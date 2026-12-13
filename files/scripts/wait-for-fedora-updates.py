#!/usr/bin/python3
"""Have dnf fetch Fedora's current list of updates before anything is installed.

Fedora makes a new list of updates once a day, and its mirrors take hours to
get it. Meanwhile Fedora's mirror list still hands out mirrors that have the
list of the day before, and dnf takes that list without a word. A build has
dnf fetch the list at least twice: for its first step, `dnf5 -y upgrade`, and
again when a later step installs a file by its path, because dnf then wants
the file names too. Each time dnf draws another mirror. When two draws give
two lists, part of the image comes from one day's updates and part from the
other's. On 2026-12-12 a build's first draw was the older list. Its upgrade
found nothing, and later installs pulled in 116 of that day's 238 updated
packages, with KDE Frameworks at two versions. Every check passed.

So common.yml runs this before the upgrade. It has dnf fetch the list with
the file names, so that no later step has to fetch it again. Then it looks at
what dnf got, and has dnf fetch it again until it is the list that Fedora's
mirror list calls the current one. After ten minutes it stops asking, says so
and lets the build go on with the older list. check-fedora-updates.py stops
the build at the end if dnf has another list by then.

    wait-for-fedora-updates.py [--root DIR] [--tries N] [--pause SECONDS]
"""

import glob
import hashlib
import os
import re
import subprocess
import sys
import time

REPO = "updates"
DNF = ["dnf5", "makecache", "--refresh", "--repo", REPO,
       # The file names too. For this setting dnf adds what it is given to what it fetches anyway.
       "--setopt=optional_metadata_types=filelists",
       # Fedora's own setting lets dnf carry on without a repository it can't read.
       f"--setopt={REPO}.skip_if_unavailable=False"]
# dnf keeps each repository's list, and the mirror list it came with, in a
# folder named after the repository and a checksum of its address.
CACHE = "var/cache/libdnf5"
FOLDER = REPO + "-" + "[0-9a-f]" * 16
TRIES = 40
PAUSE = 15

SHA256 = re.compile(r'<hash type="sha256">([0-9a-f]{64})</hash>')
REVISION = re.compile(rb"<revision>(\d{9,10})</revision>")


def made(repomd):
    """' made 2026-12-12 00:28 UTC' from a list's repomd.xml: Fedora numbers its lists by the time."""
    revision = REVISION.search(repomd)
    return time.strftime(" made %Y-%m-%d %H:%M UTC", time.gmtime(int(revision.group(1)))) if revision else ""


def what_dnf_has(root):
    """(sha256 of dnf's list, when it was made, sha256 of the current list), or None.

    None when dnf keeps no list of the repository where this looks, or one
    that didn't come with a mirror list.
    """
    found = []
    for folder in glob.glob(os.path.join(root, CACHE, FOLDER)):
        repomd = os.path.join(folder, "repodata/repomd.xml")
        if os.path.isfile(repomd):
            found.append((os.stat(repomd).st_mtime_ns, folder))
    if not found:
        return None
    folder = max(found)[1]
    try:
        with open(os.path.join(folder, "repodata/repomd.xml"), "rb") as f:
            repomd = f.read()
        with open(os.path.join(folder, "metalink.xml"), encoding="utf-8", errors="replace") as f:
            mirror_list = f.read()
    except OSError:
        return None
    # The mirror list names the current list first, then the older ones it still accepts.
    current = SHA256.search(mirror_list.split("<mm0:alternates>")[0])
    if not current:
        return None
    return hashlib.sha256(repomd).hexdigest(), made(repomd), current.group(1)


def main(argv):
    args = argv[1:]
    root, tries, pause = "/", TRIES, PAUSE
    try:
        while args:
            option, value = args[0], args[1]
            if option == "--root":
                root = value
            elif option == "--tries" and int(value) > 0:
                tries = int(value)
            elif option == "--pause" and float(value) >= 0:
                pause = float(value)
            else:
                raise ValueError(option)
            args = args[2:]
    except (IndexError, ValueError):
        print("usage: wait-for-fedora-updates.py [--root DIR] [--tries N] [--pause SECONDS]", file=sys.stderr)
        return 2

    said, got_a_list, lagged = "", False, False
    for attempt in range(1, tries + 1):
        try:
            dnf = subprocess.run(DNF, capture_output=True, text=True)
        except OSError as error:
            print(f"Fedora's updates: dnf5 can't be run ({error.strerror}), so nothing can be installed either.",
                  file=sys.stderr)
            return 1
        if dnf.returncode != 0:
            lines = (dnf.stderr.strip() or dnf.stdout.strip()).splitlines()
            said = f"dnf could not fetch the list ({lines[-1].strip() if lines else f'exit status {dnf.returncode}'})"
        else:
            state = what_dnf_has(root)
            if state is None:
                # Nothing to compare: another dnf, or a repository without a mirror list. Asking again won't help.
                print("Fedora's updates: dnf fetched the list, but which one it has can't be told: it keeps no list "
                      f"of the {REPO} repository with a mirror list beside it under /{CACHE}. The build goes on. "
                      "check-fedora-updates.py stops it at the end if a later step changes packages that were "
                      "already upgraded.")
                return 0
            got_a_list = True
            have, when, current = state
            if have == current:
                again = "" if attempt == 1 else f" It took {attempt} tries" + (
                    ": the mirrors dnf drew before had an older one." if lagged else ".")
                print(f"Fedora's updates: dnf has the current list{when}.{again}")
                return 0
            lagged = True
            said = f"dnf got the list{when}, and Fedora's mirror list names another one as current"
        if attempt < tries:
            print(f"Fedora's updates: {said}. Asking again, try {attempt + 1} of {tries}.", flush=True)
            time.sleep(pause)

    after = f"after {tries} {'try' if tries == 1 else 'tries'} {said}"
    if not got_a_list:
        print(f"Fedora's updates: {after}. Without the list nothing can be upgraded.", file=sys.stderr)
        return 1
    print(f"warning: Fedora's updates: {after}. The build goes on with the list dnf has. "
          "check-fedora-updates.py stops it at the end if dnf has another one by then.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
