#!/usr/bin/python3
"""Keep a machine ID out of the image.

/etc/machine-id names one computer. An image ships the file empty, and systemd
gives each computer an ID of its own when it first starts. An image that ships
an ID gives that same ID to every computer installed from it, and the image is
public.

Fedora's base image has the file empty. But systemd's package runs
systemd-machine-id-setup when it is installed, and that fills an empty file
in. On a day when Fedora has a systemd update that its base image doesn't have
yet, the build's own `dnf5 upgrade` installs it, and the ID that program made
up stays in the image. All four editions of 2026-11-30 were published that
way.

So the recipes run this after everything that installs packages. It empties
the file when something has filled it in, and stops the build when the file
still isn't fit to publish. It never prints an ID.

    empty-machine-id.py [--root DIR]
"""

import os
import stat
import sys

# What systemd writes there itself while a computer's first start is under
# way. An image may carry it to ask for that start's one-time setup; see
# machine-id(5), "First Boot Semantics".
FIRST_START = b"uninitialized"


def main(argv):
    args = argv[1:]
    root = "/"
    if args[:1] == ["--root"] and len(args) == 2:
        root, args = args[1], []
    if args:
        print("usage: empty-machine-id.py [--root DIR]", file=sys.stderr)
        return 2
    path = os.path.join(root, "etc/machine-id")

    try:
        kind = os.lstat(path).st_mode
    except FileNotFoundError:
        print("Machine ID: the image has no /etc/machine-id, so every computer makes its own on its first start.")
        return 0
    if not stat.S_ISREG(kind):
        # Not followed and not written through: nobody has looked at what
        # such a link or folder would mean for the computers.
        print(f"/etc/machine-id is not a plain file ({stat.filemode(kind)}). Fedora's base image has an empty file "
              "there; find out what changed before an image goes out with this.", file=sys.stderr)
        return 1

    try:
        with open(path, "rb") as f:
            content = f.read()
        filled_in = bool(content) and content.strip() != FIRST_START
        if filled_in:
            # In place, so the file keeps its mode, owner and SELinux label.
            os.truncate(path, 0)
            with open(path, "rb") as f:
                content = f.read()
    except OSError as error:
        print(f"/etc/machine-id can't be read or emptied ({error.strerror}). An image must not carry a machine ID: "
              "every computer installed from it would get the same one.", file=sys.stderr)
        return 1
    if filled_in and content:
        print("/etc/machine-id still has something in it after being emptied. An image must not carry a machine "
              "ID: every computer installed from it would get the same one.", file=sys.stderr)
        return 1

    if filled_in:
        print("Machine ID: a package's install script had filled in /etc/machine-id. It is empty again, so every "
              "computer makes its own.")
    elif content:
        print("Machine ID: /etc/machine-id says uninitialized, so every computer makes its own on its first start.")
    else:
        print("Machine ID: /etc/machine-id is empty, so every computer makes its own.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
