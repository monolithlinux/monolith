#!/usr/bin/env python3
"""stabilize-layers.py on made-up images.

Each test builds a small image in a temporary folder, with a stand-in for rpm
that prints the package lists the test describes, runs the script on it and
looks at what chunkah would then write into a layer.

    python3 tests/stabilize-layers.py
"""

import contextlib
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "files/scripts/stabilize-layers.py"

# The made-up packages' times. All lie in the past, as a real build's do: what
# the script itself writes gets the clock's time, which is later than all of them.
BUILT = 1_600_000_000       # when the packages under test were built
FROM = BUILT - 1_000        # the script's date in tests where those packages count as new
OLD = BUILT - 500_000       # a package built long before that date
PULL = BUILT + 5_000        # podman unpacked the base image
INSTALLED = BUILT + 6_000   # the build's dnf installed a package
WRITTEN = BUILT + 7_000     # a later build step wrote a file
NEVER = 4_000_000_000       # a date no package of these tests reaches

FAKE_RPM = """#!{python}
import os, sys
arguments = sys.argv[1:]
with open(os.environ["RPM_CALLS"], "a") as calls:
    calls.write(" ".join(word for word in arguments if "%" not in word) + "\\n")
which = "RPM_LIST"
if "--dbpath" in arguments:
    which = "RPM_BASE_LIST"
    copy = os.path.join(arguments[arguments.index("--dbpath") + 1], "rpmdb.sqlite")
    with open(copy) as database:
        if not database.read().startswith("the base image's packages"):
            print("error: this is not the base image's database", file=sys.stderr)
            sys.exit(1)
if os.environ.get(which + "_FAILS"):
    print("error: cannot open Packages database", file=sys.stderr)
    sys.exit(1)
with open(os.environ[which]) as listing:
    sys.stdout.write(listing.read())
"""


def load():
    spec = importlib.util.spec_from_file_location("stabilize_layers", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Image:
    """A made-up image on disk, and the package lists that go with it."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.root = self.folder / "image"
        self.lines = []        # the image's `rpm -qa`, in the script's query format
        self.base_lines = []   # the base image's
        self.folder_times = {}
        self.objects = 0
        for name in ("usr/bin", "usr/lib/fontconfig/cache", "usr/share/rpm", "usr/share/fonts/nerd-fonts",
                     "usr/lib/sysimage/rpm-ostree-base-db", "etc", "run", "tmp", "var", "sysroot/objects"):
            (self.root / name).mkdir(parents=True)
        (self.root / "bin").symlink_to("usr/bin")
        (self.root / "lib").symlink_to("usr/lib")
        # The two package databases, as large as real ones are for the script: too large to be tagged.
        for name, content in (("usr/share/rpm", "the image's packages"),
                              ("usr/lib/sysimage/rpm-ostree-base-db", "the base image's packages")):
            database = self.root / name / "rpmdb.sqlite"
            database.write_text(content)
            os.truncate(database, 1 << 20)
            os.utime(database, ns=(0, 0))
        fake = self.folder / "bin"
        fake.mkdir()
        (fake / "rpm").write_text(FAKE_RPM.format(python=sys.executable))
        (fake / "rpm").chmod(0o755)

    def path(self, name):
        return self.root / name.lstrip("/")

    def folder_at(self, name, time=PULL, mode=0o755):
        self.path(name).mkdir(parents=True, exist_ok=True)
        self.path(name).chmod(mode)
        self.folder_times[name] = time
        return name

    def file(self, name, content="x", time=0, mode=0o644, size=None):
        path = self.path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        if size is not None:
            os.truncate(path, size)
        path.chmod(mode)
        os.utime(path, ns=(time * 10**9, time * 10**9))
        return name

    def link(self, name, target, time=0):
        path = self.path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
        os.utime(path, ns=(time * 10**9, time * 10**9), follow_symlinks=False)
        return name

    def same_inode(self, name, existing):
        """Another name for what is at existing: a hard link, to a file or to a link."""
        self.path(name).parent.mkdir(parents=True, exist_ok=True)
        os.link(self.path(existing), self.path(name), follow_symlinks=False)
        return name

    def object_for(self, name):
        """The second name every file of the base image has: its object under /sysroot."""
        self.objects += 1
        os.link(self.path(name), self.root / "sysroot/objects" / f"{self.objects}.file", follow_symlinks=False)

    def package(self, name, files, built=BUILT, installed=INSTALLED, vendor="Fedora Project", release="1",
                arch="x86_64"):
        """Add a package to the image's list. files: (path, kind) or (path, kind, set); kind is file, link,
        folder or ghost; files with the same set name are the package's own hard links."""
        self.lines.append(f"P\t{name}\t{arch}\t{vendor}\t{built}\t{installed}\t{name}-1.0-{release}.{arch}")
        first, count = {}, {}
        for entry in files:
            if len(entry) > 2:
                count[entry[2]] = count.get(entry[2], 0) + 1
        for number, entry in enumerate(files, start=1):
            path, kind = entry[0], entry[1]
            group = entry[2] if len(entry) > 2 else None
            inode = first.setdefault(group, number) if group else number
            mode = {"file": 0o100644, "ghost": 0o100644, "link": 0o120777, "folder": 0o040755}[kind]
            self.lines.append(f"F\t{64 if kind == 'ghost' else 0}\t{mode}\t{inode}\t{count.get(group, 1)}\t{path}")

    def in_base(self, name, built=BUILT, vendor="Fedora Project", release="1"):
        self.base_lines.append(f"{name}\tx86_64\t{vendor}\t{built}\t{name}-1.0-{release}.x86_64")

    def settle(self):
        """Give the folders their times, deepest first: making what is in them moved those."""
        for name in sorted(self.folder_times, key=len, reverse=True):
            time = self.folder_times[name] * 10**9
            os.utime(self.path(name), ns=(time, time))

    def run(self, module, routes_from=NEVER, settle=True, **environment):
        """Run the script on the image. Returns (exit status, what it printed, its warnings)."""
        if settle:
            self.settle()
        (self.folder / "list").write_text("".join(line + "\n" for line in self.lines))
        (self.folder / "base-list").write_text("".join(line + "\n" for line in self.base_lines))
        (self.folder / "calls").write_text("")
        settings = {"PATH": f"{self.folder / 'bin'}{os.pathsep}{os.environ['PATH']}",
                    "RPM_LIST": str(self.folder / "list"), "RPM_BASE_LIST": str(self.folder / "base-list"),
                    "RPM_CALLS": str(self.folder / "calls"), **environment}
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, settings), mock.patch.object(module, "ROUTES_FROM", routes_from), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = module.main(["stabilize-layers.py", "--root", str(self.root)])
        return status, out.getvalue(), err.getvalue()

    def time(self, name):
        return os.lstat(self.path(name)).st_mtime_ns // 10**9

    def inode(self, name):
        return os.lstat(self.path(name)).st_ino

    def component(self, name):
        try:
            return (os.getxattr(self.path(name), "user.component").decode(),
                    os.getxattr(self.path(name), "user.update-interval").decode())
        except OSError:
            return None

    def spare_names(self):
        """Names the script uses while it writes a file or link again; none may stay behind."""
        return sorted(str(path) for path in self.root.rglob("*.stabilize-layers"))

    def listed(self, package=None):
        """The paths the packages list, or one package does, as the image has them."""
        paths, current = set(), None
        for line in self.lines:
            fields = line.split("\t")
            if fields[0] == "P":
                current = fields[1]
            elif package in (None, current):
                paths.add(fields[5].lstrip("/"))
        return paths

    def layer(self, only=None, clamp=None):
        """Every entry in path order as chunkah writes it into a layer: type, mode, time, and for a file its
        size, content and tags. A later name of an inode that has more than one name is a hard link to the
        first. only: the layer holds just these paths and the folders above them. clamp: the layer's own
        time, which no entry's time exceeds."""
        entries, seen = [], {}
        paths = set()
        for top, folders, files in os.walk(self.root):
            inside = os.path.relpath(top, self.root)
            if inside == ".":
                folders[:] = [name for name in folders if name not in ("sysroot", "tmp", "var")]
            paths.update(os.path.normpath(os.path.join(inside, name)) for name in folders + files)
        if only is not None:
            wanted = set()
            for path in only:
                while path and path not in wanted:
                    wanted.add(path)
                    path = os.path.dirname(path)
            paths &= wanted
        for path in sorted(paths):
            info = os.lstat(self.root / path)
            time = info.st_mtime_ns // 10**9
            if clamp is not None:
                time = min(time, clamp)
            mode = oct(stat.S_IMODE(info.st_mode))
            if stat.S_ISDIR(info.st_mode):
                entries.append((path, "folder", mode, time))
            elif info.st_nlink > 1 and info.st_ino in seen:
                entries.append((path, "hard link", seen[info.st_ino]))
            else:
                if info.st_nlink > 1:
                    seen[info.st_ino] = path
                if stat.S_ISLNK(info.st_mode):
                    entries.append((path, "link", os.readlink(self.root / path), time))
                else:
                    tags = {name: os.getxattr(self.root / path, name) for name in os.listxattr(self.root / path)}
                    content = hashlib.sha256((self.root / path).read_bytes()).hexdigest()[:12]
                    entries.append((path, "file", mode, time, info.st_size, content, tags))
        return entries


class Case(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.module = load()
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.count = 0

    def image(self):
        self.count += 1
        return Image(Path(self.scratch.name) / str(self.count))

    def run_ok(self, image, **options):
        status, out, err = image.run(self.module, **options)
        self.assertEqual(status, 0, err)
        return out, err


class WhatNoPackageOwns(Case):
    def test_unowned_files_folders_and_links_are_dated_0_and_small_files_tagged(self):
        image = self.image()
        image.folder_at("/usr/share/made", time=WRITTEN)
        image.file("/usr/share/made/small", time=WRITTEN)
        image.file("/usr/share/made/large", time=WRITTEN, size=self.module.OWN_LAYER_SIZE)
        image.link("/usr/share/made/link", "small", time=WRITTEN)
        out, _ = self.run_ok(image)
        for name in ("/usr/share/made", "/usr/share/made/small", "/usr/share/made/large", "/usr/share/made/link"):
            self.assertEqual(image.time(name), 0, name)
        self.assertEqual(image.component("/usr/share/made/small"), ("unowned", "daily"))
        self.assertIsNone(image.component("/usr/share/made/large"))
        self.assertIn("tagged 1 of them as unowned", out)

    def test_what_a_package_lists_is_left_alone(self):
        image = self.image()
        image.folder_at("/usr/share/tool", time=PULL)
        image.file("/usr/share/tool/data", time=BUILT - 9)
        image.link("/usr/share/tool/link", "data", time=BUILT - 9)
        image.file("/etc/tool.cache", time=WRITTEN)
        image.package("tool", [("/usr/share/tool", "folder"), ("/usr/share/tool/data", "file"),
                               ("/usr/share/tool/link", "link"), ("/etc/tool.cache", "ghost")])
        self.run_ok(image)
        self.assertEqual(image.time("/usr/share/tool"), PULL)
        self.assertEqual(image.time("/usr/share/tool/data"), BUILT - 9)
        self.assertEqual(image.time("/usr/share/tool/link"), BUILT - 9)
        self.assertIsNone(image.component("/usr/share/tool/data"))
        # A ghost file is written by the build: dated 0, but left where chunkah puts it.
        self.assertEqual(image.time("/etc/tool.cache"), 0)
        self.assertIsNone(image.component("/etc/tool.cache"))

    def test_a_package_path_is_followed_through_the_images_links(self):
        image = self.image()
        image.file("/usr/bin/tool", time=BUILT)
        image.file("/usr/lib/tool.so", time=BUILT)
        image.package("tool", [("/bin/tool", "file"), ("/lib/../lib/tool.so", "file")])
        self.run_ok(image)
        self.assertEqual(image.time("/usr/bin/tool"), BUILT)
        self.assertEqual(image.time("/usr/lib/tool.so"), BUILT)

    def test_a_link_that_leaves_the_image_is_followed_inside_it(self):
        image = self.image()
        (image.root / "opt").symlink_to("/usr/lib/opt")
        image.file("/usr/lib/opt/app/run", time=BUILT)
        image.link("/usr/share/app", "/usr/lib/opt/app")
        image.package("app", [("/opt/app/run", "file"), ("/usr/share/app", "link")])
        self.run_ok(image)
        self.assertEqual(image.time("/usr/lib/opt/app/run"), BUILT)
        self.assertIsNone(image.component("/usr/lib/opt/app/run"))
        with mock.patch.object(self.module, "ROOT", str(image.root)):
            self.assertEqual(self.module.resolve("/usr/share/app/run"), "/usr/lib/opt/app/run")
            # As the kernel does it: ".." is the folder above where the link led, not above the link.
            self.assertEqual(self.module.resolve("/usr/share/./app/../missing/x"), "/usr/lib/opt/missing/x")
            self.assertEqual(self.module.resolve("/usr/share/./missing/../x"), "/usr/share/x")
            self.assertEqual(self.module.resolve("/"), "/")

    def test_only_the_type_a_package_lists_counts(self):
        image = self.image()
        image.link("/usr/share/place", "elsewhere", time=WRITTEN)
        image.package("filesystem", [("/usr/share/place", "folder")])
        self.run_ok(image)
        self.assertEqual(image.time("/usr/share/place"), 0)

    def test_a_file_whose_other_name_is_its_object_under_sysroot_is_tagged(self):
        image = self.image()
        image.file("/usr/lib/made.json")
        image.object_for("/usr/lib/made.json")
        self.run_ok(image)
        self.assertEqual(image.component("/usr/lib/made.json"), ("unowned", "daily"))

    def test_a_file_with_a_second_name_in_the_image_is_not_tagged(self):
        image = self.image()
        image.file("/usr/lib/packaged")
        image.same_inode("/usr/lib/twin", "/usr/lib/packaged")
        image.package("tool", [("/usr/lib/packaged", "file")])
        self.run_ok(image)
        self.assertIsNone(image.component("/usr/lib/twin"))
        self.assertIsNone(image.component("/usr/lib/packaged"))

    def test_a_file_that_has_a_component_keeps_it(self):
        image = self.image()
        image.file("/usr/share/fonts/nerd-fonts/font.ttf", time=WRITTEN)
        image.file("/usr/lib/fontconfig/cache/one.cache-9", time=WRITTEN)
        out, _ = self.run_ok(image)
        self.assertEqual(image.component("/usr/share/fonts/nerd-fonts/font.ttf"), ("nerd-fonts", "quarterly"))
        self.assertEqual(image.component("/usr/lib/fontconfig/cache/one.cache-9"), ("fontconfig-cache", "daily"))
        self.assertIn("Tagged 1 files in /usr/share/fonts/nerd-fonts as nerd-fonts.", out)

    def test_cosmics_theme_bundles_share_a_component(self):
        image = self.image()
        ours = [image.file("/usr/share/backgrounds/cosmic/system76-dunes.png", size=self.module.OWN_LAYER_SIZE),
                image.file("/usr/share/backgrounds/cosmic/seth-universe-red-dark.png"),
                image.file("/usr/share/cosmic/com.system76.CosmicThemeBundle.dunes-dark.Theme/v2/base"),
                image.file("/usr/share/icons/Universe - Red/apps/scalable/steam.svg")]
        theirs = [image.file("/usr/share/backgrounds/cosmic/webb-inspired-wallpaper-system76.jpg"),
                  image.file("/usr/share/cosmic/com.system76.CosmicBackground.Dark/v1/all"),
                  image.file("/usr/share/icons/Cosmic/index.theme")]
        image.package("cosmic", [(path, "file") for path in theirs])
        out, err = self.run_ok(image)
        for path in ours:
            self.assertEqual(image.component(path), ("cosmic-theme-bundles", "quarterly"), path)
        for path in theirs:
            self.assertIsNone(image.component(path), path)
        self.assertIn("Tagged 1 files in /usr/share/icons/Universe - * as cosmic-theme-bundles.", out)
        self.assertNotIn("warning", err)

    def test_an_edition_without_the_theme_bundles_says_nothing_about_them(self):
        out, err = self.run_ok(self.image())
        self.assertNotIn("cosmic-theme-bundles", out + err)

    def test_a_missing_folder_is_reported(self):
        image = self.image()
        image.path("/usr/share/fonts/nerd-fonts").rmdir()
        out, err = self.run_ok(image)
        self.assertIn("warning: /usr/share/fonts/nerd-fonts is missing; nothing to tag as nerd-fonts", err)
        self.assertIn("Tagged 0 files in /usr/share/fonts/nerd-fonts as nerd-fonts.", out)

    def test_boot_entries_of_the_build_are_removed(self):
        image = self.image()
        image.file("/boot/loader/entries/0123-6.1.conf", time=WRITTEN)
        out, _ = self.run_ok(image)
        self.assertFalse(image.path("/boot/loader/entries/0123-6.1.conf").exists())
        self.assertIn("Removed 1 build-time boot entries.", out)

    def test_run_is_emptied_and_tmp_loses_its_dot_names(self):
        image = self.image()
        image.folder_at("/run/cups/certs")
        image.file("/run/selinux-policy/extra.cil")
        image.folder_at("/tmp/.X11-unix")
        image.file("/tmp/.font-unix/socket")
        image.file("/tmp/files/kept")
        image.package("cups", [("/run/cups", "folder"), ("/run/cups/certs", "folder")])
        out, _ = self.run_ok(image)
        self.assertEqual(os.listdir(image.path("/run")), [])
        self.assertEqual(os.listdir(image.path("/tmp")), ["files"])
        self.assertIn("Removed 7 leftovers of the build under /run and /tmp.", out)

    def test_what_cannot_be_removed_under_run_stays_and_the_build_goes_on(self):
        # A mount of the build container, for one.
        image = self.image()
        image.file("/run/secrets/token", time=WRITTEN)
        real = os.unlink

        def busy(path, *args, **kwargs):
            if str(path).endswith("/run/secrets/token"):
                raise OSError(16, "Device or resource busy", str(path))
            return real(path, *args, **kwargs)

        with mock.patch.object(os, "unlink", busy):
            out, _ = self.run_ok(image)
        self.assertTrue(image.path("/run/secrets/token").exists())
        self.assertIn("Removed 0 leftovers of the build under /run and /tmp.", out)
        self.assertIsNone(image.component("/run/secrets/token"))

    def test_a_folder_whose_time_cannot_be_set_does_not_stop_the_build(self):
        image = self.image()
        image.folder_at("/usr/share/made", time=WRITTEN)
        image.folder_at("/usr/share/other", time=WRITTEN)
        image.settle()
        real = os.utime

        def refuse(path, *args, **kwargs):
            if str(path).endswith("/usr/share/made"):
                raise PermissionError(1, "Operation not permitted", str(path))
            return real(path, *args, **kwargs)

        with mock.patch.object(os, "utime", refuse):
            _, err = self.run_ok(image, settle=False)
        self.assertIn("warning: cannot set the time of /usr/share/made: Operation not permitted", err)
        self.assertEqual(image.time("/usr/share/made"), WRITTEN)
        self.assertEqual(image.time("/usr/share/other"), 0)


class WhatEveryBuildWritesAgain(Case):
    NAMES = ("/etc/brlapi.key", "/etc/pki/ca-trust/extracted/java/cacerts", "/etc/shadow", "/etc/sgml/catalog",
             "/etc/sgml/xml-docbook-4.5.cat", "/etc/dnf/versionlock.toml", "/usr/lib/sysimage/libdnf5/packages.toml",
             "/usr/lib/sysimage/libdnf5/transaction_history.sqlite-wal", "/usr/lib/os-release",
             "/usr/lib/python3.15/site-packages/sepolgen/__pycache__/__init__.cpython-315.pyc")

    def build(self):
        image = self.image()
        for name in self.NAMES:
            image.file(name, time=BUILT)
        image.package("owner", [(name, "ghost" if "sgml" in name or "brlapi" in name else "file")
                                for name in self.NAMES])
        return image

    def test_they_join_the_unowned_files_dated_0(self):
        image = self.build()
        out, _ = self.run_ok(image)
        for name in self.NAMES:
            self.assertEqual(image.component(name), ("unowned", "daily"), name)
            self.assertEqual(image.time(name), 0, name)
        self.assertIn(f"Tagged {len(self.NAMES)} files that every build writes again as unowned.", out)

    def test_size_does_not_matter_for_them(self):
        image = self.build()
        image.file("/usr/lib/sysimage/libdnf5/transaction_history.sqlite-wal", size=3 << 20)
        self.run_ok(image)
        self.assertEqual(image.component("/usr/lib/sysimage/libdnf5/transaction_history.sqlite-wal"),
                         ("unowned", "daily"))

    def test_a_link_among_them_and_the_other_files_beside_them_stay(self):
        image = self.build()
        image.link("/etc/sgml/xml-docbook.cat", "xml-docbook-4.5.cat", time=BUILT)
        image.file("/etc/sgml/sgml.conf", time=BUILT)
        image.file("/etc/gshadow", time=BUILT)
        image.file("/usr/lib/sysimage/libdnf5/comps_groups/one", time=BUILT)
        image.package("more", [("/etc/sgml/xml-docbook.cat", "link"), ("/etc/sgml/sgml.conf", "file"),
                               ("/etc/gshadow", "file"), ("/usr/lib/sysimage/libdnf5/comps_groups/one", "file")])
        self.run_ok(image)
        for name in ("/etc/sgml/sgml.conf", "/etc/gshadow", "/usr/lib/sysimage/libdnf5/comps_groups/one"):
            self.assertIsNone(image.component(name), name)
            self.assertEqual(image.time(name), BUILT, name)
        self.assertEqual(image.time("/etc/sgml/xml-docbook.cat"), BUILT)

    def test_one_that_shares_its_inode_with_another_name_stays(self):
        image = self.build()
        image.same_inode("/usr/lib/copy-of-os-release", "/usr/lib/os-release")
        self.run_ok(image)
        self.assertIsNone(image.component("/usr/lib/os-release"))

    def test_another_components_tag_is_replaced(self):
        image = self.build()
        os.setxattr(image.path("/etc/shadow"), "user.component", b"other")
        self.run_ok(image)
        self.assertEqual(image.component("/etc/shadow"), ("unowned", "daily"))


def firmware(image, route):
    """The same new package in an image, as it comes with Fedora's base image ("base") or through the
    build's dnf a day earlier ("dnf"). Beside it: an old package with an equal licence file, and the
    folders both sit in."""
    there = "/usr/lib/firmware"
    files = [(there, "folder"), (f"{there}/updates", "folder"), (f"{there}/a.bin", "file"),
             (f"{there}/b.bin", "file"), (f"{there}/c.bin", "file", "own"), (f"{there}/d.bin", "file", "own"),
             (f"{there}/one", "link"), (f"{there}/two", "link"), ("/usr/share/licenses/firmware", "folder"),
             ("/usr/share/licenses/firmware/LICENSE", "file"), ("/etc/firmware.conf", "file"),
             ("/run/firmware", "folder")]
    image.package("filesystem", [("/usr", "folder"), ("/usr/lib", "folder"), ("/usr/share", "folder"),
                                 ("/usr/share/licenses", "folder"), ("/etc", "folder"), ("/run", "folder")],
                  built=OLD, installed=PULL)
    image.in_base("filesystem", built=OLD)
    image.package("other", [("/usr/share/licenses/other", "folder"), ("/usr/share/licenses/other/LICENSE", "file")],
                  built=OLD, installed=PULL)
    image.in_base("other", built=OLD)
    image.file("/usr/share/licenses/other/LICENSE", "the licence")
    image.object_for("/usr/share/licenses/other/LICENSE")
    image.folder_at("/usr/share/licenses/other", time=PULL)
    if route == "base":
        image.package("firmware", files, installed=PULL)
        image.in_base("firmware")
        # Equal files and equal links are one inode, everything is dated 0 and has its object.
        image.file(f"{there}/a.bin", "blob")
        image.same_inode(f"{there}/b.bin", f"{there}/a.bin")
        image.file(f"{there}/c.bin", "other blob")
        image.same_inode(f"{there}/d.bin", f"{there}/c.bin")
        image.link(f"{there}/one", "a.bin")
        image.same_inode(f"{there}/two", f"{there}/one")
        image.same_inode("/usr/share/licenses/firmware/LICENSE", "/usr/share/licenses/other/LICENSE")
        for name in ("a.bin", "c.bin", "one"):
            image.object_for(f"{there}/{name}")
        # podman made the folders above the files, with the time of the pull. The empty one came with
        # an entry of its own, dated 0.
        image.folder_at(there, time=PULL)
        image.folder_at(f"{there}/updates", time=0)
        image.folder_at("/usr/share/licenses/firmware", time=PULL)
        folders = PULL
    else:
        image.package("firmware", files, installed=INSTALLED)
        image.in_base("firmware", built=OLD, release="0")
        # rpm wrote every name on its own with the package's times, linked the package's own pair,
        # and an install script made a folder under /run.
        image.file(f"{there}/a.bin", "blob", time=BUILT - 60)
        image.file(f"{there}/b.bin", "blob", time=BUILT - 60)
        image.file(f"{there}/c.bin", "other blob", time=BUILT - 60)
        image.same_inode(f"{there}/d.bin", f"{there}/c.bin")
        image.link(f"{there}/one", "a.bin", time=BUILT - 60)
        image.link(f"{there}/two", "a.bin", time=BUILT - 60)
        image.file("/usr/share/licenses/firmware/LICENSE", "the licence", time=BUILT - 60)
        image.folder_at(there, time=BUILT - 30)
        image.folder_at(f"{there}/updates", time=BUILT - 30)
        image.folder_at("/usr/share/licenses/firmware", time=BUILT - 30)
        image.folder_at("/run/firmware", time=INSTALLED)
        folders = INSTALLED
    # A later build step edits the package's settings file, whichever way the package came.
    image.file("/etc/firmware.conf", "edited", time=WRITTEN)
    for name in ("/usr", "/usr/lib", "/usr/share", "/usr/share/licenses", "/run"):
        image.folder_at(name, time=folders)
    image.folder_at("/etc", time=WRITTEN)
    return image


class TwoWaysOneLayer(Case):
    def both(self, **options):
        base, dnf = firmware(self.image(), "base"), firmware(self.image(), "dnf")
        return base, dnf, self.run_ok(base, **options), self.run_ok(dnf, **options)

    def test_the_two_ways_differ_before_the_script(self):
        base, dnf = firmware(self.image(), "base"), firmware(self.image(), "dnf")
        base.settle()
        dnf.settle()
        self.assertNotEqual(base.layer(), dnf.layer())

    def test_a_package_built_after_the_date_gives_the_same_layer_both_ways(self):
        base, dnf, (base_out, _), (out, err) = self.both(routes_from=FROM)
        self.assertEqual(err, "")
        self.assertEqual(base.layer(), dnf.layer())
        self.assertIn("Packages built after 2020-09-13: 1, 1 of them ahead of Fedora's base image", out)
        self.assertIn("Packages built after 2020-09-13: 1, 0 of them ahead of Fedora's base image", base_out)

    def test_what_that_layer_holds(self):
        base, _, _, _ = self.both(routes_from=FROM)
        there = "/usr/lib/firmware"
        # Every name on its own, the package's own pair still one file.
        self.assertNotEqual(base.inode(f"{there}/a.bin"), base.inode(f"{there}/b.bin"))
        self.assertNotEqual(base.inode(f"{there}/one"), base.inode(f"{there}/two"))
        self.assertEqual(base.inode(f"{there}/c.bin"), base.inode(f"{there}/d.bin"))
        self.assertNotEqual(base.inode("/usr/share/licenses/firmware/LICENSE"),
                            base.inode("/usr/share/licenses/other/LICENSE"))
        for name in ("a.bin", "b.bin", "c.bin", "d.bin", "one", "two"):
            self.assertEqual(base.time(f"{there}/{name}"), 0, name)
        self.assertEqual(base.path(f"{there}/b.bin").read_text(), "blob")
        self.assertEqual(os.readlink(base.path(f"{there}/two")), "a.bin")
        # Folders: the date where the base image's files lie below, 0 where nothing does.
        self.assertEqual(base.time(there), FROM)
        self.assertEqual(base.time(f"{there}/updates"), 0)
        self.assertEqual(base.time("/usr/share/licenses"), FROM)
        # What the build wrote after the install keeps the build's time.
        self.assertEqual(base.time("/etc/firmware.conf"), WRITTEN)
        self.assertFalse(base.path("/run/firmware").exists())

    def test_before_the_date_no_package_entry_changes(self):
        for route in ("base", "dnf"):
            with self.subTest(route=route):
                image = firmware(self.image(), route)
                image.settle()
                packaged = {path for path in image.listed() if not path.startswith("run")}
                before = image.layer(only=packaged)
                out, _ = self.run_ok(image, routes_from=NEVER, settle=False)
                self.assertEqual(before, image.layer(only=packaged))
                self.assertIn("so every package's layer is left as it is", out)

    def test_an_older_packages_layer_stays_as_it_is_after_the_date_too(self):
        # Its folders are written with the layer's own time at the latest, which is older than the date.
        for route in ("base", "dnf"):
            with self.subTest(route=route):
                image = firmware(self.image(), route)
                image.settle()
                before = image.layer(only=image.listed("other"), clamp=OLD)
                self.run_ok(image, routes_from=FROM, settle=False)
                self.assertEqual(before, image.layer(only=image.listed("other"), clamp=OLD))
                self.assertEqual(image.time("/usr/share/licenses/other"), FROM)

    def test_a_second_run_changes_nothing(self):
        for route in ("base", "dnf"):
            with self.subTest(route=route):
                image = firmware(self.image(), route)
                self.run_ok(image, routes_from=FROM)
                first = image.layer()
                out, err = self.run_ok(image, routes_from=FROM, settle=False)
                self.assertEqual(first, image.layer())
                self.assertIn("Gave 0 of their names an inode of their own, dated 0 of their files and links 0 "
                              "and set the time of 0 folders.", out)
                self.assertIn("Pinned the timestamps of 0 files and folders", out)

    def test_the_package_keeps_its_own_hard_links_when_changing_one_name_separates_it(self):
        # An overlay gives a file from an earlier build step an inode of its own the moment it is changed.
        # "same number": and reports the old inode number for it, so that only the time tells them apart.
        for case in ("new number", "same number"):
            with self.subTest(case=case):
                self.one_name_separated(case)

    def one_name_separated(self, case):
        image = firmware(self.image(), "dnf")
        real, real_same = os.utime, os.path.samestat

        def copy_up(path, *args, **kwargs):
            info = os.lstat(path)
            if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                content = Path(path).read_bytes()
                os.unlink(path)
                Path(path).write_bytes(content)
                os.chmod(path, stat.S_IMODE(info.st_mode))
            return real(path, *args, **kwargs)

        def same(one, other):
            if stat.S_ISREG(one.st_mode) and one.st_size == other.st_size == len("other blob"):
                return True
            return real_same(one, other)

        with mock.patch.object(os, "utime", copy_up), \
                mock.patch.object(os.path, "samestat", same if case == "same number" else real_same):
            _, err = self.run_ok(image, routes_from=FROM)
        self.assertEqual(err, "")
        there = "/usr/lib/firmware"
        self.assertEqual(image.inode(f"{there}/c.bin"), image.inode(f"{there}/d.bin"))
        self.assertEqual(image.time(f"{there}/d.bin"), 0)
        self.assertEqual(image.path(f"{there}/d.bin").read_text(), "other blob")
        base = firmware(self.image(), "base")
        self.run_ok(base, routes_from=FROM)
        self.assertEqual(base.layer(), image.layer())

    def test_a_file_that_cannot_be_dated_does_not_stop_the_build(self):
        image = firmware(self.image(), "dnf")
        image.settle()
        real = os.utime

        def refuse(path, *args, **kwargs):
            if str(path).endswith("/a.bin"):
                raise PermissionError(1, "Operation not permitted", str(path))
            return real(path, *args, **kwargs)

        with mock.patch.object(os, "utime", refuse):
            _, err = self.run_ok(image, routes_from=FROM, settle=False)
        self.assertIn("warning: cannot date /usr/lib/firmware/a.bin: Operation not permitted", err)
        self.assertEqual(image.time("/usr/lib/firmware/a.bin"), BUILT - 60)
        self.assertEqual(image.time("/usr/lib/firmware/b.bin"), 0)

    def test_what_the_32_bit_twin_lists_too_keeps_its_times_both_ways(self):
        # The base image has no 32-bit packages: the build's dnf installs the twin every day, and with
        # it rpm gives the files and folders both list the package's own times.
        images = {}
        for route in ("base", "dnf"):
            image = self.image()
            shared = [("/usr/share/doc/k", "folder"), ("/usr/share/doc/k/README", "file")]
            image.file("/usr/lib/libk.so", "32 bit", time=BUILT - 60)
            image.file("/usr/share/doc/k/README", "read me", time=BUILT - 60)
            image.folder_at("/usr/share/doc/k", time=OLD)
            if route == "base":
                image.file("/usr/lib64/libk.so", "64 bit")
                image.object_for("/usr/lib64/libk.so")
                image.package("k", [("/usr/lib64/libk.so", "file")] + shared, installed=PULL)
                image.in_base("k")
            else:
                image.file("/usr/lib64/libk.so", "64 bit", time=BUILT - 60)
                image.package("k", [("/usr/lib64/libk.so", "file")] + shared)
                image.in_base("k", built=OLD, release="0")
            image.package("k", [("/usr/lib/libk.so", "file")] + shared, arch="i686")
            out, _ = self.run_ok(image, routes_from=FROM)
            self.assertIn(f"2, {int(route == 'dnf')} of them ahead of Fedora's base image", out)
            self.assertEqual(image.time("/usr/lib64/libk.so"), 0, route)
            self.assertEqual(image.time("/usr/lib/libk.so"), BUILT - 60, route)
            self.assertEqual(image.time("/usr/share/doc/k/README"), BUILT - 60, route)
            self.assertEqual(image.time("/usr/share/doc/k"), OLD, route)
            images[route] = image
        self.assertEqual(images["base"].layer(), images["dnf"].layer())

    def test_a_package_of_another_vendor_under_the_same_name_keeps_its_times(self):
        image = self.image()
        image.file("/usr/lib/mesa.so", time=BUILT - 60)
        image.package("mesa", [("/usr/lib/mesa.so", "file")], vendor="Terra")
        image.in_base("mesa", built=OLD, release="0")
        out, _ = self.run_ok(image, routes_from=FROM)
        self.assertEqual(image.time("/usr/lib/mesa.so"), BUILT - 60)
        self.assertIn("0 of them ahead of Fedora's base image", out)

    def test_a_package_the_base_image_does_not_have_keeps_its_times(self):
        image = self.image()
        image.file("/usr/lib/steam.so", time=BUILT - 60)
        image.package("steam", [("/usr/lib/steam.so", "file")])
        self.run_ok(image, routes_from=FROM)
        self.assertEqual(image.time("/usr/lib/steam.so"), BUILT - 60)

    def test_without_the_base_images_list_files_keep_their_times(self):
        for case in ("same file", "missing", "rpm fails"):
            with self.subTest(case=case):
                image = firmware(self.image(), "dnf")
                theirs = image.path("/usr/lib/sysimage/rpm-ostree-base-db/rpmdb.sqlite")
                environment = {}
                if case == "rpm fails":
                    environment["RPM_BASE_LIST_FAILS"] = "1"
                else:
                    theirs.unlink()
                if case == "same file":
                    os.link(image.path("/usr/share/rpm/rpmdb.sqlite"), theirs)
                out, err = self.run_ok(image, routes_from=FROM, **environment)
                self.assertIn("keep their timestamps today", err)
                self.assertIn("is the image's own" if case == "same file" else "cannot read the base image's", err)
                self.assertEqual(image.time("/usr/lib/firmware/a.bin"), BUILT - 60)
                self.assertIn("0 of them ahead of Fedora's base image", out)
                self.assertNotIn("Fedora's base image came with", out)
                self.assertEqual(os.listdir(image.path("/tmp")), [])

    def test_the_base_images_database_is_read_from_a_copy(self):
        image = firmware(self.image(), "dnf")
        self.run_ok(image, routes_from=FROM)
        calls = (image.folder / "calls").read_text().splitlines()
        self.assertEqual(len(calls), 2)
        self.assertRegex(calls[0], r"^--dbpath \S+/tmp/stabilize-layers\.\d+ -qa --qf$")
        self.assertEqual(os.listdir(image.path("/tmp")), [])
        self.assertEqual(os.listdir(image.path("/usr/lib/sysimage/rpm-ostree-base-db")), ["rpmdb.sqlite"])
        # The build's log shows whose list it was: the base image has fewer packages than the image.
        image.package("steam", [])
        out, _ = self.run_ok(image, routes_from=FROM, settle=False)
        self.assertIn("The image has 4 packages; Fedora's base image came with 3.", out)

    def test_a_copy_that_cannot_be_removed_does_not_stop_the_build(self):
        image = firmware(self.image(), "dnf")
        real = os.rmdir

        def stuck(path, *args, **kwargs):
            if "stabilize-layers." in str(path):
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, *args, **kwargs)

        with mock.patch.object(os, "rmdir", stuck):
            out, err = self.run_ok(image, routes_from=FROM)
        self.assertEqual(err, "")
        self.assertIn("1 of them ahead of Fedora's base image", out)
        self.assertEqual(image.time("/usr/lib/firmware/a.bin"), 0)


class Twins(Case):
    def build(self):
        image = self.image()
        image.file("/usr/lib/new", "same", mode=0o4755)
        os.setxattr(image.path("/usr/lib/new"), "user.note", b"kept")
        image.same_inode("/usr/lib/old", "/usr/lib/new")
        image.object_for("/usr/lib/new")
        image.package("new", [("/usr/lib/new", "file")], installed=PULL)
        image.package("old", [("/usr/lib/old", "file")], built=OLD, installed=PULL)
        return image

    def test_the_new_packages_name_gets_an_inode_with_everything_the_old_one_had(self):
        image = self.build()
        kept = image.inode("/usr/lib/old")
        out, err = self.run_ok(image, routes_from=FROM)
        self.assertEqual(err, "")
        self.assertEqual(image.inode("/usr/lib/old"), kept)
        self.assertNotEqual(image.inode("/usr/lib/new"), kept)
        info = os.lstat(image.path("/usr/lib/new"))
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o4755)
        self.assertEqual(info.st_mtime_ns, 0)
        self.assertEqual(os.getxattr(image.path("/usr/lib/new"), "user.note"), b"kept")
        self.assertEqual(image.path("/usr/lib/new").read_text(), "same")
        self.assertIn("Gave 1 of their names an inode of their own", out)
        self.assertEqual(image.spare_names(), [])

    def test_a_copy_that_differs_is_thrown_away(self):
        for content in ("something else", "SAME"):
            with self.subTest(content=content):
                image = self.build()
                kept = image.inode("/usr/lib/new")

                def wrong(source, target):
                    Path(target).write_text(content)

                with mock.patch.object(self.module, "copy_bytes", wrong):
                    _, err = self.run_ok(image, routes_from=FROM)
                self.assertIn("/usr/lib/new stays linked to its twin", err)
                self.assertEqual(image.inode("/usr/lib/new"), kept)
                self.assertEqual(image.path("/usr/lib/new").read_text(), "same")
                self.assertEqual(image.spare_names(), [])

    def test_two_new_packages_names_are_separated_too(self):
        image = self.image()
        image.link("/usr/lib/one", "target")
        image.same_inode("/usr/lib/two", "/usr/lib/one")
        image.package("one", [("/usr/lib/one", "link")], installed=PULL)
        image.package("two", [("/usr/lib/two", "link")], installed=PULL)
        self.run_ok(image, routes_from=FROM)
        self.assertNotEqual(image.inode("/usr/lib/one"), image.inode("/usr/lib/two"))
        self.assertEqual(os.readlink(image.path("/usr/lib/two")), "target")

    def test_old_packages_twins_stay_as_they_are(self):
        image = self.image()
        image.file("/usr/lib/a", "same")
        image.same_inode("/usr/lib/b", "/usr/lib/a")
        image.package("a", [("/usr/lib/a", "file")], built=OLD, installed=PULL)
        image.package("b", [("/usr/lib/b", "file")], built=OLD, installed=PULL)
        out, _ = self.run_ok(image, routes_from=FROM)
        self.assertEqual(image.inode("/usr/lib/a"), image.inode("/usr/lib/b"))
        self.assertIn("so every package's layer is left as it is", out)


class Folders(Case):
    def test_a_packaged_folder_is_capped_at_the_date_and_gets_its_own_time_back(self):
        image = self.image()
        image.folder_at("/usr/share/early", time=OLD)
        image.folder_at("/usr/share/late", time=PULL)
        image.file("/usr/share/early/new", "same")
        image.same_inode("/usr/share/early/old", "/usr/share/early/new")
        image.package("new", [("/usr/share/early", "folder"), ("/usr/share/late", "folder"),
                              ("/usr/share/early/new", "file")], installed=PULL)
        image.package("old", [("/usr/share/early/old", "file")], built=OLD, installed=PULL)
        out, _ = self.run_ok(image, routes_from=FROM)
        self.assertIn("Gave 1 of their names an inode of their own", out)
        # Writing the new name moved the folder's time; it has the old one again.
        self.assertEqual(image.time("/usr/share/early"), OLD)
        self.assertEqual(image.time("/usr/share/late"), FROM)

    def test_a_folder_of_a_package_ahead_of_the_base(self):
        image = self.image()
        for name in ("/usr/lib/pkg", "/usr/lib/pkg/empty", "/usr/lib/pkg/only-folders",
                     "/usr/lib/pkg/only-folders/inner", "/usr/lib/pkg/made-into", "/usr/lib/pkg/deep",
                     "/usr/lib/pkg/deep/er"):
            image.folder_at(name, time=OLD)
        image.file("/usr/lib/pkg/deep/er/file", time=OLD)
        image.file("/usr/lib/pkg/made-into/by-the-build", time=WRITTEN)
        image.package("pkg", [(name, "folder") for name in image.folder_times] + [("/usr/lib/pkg/deep/er/file", "file")])
        image.in_base("pkg", built=OLD, release="0")
        self.run_ok(image, routes_from=FROM)
        self.assertEqual(image.time("/usr/lib/pkg/empty"), 0)
        self.assertEqual(image.time("/usr/lib/pkg/only-folders"), 0)
        self.assertEqual(image.time("/usr/lib/pkg/only-folders/inner"), 0)
        self.assertEqual(image.time("/usr/lib/pkg/made-into"), FROM)
        self.assertEqual(image.time("/usr/lib/pkg/deep"), FROM)
        self.assertEqual(image.time("/usr/lib/pkg/deep/er"), FROM)
        self.assertEqual(image.time("/usr/lib/pkg"), FROM)


class Wiring(Case):
    def test_usage(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.module.main(["stabilize-layers.py", "--elsewhere"]), 2)
        self.assertIn("usage:", err.getvalue())

    def test_the_script_imports_nothing_new(self):
        # Python run as root writes the byte code of a module it imports into the image again when
        # the stored one is out of date, which changes Python's layer. These are the modules the
        # build has always imported here; time is built in and has no byte code.
        text = SCRIPT.read_text()
        imported = set(re.findall(r"^(?:import|from) (\w+)", text, re.MULTILINE))
        self.assertEqual(imported, {"errno", "glob", "os", "stat", "subprocess", "sys", "time"})
        self.assertTrue(text.startswith("#!/usr/bin/python3\n"))

    def test_every_recipe_runs_it_last(self):
        recipes = sorted((REPO / "recipes").glob("recipe-*.yml"))
        self.assertEqual(len(recipes), 4)
        for recipe in recipes:
            with self.subTest(recipe=recipe.name):
                scripts = re.findall(r"^\s+- (\S+\.(?:py|sh))\s*$", recipe.read_text(), re.MULTILINE)
                self.assertEqual(scripts[-1], "stabilize-layers.py")
                self.assertTrue(recipe.read_text().rstrip().endswith("- stabilize-layers.py"))

    def test_the_build_runs_these_tests(self):
        workflow = (REPO / ".github/workflows/build.yml").read_text()
        self.assertIn("python3 tests/stabilize-layers.py", workflow)

    def test_the_date(self):
        # 2026-12-13 00:00 UTC, the day the date was set. An earlier date makes every computer
        # download the layers of all packages built since, once: about 3.6 GB for a date in October.
        # Move it only on purpose, and this test with it.
        self.assertEqual(self.module.ROUTES_FROM, 1797120000)
        self.assertEqual(self.module.ROUTES_FROM % 86400, 0)

    def test_the_script_can_be_run(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))


if __name__ == "__main__":
    unittest.main()
