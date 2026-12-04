# Argus

Fan and temperature control for HP Victus laptops.

**Early version.** It has been tested on one laptop. Please read the warning below before installing it.

![The Argus window: temperatures, fan speeds and the fan curve](docs/fans.png)

*Pictures show made-up readings.*

## Features

- Automatic, target-temperature or manual fan control
- Limits the CPU if it stays too hot
- Live temperatures, fan speeds and alerts
- Game profiles: Argus starts a game from a safe preset and suggests changes from how your laptop performed
- Finds games from the common launchers and from folders you choose
- An FPS overlay
- A short setup on first start

## Supported laptops

Tested on the Victus 15-fb3xxx (board `8E5F`). Other Victus models only monitor until you allow control.
On any other PC Argus can only monitor.

## Requirements

- Windows 11
- Administrator rights

Optional:

- **AMD Ryzen Master SDK**, on AMD processors: fast CPU temperature readings. Argus looks for it in
  `C:\Program Files\AMD\RyzenMasterSDK`. Without it Argus uses a Windows sensor that updates only every few seconds.
- **MSI Afterburner**, for GPU curves
- **PresentMon**, for FPS (Argus uses the copy that comes with some AMD and NVIDIA drivers)

## Install

1. From the [latest release](https://github.com/SE7EN395/Argus/releases/latest), download
   **`Argus-<version>-windows.zip`** (not "Source code").
2. Right-click it, choose **Extract All**, and open the extracted `Argus` folder.
3. Double-click **`Install.cmd`** and approve the administrator prompt.

The ZIP brings its own copy of Python, so you do not need to install anything first. Argus is copied to
`C:\Program Files\Argus`, starts now and at every logon, and appears in the system tray and the Start menu.

The files are not signed, so Windows may warn you about a download from the internet. Only continue if you got the
ZIP from this repository's releases page.

On first start Argus shows what it found and asks a few everyday options. On a tested model it also asks for a
fan style. You can skip the setup, or open it again with **Settings > Run setup again**.

![The fan style page of the first-start setup](docs/setup.png)

## Update

Quit Argus from its tray icon, download and extract the newer ZIP, and double-click its `Install.cmd`.

## Uninstall

Quit Argus from its tray icon (this hands the fans back to the HP BIOS and restores your power settings), then
double-click **`Uninstall.cmd`** in the extracted folder. If you deleted the folder, download the ZIP again.

Your settings, history and logs stay in `%APPDATA%\Argus`; delete that folder if you do not want them. A custom GPU
curve you saved stays in your MSI Afterburner profiles.

## From source

With Python 3.12 from [python.org](https://www.python.org/downloads/) (with the `py` launcher, not the Microsoft
Store version), get the code and run in its folder:

    py -3.12 -m pip install -r requirements.txt
    powershell -ExecutionPolicy Bypass -File .\update.ps1

If the installer cannot find Python, add `-PythonDir "<the folder that holds pythonw.exe>"` to the second command.

## Problems and other models

In Argus, open **Settings** and press **Copy diagnostics**, then paste it into a
[new issue](https://github.com/SE7EN395/Argus/issues/new/choose). It leaves out your names and folders; read it
before you post it. Reports from other Victus models are very welcome.

## Warning

Argus runs as administrator and changes fan speeds, Windows power settings and, if you ask it to, GPU settings.
Use it at your own risk. It is not affiliated with HP.

## License

[MIT](LICENSE). The release ZIP also holds Python and the packages in `requirements.txt`, each under its own
license (in the ZIP's `python` folder).
