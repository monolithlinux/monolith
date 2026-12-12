#!/usr/bin/env python3
"""Tests for files/scripts/empty-machine-id.py, which keeps a machine ID out of
the image: it empties /etc/machine-id when a package's install script filled it
in during the build, and stops the build when the file isn't fit to publish.

Run: python3 tests/machine-id.py
"""

import os
import stat
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO, "files/scripts/empty-machine-id.py")
# The shape of what systemd-machine-id-setup writes: 32 hex digits and a line end.
AN_ID = "0123456789abcdef0123456789abcdef"


def read(path, mode="r"):
    with open(path, mode) as f:
        return f.read()


class Root:
    """A folder standing in for the image, with etc/ in it."""

    def __init__(self, case):
        self.dir = tempfile.TemporaryDirectory()
        case.addCleanup(self.dir.cleanup)
        self.path = self.dir.name
        os.mkdir(os.path.join(self.path, "etc"))
        self.file = os.path.join(self.path, "etc/machine-id")

    def write(self, content, mode=0o644):
        with open(self.file, "wb") as f:
            f.write(content)
        os.chmod(self.file, mode)
        return os.lstat(self.file)

    def run(self, *args):
        return subprocess.run([sys.executable, "-B", SCRIPT, *(args or ("--root", self.path))],
                              capture_output=True, text=True)


class Emptying(unittest.TestCase):
    def setUp(self):
        self.root = Root(self)

    def said(self, result):
        return result.stdout + result.stderr

    def test_an_empty_file_is_left_as_it_is(self):
        before = self.root.write(b"", 0o444)
        result = self.root.run()
        self.assertEqual((result.returncode, result.stderr), (0, ""), result)
        self.assertEqual(result.stdout, "Machine ID: /etc/machine-id is empty, so every computer makes its own.\n")
        after = os.lstat(self.root.file)
        self.assertEqual((after.st_ino, after.st_mode, after.st_size, after.st_mtime_ns),
                         (before.st_ino, before.st_mode, 0, before.st_mtime_ns))

    def test_an_id_a_package_wrote_is_taken_out(self):
        self.root.write(f"{AN_ID}\n".encode())
        result = self.root.run()
        self.assertEqual((result.returncode, result.stderr), (0, ""), result)
        self.assertEqual(read(self.root.file, "rb"), b"")
        self.assertIn("It is empty again", result.stdout)

    def test_it_is_the_same_file_afterwards(self):
        # Emptied in place: the mode, the owner and the SELinux label stay the package's.
        for mode in (0o644, 0o600, 0o664):
            with self.subTest(mode=oct(mode)):
                before = self.root.write(f"{AN_ID}\n".encode(), mode)
                self.assertEqual(self.root.run().returncode, 0)
                after = os.lstat(self.root.file)
                self.assertEqual((after.st_ino, stat.S_IMODE(after.st_mode), after.st_size),
                                 (before.st_ino, mode, 0))

    def test_the_id_is_never_printed(self):
        self.root.write(f"{AN_ID}\n".encode())
        self.assertNotIn(AN_ID, self.said(self.root.run()))
        self.root.write(f"{AN_ID}\n".encode(), 0o444)
        os.chmod(os.path.dirname(self.root.file), 0o555)
        self.addCleanup(os.chmod, os.path.dirname(self.root.file), 0o755)
        self.assertNotIn(AN_ID, self.said(self.root.run()))

    def test_anything_else_in_the_file_goes_too(self):
        for content in (AN_ID.encode(), f"{AN_ID}\n{AN_ID}\n".encode(), b"\n", b"not an id\n", b"\0" * 16,
                        b"uninitialized\nand more\n", AN_ID.upper().encode() + b"\n"):
            with self.subTest(content=content[:12]):
                self.root.write(content)
                result = self.root.run()
                self.assertEqual(result.returncode, 0, result)
                self.assertEqual(read(self.root.file, "rb"), b"")
                self.assertIn("It is empty again", result.stdout)

    def test_systemds_own_first_start_mark_stays(self):
        for content in (b"uninitialized\n", b"uninitialized"):
            with self.subTest(content=content):
                self.root.write(content)
                result = self.root.run()
                self.assertEqual((result.returncode, result.stderr), (0, ""), result)
                self.assertEqual(read(self.root.file, "rb"), content)
                self.assertIn("says uninitialized", result.stdout)

    def test_an_image_without_the_file_passes_and_gets_none(self):
        result = self.root.run()
        self.assertEqual((result.returncode, result.stderr), (0, ""), result)
        self.assertIn("has no /etc/machine-id", result.stdout)
        self.assertEqual(os.listdir(os.path.dirname(self.root.file)), [])

    def test_a_link_stops_the_build_and_is_not_followed(self):
        elsewhere = os.path.join(self.root.path, "etc/elsewhere")
        with open(elsewhere, "w") as f:
            f.write(f"{AN_ID}\n")
        os.symlink("elsewhere", self.root.file)
        result = self.root.run()
        self.assertEqual((result.returncode, result.stdout), (1, ""), result)
        self.assertIn("not a plain file (lrwxrwxrwx)", result.stderr)
        self.assertEqual(read(elsewhere), f"{AN_ID}\n")
        self.assertTrue(os.path.islink(self.root.file))

    def test_a_folder_stops_the_build(self):
        os.mkdir(self.root.file)
        result = self.root.run()
        self.assertEqual((result.returncode, result.stdout), (1, ""), result)
        self.assertIn("not a plain file (d", result.stderr)

    @unittest.skipIf(os.geteuid() == 0, "root can write to any file")
    def test_a_file_it_cant_empty_stops_the_build(self):
        self.root.write(f"{AN_ID}\n".encode(), 0o444)
        result = self.root.run()
        self.assertEqual((result.returncode, result.stdout), (1, ""), result)
        self.assertIn("can't be read or emptied (Permission denied)", result.stderr)
        self.assertIn("every computer installed from it would get the same one", result.stderr)
        self.assertEqual(read(self.root.file), f"{AN_ID}\n")

    @unittest.skipIf(os.geteuid() == 0, "root can read any file")
    def test_a_file_it_cant_read_stops_the_build(self):
        self.root.write(f"{AN_ID}\n".encode(), 0o000)
        self.addCleanup(os.chmod, self.root.file, 0o644)
        result = self.root.run()
        self.assertEqual((result.returncode, result.stdout), (1, ""), result)
        self.assertIn("can't be read or emptied (Permission denied)", result.stderr)

    def test_bad_arguments(self):
        self.root.write(f"{AN_ID}\n".encode())
        for args in (("--root",), ("--root", self.root.path, "more"), (self.root.path,), ("--rot", self.root.path)):
            with self.subTest(args=args[:1] + args[2:]):
                result = self.root.run(*args)
                self.assertEqual((result.returncode, result.stdout), (2, ""), result)
                self.assertIn("usage: empty-machine-id.py [--root DIR]", result.stderr)
        self.assertEqual(read(self.root.file), f"{AN_ID}\n")


class Wiring(unittest.TestCase):
    def test_every_edition_empties_it_after_the_packages_and_before_the_timestamps(self):
        # stabilize-layers.py, the last script, gives the file the timestamp 0 it has on every other day.
        recipes = sorted(name for name in os.listdir(os.path.join(REPO, "recipes")) if name.startswith("recipe-"))
        self.assertGreaterEqual(len(recipes), 4, recipes)
        for recipe in recipes:
            text = read(os.path.join(REPO, "recipes", recipe))
            self.assertEqual(text.count("empty-machine-id.py"), 1, recipe)
            self.assertIn("    scripts:\n      - empty-machine-id.py\n      - stabilize-layers.py\n", text, recipe)
            after = text[text.index("      - empty-machine-id.py\n"):]
            self.assertEqual(after.count("  - type:"), 0, f"{recipe}: a module runs after it")
            self.assertEqual(after.count("from-file:"), 0, f"{recipe}: a module runs after it")

    def test_the_build_can_run_it(self):
        self.assertTrue(read(SCRIPT).startswith("#!/usr/bin/python3\n"))
        self.assertTrue(os.access(SCRIPT, os.X_OK))

    def test_running_it_leaves_nothing_beside_the_scripts(self):
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(SCRIPT), "__pycache__")))

    def test_ci_runs_these_tests(self):
        self.assertIn("        run: python3 tests/machine-id.py\n", read(os.path.join(REPO, ".github/workflows/build.yml")))


if __name__ == "__main__":
    unittest.main()
