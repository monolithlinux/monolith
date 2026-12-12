#!/usr/bin/env python3
"""Tests for keeping the base image's date out of the initramfs: the dracut
module in files/system/usr/lib/dracut/modules.d/99monolith-initrd-release and
the build check files/scripts/check-initramfs-date.py.

dracut can't run on the test machine. So the module's install function runs
here, loaded the way dracut loads it, on the file dracut's own modules have
written by then: usr/lib/initrd-release as dracut 111 wrote it in the kde and
cosmic images of 2026-12-11. The check runs against images put together here.

Run: python3 tests/initramfs-date.py
"""

import contextlib
import gzip
import importlib.machinery
import importlib.util
import io
import lzma
import os
import stat
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULE_DIR = os.path.join(REPO, "files/system/usr/lib/dracut/modules.d/99monolith-initrd-release")
MODULE = os.path.join(MODULE_DIR, "module-setup.sh")
CHECK = os.path.join(REPO, "files/scripts/check-initramfs-date.py")
BASE = "45.20261210.0"


def read(path, mode="r"):
    with open(path, mode) as f:
        return f.read()


def from_dracut(base=BASE, variant="KDE", variant_id="kde", flavour="Kinoite"):
    """usr/lib/initrd-release as dracut leaves it in a build on the Fedora base `base`."""
    return f'''NAME="Monolith"
RELEASE_TYPE="stable"
ID="monolith"
VERSION_ID="45"
VERSION_CODENAME=""
ANSI_COLOR="0;38;2;60;110;180"
LOGO="monolith-logo-icon"
CPE_NAME="cpe:/o:fedoraproject:fedora:45"
DEFAULT_HOSTNAME="monolith"
HOME_URL="https://github.com/monolithlinux/monolith"
DOCUMENTATION_URL="https://github.com/monolithlinux/monolith"
SUPPORT_URL="https://github.com/monolithlinux/monolith/issues"
BUG_REPORT_URL="https://github.com/monolithlinux/monolith/issues"
REDHAT_BUGZILLA_PRODUCT="Fedora"
REDHAT_BUGZILLA_PRODUCT_VERSION="45"
REDHAT_SUPPORT_PRODUCT="Fedora"
REDHAT_SUPPORT_PRODUCT_VERSION="45"
SUPPORT_END="2027-12-08"
VARIANT="{variant}"
VARIANT_ID="{variant_id}"
OSTREE_VERSION="{base}"
ID_LIKE="fedora"
VERSION="{base} ({flavour}) dracut-111-5.fc45"
PRETTY_NAME="Monolith {variant} dracut-111-5.fc45 (Initramfs)"
DRACUT_VERSION="111-5.fc45"
'''


def install(initdir):
    """What dracut does with a module: read its file, then call its install function."""
    return subprocess.run(["bash", "-c", 'initdir=$1; . "$2"; install', "dracut", initdir, MODULE],
                          capture_output=True, text=True)


class Module(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.initdir = tmp.name
        os.makedirs(os.path.join(self.initdir, "usr/lib"))
        self.path = os.path.join(self.initdir, "usr/lib/initrd-release")

    def after(self, text, mode=0o644):
        with open(self.path, "w") as f:
            f.write(text)
        os.chmod(self.path, mode)
        done = install(self.initdir)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        return read(self.path)

    def test_the_base_version_goes_and_the_rest_stays(self):
        before = from_dracut()
        want = [line for line in before.splitlines() if not line.startswith("OSTREE_VERSION=")]
        want[want.index(f'VERSION="{BASE} (Kinoite) dracut-111-5.fc45"')] = 'VERSION="45 (Kinoite) dracut-111-5.fc45"'
        self.assertEqual(len(want), len(before.splitlines()) - 1)
        after = self.after(before)
        self.assertEqual(after.splitlines(), want)
        self.assertTrue(after.endswith('DRACUT_VERSION="111-5.fc45"\n'))

    def test_builds_on_different_days_get_the_same_file(self):
        results = {self.after(from_dracut(base)) for base in ("45.20261209.0", BASE, "45.20261211.1", "46.20270420.0")}
        self.assertEqual(len(results), 1, results)

    def test_the_cosmic_editions_too(self):
        after = self.after(from_dracut(BASE, "COSMIC", "cosmic", "COSMIC Atomic"))
        self.assertIn('\nVERSION="45 (COSMIC Atomic) dracut-111-5.fc45"\n', after)
        self.assertNotIn("OSTREE_VERSION", after)
        self.assertNotIn("2026", after)

    def test_the_version_goes_from_any_line(self):
        after = self.after(from_dracut() + f'IMAGE_VERSION="{BASE}"\n')
        self.assertTrue(after.endswith('\nIMAGE_VERSION="45"\n'))
        self.assertNotIn("2026", after)

    def test_however_os_release_quotes_it(self):
        want = self.after(from_dracut())
        for line in (f"OSTREE_VERSION={BASE}", f"OSTREE_VERSION='{BASE}'"):
            with self.subTest(line=line):
                before = from_dracut().replace(f'OSTREE_VERSION="{BASE}"', line)
                self.assertNotEqual(before, from_dracut())
                self.assertEqual(self.after(before), want)

    def test_a_last_line_without_a_line_end_is_kept(self):
        after = self.after(from_dracut().rstrip("\n"))
        self.assertEqual(after, self.after(from_dracut()))

    def test_a_fedora_without_ostree_keeps_its_file(self):
        before = ('NAME="Fedora Linux"\nVERSION_ID=45\nVARIANT="KDE Plasma Desktop Edition"\n'
                  'VERSION="45 (KDE Plasma Desktop Edition) dracut-111-5.fc45"\n'
                  'PRETTY_NAME="Fedora Linux 45 (KDE Plasma Desktop Edition) dracut-111-5.fc45 (Initramfs)"\n'
                  'DRACUT_VERSION="111-5.fc45"\n')
        self.assertEqual(self.after(before), before)

    def test_it_is_the_same_file_afterwards(self):
        # dracut has made links to the file by then, and its mode decides who can read it.
        for mode in (0o644, 0o600):
            with self.subTest(mode=oct(mode)):
                with open(self.path, "w") as f:
                    f.write(from_dracut())
                inode = os.stat(self.path).st_ino
                self.after(from_dracut(), mode)
                info = os.lstat(self.path)
                self.assertTrue(stat.S_ISREG(info.st_mode))
                self.assertEqual((info.st_ino, stat.S_IMODE(info.st_mode)), (inode, mode))

    def test_an_initramfs_without_the_file_is_no_error(self):
        done = install(self.initdir)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.assertEqual(os.listdir(os.path.join(self.initdir, "usr/lib")), [])

    def test_dracut_takes_it_into_every_initramfs(self):
        # check answers 0 ("always"), and it needs no other module.
        done = subprocess.run(["bash", "-c", '. "$1"; check; echo "check $?"; depends; echo "depends $?"', "dracut", MODULE],
                              capture_output=True, text=True)
        self.assertEqual((done.stdout, done.stderr), ("check 0\ndepends 0\n", ""))

    def test_it_runs_after_the_modules_that_write_the_file(self):
        # dracut goes through its modules in the order of their folders' names. 77dracut-systemd
        # writes the file, or 80base in an initramfs without systemd.
        name = os.path.basename(MODULE_DIR)
        self.assertRegex(name, r"^[0-9]{2}[a-z]")
        self.assertGreater(name, "80base")
        self.assertEqual(os.listdir(MODULE_DIR), ["module-setup.sh"])


def cpio(entries):
    """A cpio archive in the kernel's "newc" format. An entry is (name, bytes) for a file,
    (name, None) for a folder or (name, ("link", target)) for a link."""
    out = bytearray()

    def add(name, mode, body, inode, links):
        raw = name.encode() + b"\0"
        fields = (inode, mode, 0, 0, links, 0, len(body), 0, 3, 0, 0, len(raw), 0)
        out.extend(b"070701" + b"".join(b"%08X" % f for f in fields) + raw)
        out.extend(b"\0" * (-len(out) % 4))
        out.extend(body)
        out.extend(b"\0" * (-len(out) % 4))

    for number, (name, body) in enumerate(entries, 1):
        if body is None:
            add(name, 0o040755, b"", number, 2)
        elif isinstance(body, tuple):
            add(name, 0o120777, body[1].encode(), number, 1)
        else:
            add(name, 0o100644, body, number, 1)
    add("TRAILER!!!", 0, b"", 0, 1)
    out.extend(b"\0" * (-len(out) % 512))
    return bytes(out)


def zstd_or_none():
    try:
        from compression import zstd
    except ImportError:
        return None
    return zstd.compress


PACK = {"gzip": gzip.compress, "xz": lzma.compress, "none": bytes, "zstd": zstd_or_none()}


class Check(unittest.TestCase):
    """files/scripts/check-initramfs-date.py, against images put together here."""

    KERNEL = "7.3.8-1.cachyos1.fc45.x86_64"
    # The lines of the image's os-release that matter here, as in the kde image of 2026-12-11.
    OS_RELEASE = (f'NAME="Monolith"\nVERSION="{BASE} (Kinoite)"\nID="monolith"\nVERSION_ID="45"\n'
                  f'PRETTY_NAME="Monolith KDE"\nVARIANT_ID="kde"\nOSTREE_VERSION="{BASE}"\n')

    @classmethod
    def setUpClass(cls):
        loader = importlib.machinery.SourceFileLoader("check_initramfs_date", CHECK)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        cls.check = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.check)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.put("usr/lib/os-release", self.OS_RELEASE)

    def put(self, name, text):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def fixed(self, text=None):
        """What the module makes of dracut's file."""
        initdir = os.path.join(self.root, "initdir")
        os.makedirs(os.path.join(initdir, "usr/lib"), exist_ok=True)
        path = os.path.join(initdir, "usr/lib/initrd-release")
        with open(path, "w") as f:
            f.write(from_dracut() if text is None else text)
        self.assertEqual(install(initdir).returncode, 0)
        return read(path)

    def inside(self, release, **more):
        """An initramfs's files around usr/lib/initrd-release, with dracut's links to it."""
        files = {"usr/bin/systemctl": b"\x7fELF", "usr/lib/dracut/build-parameter.txt": b"--kver 'x' --no-hostonly --reproducible\n",
                 "usr/lib/initrd-release": release.encode(), "usr/lib/os-release": ("link", "initrd-release"),
                 "etc/initrd-release": ("link", "../usr/lib/initrd-release"), "etc/os-release": ("link", "initrd-release")}
        files.update({name: (body.encode() if isinstance(body, str) else body) for name, body in more.items()})
        return [(".", None), ("etc", None), ("usr", None), ("usr/lib", None)] + sorted(files.items())

    def image(self, entries, pack="zstd", kernel=None, early=True):
        if PACK[pack] is None:
            pack = "gzip"
        path = os.path.join(self.root, "usr/lib/modules", kernel or self.KERNEL, "initramfs.img")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        microcode = cpio([(".", None), ("early_cpio", b"1\n"), ("kernel/x86/microcode/AuthenticAMD.bin", b"\0" * 700)])
        with open(path, "wb") as f:
            f.write((microcode if early else b"") + PACK[pack](cpio(entries)))
        return path

    def run_check(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.check.main(["check-initramfs-date.py", "--root", self.root, *args])
        return code, out.getvalue(), err.getvalue()

    def test_what_the_module_leaves_passes_however_it_is_packed(self):
        for pack in PACK:
            for early in (True, False):
                with self.subTest(pack=pack, early=early):
                    if PACK[pack] is None:
                        self.skipTest("this Python has no zstd")
                    self.image(self.inside(self.fixed()), pack, early=early)
                    code, out, err = self.run_check()
                    self.assertEqual((code, err), (0, ""))
                    # Four folders and six files and links; the microcode in front is two more.
                    self.assertEqual(out, f"Initramfs date: none of the {12 if early else 10} entries in 1 initramfs "
                                          f"contains the base image's version, {BASE}.\n")

    def test_what_dracut_writes_by_itself_fails(self):
        path = self.image(self.inside(from_dracut()))
        code, out, err = self.run_check()
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "The initramfs would be downloaded again with every update:\n"
                              f"  {path}: usr/lib/initrd-release contains the base image's version, {BASE}\n"
                              "/usr/lib/dracut/modules.d/99monolith-initrd-release is there to take the version out; "
                              "see its module-setup.sh.\n")

    def test_the_version_in_any_other_file_fails(self):
        # Such as a copy of the image's own os-release beside the fixed file.
        path = self.image(self.inside(self.fixed(), **{"usr/lib/os-release.d/monolith": self.OS_RELEASE}))
        code, out, err = self.run_check()
        self.assertEqual((code, out), (1, ""))
        self.assertIn(f"  {path}: usr/lib/os-release.d/monolith contains the base image's version, {BASE}\n", err)
        self.assertNotIn("initrd-release contains", err)

    def test_a_build_on_another_base_is_judged_by_its_own_version(self):
        # Yesterday's version in the file is as bad, but only today's is known here; the module
        # takes out the one the file itself names.
        self.put("usr/lib/os-release", self.OS_RELEASE.replace(BASE, "45.20261211.0"))
        self.image(self.inside(self.fixed(from_dracut("45.20261211.0"))))
        self.assertEqual(self.run_check()[0], 0)
        self.image(self.inside(from_dracut("45.20261211.0")))
        self.assertEqual(self.run_check()[0], 1)

    def test_every_initramfs_is_checked(self):
        self.image(self.inside(self.fixed()))
        bad = self.image(self.inside(from_dracut()), kernel="7.3.9-300.fc45.x86_64")
        code, out, err = self.run_check()
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err.count("contains the base image's version"), 1)
        self.assertIn(f"  {bad}: usr/lib/initrd-release contains", err)

    def test_two_good_ones_are_counted_together(self):
        self.image(self.inside(self.fixed()))
        self.image(self.inside(self.fixed()), kernel="7.3.9-300.fc45.x86_64")
        code, out, err = self.run_check()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("none of the 24 entries in 2 initramfs contains", out)

    def test_an_initramfs_named_on_the_command_line_is_checked_instead(self):
        self.image(self.inside(from_dracut()))
        other = os.path.join(self.root, "other.img")
        with open(other, "wb") as f:
            f.write(gzip.compress(cpio(self.inside(self.fixed()))))
        self.assertEqual(self.run_check(other)[0], 0)
        self.assertEqual(self.run_check()[0], 1)

    def test_no_initramfs_fails(self):
        code, out, err = self.run_check()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("  There is no initramfs in /usr/lib/modules to check.\n", err)

    def test_an_image_that_names_no_base_version_fails(self):
        # Then nobody knows what to look for, and a check that looks for nothing would always pass.
        self.image(self.inside(self.fixed()))
        for text in (None, 'NAME="Monolith"\nVERSION_ID="45"\n', 'OSTREE_VERSION=""\n'):
            with self.subTest(text=text):
                if text is None:
                    os.remove(os.path.join(self.root, "usr/lib/os-release"))
                else:
                    self.put("usr/lib/os-release", text)
                code, out, err = self.run_check()
                self.assertEqual((code, out), (1, ""))
                self.assertIn("  /usr/lib/os-release has no OSTREE_VERSION, so there is no base version to look for.\n", err)

    def test_however_os_release_quotes_the_version(self):
        self.image(self.inside(from_dracut()))
        for line in (f"OSTREE_VERSION={BASE}", f"OSTREE_VERSION='{BASE}'", f'OSTREE_VERSION="{BASE}"'):
            with self.subTest(line=line):
                self.put("usr/lib/os-release", f'NAME="Monolith"\n{line}\nVERSION_ID="45"\n')
                code, out, err = self.run_check()
                self.assertEqual(code, 1)
                self.assertIn(f"usr/lib/initrd-release contains the base image's version, {BASE}\n", err)

    def test_an_initramfs_it_cant_read_fails(self):
        whole = gzip.compress(cpio(self.inside(self.fixed())))
        path = os.path.join(self.root, "usr/lib/modules", self.KERNEL, "initramfs.img")
        os.makedirs(os.path.dirname(path))
        for what, data in {"its compressed part can't be unpacked": whole[:len(whole) // 2],
                           "it isn't a cpio archive all the way through": cpio(self.inside(self.fixed()))[:300],
                           "it is empty": b""}.items():
            with self.subTest(what=what):
                with open(path, "wb") as f:
                    f.write(data)
                code, out, err = self.run_check()
                self.assertEqual((code, out), (1, ""))
                self.assertIn(f"  {path}: {what}", err)
        self.assertEqual(self.run_check(os.path.join(self.root, "missing.img"))[0], 1)

    def test_bad_arguments(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.check.main(["check-initramfs-date.py", "--root"])
        self.assertEqual((code, out.getvalue(), err.getvalue()), (2, "", "check-initramfs-date.py: --root needs a folder\n"))


class Wiring(unittest.TestCase):
    def test_every_edition_checks_its_initramfs_once_it_is_built(self):
        recipes = sorted(name for name in os.listdir(os.path.join(REPO, "recipes")) if name.startswith("recipe-"))
        self.assertGreaterEqual(len(recipes), 4, recipes)
        for recipe in recipes:
            text = read(os.path.join(REPO, "recipes", recipe))
            self.assertEqual(text.count("      - check-initramfs-date.py\n"), 1, recipe)
            self.assertLess(text.index("- type: initramfs"), text.index("check-initramfs-date.py"), recipe)

    def test_the_check_finds_the_reader_and_names_the_module(self):
        # It reads the initramfs with the startup screen's check, which the build has in the same folder.
        self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(CHECK), "check-boot-splash.py")))
        text = read(CHECK)
        self.assertTrue(text.startswith("#!/usr/bin/python3\n"))
        self.assertIn(f'MODULE = "{MODULE_DIR[len(os.path.join(REPO, "files/system")):]}"\n', text)
        self.assertTrue(os.access(CHECK, os.X_OK))

    def test_running_the_check_leaves_nothing_beside_the_scripts(self):
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(CHECK), "__pycache__")))

    def test_ci_runs_these_tests(self):
        self.assertIn("        run: python3 tests/initramfs-date.py\n", read(os.path.join(REPO, ".github/workflows/build.yml")))


if __name__ == "__main__":
    unittest.main()
