#!/usr/bin/env bash
# Give the NVIDIA editions the kernel Bazzite uses and NVIDIA's driver built
# for it, both as Universal Blue publishes them.
#
# Easy Anti-Cheat accepts a kernel and its modules only when they are signed
# with a key Epic knows. Universal Blue's is one and Monolith's own is not, so
# these editions no longer build and sign NVIDIA's module themselves.
# Universal Blue keeps one image per kernel with everything in it:
#
#   ghcr.io/ublue-os/akmods-nvidia-open:ogc-<fedora release>
#     /kernel-rpms   the OGC kernel, signed with Universal Blue's key
#     /rpms/kmods    NVIDIA's open module, built and signed for that kernel
#     /rpms/nvidia   negativo17's driver packages in the module's version
#
# Taking all three from the one image keeps them in step. The image is used
# only when skopeo finds Universal Blue's signature on it, and the kernel only
# when sbverify accepts its signature for the key this image has Secure Boot
# trust, /etc/pki/akmods/certs/akmods-ublue.der. check-nvidia-kernel.py checks
# the modules after the last package change.
#
# The base image stays Fedora's, and nothing else of Universal Blue's comes in.
set -euo pipefail

# tests/install-nvidia-kernel.sh points this at a folder.
root="${MONOLITH_BUILD_ROOT-}"
source_image="ghcr.io/ublue-os/akmods-nvidia-open"
certificate="$root/etc/pki/akmods/certs/akmods-ublue.der"
hooks="$root/usr/lib/kernel/install.d"
modules="$root/usr/lib/modules"

fail() { printf '%s\n' "$*" >&2; exit 1; }
step() { printf '\n== %s\n' "$*"; }

# pick DIR NAME ARCH...: the one package file called NAME in DIR built for one
# of those architectures. NAME-[0-9]* keeps nvidia-driver from matching
# nvidia-driver-libs.
pick() {
    local dir="$1" name="$2" arch matches=()
    shift 2
    shopt -s nullglob
    for arch in "$@"; do
        matches+=("$dir/$name"-[0-9]*."$arch".rpm)
    done
    shopt -u nullglob
    ((${#matches[@]} == 1)) ||
        fail "Expected one $name package ($*) in Universal Blue's image, found ${#matches[@]}."
    printf '%s\n' "${matches[0]}"
}

fedora="$(rpm -E %fedora)"
[[ $fedora =~ ^[0-9]+$ ]] || fail "Couldn't read the Fedora release: $fedora"
tag="ogc-$fedora"
[[ -f $certificate ]] || fail "The Secure Boot key is missing: $certificate"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

step "Fetching $source_image:$tag"
# Universal Blue's key for its images: cosign.pub, the same file in
# ublue-os/main, ublue-os/akmods and ublue-os/bazzite.
cat >"$work/cosign.pub" <<'EOF'
-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEHLRpBfPRYiMl9wb7s6fx47PzzNWu
3zyJgXhWEvxoOgwv9CpwjbvUwR9qHxNMWkJhuGE6cjDA2hpy1I6NbA+24Q==
-----END PUBLIC KEY-----
EOF
# Everything is refused but an image of that repository with that signature.
cat >"$work/policy.json" <<EOF
{"default": [{"type": "reject"}],
 "transports": {"docker": {"$source_image": [
   {"type": "sigstoreSigned", "keyPath": "$work/cosign.pub",
    "signedIdentity": {"type": "matchRepository"}}]}}}
EOF
mkdir -p "$work/registries.d"
printf 'docker:\n  %s:\n    use-sigstore-attachments: true\n' "$source_image" >"$work/registries.d/ublue.yaml"
skopeo --policy "$work/policy.json" --registries.d "$work/registries.d" \
    copy --retry-times 3 "docker://$source_image:$tag" "dir:$work/image"

# The image is a box of packages. Only they are unpacked.
python3 - "$work/image" "$work/box" <<'EOF'
import json
import os
import sys
import tarfile

image, box = sys.argv[1:3]
with open(os.path.join(image, "manifest.json")) as handle:
    layers = json.load(handle)["layers"]
names = []
for layer in layers:
    with tarfile.open(os.path.join(image, layer["digest"].split(":", 1)[1])) as archive:
        for member in archive:
            name = member.name.removeprefix("./")
            if member.isfile() and name.startswith(("kernel-rpms/", "rpms/")):
                member.name = name
                archive.extract(member, box, filter="data")
                names.append(name)
print(f"Unpacked {len(names)} files:")
for name in sorted(names):
    print(f"  {name}")
EOF
rm -rf "$work/image"

vars="$work/box/rpms/kmods/nvidia-vars"
[[ -f $vars ]] || fail "Universal Blue's image has no rpms/kmods/nvidia-vars."
kver="$(sed -n 's/^KERNEL_VERSION=//p' "$vars" | tr -d \"\')"
[[ $kver =~ ^[0-9][A-Za-z0-9._+-]+$ ]] || fail "Couldn't read the kernel's version from nvidia-vars: $kver"

# Every package is found before anything in the image changes.
kernel_names=(kernel kernel-core kernel-modules)
kernel_rpms=()
for name in "${kernel_names[@]}"; do
    file="$work/box/kernel-rpms/$name-$kver.rpm"
    [[ -f $file ]] || fail "Universal Blue's image has no kernel-rpms/$name-$kver.rpm."
    kernel_rpms+=("$file")
done
# Kernels packaged the way Fedora's is split their modules further.
for name in kernel-modules-core kernel-modules-extra; do
    file="$work/box/kernel-rpms/$name-$kver.rpm"
    [[ ! -f $file ]] || { kernel_names+=("$name"); kernel_rpms+=("$file"); }
done

kmod="$(pick "$work/box/rpms/kmods" "kmod-nvidia-$kver" x86_64)"
# What `dnf5 install nvidia-driver nvidia-driver-libs nvidia-driver-libs.i686
# nvidia-settings` brings from negativo17's repository. They come out of the
# image instead: negativo17 keeps only its newest driver, which can be ahead
# of the module Universal Blue has built.
driver_rpms=()
for name in nvidia-driver nvidia-driver-libs nvidia-driver-common nvidia-driver-cuda-libs \
    nvidia-kmod-common nvidia-libXNVCtrl nvidia-modprobe nvidia-settings; do
    file="$(pick "$work/box/rpms/nvidia" "$name" x86_64 noarch)"
    driver_rpms+=("$file")
done
for name in nvidia-driver-libs nvidia-driver-common; do
    file="$(pick "$work/box/rpms/nvidia" "$name" i686)"
    driver_rpms+=("$file")
done

step "Replacing Fedora's kernel with $kver"
# Keep kernel-install's hooks quiet during the transaction; the recipe's
# initramfs module runs once the NVIDIA modules are in place.
for hook in 05-rpmostree.install 50-dracut.install; do
    mv "$hooks/$hook" "$hooks/$hook.bak"
    printf '%s\n' '#!/bin/sh' 'exit 0' >"$hooks/$hook"
    chmod +x "$hooks/$hook"
done
for package in kernel kernel-core kernel-modules kernel-modules-core kernel-modules-extra; do
    rpm --erase "$package" --nodeps || true
done
rm -rf "$modules"
dnf5 -y install --nogpgcheck "${kernel_rpms[@]}"
for hook in 05-rpmostree.install 50-dracut.install; do
    mv -f "$hooks/$hook.bak" "$hooks/$hook"
done
found=()
for kernel in "$modules"/*/; do
    [[ ! -d $kernel ]] || found+=("$(basename "$kernel")")
done
[[ ${#found[@]} == 1 && ${found[0]} == "$kver" ]] ||
    fail "Expected the one kernel $kver in $modules, found: ${found[*]:-none}"
# No later transaction may bring Fedora's kernel back beside it.
dnf5 versionlock add "${kernel_names[@]}"

step "Checking the kernel's signature"
# sbverify comes with sbsigntools, which is only needed here.
borrowed=no
if ! command -v sbverify >/dev/null; then
    dnf5 -y install --setopt=install_weak_deps=False sbsigntools
    borrowed=yes
fi
openssl x509 -inform DER -in "$certificate" -out "$work/ublue.pem"
sbverify --cert "$work/ublue.pem" "$modules/$kver/vmlinuz" ||
    fail "The kernel isn't signed with the key in $certificate, so Secure Boot would refuse it."
if [[ $borrowed == yes ]]; then
    dnf5 -y remove --no-autoremove sbsigntools
fi

step "Installing NVIDIA's driver for $kver"
# The module and the driver's programs go in together, since each needs the
# other. Mesa's 32-bit libraries have to match the Mesa from Terra.
dnf5 --enable-repo=terra-mesa -y install --nogpgcheck \
    "$kmod" "${driver_rpms[@]}" mesa-libGL.i686 mesa-libEGL.i686
# Every one of those packages has to be the image's, not a newer one from a
# repository.
for file in "$kmod" "${driver_rpms[@]}"; do
    wanted="$(rpm -qp --nosignature --qf '%{NAME}.%{ARCH} %{EPOCHNUM}:%{VERSION}-%{RELEASE}\n' "$file")"
    installed="$(rpm -q --qf '%{NAME}.%{ARCH} %{EPOCHNUM}:%{VERSION}-%{RELEASE}\n' "${wanted%% *}")" ||
        installed="not installed"
    [[ $installed == "$wanted" ]] ||
        fail "Expected $wanted from Universal Blue's image, but the image has: $installed"
done
compgen -G "$modules/$kver/extra/nvidia/nvidia.ko*" >/dev/null ||
    fail "NVIDIA's module isn't in $modules/$kver/extra/nvidia after the install."
depmod -a "$kver"

# Keep the driver at the version its module was built for.
mapfile -t locked < <(rpm -qa --qf '%{NAME}\n' 'nvidia*' 'kmod-nvidia*' | sort -u)
((${#locked[@]} > 0)) || fail "No NVIDIA packages are installed to lock."
dnf5 versionlock add "${locked[@]}"

printf '\nKernel %s with NVIDIA driver %s, from %s:%s.\n' \
    "$kver" "$(rpm -q --qf '%{VERSION}' nvidia-driver)" "$source_image" "$tag"
