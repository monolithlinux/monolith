#!/usr/bin/env python3
"""monolith check-anticheat, on made-up computers.

Each test builds a computer in a folder: its /proc and /sys files, a kernel
file with an EFI program's headers and signatures, the keys Secure Boot
trusts, and stand-ins for mokutil, rpm-ostree and modinfo. The command only
reads who signed a kernel, so the certificates Monolith ships can sign the
made-up ones here.

    python3 tests/check-anticheat.py
"""

import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "files/system/usr/libexec/monolith/check-anticheat"
CERTS = ROOT / "files/system/etc/pki/akmods/certs"
UBLUE = CERTS / "akmods-ublue.der"
MONOLITH = CERTS / "akmods-monolith.der"
BASH = shutil.which("bash")
FEDORA_KERNEL = "7.3.6-300.fc45.x86_64"
OGC_KERNEL = "7.3.6-ogc3.1.fc45.x86_64"
# The kernel arguments in Epic's setup steps
# (https://www.easy.ac/support/articles#linux-setup), in its order.
EAC = ["lockdown=integrity", "iommu.passthrough=0", "intel_iommu=on", "sysctl.kernel.kexec_load_disabled=1"]
BOOTED = "BOOT_IMAGE=(hd0,gpt2)/ostree/default-0a1b/vmlinuz root=UUID=0a1b rw quiet"
OLD_KEY_IN_IMAGE = "/etc/pki/akmods/certs/akmods-monolith.der"
ROWS = ["Secure Boot", "Keys", "TPM", "Measured boot", "Kernel", "Modules", "IOMMU", "Lockdown", "Kexec", "BPF LSM"]
SET = ["Set the kernel arguments Easy Anti-Cheat asks for:", "-> monolith check-anticheat --set-kargs"]
PASSWORD = ["mokutil asks you to pick a password. At your next restart, choose Delete MOK and type it."]
DISK = ["If your disk unlocks with the TPM, it asks for its password after this. Type it, then set the unlocking up "
        "again:", "-> monolith setup-luks-tpm-unlock"]
FIRMWARE = ["It's a switch in your computer's firmware setup:", "-> monolith bios"]

MOKUTIL = """#!/bin/bash
case "$1" in
    --sb-state) printf '%s\\n' "${SB_STATE-SecureBoot enabled}" ;;
    --test-key) printf '%s %s\\n' "$2" "${KEY_STATE-is already enrolled}" ;;
    --export)
        [ -z "${EXPORT_FAILS-}" ] || { echo 'Failed to read MokListRT' >&2; exit 1; }
        number=0
        for der in $MOKS; do
            number=$((number + 1))
            cp "$der" "$(printf 'MOK-%04d.der' "$number")"
        done
        [ "$number" != 0 ] || echo 'MokListRT is empty'
        ;;
    *) echo "unexpected: mokutil $*" >&2; exit 2 ;;
esac
"""

# rpm-ostree kargs prints the next restart's arguments, and changes them the
# way the real one does: nothing twice, nothing that isn't there.
RPM_OSTREE = """#!/bin/bash
case "$1" in
    status)
        [ -e "$COMPUTER/status.json" ] || exit 1
        cat "$COMPUTER/status.json"
        ;;
    kargs)
        shift
        [ -e "$COMPUTER/next-kargs" ] || { echo 'error: no answer' >&2; exit 1; }
        if [ $# = 0 ]; then
            cat "$COMPUTER/next-kargs"
            exit 0
        fi
        printf '%s\\n' "$*" >>"$COMPUTER/changes"
        [ -z "${KARGS_FAIL-}" ] || { echo 'error: Authorization failed' >&2; exit 1; }
        read -r -a next <"$COMPUTER/next-kargs"
        for change in "$@"; do
            value="${change#*=}"
            kept=()
            for arg in "${next[@]}"; do
                [ "$arg" = "$value" ] || kept+=("$arg")
            done
            case "$change" in
                --append-if-missing=*) [ "${#kept[@]}" != "${#next[@]}" ] || next+=("$value") ;;
                --delete-if-present=*) next=("${kept[@]}") ;;
                *) echo "unexpected: rpm-ostree kargs $change" >&2; exit 2 ;;
            esac
        done
        printf '%s\\n' "${next[*]}" >"$COMPUTER/next-kargs"
        echo 'Kernel arguments updated.'
        ;;
    *) echo "unexpected: rpm-ostree $*" >&2; exit 2 ;;
esac
"""

MODINFO = """#!/bin/bash
[ "$1 $2" = "-F signer" ] || { echo "unexpected: modinfo $*" >&2; exit 2; }
[ ! -e "$COMPUTER/signers/$3" ] || cat "$COMPUTER/signers/$3"
"""


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w" if isinstance(text, str) else "wb") as handle:
        handle.write(text)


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


class Certificate:
    """A certificate: one Monolith ships (shipped), or one made for this run
    with that subject, signed by itself or by issuer."""

    def __init__(self, folder, name, subject=None, issuer=None, shipped=None):
        self.key = os.path.join(folder, f"{name}.key")
        self.pem = os.path.join(folder, f"{name}.pem")
        self.der = os.path.join(folder, f"{name}.der")
        if shipped:
            openssl("x509", "-inform", "DER", "-in", str(shipped), "-out", self.pem)
        elif issuer:
            request = os.path.join(folder, f"{name}.csr")
            openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", subject, "-keyout", self.key,
                    "-out", request)
            openssl("x509", "-req", "-in", request, "-CA", issuer.pem, "-CAkey", issuer.key, "-CAcreateserial",
                    "-days", "2", "-out", self.pem)
        else:
            openssl("req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", subject,
                    "-keyout", self.key, "-out", self.pem)
        openssl("x509", "-in", self.pem, "-outform", "DER", "-out", self.der)

    def on_kernel(self):
        """A signature block that carries this certificate, as the one on a
        signed kernel does."""
        return openssl("crl2pkcs7", "-nocrl", "-certfile", self.pem, "-outform", "DER")


class CheckAnticheat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.folder)
        make = lambda *arguments, **more: Certificate(cls.folder, *arguments, **more)  # noqa: E731
        # Fedora's kernel carries its signer's certificate, and Secure Boot
        # trusts the authority that issued it.
        cls.fedora_ca = make("fedora-ca", "/OU=Fedora Secure Boot CA 20200709/CN=fedoraca")
        cls.fedora = make("fedora", "/O=Red Hat, Inc./OU=Fedora Secure Boot Signer/OU=bkernel01 kernel"
                          "/CN=kernel-signer", issuer=cls.fedora_ca)
        cls.ublue = make("ublue", shipped=UBLUE)
        cls.monolith = make("monolith", shipped=MONOLITH)
        cls.stranger = make("stranger", "/CN=Stranger")
        cls.home_ca = make("home-ca", "/CN=Home CA")
        cls.home = make("home", "/CN=Home signer", issuer=cls.home_ca)
        cls.namesake = make("namesake", "/O=Monolith/CN=Monolith Secure Boot")
        cls.fedora_kernel = efi_program([cls.fedora.on_kernel()])
        cls.ublue_kernel = efi_program([cls.ublue.on_kernel()])
        # The command may run these and the stand-ins, and nothing else that
        # happens to be installed where the tests run.
        cls.bin = os.path.join(cls.folder, "bin")
        os.mkdir(cls.bin)
        for name, text in (("mokutil", MOKUTIL), ("rpm-ostree", RPM_OSTREE), ("modinfo", MODINFO)):
            write(os.path.join(cls.bin, name), text)
            os.chmod(os.path.join(cls.bin, name), 0o755)
        for name in ("openssl", "sha256sum", "sed", "grep", "fold", "mktemp", "rm", "readlink", "dirname", "cat", "cp",
                     "timeout", "jq"):
            os.symlink(shutil.which(name), os.path.join(cls.bin, name))
        os.symlink(sys.executable, os.path.join(cls.bin, "python3"))

    def computer(self, edition="kde", kargs=EAC, next_kargs=None, kernel=None, moks=None, modules=None,
                 signers=None, boot=None, pcrs=None, **facts):
        """A folder with a computer in it, and the environment that points
        the command at it. The default one has everything Easy Anti-Cheat
        asks for; facts changes what its files say (None leaves one out)."""
        nvidia = bool(edition) and edition.endswith("-nvidia")
        name = OGC_KERNEL if nvidia else FEDORA_KERNEL
        if kernel is None:
            kernel = self.ublue_kernel if nvidia else self.fedora_kernel
        if moks is None:
            moks = [self.fedora_ca, self.ublue] if nvidia else [self.fedora_ca]
        if modules is None:
            modules = {"xfs": "", "snd_hda_intel": ""}
            if nvidia:
                modules.update({"nvidia": "O", "nvidia_drm": "O"})
        root = tempfile.mkdtemp(dir=self.folder)
        os.mkdir(os.path.join(root, "tmp"))
        files = {
            "proc/cmdline": " ".join([BOOTED, *kargs]),
            "proc/sys/kernel/osrelease": name,
            "proc/sys/kernel/tainted": "0",
            "proc/sys/kernel/kexec_load_disabled": "1",
            "proc/cpuinfo": "processor\t: 0\nvendor_id\t: AuthenticAMD",
            "proc/modules": "\n".join(f"{module} 16384 0 - Live 0x0000000000000000" for module in modules),
            "sys/class/dmi/id/product_name": "MS-7E12",
            "sys/class/tpm/tpm0/tpm_version_major": "2",
            "sys/kernel/security/tpm0/binary_bios_measurements": "",
            "sys/kernel/security/lockdown": "none [integrity] confidentiality",
            "sys/kernel/security/lsm": "lockdown,capability,yama,selinux,bpf,landlock,ipe",
            "sys/class/iommu/ivhd0/uevent": "",
            f"modules/{name}/vmlinuz": kernel,
            "next-kargs": " ".join([BOOTED, *(kargs if next_kargs is None else next_kargs)]),
        }
        for register, value in ({"8": "3F" * 32, "9": "A0" * 32, "11": "0" * 64, "12": "0" * 64}
                                if pcrs is None else pcrs).items():
            files[f"sys/class/tpm/tpm0/pcr-sha256/{register}"] = value
        for module, taint in modules.items():
            files[f"sys/module/{module}/taint"] = taint
        for module, signer in (signers or {}).items():
            files[f"signers/{module}"] = signer
        # ostree's copy of each installed build's kernel.
        for build, content in ({"default-0a1b": kernel} if boot is None else boot).items():
            files[f"boot/ostree/{build}/vmlinuz-{name}"] = content
        if edition:
            image = "ghcr.io/someone/desktop" if edition == "other" else f"ghcr.io/monolithlinux/{edition}"
            files["status.json"] = json.dumps({"deployments": [{
                "booted": True, "version": "45.20261203.0",
                "container-image-reference": f"ostree-image-signed:docker://{image}:latest"}]})
        files.update(facts)
        for path, content in files.items():
            if content is not None:
                write(os.path.join(root, path), content if isinstance(content, bytes) else content + "\n")
        return {
            "PATH": self.bin, "HOME": root, "TMPDIR": os.path.join(root, "tmp"), "COMPUTER": root,
            "NO_COLOR": "1", "COLUMNS": "80",
            "MONOLITH_SYSFS": os.path.join(root, "sys"), "MONOLITH_PROC": os.path.join(root, "proc"),
            "MONOLITH_MODULES": os.path.join(root, "modules"), "MONOLITH_BOOT": os.path.join(root, "boot"),
            "MONOLITH_MOK_KEY": str(UBLUE), "MONOLITH_OLD_KEY": str(MONOLITH),
            "MOKS": " ".join(certificate.der for certificate in moks),
        }

    def run_command(self, computer, *arguments, **environment):
        result = subprocess.run([BASH, str(SCRIPT), *arguments], env={**computer, **environment},
                                capture_output=True, text=True, stdin=subprocess.DEVNULL)
        # Nothing is left behind, such as the folder the keys are exported to.
        self.assertEqual(os.listdir(computer["TMPDIR"]), [])
        return result

    def report(self, computer, code=1, **environment):
        """Run the check: its rows as {name: (level, value, what's below)},
        and everything it printed. What's below a row is its notes, each
        with its lines joined, and its commands."""
        result = self.run_command(computer, **environment)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.returncode, code, result.stdout)
        for line in result.stdout.splitlines():
            # In an image the old key's file has a short path, which fits
            # further left. Here it is this checkout's.
            if str(MONOLITH) in line:
                line = "    " + line.strip().replace(str(MONOLITH), OLD_KEY_IN_IMAGE)
            self.assertLessEqual(len(line), 80, line)
        levels = {"+": "ok", "!": "warn", "^": "wait", "-": "note"}
        rows, current = {}, None
        for line in result.stdout.splitlines():
            match = re.fullmatch(r"  ([-+!^]) (.{13}) (.*)", line)
            if match:
                current = match.group(2).strip()
                self.assertNotIn(current, rows)
                rows[current] = (levels[match.group(1)], match.group(3), [])
            elif current and line.startswith("    "):
                below, text = rows[current][2], line.strip()
                if below and not text.startswith("-> ") and not below[-1].startswith("-> "):
                    below[-1] += " " + text
                else:
                    below.append(text)
            else:
                current = None
        return rows, result.stdout

    def change(self, computer, option, code=0, **environment):
        """Run --set-kargs or --unset-kargs: what it printed, and what it
        had rpm-ostree change."""
        result = self.run_command(computer, option, **environment)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        changes = os.path.join(computer["COMPUTER"], "changes")
        asked = []
        if os.path.exists(changes):
            with open(changes, encoding="utf-8") as handle:
                asked = handle.read().splitlines()
        return result.stdout + result.stderr, asked

    def refused(self, computer, *reasons):
        output, asked = self.change(computer, "--set-kargs", code=1, MONOLITH_YES="1")
        self.assertEqual([line for line in output.splitlines() if len(line) > 80 and "rpm-ostree kargs" not in line], [])
        for reason in reasons:
            self.assertIn(reason, " ".join(output.split()))
        self.assertTrue(output.endswith("\nNothing changed.\n"), output)
        self.assertEqual(asked, [])

    # The whole report.

    def test_a_computer_with_everything_passes(self):
        rows, output = self.report(self.computer(), code=0)
        self.assertEqual(list(rows), ROWS)
        self.assertEqual(rows, {
            "Secure Boot": ("ok", "on", []),
            "Keys": ("ok", "only ones Easy Anti-Cheat knows", []),
            "TPM": ("ok", "2.0", []),
            "Measured boot": ("ok", "recorded by the firmware and the boot loader", []),
            "Kernel": ("ok", f"{FEDORA_KERNEL}, signed by Fedora", []),
            "Modules": ("ok", "every loaded kernel module is signed", []),
            "IOMMU": ("ok", "on, passthrough off", []),
            "Lockdown": ("ok", "integrity", []),
            "Kexec": ("ok", "off", []),
            "BPF LSM": ("ok", "active", []),
        })
        self.assertEqual(output.splitlines()[:3], [
            "Easy Anti-Cheat", "What Fortnite's anti-cheat asks of a Linux computer",
            "+ This computer has everything it asks for"])
        self.assertEqual(output.splitlines()[-1], "  Epic's setup steps: https://www.easy.ac/support/articles#linux-setup")

    def test_an_nvidia_edition_passes_with_universal_blues_kernel_and_key(self):
        rows, _ = self.report(self.computer("kde-nvidia", signers={"nvidia": "ublue kernel"}), code=0)
        self.assertEqual(rows["Kernel"], ("ok", f"{OGC_KERNEL}, signed by Universal Blue", []))
        self.assertEqual(rows["Keys"], ("ok", "only ones Easy Anti-Cheat knows", []))
        self.assertEqual({level for level, _, _ in rows.values()}, {"ok"})

    def test_the_kernel_arguments_are_epics_four(self):
        with open(SCRIPT, encoding="utf-8") as handle:
            script = handle.read()
        self.assertIn(f"EAC_KARGS=({' '.join(EAC)})", script)

    # The kernel arguments.

    def fresh(self, edition="kde", **facts):
        """A computer as Monolith leaves it: nothing asked for on the kernel's
        command line. Fedora's kernel locks itself down under Secure Boot."""
        facts.setdefault("proc/sys/kernel/kexec_load_disabled", "0")
        return self.computer(edition, kargs=[], **facts)

    def test_without_the_arguments_one_row_says_how_to_set_them(self):
        rows, output = self.report(self.fresh())
        self.assertEqual(rows["IOMMU"], ("warn", "on, but not asked for with kernel arguments", SET))
        self.assertEqual(rows["Lockdown"], ("warn", "integrity, but not asked for with a kernel argument", []))
        self.assertEqual(rows["Kexec"], ("warn", "on", []))
        self.assertIn("\n! 3 things to fix\n", output)
        self.assertEqual(output.count("--set-kargs"), 1)

    def test_set_kargs_sets_them_for_the_next_restart(self):
        computer = self.fresh()
        output, asked = self.change(computer, "--set-kargs", MONOLITH_YES="1")
        self.assertEqual(asked, [" ".join(f"--append-if-missing={arg}" for arg in EAC)])
        self.assertIn("This sets the kernel arguments Easy Anti-Cheat asks for:\n" + "".join(
            f"  {arg}\n" for arg in EAC), output)
        self.assertIn("Done. Restart, then run monolith check-anticheat to check again.", output)
        self.assertIn("monolith check-anticheat --unset-kargs", output)
        # Fedora's kernel is locked down already, so there's nothing new to warn about.
        self.assertNotIn("hibernation", output)
        # Until that restart the check says they wait, and so does a second go.
        rows, output = self.report(computer, code=0)
        for name in ("IOMMU", "Lockdown", "Kexec"):
            self.assertEqual(rows[name], ("wait", "set for your next restart", []))
        self.assertIn("\n^ Restart to finish setting it up\n", output)
        output, asked = self.change(computer, "--set-kargs", MONOLITH_YES="1")
        self.assertEqual(output, "Easy Anti-Cheat's kernel arguments are already set. Restart to use them.\n")
        self.assertEqual(len(asked), 1)

    def test_set_kargs_changes_nothing_without_a_yes(self):
        output, asked = self.change(self.fresh(), "--set-kargs")
        self.assertIn("Nothing changed.", output)
        self.assertEqual(asked, [])

    def test_set_kargs_has_nothing_to_do_when_they_are_set(self):
        output, asked = self.change(self.computer(), "--set-kargs", MONOLITH_YES="1")
        self.assertEqual(output, "Easy Anti-Cheat's kernel arguments are already set.\n")
        self.assertEqual(asked, [])

    def test_set_kargs_says_what_lockdown_takes_away_where_it_is_new(self):
        computer = self.fresh("kde-nvidia", **{"sys/kernel/security/lockdown": "[none] integrity confidentiality"})
        output, _ = self.change(computer, "--set-kargs", MONOLITH_YES="1")
        self.assertIn("Lockdown turns off hibernation", output)
        self.assertIn("undervolting", output)

    def test_set_kargs_takes_out_arguments_that_ask_for_the_opposite(self):
        rows, _ = self.report(self.computer(kargs=[*EAC, "iommu=pt", "amd_iommu=pt"]))
        self.assertEqual(rows["IOMMU"], ("warn", "passthrough is on (iommu=pt amd_iommu=pt)", SET))
        mine = ["iommu=pt", "lockdown=confidentiality", "amd_iommu=pt", "iommu.passthrough=1", "intel_iommu=on"]
        computer = self.computer(kargs=mine)
        output, asked = self.change(computer, "--set-kargs", MONOLITH_YES="1")
        self.assertEqual(asked, [
            "--delete-if-present=iommu=pt --delete-if-present=iommu.passthrough=1 --delete-if-present=amd_iommu=pt "
            "--delete-if-present=lockdown=confidentiality --append-if-missing=lockdown=integrity "
            "--append-if-missing=iommu.passthrough=0 --append-if-missing=sysctl.kernel.kexec_load_disabled=1"])
        self.assertIn("This takes out kernel arguments that ask for the opposite:\n  iommu=pt\n", output)
        with open(os.path.join(computer["COMPUTER"], "next-kargs"), encoding="utf-8") as handle:
            self.assertEqual(handle.read().split(), [
                *BOOTED.split(), "intel_iommu=on", "lockdown=integrity", "iommu.passthrough=0",
                "sysctl.kernel.kexec_load_disabled=1"])

    def test_an_iommu_that_was_turned_off_is_left_alone(self):
        rows, output = self.report(self.computer(kargs=["intel_iommu=off"]))
        self.assertEqual(rows["IOMMU"], ("warn", "turned off with intel_iommu=off", [
            "That is usually there because a computer has trouble with it on. If yours doesn't, take it out:",
            "-> rpm-ostree kargs --delete-if-present=intel_iommu=off"]))
        self.assertEqual(rows["Lockdown"][2], ["They can be set once the IOMMU isn't turned off."])
        self.assertNotIn("--set-kargs", output)
        computer = self.computer(kargs=["intel_iommu=off", "amd_iommu=off"])
        self.refused(computer, "The IOMMU is turned off with amd_iommu=off intel_iommu=off.",
                     "rpm-ostree kargs --delete-if-present=amd_iommu=off --delete-if-present=intel_iommu=off")
        # Without rpm-ostree's answer, this boot's arguments say so.
        rows, output = self.report(self.computer(kargs=["intel_iommu=off"], **{"next-kargs": None}))
        self.assertEqual(rows["Lockdown"][2], ["They can be set once the IOMMU isn't turned off."])
        self.assertNotIn("--set-kargs", output)

    def test_an_nvidia_edition_waits_for_secure_boot_before_lockdown(self):
        computer = self.fresh("cosmic-nvidia", **{"sys/kernel/security/lockdown": "[none] integrity confidentiality"})
        computer["SB_STATE"] = "SecureBoot disabled"
        rows, output = self.report(computer)
        self.assertEqual(rows["IOMMU"][2], ["They can be set once Secure Boot is on."])
        self.assertEqual(rows["Lockdown"], ("warn", "off", []))
        self.assertEqual(rows["Modules"], ("note", "checked once Secure Boot is on", []))
        self.assertNotIn("--set-kargs", output)
        self.refused(computer, "Secure Boot is off.", "lockdown would keep the driver from loading")

    def test_an_image_that_is_not_monoliths_gets_the_same_care(self):
        # There's no telling which kernel it runs, or which keys that needs.
        for edition in ("other", None):
            with self.subTest(edition):
                computer = self.fresh(edition)
                computer["SB_STATE"] = "SecureBoot disabled"
                rows, output = self.report(computer)
                self.assertEqual(rows["IOMMU"][2], ["They can be set once Secure Boot is on."])
                self.assertEqual(rows["Modules"], ("note", "checked once Secure Boot is on", []))
                self.assertNotIn("--set-kargs", output)
                self.refused(computer, "Secure Boot is off.", "the kernel trusts no key enrolled on this computer")
                output, _ = self.change(computer, "--set-kargs", code=1, MONOLITH_YES="1")
                self.assertNotIn("NVIDIA", output)

    def test_fedoras_kernel_can_take_the_arguments_with_secure_boot_off(self):
        computer = self.fresh()
        computer["SB_STATE"] = "SecureBoot disabled"
        rows, _ = self.report(computer)
        self.assertEqual(rows["IOMMU"][2], SET)
        self.assertEqual(rows["Modules"], ("ok", "every loaded kernel module is signed", []))
        _, asked = self.change(computer, "--set-kargs", MONOLITH_YES="1")
        self.assertEqual(len(asked), 1)

    def test_an_unsigned_module_stops_set_kargs(self):
        computer = self.fresh(modules={"xfs": "", "vboxdrv": "OE"})
        rows, output = self.report(computer)
        self.assertEqual(rows["Modules"], ("warn", "1 loaded without a signature", ["vboxdrv"]))
        self.assertEqual(rows["IOMMU"][2], ["They can be set once no unsigned kernel module is loaded."])
        self.assertNotIn("--set-kargs", output)
        self.refused(computer, "A kernel module without a signature was loaded", "(vboxdrv)")
        # The kernel remembers one that was loaded and is gone again.
        computer = self.fresh(**{"proc/sys/kernel/tainted": "8193"})
        rows, _ = self.report(computer)
        self.assertEqual(rows["Modules"], ("warn", "one without a signature was loaded since the start",
                                           ["A restart clears that, unless it loads again."]))
        self.refused(computer, "A kernel module without a signature was loaded")

    def test_many_unsigned_modules_are_summed_up(self):
        rows, _ = self.report(self.computer(modules={name: "OE" for name in "abcdef"}))
        self.assertEqual(rows["Modules"], ("warn", "6 loaded without a signature", ["a, b, c, d and 2 more"]))

    def test_unset_kargs_takes_them_out_again(self):
        computer = self.computer()
        output, asked = self.change(computer, "--unset-kargs", MONOLITH_YES="1")
        self.assertEqual(asked, [" ".join(f"--delete-if-present={arg}" for arg in EAC)])
        self.assertIn("Fortnite won't start without them.", output)
        self.assertIn("Done. Restart to use the change.", output)
        output, asked = self.change(computer, "--unset-kargs", MONOLITH_YES="1")
        self.assertEqual(output, "None of Easy Anti-Cheat's kernel arguments are set.\n")
        self.assertEqual(len(asked), 1)

    def test_unset_kargs_changes_nothing_without_a_yes(self):
        output, asked = self.change(self.computer(), "--unset-kargs")
        self.assertIn("Nothing changed.", output)
        self.assertEqual(asked, [])

    def test_unset_kargs_keeps_the_iommu_on_for_virtual_machines(self):
        for mine in ("vfio-pci.ids=10de:2684", "vfio_pci.ids=10de:2684", "rd.driver.pre=vfio-pci"):
            with self.subTest(mine):
                output, asked = self.change(self.computer(kargs=[*EAC, mine]), "--unset-kargs", MONOLITH_YES="1")
                self.assertEqual(asked, [" ".join(f"--delete-if-present={arg}" for arg in EAC if arg != "intel_iommu=on")])
                self.assertIn("intel_iommu=on stays, because this computer hands devices to virtual machines.", output)

    def test_without_rpm_ostrees_answer_nothing_is_changed(self):
        computer = self.fresh(**{"next-kargs": None})
        for option in ("--set-kargs", "--unset-kargs"):
            output, asked = self.change(computer, option, code=1, MONOLITH_YES="1")
            self.assertEqual(output, "rpm-ostree didn't say which kernel arguments are set. Nothing changed.\n")
            self.assertEqual(asked, [])
        # The check itself goes by this boot's arguments then.
        rows, _ = self.report(computer)
        self.assertEqual(rows["IOMMU"], ("warn", "on, but not asked for with kernel arguments", SET))

    def test_a_change_rpm_ostree_refuses_is_reported(self):
        for option in ("--set-kargs", "--unset-kargs"):
            computer = self.fresh() if option == "--set-kargs" else self.computer()
            output, asked = self.change(computer, option, code=1, MONOLITH_YES="1", KARGS_FAIL="1")
            self.assertIn("rpm-ostree couldn't change the kernel arguments. Nothing changed.", output)
            self.assertNotIn("Done.", output)
            self.assertEqual(len(asked), 1)

    def test_each_argument_has_to_be_asked_for(self):
        for missing, name, value in (
                ("lockdown=integrity", "Lockdown", "integrity, but not asked for with a kernel argument"),
                ("iommu.passthrough=0", "IOMMU", "on, but not asked for with kernel arguments"),
                ("intel_iommu=on", "IOMMU", "on, but not asked for with kernel arguments"),
                ("sysctl.kernel.kexec_load_disabled=1", "Kexec", "off, but not asked for with a kernel argument")):
            with self.subTest(missing):
                rows, _ = self.report(self.computer(kargs=[arg for arg in EAC if arg != missing]))
                self.assertEqual(rows[name], ("warn", value, SET))
                self.assertEqual([key for key, row in rows.items() if row[0] != "ok"], [name])

    def test_an_argument_only_waits_when_nothing_undoes_it(self):
        computer = self.fresh(next_kargs=[*EAC, "lockdown=confidentiality", "iommu=pt"])
        rows, _ = self.report(computer)
        self.assertEqual(rows["IOMMU"][0], "warn")
        self.assertEqual(rows["Lockdown"][0], "warn")
        self.assertEqual(rows["Kexec"], ("wait", "set for your next restart", []))

    # Secure Boot and its keys.

    def test_secure_boot_off_says_what_to_do_first(self):
        switch, bios = FIRMWARE
        for edition, key, value, lines in (
                ("kde", "", "off", FIRMWARE),
                ("cosmic", "", "off", FIRMWARE),
                ("other", "", "off", [f"Turn it on once it trusts the key your kernel is signed with. {switch}", bios]),
                (None, "", "off", [f"Turn it on once it trusts the key your kernel is signed with. {switch}", bios]),
                ("kde-nvidia", "is already enrolled", "off",
                 [f"Universal Blue's key is enrolled, so you can turn it on. {switch}", bios]),
                ("kde-nvidia", "is not enrolled", "off",
                 ["Have it trust Universal Blue's key first, or Monolith won't start with Secure Boot on:",
                  "-> monolith enroll-secure-boot-key"]),
                ("cosmic-nvidia", "is already in the enrollment request", "off; Universal Blue's key waits to be enrolled",
                 ["Restart, choose Enroll MOK, and type the password monolith. Then turn Secure Boot on in the "
                  "firmware setup:", bios])):
            with self.subTest(edition=edition, key=key):
                rows, _ = self.report(self.computer(edition), SB_STATE="SecureBoot disabled", KEY_STATE=key)
                self.assertEqual(rows["Secure Boot"], ("warn", value, lines))

    def test_a_disk_that_unlocks_with_the_tpm_gets_a_warning(self):
        computer = self.computer(kargs=[*EAC, "rd.luks.uuid=luks-0a1b"], moks=[self.fedora_ca, self.monolith])
        rows, _ = self.report(computer, SB_STATE="SecureBoot disabled")
        self.assertEqual(rows["Secure Boot"][2], [*FIRMWARE, *DISK])
        self.assertEqual(rows["Keys"][2][-2:], [f"{PASSWORD[0]} {DISK[0]}", DISK[1]])
        rows, output = self.report(self.computer(moks=[self.fedora_ca, self.monolith]), SB_STATE="SecureBoot disabled")
        self.assertNotIn("unlocks with the TPM", output)

    def test_secure_boot_that_checks_nothing_does_not_count(self):
        state = "SecureBoot enabled\nSecureBoot validation is disabled in shim"
        computer = self.fresh("kde-nvidia")
        rows, _ = self.report(computer, SB_STATE=state)
        self.assertEqual(rows["Secure Boot"], ("warn", "on, but shim doesn't check signatures", [
            "Have it check them again, then restart:", "-> sudo mokutil --enable-validation"]))
        self.assertEqual(rows["Modules"][0], "note")
        computer["SB_STATE"] = state
        self.refused(computer, "Secure Boot is off.")

    def test_a_computer_without_secure_boot(self):
        computer = self.fresh()
        computer["SB_STATE"] = "EFI variables are not supported on this system"
        rows, output = self.report(computer)
        self.assertEqual(rows["Secure Boot"], ("warn", "not available on this computer", [
            "Easy Anti-Cheat needs a computer that starts with Secure Boot."]))
        self.assertNotIn("Keys", rows)
        self.assertNotIn("--set-kargs", output)
        self.refused(computer, "This computer has no Secure Boot")

    def test_monoliths_old_key_can_go_when_no_build_needs_it(self):
        rows, _ = self.report(self.computer(moks=[self.fedora_ca, self.monolith]))
        self.assertEqual(rows["Keys"], ("warn", "1 that Easy Anti-Cheat doesn't know", [
            "No build installed here needs Monolith's old key:", f"-> sudo mokutil --delete {MONOLITH}", *PASSWORD]))
        self.assertEqual([name for name, row in rows.items() if row[0] != "ok"], ["Keys"])

    def test_monoliths_old_key_stays_while_another_build_needs_it(self):
        old = efi_program([self.monolith.on_kernel()])
        computer = self.computer("kde-nvidia", boot={"default-0a1b": self.ublue_kernel, "default-9f8e": old},
                                 moks=[self.fedora_ca, self.ublue, self.monolith])
        rows, _ = self.report(computer)
        self.assertEqual(rows["Keys"][2], [
            "Only another build installed here needs Monolith's old key. Once you won't start that build again:",
            f"-> sudo mokutil --delete {MONOLITH}", *PASSWORD])

    def test_a_key_the_running_kernel_needs_is_never_offered_for_deletion(self):
        for kernel, mok, label, signer in (
                (efi_program([self.monolith.on_kernel()]), self.monolith, "Monolith's old key", "Monolith Secure Boot"),
                (efi_program([self.stranger.on_kernel()]), self.stranger, "The key 'Stranger'", "Stranger"),
                # Secure Boot trusts an authority, and the kernel carries a certificate it issued.
                (efi_program([self.home.on_kernel()]), self.home_ca, "The key 'Home CA'", "Home signer")):
            with self.subTest(label):
                rows, output = self.report(self.computer(kernel=kernel, moks=[self.fedora_ca, mok]))
                self.assertEqual(rows["Keys"][2], [f"{label} signs the running kernel, so it stays."])
                self.assertEqual(rows["Kernel"], ("warn", f"{FEDORA_KERNEL}, signed with an unknown key",
                                                  [f"Easy Anti-Cheat doesn't know the key '{signer}'."]))
                self.assertNotIn("--delete", output)

    def test_a_key_is_not_offered_for_deletion_when_the_kernel_cannot_be_read(self):
        for kernel in (b"not a kernel", None):
            with self.subTest(kernel):
                facts = {f"modules/{FEDORA_KERNEL}/vmlinuz": None} if kernel is None else {}
                computer = self.computer(kernel=kernel or b"", moks=[self.fedora_ca, self.stranger], **facts)
                rows, output = self.report(computer)
                self.assertEqual(rows["Keys"][2], ["The key 'Stranger' stays: the running kernel couldn't be read."])
                self.assertNotIn("--delete", output)

    def test_a_key_that_signs_a_module_in_use_stays(self):
        for mok, signer in ((self.stranger, "Stranger"), (self.home, "Home CA"), (self.home_ca, "Home CA")):
            with self.subTest(mok=mok.der):
                computer = self.computer(moks=[self.fedora_ca, mok], modules={"xfs": "", "v4l2loopback": "O", "xone": "O"},
                                         signers={"xfs": "Fedora kernel signing key", "v4l2loopback": signer, "xone": signer})
                rows, output = self.report(computer)
                self.assertEqual(len(rows["Keys"][2]), 1)
                self.assertRegex(rows["Keys"][2][0],
                                 r"^The key '.*' signs kernel modules in use, so it stays: v4l2loopback, xone\.$")
                self.assertNotIn("--delete", output)

    def test_a_key_without_a_name_is_known_by_what_it_is(self):
        nameless = Certificate(self.folder, "nameless", "/")
        computer = self.computer(kernel=efi_program([nameless.on_kernel()]), moks=[self.fedora_ca, nameless])
        rows, output = self.report(computer)
        self.assertEqual(rows["Keys"][2], ["A key without a name signs the running kernel, so it stays."])
        self.assertEqual(rows["Kernel"][2], ["Easy Anti-Cheat doesn't know the key, which carries no name."])
        self.assertNotIn("--delete", output)
        # A certificate that names its issuer and not itself is read the same way.
        child = Certificate(self.folder, "nameless-child", "/", issuer=self.home_ca)
        computer = self.computer(kernel=efi_program([child.on_kernel()]), moks=[self.fedora_ca, self.home_ca])
        rows, output = self.report(computer)
        self.assertEqual(rows["Keys"][2], ["The key 'Home CA' signs the running kernel, so it stays."])
        self.assertEqual(rows["Kernel"][2], ["Easy Anti-Cheat doesn't know the key, which carries no name."])
        self.assertNotIn("--delete", output)
        rows, _ = self.report(self.computer(moks=[self.fedora_ca, nameless]))
        self.assertEqual(rows["Keys"][2][:2], [
            "Monolith's kernels and the kernel modules in use don't need a key without a name. If nothing else here "
            "starts with it:", "-> mokutil --export && sudo mokutil --delete MOK-0002.der"])

    def test_someone_elses_key_comes_with_the_way_to_delete_it(self):
        rows, _ = self.report(self.computer(moks=[self.fedora_ca, self.stranger]))
        self.assertEqual(rows["Keys"], ("warn", "1 that Easy Anti-Cheat doesn't know", [
            "Monolith's kernels and the kernel modules in use don't need the key 'Stranger'. If nothing else here "
            "starts with it:", "-> mokutil --export && sudo mokutil --delete MOK-0002.der", *PASSWORD]))

    def test_the_old_key_is_known_by_what_it_is_not_by_its_name(self):
        rows, _ = self.report(self.computer(moks=[self.namesake, self.fedora_ca]))
        self.assertEqual(rows["Keys"][2][:2], [
            "Monolith's kernels and the kernel modules in use don't need the key 'Monolith Secure Boot'. If nothing "
            "else here starts with it:", "-> mokutil --export && sudo mokutil --delete MOK-0001.der"])

    def test_several_unknown_keys_each_get_their_own_advice(self):
        old = efi_program([self.stranger.on_kernel()])
        computer = self.computer(moks=[self.monolith, self.fedora_ca, self.stranger],
                                 boot={"default-0a1b": self.fedora_kernel, "default-9f8e": old})
        rows, _ = self.report(computer)
        self.assertEqual(rows["Keys"], ("warn", "2 that Easy Anti-Cheat doesn't know", [
            "No build installed here needs Monolith's old key:", f"-> sudo mokutil --delete {MONOLITH}",
            "Only another build installed here needs the key 'Stranger'. Once you won't start that build again:",
            "-> mokutil --export && sudo mokutil --delete MOK-0003.der", *PASSWORD]))

    def test_without_the_other_builds_kernels_the_advice_says_so(self):
        rows, _ = self.report(self.computer(moks=[self.fedora_ca, self.monolith], boot={}))
        self.assertEqual(rows["Keys"][2], [
            "Nothing that's running needs Monolith's old key. An older build installed here may still start with "
            "it. If not:", f"-> sudo mokutil --delete {MONOLITH}", *PASSWORD])

    def test_keys_that_cannot_be_read(self):
        rows, _ = self.report(self.computer(), EXPORT_FAILS="1")
        self.assertEqual(rows["Keys"], ("warn", "couldn't read the keys Secure Boot trusts", []))
        broken = types.SimpleNamespace(der=os.path.join(self.folder, "broken.der"))
        write(broken.der, b"not a certificate")
        rows, output = self.report(self.computer(moks=[self.fedora_ca, broken]))
        self.assertEqual(rows["Keys"], ("warn", "1 that Easy Anti-Cheat doesn't know", [
            "One of them couldn't be read, so it's unclear what needs it."]))
        self.assertNotIn("--delete", output)

    def test_no_enrolled_keys_at_all_is_fine(self):
        rows, _ = self.report(self.computer(moks=[]), code=0)
        self.assertEqual(rows["Keys"], ("ok", "only ones Easy Anti-Cheat knows", []))

    # The kernel.

    def test_a_kernel_nobody_known_signed(self):
        nobody = openssl("crl2pkcs7", "-nocrl", "-outform", "DER")
        for kernel, value, lines in (
                (efi_program([]), f"{FEDORA_KERNEL} isn't signed", []),
                (b"not a kernel", f"{FEDORA_KERNEL} isn't a kernel Secure Boot can check", []),
                (b"MZ" + b"\0" * 20, f"{FEDORA_KERNEL} isn't a kernel Secure Boot can check", []),
                (efi_program([nobody]), f"{FEDORA_KERNEL}, signed with an unknown key",
                 ["Easy Anti-Cheat doesn't know the key, which carries no name."]),
                (efi_program([self.stranger.on_kernel()]), f"{FEDORA_KERNEL}, signed with an unknown key",
                 ["Easy Anti-Cheat doesn't know the key 'Stranger'."])):
            with self.subTest(value):
                rows, _ = self.report(self.computer(kernel=kernel))
                self.assertEqual(rows["Kernel"], ("warn", value, lines))

    def test_a_missing_kernel_file(self):
        rows, _ = self.report(self.computer(**{f"modules/{FEDORA_KERNEL}/vmlinuz": None}))
        self.assertEqual(rows["Kernel"], ("warn", "couldn't find the running kernel's file", []))

    def test_one_known_signature_among_several_is_enough(self):
        # Universal Blue's main kernel carries Fedora's signature and its own.
        for signatures, signer in (([self.stranger, self.fedora], "Fedora"), ([self.fedora, self.ublue], "Fedora"),
                                   ([self.stranger, self.ublue], "Universal Blue")):
            with self.subTest(signer):
                kernel = efi_program([certificate.on_kernel() for certificate in signatures])
                rows, _ = self.report(self.computer(kernel=kernel), code=0)
                self.assertEqual(rows["Kernel"], ("ok", f"{FEDORA_KERNEL}, signed by {signer}", []))

    def test_every_well_known_name_is_known(self):
        for subject, name in (
                ("/CN=Canonical Ltd. Master Certificate Authority", "Canonical"),
                ("/CN=Debian Secure Boot CA", "Debian"),
                ("/CN=openSUSE Secure Boot CA", "openSUSE"),
                ("/CN=SUSE Linux Enterprise Secure Boot CA", "SUSE"),
                ("/CN=Rocky Linux Secure Boot Root CA", "Rocky Linux"),
                ("/CN=AlmaLinux Secure Boot CA", "AlmaLinux"),
                ("/CN=Microsoft Corporation UEFI CA 2011", "Microsoft"),
                ("/CN=Microsoft UEFI CA 2023", "Microsoft")):
            with self.subTest(name):
                certificate = Certificate(self.folder, re.sub(r"\W", "", f"known{name}{len(subject)}"), subject)
                kernel = efi_program([certificate.on_kernel()])
                rows, _ = self.report(self.computer(kernel=kernel, moks=[certificate]), code=0)
                self.assertEqual(rows["Kernel"], ("ok", f"{FEDORA_KERNEL}, signed by {name}", []))
                self.assertEqual(rows["Keys"][0], "ok")
        # A name that only looks like one isn't.
        certificate = Certificate(self.folder, "canonical-lookalike", "/CN=Canonical LtdX Master Certificate Authority")
        rows, _ = self.report(self.computer(moks=[certificate]))
        self.assertEqual(rows["Keys"][0], "warn")

    # The TPM.

    def test_no_tpm(self):
        rows, _ = self.report(self.computer(**{"sys/class/tpm/tpm0/tpm_version_major": None}, pcrs={}))
        self.assertEqual(rows["TPM"], ("warn", "none found", [
            "Turn it on in the firmware setup, where it's often called fTPM, PTT or Security Device:",
            "-> monolith bios"]))
        self.assertEqual(rows["Measured boot"], ("note", "needs the TPM", []))

    def test_an_old_tpm(self):
        rows, _ = self.report(self.computer(**{"sys/class/tpm/tpm0/tpm_version_major": "1"}))
        self.assertEqual(rows["TPM"], ("warn", "found, but it isn't version 2.0", []))
        self.assertEqual(rows["Measured boot"], ("note", "needs the TPM", []))

    def test_measured_boot(self):
        zeros = "0" * 64
        for pcrs, log, level, value in (
                ({"8": zeros, "9": zeros, "11": "5C" * 32, "12": zeros}, "", "ok",
                 "recorded by the firmware and the boot loader"),
                ({"8": zeros, "9": zeros, "11": zeros, "12": zeros}, "", "warn",
                 "recorded by the firmware, not by the boot loader"),
                ({}, "", "note", "recorded by the firmware; the rest couldn't be read"),
                (None, None, "warn", "the firmware didn't record this start in the TPM")):
            with self.subTest(value):
                computer = self.computer(pcrs=pcrs, **{"sys/kernel/security/tpm0/binary_bios_measurements": log})
                rows, _ = self.report(computer, code=0 if level != "warn" else 1)
                self.assertEqual(rows["Measured boot"], (level, value, []))

    # The rest.

    def test_an_iommu_that_is_off_in_the_firmware(self):
        for cpu, line in (("GenuineIntel", "Turn on VT-d in the firmware setup:"),
                          ("AuthenticAMD", "Turn on the IOMMU (AMD-Vi) in the firmware setup:")):
            with self.subTest(cpu):
                computer = self.computer(**{"sys/class/iommu/ivhd0/uevent": None,
                                            "proc/cpuinfo": f"vendor_id\t: {cpu}"})
                rows, _ = self.report(computer)
                self.assertEqual(rows["IOMMU"], ("warn", "off", [line, "-> monolith bios"]))

    def test_lockdown_has_to_be_integrity(self):
        rows, _ = self.report(self.computer(kargs=[*EAC, "lockdown=confidentiality"], **{
            "sys/kernel/security/lockdown": "none integrity [confidentiality]"}))
        self.assertEqual(rows["Lockdown"], ("warn", "confidentiality, and Easy Anti-Cheat wants integrity", SET))
        # A kernel that was asked and still isn't locked down can't be.
        for state in ("[none] integrity confidentiality", None):
            with self.subTest(state):
                rows, output = self.report(self.computer(**{"sys/kernel/security/lockdown": state}))
                self.assertEqual(rows["Lockdown"], ("warn", "off, though it was asked for", [
                    "This kernel can't lock down, which only another kernel can fix."]))
                self.assertNotIn("--set-kargs", output)

    def test_kexec(self):
        rows, _ = self.report(self.computer(**{"proc/sys/kernel/kexec_load_disabled": None}))
        self.assertEqual(rows["Kexec"], ("warn", "this kernel can't turn it off", []))
        rows, _ = self.report(self.computer(**{"proc/sys/kernel/kexec_load_disabled": "0"}))
        self.assertEqual(rows["Kexec"], ("warn", "on", SET))

    def test_the_bpf_lsm(self):
        without = "lockdown,capability,yama,selinux,landlock"
        for kargs, lsm, level, lines in (
                (EAC, without, "warn", ["This kernel leaves it out, which only another kernel can fix."]),
                ([*EAC, "lsm=landlock,yama"], without, "warn",
                 ["Your lsm= kernel argument leaves bpf out. Add bpf to its list."]),
                (EAC, "bpf", "ok", []), (EAC, "capability,bpfilter", "warn", None), (EAC, None, "note", [])):
            with self.subTest(kargs=kargs, lsm=lsm):
                computer = self.computer(kargs=kargs, **{"sys/kernel/security/lsm": lsm})
                rows, _ = self.report(computer, code=1 if level == "warn" else 0)
                self.assertEqual(rows["BPF LSM"][0], level)
                if lines is not None:
                    self.assertEqual(rows["BPF LSM"][2], lines)

    def test_a_valve_device_is_told_to_leave_secure_boot_off(self):
        for product in ("Jupiter", "Galileo", "Fremont"):
            with self.subTest(product):
                computer = self.fresh(**{"sys/class/dmi/id/product_name": product})
                computer["SB_STATE"] = "SecureBoot disabled"
                rows, output = self.report(computer)
                self.assertEqual(rows, {"Hardware": ("warn", "a Valve device", [
                    "Its firmware doesn't fully support Secure Boot yet, which Easy Anti-Cheat needs. Leave it off: "
                    "turning it on can stop the device from starting."])})
                self.assertIn("\n! 1 thing to fix\n", output)
                self.assertNotIn("monolith bios", output)
                self.refused(computer, "This is a Valve device.")

    def test_help_and_wrong_options(self):
        computer = self.fresh()
        for option in ("--help", "-h"):
            output, asked = self.change(computer, option)
            self.assertTrue(output.startswith("Usage: monolith check-anticheat [--set-kargs | --unset-kargs]\n"))
            self.assertEqual(asked, [])
        for options, message in (
                (["--set"], "monolith check-anticheat takes --set-kargs, --unset-kargs or nothing, not '--set'.\n"),
                (["set-kargs"], "monolith check-anticheat takes --set-kargs, --unset-kargs or nothing, not 'set-kargs'.\n"),
                (["--set-kargs", "--unset-kargs"], "monolith check-anticheat takes one option at most.\n")):
            result = self.run_command(computer, *options, MONOLITH_YES="1")
            self.assertEqual((result.returncode, result.stdout, result.stderr), (1, "", message))
        self.assertFalse(os.path.exists(os.path.join(computer["COMPUTER"], "changes")))


if __name__ == "__main__":
    unittest.main()
