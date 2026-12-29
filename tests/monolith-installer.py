#!/usr/bin/env python3
"""monolith-installer, which asks what to install on the installer ISO.

Everything but its window, which needs PyQt6. Each test makes up a computer: a
folder with the files the program reads and writes. And iso/ostree-container, which
starts an interrupted download again on every ISO.

    python3 tests/monolith-installer.py
"""

import importlib.machinery
import importlib.util
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / "iso/installer/monolith-installer"
SECURE_BOOT = ROOT / "iso/installer/secure-boot.ks"
DOWNLOAD = ROOT / "iso/ostree-container"

OS_RELEASE = """NAME="Monolith"
VERSION_ID=45
PRETTY_NAME="Monolith"
ID="monolith"
"""

# Lines from the real list. AMD's part has a number that NVIDIA uses as well.
PCI_NAMES = """# comment
1002  Advanced Micro Devices, Inc. [AMD/ATI]
\t2484  Not a card, only here for its number
10de  NVIDIA Corporation
\t1c03  GP106 [GeForce GTX 1060 6GB]
\t\t1043 85b6  STRIX-GTX1060-6G-GAMING
\t2182  TU116 [GeForce GTX 1660 Ti]
\t228b  GA104 High Definition Audio Controller
\t2484  GA104 [GeForce RTX 3070]
\t2704  AD103 [GeForce RTX 4080]
10df  Emulex Corporation
\t2704  Not a card either
"""

# What two processors say about themselves: Intel's from 2013 and from the year before.
HASWELL = ("fpu sse sse2 ssse3 fma cx16 sse4_1 sse4_2 movbe popcnt aes xsave avx f16c rdrand lahf_lm abm "
           "fsgsbase bmi1 avx2 smep bmi2 erms invpcid")
IVY_BRIDGE = "fpu sse sse2 ssse3 cx16 sse4_1 sse4_2 popcnt aes xsave avx f16c rdrand lahf_lm fsgsbase smep erms"


def read(path):
    return Path(path).read_text(encoding="utf-8")


def editions():
    """{image: what it calls itself}, from the recipes."""
    names = {}
    for recipe in sorted((ROOT / "recipes").glob("recipe-*.yml")):
        text = read(recipe)
        names[re.search(r"(?m)^name: (.+)$", text)[1]] = re.search(r"(?m)^ +PRETTY_NAME: (.+)$", text)[1]
    return names


class InstallerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="monolith-installer-test.")
        self.addCleanup(folder.cleanup)
        self.computer = Path(folder.name)
        self.kickstart = self.computer / "usr/share/anaconda/interactive-defaults.ks"
        self.release = self.computer / "usr/lib/os-release"
        self.put("usr/share/anaconda/interactive-defaults.ks", "# Fedora's own\n")
        self.put("usr/lib/os-release", OS_RELEASE)
        self.put("usr/share/hwdata/pci.ids", PCI_NAMES)
        # Put together as in iso/installer/finish.sh.
        self.put("usr/share/monolith-installer/install.ks", read(ROOT / "iso/install.ks") + read(SECURE_BOOT))

        with mock.patch.dict(os.environ, MONOLITH_INSTALLER_ROOT=str(self.computer)):
            loader = importlib.machinery.SourceFileLoader("monolith_installer", str(PROGRAM))
            spec = importlib.util.spec_from_loader(loader.name, loader)
            self.installer = importlib.util.module_from_spec(spec)
            loader.exec_module(self.installer)

    def put(self, path, text):
        target = self.computer / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def card(self, number, vendor="0x10de", kind="0x030000", slot="0000:01:00.0"):
        for name, value in (("vendor", vendor), ("class", kind), ("device", number)):
            self.put(f"sys/bus/pci/devices/{slot}/{name}", value + "\n")

    def use(self, edition):
        return subprocess.run([sys.executable, "-B", str(PROGRAM), "--use", edition], timeout=30, umask=0o077,
                              capture_output=True, text=True,
                              env={**os.environ, "MONOLITH_INSTALLER_ROOT": str(self.computer)})

    def test_it_offers_every_edition_under_its_own_name(self):
        self.assertEqual(self.installer.EDITIONS, editions())
        choices = {desktop + card for desktop, *_ in self.installer.DESKTOPS for card in ("", "-nvidia")}
        self.assertEqual(choices, set(editions()))

    def test_the_installer_gets_the_edition_that_was_picked(self):
        # One after the other, as when somebody goes back and picks again.
        for edition, name in editions().items():
            with self.subTest(edition=edition):
                result = self.use(edition)
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                image = f"ghcr.io/monolithlinux/{edition}:latest"
                kickstart = read(self.kickstart)
                self.assertEqual(re.findall(r"(?m)^ostreecontainer .*$", kickstart),
                                 [f"ostreecontainer --url={image} --transport=registry --no-signature-verification"])
                self.assertIn(f"container-image-reference=ostree-image-signed:docker://{image}|", kickstart)
                self.assertNotIn("@IMAGE@", kickstart)
                self.assertIn("mokutil --import", kickstart)
                self.assertEqual(read(self.release),
                                 OS_RELEASE.replace('PRETTY_NAME="Monolith"', f'PRETTY_NAME="{name}"'))
        # Anaconda and the desktop read these as other users.
        for path in (self.kickstart, self.release):
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)
            self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])

    def test_something_that_is_no_edition_changes_nothing(self):
        self.assertEqual(self.use("gnome").returncode, 2)
        self.assertEqual(read(self.kickstart), "# Fedora's own\n")
        self.assertEqual(read(self.release), OS_RELEASE)

    def test_a_current_nvidia_card_gets_the_nvidia_edition(self):
        self.card("0x2484")
        self.card("0x228b", kind="0x040300", slot="0000:01:00.1")
        self.card("0x73bf", vendor="0x1002", slot="0000:03:00.0")
        self.assertEqual(self.installer.nvidia_cards(), [0x2484])
        self.assertEqual(self.installer.best_card([0x2484]), ("GeForce RTX 3070", True))
        self.assertEqual(self.installer.best_card([0x2182]), ("GeForce GTX 1660 Ti", True))

    def test_an_nvidia_card_from_before_the_open_driver_does_not(self):
        self.card("0x1c03", kind="0x030200")
        self.assertEqual(self.installer.best_card(self.installer.nvidia_cards()), ("GeForce GTX 1060 6GB", False))
        # The newer of two cards decides.
        self.assertEqual(self.installer.best_card([0x1C03, 0x2704]), ("GeForce RTX 4080", True))

    def test_a_computer_without_nvidia(self):
        self.card("0x2484", vendor="0x1002")
        self.assertEqual(self.installer.best_card(self.installer.nvidia_cards()), (None, False))

    def test_a_card_the_list_does_not_know(self):
        self.assertEqual(self.installer.best_card([0x3FFF]), ("NVIDIA card", True))

    def test_the_download_is_as_big_as_the_registry_says(self):
        registry = "https://ghcr.io"
        image = f"{registry}/v2/monolithlinux/cosmic/manifests"
        layers = {"config": {"size": 7}, "layers": [{"size": 3_000_000_000}, {"size": 2_400_000_000}]}
        listed = {"manifests": [{"digest": "sha256:other", "platform": {"architecture": "unknown"}},
                                {"digest": "sha256:ours", "platform": {"architecture": "amd64"}}]}
        for latest in (listed, layers):
            answers = {f"{registry}/token?scope=repository:monolithlinux/cosmic:pull": {"token": "abc"},
                       f"{image}/latest": latest, f"{image}/sha256:ours": layers}

            def fetch(url, headers=()):
                self.assertEqual(dict(headers).get("Authorization"), None if "/token" in url else "Bearer abc")
                return answers[url]

            with mock.patch.object(self.installer, "fetch", fetch):
                self.assertEqual(self.installer.download_size("cosmic"), 5_400_000_000)

    def program(self, name, script):
        """A stand-in on a PATH that has nothing else."""
        target = self.put(f"bin/{name}", script)
        target.chmod(0o755)
        patch = mock.patch.dict(os.environ, PATH=str(target.parent))
        patch.start()
        self.addCleanup(patch.stop)
        return target

    def test_it_explains_the_key_when_the_computer_will_ask_about_it(self):
        on, off = "SecureBoot enabled", "SecureBoot disabled"
        new, known = "akmods-monolith.der is not enrolled", "akmods-monolith.der is already enrolled"
        waiting = "akmods-monolith.der is already in the enrollment request"
        for state, key, needed in ((on, new, True), (on, waiting, True), (on, known, False), (off, new, False),
                                   (off + "\nPlatform is in Setup Mode", new, False),
                                   ("EFI variables are not supported on this system", new, False)):
            with self.subTest(state=state, key=key):
                self.program("mokutil", f"#!/bin/sh\n[ \"$1\" = --sb-state ] && echo '{state}' && exit\n"
                                        f"[ \"$1 $2\" = '--test-key {self.installer.SECURE_BOOT_KEY}' ] && echo '{key}'\n")
                self.assertEqual(self.installer.key_needed(), needed)
        self.program("mokutil", "").unlink()
        self.assertFalse(self.installer.key_needed())

    def test_a_processor_that_monolith_cannot_start_on(self):
        self.assertFalse(self.installer.processor_too_old())  # nothing known about it
        for flags, too_old in ((HASWELL, False), (IVY_BRIDGE, True), (HASWELL.replace(" bmi2", ""), True)):
            with self.subTest(flags=flags):
                self.put("proc/cpuinfo", f"processor\t: 0\nmodel name\t: A processor\nflags\t\t: {flags}\nbugs\t\t: x\n\n" * 2)
                self.assertEqual(self.installer.processor_too_old(), too_old)

    def test_the_download_is_tried_before_the_disk_is_erased(self):
        fetching = "error: Fetching manifest: failed to invoke method OpenImage: "
        host = "https://pkg-containers.githubusercontent.com/ghcrblobs02/blobs/sha256:64331916?sig=signature"
        for status, says, problem in (
                (0, "", None),
                (1, f'{fetching}Get "{host}": dial tcp: connection refused', self.installer.UNREACHABLE),
                (1, f"{fetching}A signature was required, but no signature exists", self.installer.NOT_OURS),
                (1, f"{fetching}cryptographic signature verification failed: invalid signature", self.installer.NOT_OURS)):
            with self.subTest(says=says):
                self.program("ostree", f"#!/bin/sh\necho \"$@\" >'{self.computer}/asked'\necho '{says}' >&2\nexit {status}\n")
                with mock.patch.object(sys, "stderr"):
                    self.assertEqual(self.installer.download_problem("cosmic-nvidia"), problem)
                image = "ostree-unverified-registry:ghcr.io/monolithlinux/cosmic-nvidia:latest"
                self.assertEqual(read(self.computer / "asked"), f"container compare {image} {image}\n")

        self.program("ostree", "#!/bin/sh\nread -r answer <'%s'\n" % self.pipe())
        with mock.patch.object(sys, "stderr"), mock.patch.object(self.installer, "CHECK_TIMEOUT_SECONDS", 0.2):
            self.assertEqual(self.installer.download_problem("kde"), self.installer.UNREACHABLE)
        (self.computer / "bin/ostree").unlink()
        with mock.patch.object(sys, "stderr"):
            self.assertEqual(self.installer.download_problem("kde"), self.installer.UNREACHABLE)

    def pipe(self):
        """Something that never answers."""
        os.mkfifo(self.computer / "silence")
        return self.computer / "silence"

    def test_the_window_names_the_password_the_installer_sets(self):
        typed = re.search(r"printf '(.+)\\n(.+)\\n' \| mokutil --import", read(SECURE_BOOT))
        self.assertEqual(typed[1], typed[2])
        self.assertIn(f"<b>{typed[1]}</b> as the password", read(PROGRAM))

    def test_there_is_only_one_window(self):
        with mock.patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.computer)):
            first = self.installer.only_one()
            self.assertIsNone(self.installer.only_one())
            first.close()
            again = self.installer.only_one()
            self.assertIsNotNone(again)
            again.close()


class DownloadTests(unittest.TestCase):
    """iso/ostree-container, with stand-ins for everything it starts."""

    DEPLOY = ("container", "image", "deploy", "--sysroot=/mnt/sysimage", "--image=ghcr.io/monolithlinux/kde:latest")

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="monolith-download-test.")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / "bin").mkdir()
        (self.folder / "bin/tail").symlink_to(shutil.which("tail"))
        script = read(DOWNLOAD)
        # bootc is only `ostree container` under this name.
        self.assertEqual(script.count("/usr/bin/bootc"), script.count("exec -a ostree-container /usr/bin/bootc"))
        self.script = self.program("ostree-container", script.replace("/usr/bin/bootc", f"{self.folder}/bin/bootc"))
        self.program("sleep", f'#!/bin/bash\necho "sleep $*" >>{self.folder}/log\n')
        self.program("df", f'#!/bin/bash\necho "$*" >>{self.folder}/df\necho Used\nread -r used <{self.folder}/used\necho "$used"\n')
        (self.folder / "used").write_text("5000\n")

    def program(self, name, text):
        target = self.folder / "bin" / name
        target.write_text(text, encoding="utf-8")
        target.chmod(0o755)
        return target

    def bootc(self, *lines):
        """A stand-in that knows how often it was started: $try."""
        self.program("bootc", "\n".join((
            "#!/bin/bash", f"cd {self.folder}", 'echo "$*" >>calls', "mapfile -t calls <calls", "try=${#calls[@]}", *lines)))

    def run_it(self, *arguments):
        return subprocess.run([self.script, *arguments], timeout=60, capture_output=True, text=True,
                              env={"PATH": f"{self.folder}/bin"})

    def lines(self, name):
        path = self.folder / name
        return read(path).splitlines() if path.exists() else []

    def test_every_iso_gets_the_files_its_build_reads(self):
        needed = set(re.findall(r'"\$SCRIPT_DIR/([^"$]+)"', read(ROOT / "iso/build.sh")))
        copied = re.search(r"(?m)^COPY (.*) /src/$", read(ROOT / "iso/Containerfile"))[1].split()
        self.assertIn("ostree-container", needed)
        self.assertEqual(needed - set(copied), set())

    def test_a_download_that_works_is_left_alone(self):
        self.bootc("echo fetched")
        result = self.run_it(*self.DEPLOY)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "fetched\n", ""))
        self.assertEqual(self.lines("calls"), [" ".join(self.DEPLOY)])
        self.assertEqual(self.lines("log"), [])

    def test_an_interrupted_download_is_started_again(self):
        self.bootc("[ $try = 3 ] || { echo 'connection reset' >&2; exit 1; }")
        result = self.run_it(*self.DEPLOY)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self.lines("calls"), [" ".join(self.DEPLOY)] * 3)
        self.assertEqual(self.lines("log"), ["sleep 15"] * 2)
        self.assertEqual(set(self.lines("df")), {"--output=used /mnt/sysimage"})

    def test_it_gives_up_when_nothing_arrives_any_more(self):
        self.bootc("exit 7")
        self.assertEqual(self.run_it(*self.DEPLOY).returncode, 7)
        self.assertEqual((len(self.lines("calls")), len(self.lines("log"))), (40, 39))

    def test_a_try_that_brought_something_buys_more_time(self):
        # A few KiB aren't progress. 200 MB are.
        self.bootc("[ $try = 10 ] && echo 5400 >used", "[ $try = 30 ] && echo 205000 >used", "exit 1")
        self.assertEqual(self.run_it(*self.DEPLOY).returncode, 1)
        self.assertEqual(len(self.lines("calls")), 30 + 39)

    def test_other_commands_run_once(self):
        self.bootc("exit 1")
        self.assertEqual(self.run_it("container", "compare", "a", "b").returncode, 1)
        self.assertEqual(self.lines("calls"), ["container compare a b"])

    def test_closing_the_installer_ends_the_download(self):
        self.bootc("echo $$ >pid", f"exec {shutil.which('sleep')} 60")
        running = subprocess.Popen([self.script, *self.DEPLOY], env={"PATH": f"{self.folder}/bin"})
        self.addCleanup(running.kill)
        while not self.lines("pid"):
            time.sleep(0.02)
        running.send_signal(signal.SIGTERM)
        self.assertEqual(running.wait(10), 143)
        download = Path("/proc", self.lines("pid")[0])
        for _ in range(500):
            if not download.exists():
                break
            time.sleep(0.02)
        self.assertFalse(download.exists())


if __name__ == "__main__":
    unittest.main(verbosity=1)
