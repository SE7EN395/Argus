"""GPU curve benchmark: light phase (finds the clock cap) + sustained heavy phase.

Reports throughput (TFLOPS), clocks, power, temperature and calculation errors.
Usage: python gpu_bench.py <label> <seconds_heavy> <out.jsonl>
"""
import json
import sys
import threading
import time

import pynvml
import torch

ABORT_TEMP_C = 87


class Sampler(threading.Thread):
    def __init__(self, h):
        super().__init__(daemon=True)
        self.h, self.rows, self.stop_evt, self.phase = h, [], threading.Event(), "idle"

    def run(self):
        while not self.stop_evt.is_set():
            try:
                self.rows.append({
                    "phase": self.phase,
                    "sm": pynvml.nvmlDeviceGetClockInfo(self.h, pynvml.NVML_CLOCK_SM),
                    "w": pynvml.nvmlDeviceGetPowerUsage(self.h) / 1000,
                    "t": pynvml.nvmlDeviceGetTemperature(self.h, 0),
                    "reasons": pynvml.nvmlDeviceGetCurrentClocksEventReasons(self.h),
                })
            except pynvml.NVMLError:
                pass
            time.sleep(0.5)


def main():
    label, heavy_s, out_path = sys.argv[1], float(sys.argv[2]), sys.argv[3]
    pynvml.nvmlInit()
    h = pynvml.nvmlDeviceGetHandleByIndex(0)
    s = Sampler(h)
    s.start()
    dev = torch.device("cuda")
    result = {"label": label, "errors": 0, "exception": None, "aborted_hot": False}
    try:
        # Light phase: low-power bursts let the GPU run at its curve's top clock.
        s.phase = "light"
        a = torch.randn(1024, 1024, device=dev, dtype=torch.float16)
        t_end = time.time() + 12
        while time.time() < t_end:
            (a @ a).sum().item()
            time.sleep(0.004)

        # Heavy phase: sustained tensor-core load, power-limited like a game.
        n = 8192
        A = torch.randn(n, n, device=dev, dtype=torch.float16)
        B = torch.randn(n, n, device=dev, dtype=torch.float16)
        ref = (A @ B).float().sum().item()
        ref_c = A @ B
        s.phase = "heavy"
        flops, t0, last_check = 0.0, time.time(), time.time()
        windows = []
        while time.time() - t0 < heavy_s:
            w0 = time.time()
            for _ in range(10):
                C = A @ B
            torch.cuda.synchronize()
            dt = time.time() - w0
            flops += 10 * 2 * n ** 3
            windows.append(10 * 2 * n ** 3 / dt / 1e12)
            if time.time() - last_check > 3:
                if not torch.equal(C, ref_c):
                    result["errors"] += 1
                last_check = time.time()
            if s.rows and s.rows[-1]["t"] >= ABORT_TEMP_C:
                result["aborted_hot"] = True
                break
        result["tflops_avg"] = flops / (time.time() - t0) / 1e12
        # Ignore the first 10 s (boost before power/thermal settle).
        tail = windows[len(windows) // 6:]
        result["tflops_sustained"] = sum(tail) / len(tail) if tail else None
        result["ref_sum"] = ref
    except Exception as e:  # driver reset / CUDA error = unstable
        result["exception"] = repr(e)
    finally:
        s.phase = "done"
        time.sleep(0.6)
        s.stop_evt.set()
        s.join(2)

    light = [r for r in s.rows if r["phase"] == "light"]
    heavy = [r for r in s.rows if r["phase"] == "heavy"]
    heavy_tail = heavy[len(heavy) // 6:]
    if light:
        result["light_max_mhz"] = max(r["sm"] for r in light)
    if heavy_tail:
        result["heavy_avg_mhz"] = sum(r["sm"] for r in heavy_tail) / len(heavy_tail)
        result["heavy_avg_w"] = sum(r["w"] for r in heavy_tail) / len(heavy_tail)
        result["heavy_max_t"] = max(r["t"] for r in heavy_tail)
        result["heavy_end_t"] = heavy_tail[-1]["t"]
        pw = sum(1 for r in heavy_tail if r["reasons"] & 0x4)      # SW power cap
        th = sum(1 for r in heavy_tail if r["reasons"] & 0x60)     # thermal slowdown
        result["power_limited_pct"] = round(100 * pw / len(heavy_tail))
        result["thermal_limited_pct"] = round(100 * th / len(heavy_tail))
    if result.get("tflops_sustained") and result.get("heavy_avg_w"):
        result["tflops_per_100w"] = 100 * result["tflops_sustained"] / result["heavy_avg_w"]
    with open(out_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(result) + "\n")
    pynvml.nvmlShutdown()


if __name__ == "__main__":
    main()
