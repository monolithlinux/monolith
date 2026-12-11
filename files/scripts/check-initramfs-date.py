#!/usr/bin/python3
"""Stop the build when the initramfs carries the base image's date.

An update downloads every layer of the image that changed. The initramfs is
one file of about 260 MB with a layer to itself, so it is downloaded again
when a single byte of it differs. For a long time one line did: dracut copies
/etc/os-release into the initramfs, and Monolith's names the version of the
Fedora base image the build started from, such as 45.20261208.0. Fedora
builds a new base every day.

The dracut module 99monolith-initrd-release takes that version out again. If
it ever stops working (dracut writes the file somewhere else, or something
else copies os-release in), the build would still pass and every update would
quietly grow by the size of the initramfs. So the recipes run this right
after the initramfs is built: no file in it may contain the base's version.

    check-initramfs-date.py [--root DIR] [INITRAMFS ...]

Without arguments it checks every /usr/lib/modules/*/initramfs.img.
"""

import glob
import importlib.util
import os
import sys

MODULE = "/usr/lib/dracut/modules.d/99monolith-initrd-release"


def reader():
    """The startup screen's check, next to this file, knows how to read an initramfs."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "check-boot-splash.py")
    sys.dont_write_bytecode = True      # leave no __pycache__ beside the scripts
    spec = importlib.util.spec_from_file_location("check_boot_splash", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def base_version(root):
    """OSTREE_VERSION from the image's os-release, or None."""
    try:
        with open(os.path.join(root, "usr/lib/os-release"), encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    for line in lines:
        key, sep, value = line.strip().partition("=")
        if sep and key == "OSTREE_VERSION":
            return value.strip().strip("\"'") or None
    return None


def files_naming(path, version, read):
    """(the initramfs's files that contain `version`, how many entries it has)."""
    with open(path, "rb") as f:
        inside = read.Initramfs(f.read())
    wanted = version.encode()
    return sorted(name for name, (_, body) in inside.entries.items() if wanted in bytes(body)), len(inside.entries)


def main(argv):
    args = argv[1:]
    root = "/"
    if args[:1] == ["--root"]:
        if len(args) < 2:
            print("check-initramfs-date.py: --root needs a folder", file=sys.stderr)
            return 2
        root, args = args[1], args[2:]
    images = args or sorted(glob.glob(os.path.join(root, "usr/lib/modules/*/initramfs.img")))

    problems = []
    entries = 0
    version = base_version(root)
    if not version:
        problems.append("/usr/lib/os-release has no OSTREE_VERSION, so there is no base version to look for.")
    elif not images:
        problems.append("There is no initramfs in /usr/lib/modules to check.")
    else:
        read = reader()
        for image in images:
            try:
                names, count = files_naming(image, version, read)
            except OSError as error:
                problems.append(f"{image}: it can't be read ({error})")
            except read.Unreadable as error:
                problems.append(f"{image}: {error}")
            else:
                entries += count
                problems += [f"{image}: {name} contains the base image's version, {version}" for name in names]

    if problems:
        print("The initramfs would be downloaded again with every update:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        print(f"{MODULE} is there to take the version out; see its module-setup.sh.", file=sys.stderr)
        return 1
    print(f"Initramfs date: none of the {entries} entries in {len(images)} initramfs contains the base image's "
          f"version, {version}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
