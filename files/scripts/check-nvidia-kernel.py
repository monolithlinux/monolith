#!/usr/bin/python3
"""Stop the build unless the kernel and NVIDIA's modules are signed with the
key this image has Secure Boot trust.

The NVIDIA editions take their kernel and NVIDIA's module from Universal Blue,
signed with Universal Blue's key, and `monolith enroll-secure-boot-key` has a
computer trust the copy of that key in /etc/pki/akmods/certs. Should Universal
Blue sign with another key one day, a computer with Secure Boot on would
refuse the kernel, or start it and refuse the driver. So after the last
package change this checks that:

- the image has exactly one kernel, and it is the kernel-core package's
- the kernel carries a signature that names that key (install-nvidia-kernel.sh
  has sbverify check the signature itself when it installs the kernel)
- every NVIDIA module for that kernel is signed, and the signature holds for
  that key
- the module and the driver's programs are the same driver version

Without arguments it checks /usr/lib/modules against
/etc/pki/akmods/certs/akmods-ublue.der. tests/check-nvidia-kernel.py passes
other paths.
"""

import gzip
import lzma
import os
import re
import struct
import subprocess
import sys
import tempfile

MODULES = "/usr/lib/modules"
CERTIFICATE = "/etc/pki/akmods/certs/akmods-ublue.der"
# The modules the initramfs loads for an early screen; see recipes/nvidia.yml.
REQUIRED = ("nvidia", "nvidia-drm", "nvidia-modeset", "nvidia-uvm")
# What the kernel's sign-file leaves at the end of a signed module: the
# signature, twelve bytes about it (the last four are its length) and this.
MARKER = b"~Module signature appended~\n"
PKCS7 = 2


def run(*command, data=None):
    return subprocess.run(command, input=data, capture_output=True)


def pe_signatures(blob):
    """The signatures in an EFI program's certificate table, or None when
    the file isn't an EFI program."""
    if blob[:2] != b"MZ" or len(blob) < 0x40:
        return None
    pe = struct.unpack_from("<I", blob, 0x3C)[0]
    if blob[pe:pe + 4] != b"PE\0\0":
        return None
    optional = pe + 24
    directories = optional + {0x10B: 96, 0x20B: 112}.get(struct.unpack_from("<H", blob, optional)[0], 0)
    if directories == optional:
        return None
    if struct.unpack_from("<I", blob, directories - 4)[0] < 5:
        return []
    # For this one directory the first number is an offset in the file.
    offset, size = struct.unpack_from("<II", blob, directories + 4 * 8)
    found, end = [], offset + size
    while size and offset + 8 <= end:
        length, _revision, kind = struct.unpack_from("<IHH", blob, offset)
        if length < 8:
            break
        if kind == 2:
            found.append(blob[offset + 8:offset + length])
        offset += (length + 7) & ~7
    return found


def certificates(pkcs7):
    """The certificates a signature brings along, as DER."""
    listed = run("openssl", "pkcs7", "-inform", "DER", "-print_certs", data=pkcs7)
    if listed.returncode:
        return []
    blocks = re.findall(rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", listed.stdout, re.S)
    return [run("openssl", "x509", "-outform", "DER", data=block).stdout for block in blocks]


def kernel_problem(vmlinuz, certificate):
    with open(vmlinuz, "rb") as handle:
        signatures = pe_signatures(handle.read())
    if signatures is None:
        return f"{vmlinuz} isn't an EFI program, so Secure Boot can't check it."
    if not signatures:
        return f"{vmlinuz} isn't signed."
    if not any(certificate in certificates(signature) for signature in signatures):
        return f"None of the {len(signatures)} signature(s) on {vmlinuz} names the key."
    return None


def read_module(path):
    """A module's bytes, unpacked when the kernel package compressed it."""
    opener = {".xz": lzma.open, ".gz": gzip.open}.get(os.path.splitext(path)[1])
    if opener:
        with opener(path, "rb") as handle:
            return bytes(handle.read())
    if path.endswith(".zst"):
        unpacked = run("zstd", "-dc", path)
        if unpacked.returncode:
            raise OSError(f"zstd couldn't unpack {path}")
        return bytes(unpacked.stdout)
    with open(path, "rb") as handle:
        return handle.read()


def module_problem(path, certificate_pem):
    """Check the signature sign-file appended to a module against the one
    certificate: no chain, and no certificate from the signature itself."""
    name = os.path.basename(path)
    try:
        data = read_module(path)
    except (OSError, EOFError, lzma.LZMAError) as error:
        return f"{name} can't be read ({error})."
    if not data.endswith(MARKER):
        return f"{name} isn't signed."
    end = len(data) - len(MARKER) - 12
    length = struct.unpack(">I", data[end + 8:end + 12])[0] if end >= 0 else 0
    if length <= 0 or length > end or data[end + 2] != PKCS7:
        return f"{name} has a signature this check can't read."
    with tempfile.TemporaryDirectory() as folder:
        signature, module = os.path.join(folder, "signature"), os.path.join(folder, "module")
        with open(signature, "wb") as handle:
            handle.write(data[end - length:end])
        with open(module, "wb") as handle:
            handle.write(data[:end - length])
        checked = run("openssl", "cms", "-verify", "-binary", "-inform", "DER", "-in", signature,
                      "-content", module, "-certfile", certificate_pem, "-nointern", "-noverify",
                      "-out", os.devnull)
    if checked.returncode:
        reason = checked.stderr.decode(errors="replace").strip().splitlines()[-1:] or ["no reason given"]
        return f"{name}'s signature doesn't hold for the key ({reason[0].split(':error:')[-1]})."
    return None


def rpm(*query):
    asked = run("rpm", *query)
    return asked.stdout.decode().split() if asked.returncode == 0 else []


def check(modules, certificate_path):
    """Every problem found, and a line that says what was checked."""
    problems = []
    with open(certificate_path, "rb") as handle:
        certificate = handle.read()
    kernels = sorted(name for name in os.listdir(modules)
                     if os.path.isfile(os.path.join(modules, name, "vmlinuz")))
    if len(kernels) != 1:
        found = ", ".join(kernels) or "none"
        return [f"Expected exactly one kernel in {modules}, found {len(kernels)}: {found}."], ""
    kernel = kernels[0]
    packaged = rpm("-q", "--qf", "%{VERSION}-%{RELEASE}.%{ARCH}\\n", "kernel-core")
    if packaged != [kernel]:
        problems.append(f"The kernel in {modules} is {kernel}, but kernel-core is "
                        f"{' and '.join(packaged) or 'not installed'}.")
    problem = kernel_problem(os.path.join(modules, kernel, "vmlinuz"), certificate)
    if problem:
        problems.append(problem)

    folder = os.path.join(modules, kernel, "extra", "nvidia")
    files = sorted(name for name in (os.listdir(folder) if os.path.isdir(folder) else []) if ".ko" in name)
    present = {name.split(".ko")[0] for name in files}
    for name in REQUIRED:
        if name not in present:
            problems.append(f"The {name} module for {kernel} is missing from {folder}.")
    with tempfile.NamedTemporaryFile(suffix=".pem") as pem:
        pem.write(run("openssl", "x509", "-inform", "DER", data=certificate).stdout)
        pem.flush()
        for name in files:
            problem = module_problem(os.path.join(folder, name), pem.name)
            if problem:
                problems.append(problem)

    module = rpm("-qa", "--qf", "%{VERSION}\\n", "kmod-nvidia*")
    driver = rpm("-q", "--qf", "%{VERSION}\\n", "nvidia-driver")
    if len(module) != 1 or module != driver:
        problems.append(f"The NVIDIA module is version {' and '.join(module) or 'not installed'}, "
                        f"but the driver's programs are {' and '.join(driver) or 'not installed'}.")
    summary = (f"Kernel {kernel} and its {len(files)} NVIDIA modules are signed with the key in "
               f"{os.path.basename(certificate_path)}. Driver {' '.join(driver)}.")
    return problems, summary


def main():
    modules = sys.argv[1] if len(sys.argv) > 1 else MODULES
    certificate = sys.argv[2] if len(sys.argv) > 2 else CERTIFICATE
    problems, summary = check(modules, certificate)
    if problems:
        print("The kernel or NVIDIA's modules aren't what Secure Boot is asked to trust:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
