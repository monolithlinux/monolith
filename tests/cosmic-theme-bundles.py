#!/usr/bin/env python3
"""Offline checks for COSMIC's wallpapers and themes: install-cosmic-theme-bundles.sh and the build check in cosmic.yml.

The script runs against a made-up archive, with stand-ins for curl and rpm.
"""

import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "files/scripts/install-cosmic-theme-bundles.sh"
RECIPE = REPO / "recipes/cosmic.yml"

# The programs the script and the build check need besides the stand-ins.
PROGRAMS = ("bash", "chmod", "cp", "find", "grep", "gzip", "install", "ls", "mktemp", "rm", "sed", "sha256sum",
            "sort", "tar", "xargs")

# Copies the file that belongs to a URL and notes the URL. 22 is what curl
# --fail ends with when the server has no such file.
FAKE_CURL = """#!/bin/bash
while [ $# -gt 0 ]; do
  case "$1" in
    --output) output=$2; shift 2 ;;
    --retry) shift 2 ;;
    --*) shift ;;
    *) url=$1; shift ;;
  esac
done
printf '%s\\n' "$url" >> "$WEB/asked"
[ -f "$WEB/${url#https://}" ] || exit 22
cp "$WEB/${url#https://}" "$output"
"""

BACKGROUND = """(
    output: "all",
    source: Path("{picture}"),
    filter_by_theme: false,
    rotation_frequency: 3600,
)"""


def read(path):
    return Path(path).read_text("utf-8")


def setting(name):
    return re.search(rf"^{name}=(\S+)$", read(SCRIPT), re.MULTILINE).group(1)


def pointer(content):
    """What Git LFS leaves in an archive in place of a picture."""
    return (f"version https://git-lfs.github.com/spec/v1\noid sha256:{hashlib.sha256(content).hexdigest()}\n"
            f"size {len(content)}\n").encode()


class Case(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="cosmic themes ")
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        self.root = self.scratch / "image"
        self.root.mkdir()
        self.web = self.scratch / "web"
        self.temp = self.scratch / "tmp"
        self.temp.mkdir()
        self.bin = self.scratch / "bin"
        self.bin.mkdir()
        for program in PROGRAMS:
            (self.bin / program).symlink_to(shutil.which(program))
        self.program("curl", FAKE_CURL)
        self.packaged(False)

    def program(self, name, text):
        (self.bin / name).write_text(text)
        (self.bin / name).chmod(0o755)

    def packaged(self, installed):
        self.program("rpm", f"#!/bin/bash\n[ \"$*\" = '-q cosmic-theme-bundles' ] || exit 9\nexit {0 if installed else 1}\n")

    def environment(self):
        return {"PATH": str(self.bin), "WEB": str(self.web), "TMPDIR": str(self.temp), "LC_ALL": "C.UTF-8"}


class Install(Case):
    PICTURES = {"system76-cosmic-dark.png": b"the dark picture", "system76-cosmic-light.png": b"the light picture"}
    FILES = {
        "resources/default_schema/com.system76.CosmicThemeBundle.cosmic-dark.Theme/v2/base": b"(name: \"COSMIC\")",
        "resources/icons/Universe - Blue/index.theme": b"[Icon Theme]\n",
        "resources/icons/Universe - Blue/apps/scalable/steam.svg": b"<svg/>",
        "resources/extra.txt": b"not for the image",
        "COPYING": b"CC BY-SA", "LICENSE.md": b"GPL", "debian/copyright": b"System76",
    }

    def setUp(self):
        super().setUp()
        self.repository, self.revision = setting("repository"), setting("revision")
        self.publish()

    def publish(self):
        """Put the archive and the pictures where the script looks for them."""
        files = dict(self.FILES)
        files.update({f"resources/backgrounds/{name}": pointer(content) for name, content in self.PICTURES.items()})
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as archive:
            for name, content in files.items():
                member = tarfile.TarInfo(f"cosmic-theme-bundles-{self.revision}/{name}")
                member.size, member.mode = len(content), 0o600
                archive.addfile(member, io.BytesIO(content))
        self.archive = self.serve(f"codeload.github.com/{self.repository}/tar.gz/{self.revision}", packed.getvalue())
        self.pictures = {
            name: self.serve(f"media.githubusercontent.com/media/{self.repository}/{self.revision}"
                             f"/resources/backgrounds/{name}", content)
            for name, content in self.PICTURES.items()}

    def serve(self, address, content):
        path = self.web / address
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def run_script(self, checksum=None):
        """Run the script with the made-up archive's checksum in place of the real one."""
        checksum = checksum or hashlib.sha256(self.archive.read_bytes()).hexdigest()
        script = self.scratch / "install.sh"
        text, changed = re.subn(r"^checksum=[0-9a-f]{64}$", f"checksum={checksum}", read(SCRIPT), flags=re.MULTILINE)
        self.assertEqual(changed, 1)
        script.write_text(text)
        return subprocess.run([str(self.bin / "bash"), str(script), str(self.root)], env=self.environment(),
                              capture_output=True, text=True, timeout=60, umask=0o022)

    def image(self):
        return {str(path.relative_to(self.root)): path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

    def assert_stops(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.image(), {})
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_everything_lands_where_cosmic_looks_for_it(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        image = self.image()
        source = image.pop("usr/share/licenses/cosmic-theme-bundles/SOURCE").decode()
        self.assertEqual(image, {
            "usr/share/backgrounds/cosmic/system76-cosmic-dark.png": b"the dark picture",
            "usr/share/backgrounds/cosmic/system76-cosmic-light.png": b"the light picture",
            "usr/share/cosmic/com.system76.CosmicThemeBundle.cosmic-dark.Theme/v2/base": b"(name: \"COSMIC\")",
            "usr/share/icons/Universe - Blue/index.theme": b"[Icon Theme]\n",
            "usr/share/icons/Universe - Blue/apps/scalable/steam.svg": b"<svg/>",
            "usr/share/licenses/cosmic-theme-bundles/COPYING": b"CC BY-SA",
            "usr/share/licenses/cosmic-theme-bundles/LICENSE.md": b"GPL",
            "usr/share/licenses/cosmic-theme-bundles/copyright": b"System76",
        })
        self.assertIn(self.revision, source)
        self.assertIn(self.repository, source)
        for path in self.root.rglob("*"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o755 if path.is_dir() else 0o644, path)
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_what_other_packages_have_there_stays(self):
        there = self.root / "usr/share/backgrounds/cosmic/orion_nebula.jpg"
        there.parent.mkdir(parents=True)
        there.write_bytes(b"from a package")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(there.read_bytes(), b"from a package")
        self.assertIn("usr/share/backgrounds/cosmic/system76-cosmic-light.png", self.image())

    def test_fedoras_package_is_enough(self):
        self.packaged(True)
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("this script can go", result.stdout)
        self.assertEqual(self.image(), {})
        self.assertFalse((self.web / "asked").exists())

    def test_another_archive_is_refused(self):
        self.assert_stops(self.run_script(checksum="0" * 64))

    def test_another_picture_is_refused(self):
        self.pictures["system76-cosmic-light.png"].write_bytes(b"something else")
        self.assert_stops(self.run_script())

    def test_a_missing_picture_stops_the_build(self):
        self.pictures["system76-cosmic-dark.png"].unlink()
        self.assert_stops(self.run_script())

    def test_a_picture_without_a_checksum_stops_the_build(self):
        name = "resources/backgrounds/system76-cosmic-dark.png"
        self.FILES = {**self.FILES, name: b"\x89PNG"}
        self.PICTURES = {"system76-cosmic-light.png": b"the light picture"}
        self.publish()
        self.assert_stops(self.run_script())


class WallpaperCheck(Case):
    def setUp(self):
        super().setUp()
        self.pictures = self.root / "usr/share/backgrounds/cosmic"
        self.pictures.mkdir(parents=True)
        self.settings = self.root / "usr/share/cosmic"
        for folder, key, name in (("com.system76.CosmicBackground.Dark", "all", "dark.png"),
                                  ("com.system76.CosmicBackground.Light", "all", "light.png"),
                                  ("com.system76.CosmicThemeBundle.dunes-dark.Background", "base", "two words.png")):
            self.write(folder, key, BACKGROUND.format(picture=self.pictures / name))
            (self.pictures / name).write_bytes(b"picture")

    def write(self, folder, key, text):
        path = self.settings / folder / "v1" / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def run_check(self):
        """Run the recipe's own lines on the made-up image."""
        found = [part for part in re.split(r"^      - \|\n", read(RECIPE), flags=re.MULTILINE)
                 if "CosmicBackground.{Dark,Light}" in part]
        self.assertEqual(len(found), 1)
        lines = [line[8:] for line in found[0].splitlines() if line.startswith("        ")]
        script = "\n".join(lines).replace("/usr/share/cosmic", f"'{self.settings}'")
        return subprocess.run([str(self.bin / "bash"), "-c", script], env=self.environment(), capture_output=True,
                              text=True, timeout=60)

    def test_it_passes_when_every_picture_is_there(self):
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("dark.png", "light.png", "two words.png"):
            self.assertIn(name, result.stdout)

    def test_it_fails_when_a_picture_is_missing(self):
        for name in ("dark.png", "light.png", "two words.png"):
            with self.subTest(name=name):
                (self.pictures / name).unlink()
                self.assertNotEqual(self.run_check().returncode, 0)
                (self.pictures / name).write_bytes(b"picture")

    def test_it_fails_without_cosmics_settings_or_its_themes(self):
        for folder in ("com.system76.CosmicBackground.Light", "com.system76.CosmicThemeBundle.dunes-dark.Background"):
            with self.subTest(folder=folder):
                (self.settings / folder).rename(self.settings / "away")
                self.assertNotEqual(self.run_check().returncode, 0)
                (self.settings / "away").rename(self.settings / folder)

    def test_it_fails_when_the_settings_name_no_picture(self):
        for path in self.settings.rglob("*"):
            if path.is_file():
                path.write_text("(output: \"all\", source: Color(Single((0.1, 0.1, 0.1))))")
        self.assertNotEqual(self.run_check().returncode, 0)


class Wiring(unittest.TestCase):
    def test_the_recipe_installs_the_bundles_before_the_check(self):
        recipe = read(RECIPE)
        self.assertEqual(recipe.count("- install-cosmic-theme-bundles.sh\n"), 1)
        self.assertLess(recipe.index("- install-cosmic-theme-bundles.sh\n"), recipe.index("CosmicBackground.{Dark,Light}"))
        self.assertTrue(os.access(SCRIPT, os.X_OK))

    def test_the_build_runs_these_tests(self):
        self.assertIn("python3 tests/cosmic-theme-bundles.py", read(REPO / ".github/workflows/build.yml"))


if __name__ == "__main__":
    unittest.main()
