"""Copy installed packages (and the packages they need) into a fresh site-packages folder.

Used by install_secure.ps1 to build a small private Python for the admin-only install, instead of copying
a whole site-packages that may hold gigabytes of unrelated packages.

    python tools/pack_deps.py <target site-packages> <distribution> [<distribution> ...]

Run it with the Python you want to copy FROM. It copies exactly the files each distribution's RECORD lists
(skipping bytecode caches and anything outside site-packages), and follows the requirements recursively.
"""
import importlib.metadata as md
import os
import re
import shutil
import sys


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def requirement_wanted(req):
    """(name, wanted) for a Requires-Dist string: optional extras and other platforms are skipped."""
    name = re.split(r"[ ;<>=!~\[(]", req.strip(), maxsplit=1)[0]
    if ";" not in req:
        return name, True
    marker = req.split(";", 1)[1]
    if "extra" in marker:
        return name, False
    try:
        from packaging.markers import Marker
        return name, Marker(marker.strip()).evaluate()
    except Exception:
        return name, "sys_platform" not in marker and "platform_system" not in marker


def collect(roots):
    seen, order, todo = set(), [], list(roots)
    while todo:
        name = todo.pop()
        key = norm(name)
        if key in seen:
            continue
        seen.add(key)
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError:
            raise SystemExit(f"distribution not installed: {name}")
        order.append(dist)
        for req in dist.requires or []:
            dep, wanted = requirement_wanted(req)
            if wanted:
                todo.append(dep)
    return order


def copy_dist(dist, target):
    n = 0
    for f in dist.files or []:
        rel = str(f).replace("\\", "/")
        if rel.startswith("..") or os.path.isabs(rel) or "__pycache__" in rel or rel.endswith(".pyc"):
            continue
        src = dist.locate_file(f)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(target, *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        n += 1
    return n


def main(argv):
    if len(argv) < 3:
        raise SystemExit(__doc__)
    target, roots = argv[1], argv[2:]
    os.makedirs(target, exist_ok=True)
    for dist in collect(roots):
        n = copy_dist(dist, target)
        print(f"{dist.metadata['Name']} {dist.version}: {n} files")


if __name__ == "__main__":
    main(sys.argv)
