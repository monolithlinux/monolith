#!/usr/bin/env bash
# Stop the build unless the image has exactly one kernel and it is the one
# from Fedora's kernel-core package.
#
# The KDE and COSMIC editions keep the kernel their base image came with. A
# computer starts the first kernel ostree finds in the image, and Easy
# Anti-Cheat only accepts a kernel that Fedora signed, so a second kernel or
# somebody else's must not slip in with a later package. The NVIDIA editions
# swap the kernel and have check-nvidia-kernel.py for theirs.
#
# Without arguments it checks /usr/lib/modules; tests/check-kernel.sh passes
# another folder.
set -euo pipefail

modules="${1:-/usr/lib/modules}"
kernels=()
for kernel in "$modules"/*/vmlinuz; do
    [[ ! -e $kernel ]] || kernels+=("$(basename "$(dirname "$kernel")")")
done
if ((${#kernels[@]} != 1)); then
    printf 'Expected exactly one kernel in %s, found %d.\n' "$modules" "${#kernels[@]}" >&2
    ((${#kernels[@]} == 0)) || printf '  %s\n' "${kernels[@]}" >&2
    exit 1
fi

if ! packages="$(rpm -q --qf '%{VENDOR}\t%{VERSION}-%{RELEASE}.%{ARCH}\n' kernel-core)"; then
    printf "Fedora's kernel-core package isn't installed, so %s is another kernel.\n" "${kernels[0]}" >&2
    exit 1
fi
if [[ $(wc -l <<<"$packages") != 1 ]]; then
    printf 'Expected one kernel-core package, found:\n%s\n' "$packages" >&2
    exit 1
fi
IFS=$'\t' read -r vendor version <<<"$packages"
if [[ $vendor != "Fedora Project" ]]; then
    printf 'kernel-core %s comes from %s, not from Fedora.\n' "$version" "$vendor" >&2
    exit 1
fi
if [[ $version != "${kernels[0]}" ]]; then
    printf 'The kernel in %s is %s, but kernel-core is %s.\n' "$modules" "${kernels[0]}" "$version" >&2
    exit 1
fi
printf "Kernel %s: the only one in this image, from Fedora's kernel-core.\n" "$version"
