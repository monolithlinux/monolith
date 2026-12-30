#!/usr/bin/python3
"""Keep files that did not change in layers that did not change.

chunkah splits the finished image into layers by package, and an update
downloads every layer that is not byte for byte the one the computer has.
This runs last in the build and takes away three reasons for a layer to come
out different when nothing in it changed.

What no package owns. Such a file or folder keeps the timestamp of the build.
chunkah also writes each layer's folders with timestamps capped at that
layer's own time; for its catch-all "unclaimed" layer that time is the
build's. So everything no package owns gets the timestamp 0, and the small
unowned files move out of "unclaimed" into a component of their own, whose
time is that of its newest member, here 0.

What every build writes again. A few files that packages list differ from one
day to the next for no reason a user cares about: a random key, a time inside
the file, the same lines in another order. Each took its package's layer
along every day. They join the unowned component, which changes daily anyway.

The two ways a package arrives. Fedora's base image is a day behind Fedora's
updates, so a new version first comes through the build's own dnf and a day
later with the base image. The files are the same both times. But dnf leaves
the package's timestamps, one inode per name and folders under /run, where
the base image has timestamp 0, one inode for equal files and an empty /run.
So every such package was downloaded twice. For packages built after
ROUTES_FROM both ways now give the same layer. Older packages are left as
they are, so no layer that computers already have changes because of this.

Installed systems never see any of it: ostree stores no timestamps, shows
every file and folder in /usr as 1970-01-01 (the value used here), links
equal files itself, creates /etc at deployment and mounts a tmpfs on /run.
fontconfig treats a font folder dated 0 as matching its cache. Nothing here
changes a file's content, mode or owner. The recipes run this last, after
everything that writes files.

    stabilize-layers.py [--root DIR]
"""

import errno
import glob
import os
import stat
import subprocess
import sys
import time

# Files that get a chunkah component, and so a layer, of their own instead of
# sharing one with unrelated files: (directory, component, update interval).
# With a * it is a pattern for files and directories that not every edition has.
COMPONENTS = (
    # Installed by the fonts module in common.yml; Nerd Fonts releases a few
    # times a year.
    ("/usr/share/fonts/nerd-fonts", b"nerd-fonts", b"quarterly"),
    # Rebuilt by every build because they record folder timestamps; on their
    # own, their changes no longer pull other files' layers along.
    ("/usr/lib/fontconfig/cache", b"fontconfig-cache", b"daily"),
    # Homebrew, 102 MB that only change when common.yml names another build of it.
    ("/usr/share/monolith/homebrew.tar.zst*", b"homebrew", b"yearly"),
    # COSMIC's themes and wallpapers, 60 MB that only change when
    # install-cosmic-theme-bundles.sh gets a new commit.
    ("/usr/share/backgrounds/cosmic/seth-*", b"cosmic-theme-bundles", b"quarterly"),
    ("/usr/share/backgrounds/cosmic/system76-*", b"cosmic-theme-bundles", b"quarterly"),
    ("/usr/share/cosmic/com.system76.CosmicThemeBundle.*", b"cosmic-theme-bundles", b"quarterly"),
    ("/usr/share/icons/Universe - *", b"cosmic-theme-bundles", b"quarterly"),
)

# The small unowned files. Files from 1 MiB up already get a layer each from
# chunkah. What stays in "unclaimed" are links, which cannot carry the tag,
# and the files of packages chunkah does not see: it keeps one package per
# name, and many are installed as 64-bit and as 32-bit.
UNOWNED = (b"unowned", b"daily")
OWN_LAYER_SIZE = 1 << 20

# Files a package lists that differ in every build although nothing a user
# would notice changed. Tagged like the unowned files, so that they stop
# changing their package's layer.
REWRITTEN = (
    # brlapi's install script writes a random key.
    "/etc/brlapi.key",
    # update-ca-trust stores the time it ran in every entry.
    "/etc/pki/ca-trust/extracted/java/cacerts",
    # Two accounts made during the build carry the day they were made.
    "/etc/shadow",
    # xmlcatalog writes the same lines in another order every time.
    "/etc/sgml/catalog",
    "/etc/sgml/*.cat",
    # The recipe's `dnf versionlock add` writes the time into a comment.
    "/etc/dnf/versionlock.toml",
    # dnf5's own record of the build's transactions.
    "/usr/lib/sysimage/libdnf5/*",
    # Carries the base image's date.
    "/usr/lib/os-release",
    # Byte code of an empty file; its header holds the time of Fedora's image build.
    "/usr/lib/python3*/site-packages/sepolgen/__pycache__/__init__.*.pyc",
)

# Written when the kernel package is installed, named after a random machine ID,
# so it differed in every build. Installed systems get their boot entries from
# bootc/ostree, never from the image's /boot.
BUILD_BOOT_ENTRIES = "/boot/loader/entries/*.conf"

# Mounts and scratch space of the build container, and ostree's /sysroot, which
# the image build leaves out: not image content.
SKIP = {"/proc", "/sys", "/dev", "/tmp", "/var", "/sysroot"}

# Listed by a package but not part of its payload, such as /etc/ld.so.cache, and
# rewritten at build time: pinned like unowned files, but left to chunkah's own
# placement, which may be the package's layer.
RPMFILE_GHOST = 64

# Packages built after this moment (2026-12-13 00:00 UTC) come out the same
# whichever way they arrived; see "The two ways a package arrives" above. It
# is also the time folders get from then on instead of the build's, in every
# layer whose own time is later. It is the day the date was set: the images
# published until then held nothing built later, apart from the NVIDIA
# module every build compiles itself, so no layer that computers had changed
# because of it. Moving it changes every layer newer than the earlier of the
# two dates, once.
ROUTES_FROM = 1797120000

# The image's package database, and the copy the base image carries of its
# own. The build's dnf writes to the first; the second still lists what
# Fedora's image came with, until BlueBuild links the two again after this
# script.
DATABASE = "/usr/share/rpm"
BASE_DATABASE = "/usr/lib/sysimage/rpm-ostree-base-db"

QUERY = ("P\t%{NAME}\t%{ARCH}\t%{VENDOR}\t%{BUILDTIME}\t%{INSTALLTIME}\t%{NEVRA}\n"
         "[F\t%{FILEFLAGS}\t%{FILEMODES}\t%{FILEINODES}\t%{FILENLINKS}\t%{FILENAMES}\n]")
BASE_QUERY = "%{NAME}\t%{ARCH}\t%{VENDOR}\t%{BUILDTIME}\t%{NEVRA}\n"

# A name nothing else uses, for the moment a file or link is written again.
SPARE = ".stabilize-layers"

# The image's "/" on disk. Only the tests set it.
ROOT = ""


def walk(top, device):
    """Yield (path, lstat) of every entry below top, skipping SKIP and anything mounted from elsewhere.

    A folder comes before what is in it.
    """
    pending = [top]
    while pending:
        folder = pending.pop()
        with os.scandir(ROOT + folder) as found:
            for entry in found:
                path = os.path.join(folder, entry.name)
                if path in SKIP:
                    continue
                info = entry.stat(follow_symlinks=False)
                if info.st_dev != device:
                    continue
                yield path, info
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)


def resolve(path):
    """Follow the links in a path of the image, staying inside the image."""
    done, todo, hops = "/", [part for part in path.split("/") if part], 0
    while todo:
        part = todo.pop(0)
        if part == ".":
            continue
        if part == "..":
            done = os.path.dirname(done)
            continue
        step = os.path.join(done, part)
        try:
            target = os.readlink(ROOT + step)
        except OSError:
            done = step
            continue
        hops += 1
        if hops > 40:
            return path
        todo = [part for part in target.split("/") if part] + todo
        if target.startswith("/"):
            done = "/"
    return done


def rpm(*arguments):
    return subprocess.run(["rpm", *arguments], check=True, capture_output=True, text=True).stdout


def copy_bytes(source, target):
    with open(source, "rb") as reader, open(target, "xb") as writer:
        while block := reader.read(1 << 20):
            writer.write(block)


def base_packages():
    """Return {(name, arch): (vendor, build time, NEVRA)} for the packages Fedora's base image came with.

    None when that cannot be known. rpm gets a copy of the database to read,
    because it writes beside the one it opens.
    """
    ours = os.path.join(ROOT + DATABASE, "rpmdb.sqlite")
    theirs = os.path.join(ROOT + BASE_DATABASE, "rpmdb.sqlite")
    scratch = f"{ROOT}/tmp/stabilize-layers.{os.getpid()}"
    try:
        if os.path.samestat(os.stat(ours), os.stat(theirs)):
            print("warning: the base image's package list is the image's own; packages that arrived ahead of the "
                  "base image keep their timestamps today", file=sys.stderr)
            return None
        os.makedirs(scratch)
        for name in os.listdir(ROOT + BASE_DATABASE):
            if name.startswith("rpmdb.sqlite"):
                copy_bytes(os.path.join(ROOT + BASE_DATABASE, name), os.path.join(scratch, name))
        listing = rpm("--dbpath", scratch, "-qa", "--qf", BASE_QUERY)
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"warning: cannot read the base image's package list ({error}); packages that arrived ahead of the "
              "base image keep their timestamps today", file=sys.stderr)
        return None
    finally:
        try:
            for name in os.listdir(scratch):
                os.remove(os.path.join(scratch, name))
            os.rmdir(scratch)
        except OSError:
            # Never made, or not ours to remove; BlueBuild empties /tmp after this script.
            pass
    base = {}
    for line in listing.splitlines():
        fields = line.split("\t")
        if len(fields) == 5 and fields[3].isdigit():
            base[(fields[0], fields[1])] = (fields[2], int(fields[3]), fields[4])
    return base


class Listed:
    """What the package database says about the image's files. Paths are resolved through merged-/usr links."""

    def __init__(self):
        self.entries = {}           # path -> the file types packages list it with
        self.ghosts = set()         # listed by a package, but not part of its payload
        self.sets = {}              # path -> (package, inode): names one package installs as hard links
        self.late = set()           # files and links of packages built after ROUTES_FROM
        self.ahead = {}             # files and links of packages that arrived ahead of the base -> install time
        self.ahead_folders = set()  # the folders those packages list
        self.by_build = set()       # what a package lists that the build's dnf installs on any day
        self.base_folders = set()   # folders listed by packages the base image has too
        self.below_base = set()     # folders with a file or link of such a package somewhere below
        self.packages = self.late_packages = self.ahead_packages = 0


def package_entries(base):
    """Read the image's package database into a Listed.

    base is base_packages()'s answer. A package the base image has too, from
    the same vendor but in another build, arrived ahead of the base: Fedora
    had the update before its image did. A package of another vendor under
    the same name is one Monolith swaps in every day, and never comes with
    the base.
    """
    listed = Listed()
    resolved_dirs = {}
    number = installed = 0
    late = ahead = with_base = False
    for line in rpm("-qa", "--qf", QUERY).splitlines():
        fields = line.split("\t", 5 if line.startswith("F\t") else -1)
        if fields[0] == "P" and len(fields) == 7:
            name, arch, vendor, nevra = fields[1], fields[2], fields[3], fields[6]
            built = int(fields[4]) if fields[4].isdigit() else 0
            installed = int(fields[5]) if fields[5].isdigit() else 0
            number += 1
            theirs = (base or {}).get((name, arch))
            with_base = theirs is not None and theirs[0] == vendor
            late = built > ROUTES_FROM
            ahead = late and with_base and theirs[1:] != (built, nevra)
            listed.late_packages += late
            listed.ahead_packages += ahead
            continue
        if fields[0] != "F" or len(fields) != 6:
            continue
        flags, mode, inode, links, path = fields[1:]
        parent, name = os.path.split(path)
        if parent not in resolved_dirs:
            resolved_dirs[parent] = resolve(parent)
        path = os.path.join(resolved_dirs[parent], name)
        if int(flags) & RPMFILE_GHOST:
            listed.ghosts.add(path)
            continue
        kind = stat.S_IFMT(int(mode))
        listed.entries.setdefault(path, set()).add(kind)
        if not with_base:
            listed.by_build.add(path)
        if kind == stat.S_IFDIR:
            if with_base:
                listed.base_folders.add(path)
            if ahead:
                listed.ahead_folders.add(path)
        elif kind in (stat.S_IFREG, stat.S_IFLNK):
            if kind == stat.S_IFREG and links.isdigit() and int(links) > 1:
                listed.sets[path] = (number, inode)
            if late:
                listed.late.add(path)
            if ahead:
                listed.ahead[path] = min(installed, listed.ahead.get(path, installed))
            if with_base:
                above = resolved_dirs[parent]
                while above not in listed.below_base:
                    listed.below_base.add(above)
                    above = os.path.dirname(above)
    # A path that a package ahead of the base shares with one the build's dnf
    # installs on any day, like its 32-bit twin, gets its times from rpm
    # whichever way the first package came.
    for path in listed.by_build:
        listed.ahead.pop(path, None)
        listed.ahead_folders.discard(path)
    listed.packages = number
    return listed


def set_component(path, component, interval):
    os.setxattr(ROOT + path, "user.component", component, follow_symlinks=False)
    os.setxattr(ROOT + path, "user.update-interval", interval, follow_symlinks=False)


def component_of(path):
    try:
        return os.getxattr(ROOT + path, "user.component", follow_symlinks=False)
    except OSError as error:
        if error.errno == errno.ENODATA:
            return None
        raise


def tag(pattern, component, interval):
    tops = [top[len(ROOT):] for top in sorted(glob.glob(glob.escape(ROOT) + pattern))]
    if not tops and "*" not in pattern:
        print(f"warning: {pattern} is missing; nothing to tag as {component.decode()}", file=sys.stderr)
    tagged = 0
    for top in tops:
        info = os.lstat(ROOT + top)
        for path, info in walk(top, info.st_dev) if stat.S_ISDIR(info.st_mode) else [(top, info)]:
            if stat.S_ISREG(info.st_mode):
                set_component(path, component, interval)
                tagged += 1
    return tagged


def remove_leftovers(device):
    """Empty /run and remove /tmp's dot names: what install scripts leave there on the days dnf runs them.

    BlueBuild's own cleanup after this script takes /tmp/* but no dot names.
    Mounts of the build container are on another device and stay.
    """
    leftovers = list(walk("/run", device)) if os.path.isdir(ROOT + "/run") else []
    if os.path.isdir(ROOT + "/tmp"):
        with os.scandir(ROOT + "/tmp") as found:
            hidden = [(os.path.join("/tmp", entry.name), entry.stat(follow_symlinks=False))
                      for entry in found if entry.name.startswith(".")]
        for path, info in hidden:
            if info.st_dev == device:
                leftovers.append((path, info))
                if stat.S_ISDIR(info.st_mode):
                    leftovers.extend(walk(path, device))
    removed = 0
    for path, info in reversed(leftovers):
        try:
            if stat.S_ISDIR(info.st_mode):
                os.rmdir(ROOT + path)
            else:
                os.unlink(ROOT + path)
            removed += 1
        except OSError:
            # A mount point, or a folder with one below it.
            pass
    return removed


def attributes(path):
    return {name: os.getxattr(ROOT + path, name, follow_symlinks=False)
            for name in os.listxattr(ROOT + path, follow_symlinks=False)}


def same_bytes(one, other):
    with open(ROOT + one, "rb") as first, open(ROOT + other, "rb") as second:
        while True:
            block = first.read(1 << 20)
            if block != second.read(1 << 20):
                return False
            if not block:
                return True


def same_entry(one, other):
    """Whether two names hold the same thing: type, mode, owner, time, attributes and content."""
    first, second = os.lstat(ROOT + one), os.lstat(ROOT + other)
    if ((first.st_mode, first.st_uid, first.st_gid, first.st_size, first.st_mtime_ns)
            != (second.st_mode, second.st_uid, second.st_gid, second.st_size, second.st_mtime_ns)):
        return False
    if attributes(one) != attributes(other):
        return False
    if stat.S_ISLNK(first.st_mode):
        return os.readlink(ROOT + one) == os.readlink(ROOT + other)
    return same_bytes(one, other)


def link_again(first, other):
    """Make other a hard link to first, which it was until a moment ago."""
    spare = other + SPARE
    os.link(ROOT + first, ROOT + spare, follow_symlinks=False)
    os.replace(ROOT + spare, ROOT + other)


def own_inode(names):
    """Write names, which share an inode with other names, again so that they share one among themselves only.

    The new file or link is checked against the old one before it takes its
    place, so a name never ends up holding anything but what it held.
    Returns how many names were given the new inode.
    """
    first, spare = names[0], names[0] + SPARE
    info = os.lstat(ROOT + first)
    for other in names[1:]:
        if not os.path.samestat(os.lstat(ROOT + other), info):
            raise OSError(errno.ESTALE, "the names no longer share an inode", other)
    if stat.S_ISLNK(info.st_mode):
        os.symlink(os.readlink(ROOT + first), ROOT + spare)
    elif stat.S_ISREG(info.st_mode):
        copy_bytes(ROOT + first, ROOT + spare)
    else:
        return 0
    try:
        os.chown(ROOT + spare, info.st_uid, info.st_gid, follow_symlinks=False)
        if stat.S_ISREG(info.st_mode):
            os.chmod(ROOT + spare, stat.S_IMODE(info.st_mode))
        for name, value in attributes(first).items():
            os.setxattr(ROOT + spare, name, value, follow_symlinks=False)
        os.utime(ROOT + spare, ns=(info.st_atime_ns, info.st_mtime_ns), follow_symlinks=False)
        if not same_entry(first, spare):
            raise OSError(errno.EIO, "the copy differs from the original", first)
        os.replace(ROOT + spare, ROOT + first)
    except BaseException:
        if os.path.lexists(ROOT + spare):
            os.unlink(ROOT + spare)
        raise
    for other in names[1:]:
        link_again(first, other)
    return len(names)


def separate_twins(names, listed):
    """Give the names of packages built after ROUTES_FROM an inode of their own.

    The base image stores equal files once, and equal links too, so there two
    names can share an inode although no package asked for that, and chunkah
    then writes the second as a hard link to the first. dnf writes each name
    separately. Names that one package installs as hard links stay together
    either way. names maps an inode to the names the image has for it.
    """
    separated = failed = 0
    for paths in names.values():
        if len(paths) < 2 or not any(path in listed.late for path in paths):
            continue
        parts = {}
        for path in sorted(paths):
            parts.setdefault(listed.sets.get(path, path), []).append(path)
        moving = [part for part in parts.values() if any(path in listed.late for path in part)]
        if len(moving) == len(parts):
            # Nothing else keeps the inode, so the first of them may.
            moving = moving[1:]
        for part in moving:
            try:
                separated += own_inode(part)
            except OSError as error:
                failed += 1
                if failed <= 5:
                    print(f"warning: {part[0]} stays linked to its twin: {error}", file=sys.stderr)
    if failed > 5:
        print(f"warning: {failed} names in all stay linked to a twin", file=sys.stderr)
    return separated


def date_ahead(listed):
    """Date the files and links of packages that arrived ahead of the base image 0, as that image dates them.

    A file the build wrote after installing its package keeps its time: it
    gets the build's time by either way. Names that share an inode are done
    as one: where changing one of them gives it an inode of its own (an
    overlay does that to a file from an earlier build step), the others are
    linked to it again.
    """
    dated, linked, failed = 0, {}, []
    for path, installed in listed.ahead.items():
        try:
            info = os.lstat(ROOT + path)
            kind = stat.S_IFMT(info.st_mode)
            if kind not in (stat.S_IFREG, stat.S_IFLNK) or kind not in listed.entries.get(path, ()):
                continue
            if info.st_mtime_ns == 0 or info.st_mtime_ns >= installed * 10**9:
                continue
            if kind == stat.S_IFREG and info.st_nlink > 1:
                linked.setdefault(info.st_ino, []).append(path)
                continue
            os.utime(ROOT + path, ns=(0, 0), follow_symlinks=False)
            dated += 1
        except FileNotFoundError:
            pass
        except OSError as error:
            failed.append(f"{path}: {error.strerror}")
    for paths in linked.values():
        paths.sort()
        try:
            os.utime(ROOT + paths[0], ns=(0, 0))
            first = os.lstat(ROOT + paths[0])
            for other in paths[1:]:
                second = os.lstat(ROOT + other)
                # Still the old time: the name was left behind on an inode of its own.
                if second.st_mtime_ns != 0 or not os.path.samestat(second, first):
                    if not same_bytes(paths[0], other):
                        raise OSError(errno.EIO, "the names no longer hold the same bytes", other)
                    link_again(paths[0], other)
            dated += len(paths)
        except OSError as error:
            failed.append(f"{paths[0]} and its hard links: {error.strerror}")
    for line in failed[:5]:
        print(f"warning: cannot date {line}", file=sys.stderr)
    if len(failed) > 5:
        print(f"warning: {len(failed)} files and links in all keep their package's timestamp", file=sys.stderr)
    return dated


def stabilize_unowned(entries, names, listed):
    """Date 0 the files and links no package owns and tag the small files, and the REWRITTEN ones, as unowned."""
    rewritten = set()
    for pattern in REWRITTEN:
        rewritten.update(path[len(ROOT):] for path in glob.glob(ROOT + pattern))
    pinned = tagged = moved = 0
    tagging = True
    for path, info in entries:
        kind = stat.S_IFMT(info.st_mode)
        again = kind == stat.S_IFREG and path in rewritten
        # Only the type a package lists counts: /opt is a package folder but a
        # link on disk, and chunkah layers it as unowned.
        if not again and (kind in listed.entries.get(path, ()) or kind not in (stat.S_IFREG, stat.S_IFLNK)):
            continue
        # A file with more than one name in the image may also be a package
        # file. A second name under /sysroot, which every file of the base
        # image has, is not in names.
        if kind == stat.S_IFREG and info.st_nlink > 1 and names.get(info.st_ino) != [path]:
            continue
        if info.st_mtime_ns != 0:
            os.utime(ROOT + path, ns=(0, 0), follow_symlinks=False)
            pinned += 1
        if not tagging or kind != stat.S_IFREG:
            continue
        if not again and (info.st_size >= OWN_LAYER_SIZE or path in listed.ghosts or path.startswith("/run/")):
            continue
        try:
            before = component_of(path)
            if before is None or (again and before != UNOWNED[0]):
                set_component(path, *UNOWNED)
                tagged += not again
                moved += again
        except OSError as error:
            # Only the layer split depends on the tags, so keep pinning.
            print(f"warning: cannot tag {path} for chunkah: {error.strerror}", file=sys.stderr)
            tagging = False
    return pinned, tagged, moved


def base_dates_it(path, listed):
    """Whether the base image's copy of a folder would carry the time of the day's pull, not 0.

    The base image has an entry of its own, dated 0, only for the folders;
    podman makes every folder above a packaged file or link itself when it
    unpacks one, with the time of doing so. And whatever the build puts into
    a folder moves the folder's time as well.
    """
    if path in listed.below_base:
        return True
    with os.scandir(ROOT + path) as found:
        for entry in found:
            if not entry.is_dir(follow_symlinks=False) or os.path.join(path, entry.name) not in listed.base_folders:
                return True
    return False


def date_folders(entries, listed):
    """Give every folder the time it would have had on any other day.

    No package owns it: 0. A package that arrived ahead of the base image
    lists it: what the base image's copy would have. Any other: its own time,
    as it was before this script wrote anything into it, but ROUTES_FROM at
    the latest. Until that date has passed this leaves a packaged folder as
    it is; after it, the folders of a layer no longer carry the day's time.
    Returns how many unowned and how many packaged folders it changed.
    """
    limit = ROUTES_FROM * 10**9
    unowned = packaged = failed = 0
    for path, info in entries:
        if not stat.S_ISDIR(info.st_mode):
            continue
        owned = stat.S_IFDIR in listed.entries.get(path, ())
        try:
            if not owned:
                wanted = 0
            elif path in listed.ahead_folders:
                wanted = limit if base_dates_it(path, listed) else 0
            else:
                wanted = min(info.st_mtime_ns, limit)
            if os.lstat(ROOT + path).st_mtime_ns != wanted:
                os.utime(ROOT + path, ns=(wanted, wanted), follow_symlinks=False)
                unowned += not owned
                packaged += owned
        except FileNotFoundError:
            pass
        except OSError as error:
            failed += 1
            if failed == 1:
                print(f"warning: cannot set the time of {path}: {error.strerror}", file=sys.stderr)
    if failed > 1:
        print(f"warning: {failed} folders in all keep the time they had", file=sys.stderr)
    return unowned, packaged


def main(argv):
    global ROOT
    args = argv[1:]
    if args[:1] == ["--root"] and len(args) == 2:
        ROOT, args = args[1].rstrip("/"), []
    if args:
        print("usage: stabilize-layers.py [--root DIR]", file=sys.stderr)
        return 2
    started = time.monotonic()
    device = os.lstat(ROOT + "/").st_dev

    boot_entries = glob.glob(ROOT + BUILD_BOOT_ENTRIES)
    for path in boot_entries:
        os.remove(path)
    print(f"Removed {len(boot_entries)} build-time boot entries.")
    try:
        for pattern, component, interval in COMPONENTS:
            tagged = tag(pattern, component, interval)
            if tagged or "*" not in pattern:
                print(f"Tagged {tagged} files in {pattern} as {component.decode()}.")
    except OSError as error:
        # Only the layer split depends on the tags, so keep building.
        print(f"warning: cannot tag files for chunkah: {error}", file=sys.stderr)
    print(f"Removed {remove_leftovers(device)} leftovers of the build under /run and /tmp.")

    base = base_packages()
    listed = package_entries(base)
    if base is not None:
        # In the build's log this shows that the base image's list really is the base image's.
        print(f"The image has {listed.packages} packages; Fedora's base image came with {len(base)}.")
    entries, names = [], {}
    for path, info in walk("/", device):
        entries.append((path, info))
        if info.st_nlink > 1 and not stat.S_ISDIR(info.st_mode):
            names.setdefault(info.st_ino, []).append(path)

    separated = separate_twins(names, listed) if listed.late else 0
    dated = date_ahead(listed)
    pinned, tagged, moved = stabilize_unowned(entries, names, listed)
    unowned_folders, packaged_folders = date_folders(entries, listed)
    print(f"Pinned the timestamps of {pinned + unowned_folders} files and folders no package owns; "
          f"tagged {tagged} of them as unowned.")
    print(f"Tagged {moved} files that every build writes again as unowned.")
    since = time.strftime("%Y-%m-%d", time.gmtime(ROUTES_FROM))
    if listed.late_packages:
        print(f"Packages built after {since}: {listed.late_packages}, {listed.ahead_packages} of them ahead of "
              f"Fedora's base image. Gave {separated} of their names an inode of their own, dated {dated} of their "
              f"files and links 0 and set the time of {packaged_folders} folders.")
    else:
        print(f"No package in the image was built after {since}, so every package's layer is left as it is.")
    print(f"Took {time.monotonic() - started:.0f} seconds.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
