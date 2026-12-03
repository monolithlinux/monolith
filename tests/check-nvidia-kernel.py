#!/usr/bin/env python3
"""check-nvidia-kernel.py, with made-up kernels and modules.

Each test builds an image's /usr/lib/modules in a folder: a kernel file with
an EFI program's headers and certificate table, and NVIDIA modules signed the
way the kernel's sign-file signs them, with keys made for the test. rpm is a
stand-in that answers from the environment.

    python3 tests/check-nvidia-kernel.py
"""

import gzip
import hashlib
import lzma
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "files/scripts/check-nvidia-kernel.py"
KEY_IN_IMAGE = "/etc/pki/akmods/certs/akmods-ublue.der"
SHIPPED = ROOT / "files/system" / KEY_IN_IMAGE.lstrip("/")
# certs/public_key.der of github.com/ublue-os/akmods, the key Universal Blue
# signs its kernels and modules with. A new key from them means a new file
# here and this number with it.
SHIPPED_SHA256 = "4e5c68474cb133fd8984d9599762cece9100c3e6cd8a9709aeaabd85dd9e70d1"
KERNEL = "7.3.6-ogc3.1.fc45.x86_64"
DRIVER = "620.73.04"
MODULES = ("nvidia", "nvidia-drm", "nvidia-modeset", "nvidia-peermem", "nvidia-uvm")
MARKER = b"~Module signature appended~\n"

RPM = """#!/bin/bash
case "$*" in
    "-q --qf %{VERSION}-%{RELEASE}.%{ARCH}\\n kernel-core") answer="${RPM_KERNEL_CORE-}" ;;
    "-qa --qf %{VERSION}\\n kmod-nvidia*") printf '%s' "${RPM_MODULE-}"; exit 0 ;;
    "-q --qf %{VERSION}\\n nvidia-driver") answer="${RPM_DRIVER-}" ;;
    *) echo "unexpected: rpm $*" >&2; exit 2 ;;
esac
[ -n "$answer" ] || { echo 'package is not installed'; exit 1; }
printf '%s\\n' "$answer"
"""


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def openssl(*arguments, data=None):
    return subprocess.run(["openssl", *arguments], input=data, capture_output=True, check=True).stdout


def efi_program(signatures):
    """A file with an EFI program's headers and those signatures in its
    certificate table."""
    table = b""
    for signature in signatures:
        entry = struct.pack("<IHH", 8 + len(signature), 0x0200, 2) + signature
        table += entry + b"\0" * (-len(entry) % 8)
    headers = bytearray(0x200)
    headers[:2] = b"MZ"
    struct.pack_into("<I", headers, 0x3C, 0x40)
    headers[0x40:0x44] = b"PE\0\0"
    optional = 0x40 + 24
    struct.pack_into("<H", headers, optional, 0x20B)
    struct.pack_into("<I", headers, optional + 108, 16)
    if table:
        struct.pack_into("<II", headers, optional + 112 + 4 * 8, len(headers), len(table))
    return bytes(headers) + table


class Key:
    """A signing key and its certificate, made for one test run."""

    def __init__(self, folder, name):
        self.key = os.path.join(folder, f"{name}.key")
        self.pem = os.path.join(folder, f"{name}.pem")
        self.der = os.path.join(folder, f"{name}.der")
        openssl("req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", f"/CN={name}",
                "-keyout", self.key, "-out", self.pem)
        openssl("x509", "-in", self.pem, "-outform", "DER", "-out", self.der)

    def on_kernel(self):
        """A signature block that carries this key's certificate, as the one
        on a signed kernel does."""
        return openssl("crl2pkcs7", "-nocrl", "-certfile", self.pem, "-outform", "DER")

    def sign(self, module, with_certificate=False):
        """The module with a signature appended, as sign-file leaves it.
        sign-file leaves the certificate out of the signature."""
        signature = openssl("cms", "-sign", "-binary", "-noattr", "-nosmimecap", "-outform", "DER",
                            *([] if with_certificate else ["-nocerts"]),
                            "-signer", self.pem, "-inkey", self.key, data=module)
        return module + signature + struct.pack(">BBBBB3xI", 0, 0, 2, 0, 0, len(signature)) + MARKER


class CheckNvidiaKernel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.folder)
        cls.theirs = Key(cls.folder, "theirs")
        cls.other = Key(cls.folder, "other")
        # The check may run rpm and openssl, and nothing else that happens to
        # be installed where the tests run.
        cls.bin = os.path.join(cls.folder, "bin")
        os.mkdir(cls.bin)
        with open(os.path.join(cls.bin, "rpm"), "w", encoding="utf-8") as handle:
            handle.write(RPM)
        os.chmod(os.path.join(cls.bin, "rpm"), 0o755)
        os.symlink(shutil.which("openssl"), os.path.join(cls.bin, "openssl"))
        cls.plain = {name: f"the {name} module".encode() * 40 for name in MODULES}
        cls.signed = {name: cls.theirs.sign(module) for name, module in cls.plain.items()}

    def image(self, kernels=None, modules=None, pack=".xz"):
        """A modules folder: {kernel version: its kernel file} and the NVIDIA
        modules {name: bytes} of the first kernel."""
        folder = tempfile.mkdtemp(dir=self.folder)
        kernels = {KERNEL: efi_program([self.theirs.on_kernel()])} if kernels is None else kernels
        for version, content in kernels.items():
            os.makedirs(os.path.join(folder, version, "extra", "nvidia"))
            if content is not None:
                with open(os.path.join(folder, version, "vmlinuz"), "wb") as handle:
                    handle.write(content)
        first = os.path.join(folder, next(iter(kernels), KERNEL), "extra", "nvidia")
        os.makedirs(first, exist_ok=True)
        opener = {".xz": lzma.open, ".gz": gzip.open, "": open}[pack]
        for name, content in (self.signed if modules is None else modules).items():
            with opener(os.path.join(first, f"{name}.ko{pack}"), "wb") as handle:
                handle.write(content)
        return folder

    def check(self, folder, certificate=None, **answers):
        environment = {"PATH": self.bin, "RPM_KERNEL_CORE": KERNEL, "RPM_MODULE": DRIVER + "\n", "RPM_DRIVER": DRIVER}
        environment.update(answers)
        return subprocess.run([sys.executable, "-B", str(CHECK), folder, certificate or self.theirs.der],
                              env=environment, capture_output=True, text=True)

    def refused(self, result, *reasons, count=None):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        lines = result.stderr.splitlines()
        self.assertEqual(lines[0], "The kernel or NVIDIA's modules aren't what Secure Boot is asked to trust:")
        for reason in reasons:
            self.assertIn(reason, result.stderr)
        self.assertEqual(len(lines) - 1, len(reasons) if count is None else count, result.stderr)

    def test_signed_kernel_and_modules_pass(self):
        for pack in (".xz", ".gz", ""):
            with self.subTest(pack=pack):
                result = self.check(self.image(pack=pack))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
                self.assertEqual(result.stdout, f"Kernel {KERNEL} and its 5 NVIDIA modules are signed with the key in "
                                                f"theirs.der. Driver {DRIVER}.\n")

    def test_everything_signed_with_another_key_is_refused(self):
        result = self.check(self.image(), certificate=self.other.der)
        self.refused(result, "None of the 1 signature(s) on", *[f"{name}.ko.xz's signature doesn't hold for the key"
                                                              for name in MODULES])

    def test_kernel_signed_with_another_key(self):
        folder = self.image(kernels={KERNEL: efi_program([self.other.on_kernel()])})
        self.refused(self.check(folder), f"None of the 1 signature(s) on {folder}/{KERNEL}/vmlinuz names the key.")

    def test_one_of_two_kernel_signatures_is_enough(self):
        # Fedora's kernel as Universal Blue ships it carries Fedora's
        # signature and theirs.
        folder = self.image(kernels={KERNEL: efi_program([self.other.on_kernel(), self.theirs.on_kernel()])})
        self.assertEqual(self.check(folder).returncode, 0)

    def test_unsigned_kernel(self):
        folder = self.image(kernels={KERNEL: efi_program([])})
        self.refused(self.check(folder), f"{folder}/{KERNEL}/vmlinuz isn't signed.")

    def test_kernel_that_is_no_efi_program(self):
        for content in (b"", b"not a kernel", b"MZ" + b"\0" * 100):
            with self.subTest(content=content[:12]):
                folder = self.image(kernels={KERNEL: content})
                self.refused(self.check(folder), "isn't an EFI program, so Secure Boot can't check it.")

    def test_exactly_one_kernel(self):
        signed = efi_program([self.theirs.on_kernel()])
        two = self.image(kernels={KERNEL: signed, "7.3.6-300.fc45.x86_64": signed})
        self.refused(self.check(two), f"Expected exactly one kernel in {two}, found 2: 7.3.6-300.fc45.x86_64, {KERNEL}.")
        none = self.image(kernels={})
        self.refused(self.check(none), f"Expected exactly one kernel in {none}, found 0: none.")
        # A folder of modules without a kernel file doesn't count as one.
        leftover = self.image(kernels={KERNEL: signed, "7.3.4-300.fc45.x86_64": None})
        self.assertEqual(self.check(leftover).returncode, 0)

    def test_kernel_has_to_be_the_package(self):
        self.refused(self.check(self.image(), RPM_KERNEL_CORE="7.3.6-300.fc45.x86_64"),
                     f"is {KERNEL}, but kernel-core is 7.3.6-300.fc45.x86_64.")
        self.refused(self.check(self.image(), RPM_KERNEL_CORE=""), "but kernel-core is not installed.")

    def test_unsigned_module(self):
        modules = dict(self.signed, **{"nvidia-drm": self.plain["nvidia-drm"]})
        self.refused(self.check(self.image(modules=modules)), "nvidia-drm.ko.xz isn't signed.")

    def test_module_signed_with_another_key(self):
        modules = dict(self.signed, nvidia=self.other.sign(self.plain["nvidia"]))
        self.refused(self.check(self.image(modules=modules)), "nvidia.ko.xz's signature doesn't hold for the key")

    def test_a_certificate_inside_the_signature_proves_nothing(self):
        # Anyone can sign a module and put their own certificate beside the
        # signature. Only the key the image carries counts.
        modules = dict(self.signed, nvidia=self.other.sign(self.plain["nvidia"], with_certificate=True))
        self.refused(self.check(self.image(modules=modules)), "nvidia.ko.xz's signature doesn't hold for the key")
        modules = dict(self.signed, nvidia=self.theirs.sign(self.plain["nvidia"], with_certificate=True))
        self.assertEqual(self.check(self.image(modules=modules)).returncode, 0)

    def test_module_changed_after_signing(self):
        changed = bytearray(self.signed["nvidia-uvm"])
        changed[10] ^= 1
        modules = dict(self.signed, **{"nvidia-uvm": bytes(changed)})
        self.refused(self.check(self.image(modules=modules)), "nvidia-uvm.ko.xz's signature doesn't hold for the key")

    def test_only_the_last_signature_counts(self):
        # Universal Blue signs each module twice. The kernel reads the last
        # signature, so that is the one that has to be theirs.
        twice = {name: self.theirs.sign(module) for name, module in self.signed.items()}
        self.assertEqual(self.check(self.image(modules=twice)).returncode, 0)
        inside = dict(self.signed, nvidia=self.theirs.sign(self.other.sign(self.plain["nvidia"])))
        self.assertEqual(self.check(self.image(modules=inside)).returncode, 0)
        outside = dict(self.signed, nvidia=self.other.sign(self.signed["nvidia"]))
        self.refused(self.check(self.image(modules=outside)), "nvidia.ko.xz's signature doesn't hold for the key")

    def test_broken_signature(self):
        for name, content in (("cut short", MARKER), ("wrong length", b"module" + b"\0" * 8 + b"\xff" * 4 + MARKER),
                              ("another kind", b"module" + b"signature" + struct.pack(">BBBBB3xI", 0, 0, 1, 0, 0, 9) + MARKER)):
            with self.subTest(name):
                modules = dict(self.signed, nvidia=content)
                self.refused(self.check(self.image(modules=modules)), "nvidia.ko.xz has a signature this check can't read.")

    def test_module_file_that_cannot_be_unpacked(self):
        folder = self.image()
        with open(os.path.join(folder, KERNEL, "extra", "nvidia", "nvidia.ko.xz"), "wb") as handle:
            handle.write(b"not xz")
        self.refused(self.check(folder), "nvidia.ko.xz can't be read")

    def test_missing_modules(self):
        modules = {name: content for name, content in self.signed.items() if name != "nvidia-uvm"}
        self.refused(self.check(self.image(modules=modules)), f"The nvidia-uvm module for {KERNEL} is missing from")
        # nvidia-peermem isn't one the initramfs loads.
        modules = {name: content for name, content in self.signed.items() if name != "nvidia-peermem"}
        self.assertEqual(self.check(self.image(modules=modules)).returncode, 0)
        self.refused(self.check(self.image(modules={})), *[f"The {name} module" for name in MODULES if name != "nvidia-peermem"])

    def test_module_and_driver_versions(self):
        self.refused(self.check(self.image(), RPM_DRIVER="620.80"),
                     f"The NVIDIA module is version {DRIVER}, but the driver's programs are 620.80.")
        self.refused(self.check(self.image(), RPM_MODULE=""), "The NVIDIA module is version not installed")
        self.refused(self.check(self.image(), RPM_DRIVER=""), "but the driver's programs are not installed.")
        self.refused(self.check(self.image(), RPM_MODULE=f"{DRIVER}\n{DRIVER}\n"), f"version {DRIVER} and {DRIVER}")

    def test_every_problem_is_listed(self):
        modules = dict(self.signed, nvidia=self.plain["nvidia"])
        del modules["nvidia-drm"]
        folder = self.image(kernels={KERNEL: efi_program([])}, modules=modules)
        self.refused(self.check(folder, RPM_DRIVER="620.80", RPM_KERNEL_CORE="7.4.0-1.fc45.x86_64"),
                     "but kernel-core is 7.4.0-1.fc45.x86_64.", "vmlinuz isn't signed.", "The nvidia-drm module",
                     "nvidia.ko.xz isn't signed.", "but the driver's programs are 620.80.")


class ShippedKey(unittest.TestCase):
    """The key the image carries, the build checks against and the monolith
    command enrolls is one file, and it is Universal Blue's."""

    def test_the_image_ships_universal_blues_key(self):
        with open(SHIPPED, "rb") as handle:
            self.assertEqual(hashlib.sha256(handle.read()).hexdigest(), SHIPPED_SHA256)
        subject = openssl("x509", "-inform", "DER", "-in", str(SHIPPED), "-noout", "-subject", "-nameopt", "RFC2253")
        self.assertIn("O=Universal Blue", subject.decode())

    def test_build_and_command_read_that_file(self):
        self.assertIn(f'CERTIFICATE = "{KEY_IN_IMAGE}"', read(CHECK))
        self.assertIn(f'certificate="$root{KEY_IN_IMAGE}"', read(ROOT / "files/scripts/install-nvidia-kernel.sh"))
        self.assertIn(f'MONOLITH_MOK_KEY="${{MONOLITH_MOK_KEY:-{KEY_IN_IMAGE}}}"',
                      read(ROOT / "files/system/usr/libexec/monolith/common.sh"))

    def test_the_nvidia_recipes_run_the_check(self):
        for edition in ("kde-nvidia", "cosmic-nvidia"):
            with self.subTest(edition):
                recipe = read(ROOT / f"recipes/recipe-{edition}.yml")
                self.assertIn("      - check-nvidia-kernel.py\n", recipe)
                # After the driver is in and before the initramfs is made.
                self.assertLess(recipe.index("from-file: nvidia.yml"), recipe.index("check-nvidia-kernel.py"))
                self.assertLess(recipe.index("check-nvidia-kernel.py"), recipe.index("type: initramfs"))
        self.assertIn("      - install-nvidia-kernel.sh\n", read(ROOT / "recipes/nvidia.yml"))


if __name__ == "__main__":
    unittest.main()
