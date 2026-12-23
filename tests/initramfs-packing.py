#!/usr/bin/env python3
"""How the initramfs is packed: one file of 260 MB, of which a delta should only send what changed.

    python3 tests/initramfs-packing.py
"""

from pathlib import Path
import random
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]


class Packing(unittest.TestCase):
    CONF = ROOT / "files/system/usr/lib/dracut/dracut.conf.d/10-compression.conf"
    OPEN = ROOT / "files/scripts/open-initramfs.sh"

    def test_every_edition_opens_it(self):
        recipes = sorted((ROOT / "recipes").glob("recipe-*.yml"))
        self.assertEqual(len(recipes), 4)
        for recipe in recipes:
            text = recipe.read_text()
            line = "      - open-initramfs.sh\n"
            self.assertEqual(text.count(line), 1, recipe.name)
            # BlueBuild's own step closes the file, and the last script works on the finished image.
            self.assertLess(text.index("  - type: initramfs\n"), text.index(line), recipe.name)
            self.assertLess(text.index(line), text.index("      - stabilize-layers.py\n"), recipe.name)

    def test_oci_delta_can_read_it_afterwards(self):
        with tempfile.TemporaryDirectory() as folder:
            kernels = [Path(folder, "usr/lib/modules", name) for name in ("7.3.10-1.cachyos1", "7.3.11-1.cachyos1")]
            for kernel in kernels:
                kernel.mkdir(parents=True)
                (kernel / "initramfs.img").write_bytes(b"packed")
                (kernel / "initramfs.img").chmod(0o600)
            subprocess.run([str(self.OPEN), folder], check=True)
            for kernel in kernels:
                self.assertEqual(stat.S_IMODE((kernel / "initramfs.img").stat().st_mode), 0o644)

    def test_an_image_without_one_stops_the_build(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertNotEqual(subprocess.run([str(self.OPEN), folder], capture_output=True).returncode, 0)

    def command(self):
        """What dracut makes of the file, which it reads with bash."""
        done = subprocess.run(["bash", "-euc", f'. "{self.CONF}"; printf "%s\\n" $compress'],
                              capture_output=True, text=True, check=True)
        return done.stdout.split()

    def test_it_is_packed_the_way_dracut_does_it_by_itself(self):
        # Level 15 and all processors are dracut's own; a list of arguments replaces them.
        self.assertEqual(self.command()[:4], ["zstd", "-15", "-q", "-T0"])

    @unittest.skipUnless(shutil.which("zstd"), "there is no zstd here")
    def test_one_change_leaves_most_of_the_packed_file_as_it_was(self):
        dice = random.Random(3)
        words = [dice.randbytes(dice.randrange(3, 12)) for _ in range(4000)]
        data = b"".join(dice.choices(words, k=1_600_000))
        changed = data[:1000] + b"a longer version number" + data[1010:]

        def same_end(command):
            """How much of the packed file is the same for both, counted from its end. The last 4 bytes are a checksum."""
            one, other = (subprocess.run(command, input=text, capture_output=True, check=True).stdout[:-4]
                          for text in (data, changed))
            common = next((at for at in range(min(len(one), len(other))) if one[-1 - at] != other[-1 - at]), len(one))
            return common / len(one)

        self.assertGreater(same_end(self.command()), 0.7)
        self.assertLess(same_end(["zstd", "-15", "-q", "-T0"]), 0.1)

    def test_ci_runs_these_tests(self):
        self.assertIn("        run: python3 tests/initramfs-packing.py\n", (ROOT / ".github/workflows/build.yml").read_text())


if __name__ == "__main__":
    unittest.main()
