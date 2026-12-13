#!/usr/bin/python3
"""Stop the build when the image has parts of two days' updates from Fedora.

The build installs Fedora's updates once, in common.yml's first step. Every
later step only installs: it takes the newest version of what it adds and
upgrades only what that needs. So every step has to see the same list of
Fedora's updates. When a later one sees another list (dnf drew a mirror that
lags behind Fedora's daily push for one of them, or Fedora pushed in between),
the image gets part of a day's updates. On 2026-12-12 a build ended up with
116 of a day's 238 updated packages, with KDE Frameworks at two versions, and
every other check passed.

wait-for-fedora-updates.py keeps most of that from happening. This catches
the rest. Right after the first upgrade it writes down which list of updates
dnf has and every package's version. After the last package change it looks
again, and stops the build when dnf has another list, or when a package of
Fedora's that was there at the first upgrade is at another of Fedora's
versions. A package that was removed since, or replaced by one from another
repository, is the recipe's doing and passes.

    check-fedora-updates.py --note [--root DIR]    right after the first upgrade
    check-fedora-updates.py [--root DIR]           after the last package change
"""

import glob
import hashlib
import os
import re
import subprocess
import sys
import time

# Under /var, which BlueBuild empties when the build is done. The check takes
# its notes away itself once it has passed.
NOTES = "var/lib/monolith-build"
PACKAGES = "packages-after-first-upgrade"
LIST = "updates-list-after-first-upgrade"

QUERY = r"%{NAME}.%{ARCH}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{VENDOR}\n"
FEDORA = "Fedora Project"
SHOWN = 20

# dnf keeps each repository's list in a folder named after the repository and
# a checksum of its address.
CACHE = "var/cache/libdnf5"
FOLDER = "updates-" + "[0-9a-f]" * 16
REVISION = re.compile(rb"<revision>(\d{9,10})</revision>")

USAGE = "usage: check-fedora-updates.py [--note] [--root DIR]"


class Failed(Exception):
    pass


def dnfs_list(root):
    """What names the list of updates dnf has, as "made 2026-12-12 00:28 UTC, checksum 664ab371848c".

    Fedora numbers its lists by the time. None when dnf keeps no list of the
    repository where this looks.
    """
    found = []
    for folder in glob.glob(os.path.join(root, CACHE, FOLDER)):
        repomd = os.path.join(folder, "repodata/repomd.xml")
        if os.path.isfile(repomd):
            found.append((os.stat(repomd).st_mtime_ns, repomd))
    if not found:
        return None
    with open(max(found)[1], "rb") as f:
        repomd = f.read()
    revision = REVISION.search(repomd)
    when = time.strftime("made %Y-%m-%d %H:%M UTC, ", time.gmtime(int(revision.group(1)))) if revision else ""
    return f"{when}checksum {hashlib.sha256(repomd).hexdigest()[:12]}"


def installed():
    """What rpm lists now, as the lines of QUERY."""
    try:
        query = subprocess.run(["rpm", "-qa", "--queryformat", QUERY], capture_output=True, text=True)
    except OSError as error:
        raise Failed(f"rpm can't be run ({error.strerror})") from None
    if query.returncode != 0:
        lines = query.stderr.strip().splitlines()
        raise Failed(f"rpm could not list the packages ({lines[-1] if lines else f'exit status {query.returncode}'})")
    return query.stdout


def packages(text, source):
    """{name.arch: {version: vendor}} from the lines of QUERY."""
    found = {}
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) != 3 or not all(fields):
            raise Failed(f"{source} has a line that isn't a package, a version and a vendor: {line!r}")
        name, version, vendor = fields
        found.setdefault(name, {})[version] = vendor
    return found


def fedoras(versions):
    return {version for version, vendor in versions.items() if vendor == FEDORA}


def plain(versions):
    """Versions as people write them: without an epoch of 0."""
    return ", ".join(sorted(version.removeprefix("0:") for version in versions))


def note(root):
    notes = os.path.join(root, NOTES)
    listing = installed()
    watched = sum(1 for versions in packages(listing, "rpm's list").values() if fedoras(versions))
    if not watched:
        raise Failed(f'rpm lists no package whose vendor is "{FEDORA}", so there is nothing to compare later')
    os.makedirs(notes, exist_ok=True)
    with open(os.path.join(notes, PACKAGES), "w", encoding="utf-8") as f:
        f.write(listing)
    which = dnfs_list(root)
    if which:
        with open(os.path.join(notes, LIST), "w", encoding="utf-8") as f:
            f.write(which + "\n")
        told = f"which list of updates dnf has ({which})"
    else:
        if os.path.exists(os.path.join(notes, LIST)):
            os.remove(os.path.join(notes, LIST))
        told = f"no list of updates, because dnf keeps none under /{CACHE}"
    print(f"Fedora's updates: wrote down the versions of Fedora's {watched} packages after the first upgrade, and "
          f"{told}.")


def check(root):
    notes = os.path.join(root, NOTES)
    try:
        with open(os.path.join(notes, PACKAGES), encoding="utf-8") as f:
            before = packages(f.read(), "The list from the first upgrade")
    except FileNotFoundError:
        raise Failed("there is no list of packages from the first upgrade. common.yml's first module has to run "
                     "`check-fedora-updates.py --note` right after its `dnf5 -y upgrade`") from None
    try:
        with open(os.path.join(notes, LIST), encoding="utf-8") as f:
            list_then = f.read().strip()
    except FileNotFoundError:
        list_then = None
    list_now = dnfs_list(root)
    now = packages(installed(), "rpm's list")

    watched, changed = 0, []
    for name, versions in sorted(before.items()):
        was = fedoras(versions)
        if not was:
            continue
        watched += 1
        new = fedoras(now.get(name, {})) - set(versions)
        if new:
            changed.append(f"  {name}  {plain(was)} -> {plain(new)}")
    if not watched:
        raise Failed(f'the list from the first upgrade names no package whose vendor is "{FEDORA}"')

    another_list = bool(list_then and list_now and list_then != list_now)
    if another_list:
        print("Fedora's updates: dnf's list of updates changed during the build. At the first upgrade it had the "
              f"list {list_then}. Now it has the list {list_now}.", file=sys.stderr)
    if changed:
        count = len(changed)
        print(f"Fedora's updates: {count} package{'s' if count != 1 else ''} of Fedora's changed version after "
              "the first upgrade:", file=sys.stderr)
        for line in changed[:SHOWN]:
            print(line, file=sys.stderr)
        if count > SHOWN:
            print(f"  and {count - SHOWN} more", file=sys.stderr)
    if another_list:
        print("What was installed after the first upgrade can come from either list, so the image can have parts of "
              "two days' updates. Run the build again.", file=sys.stderr)
        return 1
    if changed:
        meant = "it belongs before `check-fedora-updates.py --note` in common.yml"
        if list_then and list_now:
            print("A later step changed them, though dnf has the same list of updates as at the first upgrade. "
                  f"If a step of the recipe is meant to, {meant}. If not, run the build again.", file=sys.stderr)
        else:
            print("A later step changed them. Most likely it read another list of Fedora's updates than the first "
                  f"upgrade did: run the build again. If a step of the recipe is meant to change them, {meant}.",
                  file=sys.stderr)
        return 1

    for name in (PACKAGES, LIST):
        if os.path.exists(os.path.join(notes, name)):
            os.remove(os.path.join(notes, name))
    try:
        os.rmdir(notes)
    except OSError:
        pass
    if list_then and list_now:
        print(f"Fedora's updates: dnf still has the list it had at the first upgrade ({list_now}), and none of "
              f"Fedora's {watched} packages from then changed version.")
    else:
        why = "dnf keeps none now" if list_then else "none was written down at the first upgrade"
        print(f"Fedora's updates: none of Fedora's {watched} packages from the first upgrade changed version. "
              f"Which list of updates dnf had could not be compared: {why}.")
    return 0


def main(argv):
    args = argv[1:]
    noting = args[:1] == ["--note"]
    if noting:
        args = args[1:]
    root = "/"
    if args[:1] == ["--root"] and len(args) == 2:
        root, args = args[1], []
    if args:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        if noting:
            note(root)
            return 0
        return check(root)
    except Failed as failure:
        print(f"Fedora's updates can't be checked: {failure}.", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"Fedora's updates can't be checked: {error.filename or NOTES}: {error.strerror}.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
