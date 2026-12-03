#!/usr/bin/env bash
# Tests for files/scripts/check-kernel.sh, the build check that an image has
# exactly one kernel and that it is Fedora's. rpm is a stand-in that prints
# RPM_LINES, one line per installed kernel-core, or fails when it's empty.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
check="$repo_root/files/scripts/check-kernel.sh"
test_root="$(mktemp -d)"
trap 'rm -rf "$test_root"' EXIT
modules="$test_root/modules"
mkdir -p "$test_root/bin"
cat >"$test_root/bin/rpm" <<'EOF'
#!/bin/bash
[ "$*" = '-q --qf %{VENDOR}\t%{VERSION}-%{RELEASE}.%{ARCH}\n kernel-core' ] || { echo "unexpected: rpm $*" >&2; exit 2; }
[ -n "${RPM_LINES-}" ] || { echo 'package kernel-core is not installed'; exit 1; }
printf '%s\n' "$RPM_LINES"
EOF
chmod +x "$test_root/bin/rpm"
export PATH="$test_root/bin:$PATH"

fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
has() { grep -qF -- "$2" <<<"$1" || fail "expected '$2' in:"$'\n'"$1"; }
# kernels VERSION...: an image with those kernels and nothing else.
kernels() {
    local version
    rm -rf "$modules"
    mkdir -p "$modules"
    for version in "$@"; do
        mkdir -p "$modules/$version"
        : >"$modules/$version/vmlinuz"
    done
}
fedora=$'Fedora Project\t7.3.6-300.fc45.x86_64'

kernels 7.3.6-300.fc45.x86_64
out="$(RPM_LINES="$fedora" "$check" "$modules" 2>&1)" || fail "Fedora's kernel was refused: $out"
has "$out" "Kernel 7.3.6-300.fc45.x86_64: the only one in this image, from Fedora's kernel-core."

# A folder of modules without a kernel doesn't count as one.
mkdir -p "$modules/7.3.4-300.fc45.x86_64/extra"
RPM_LINES="$fedora" "$check" "$modules" >/dev/null 2>&1 || fail 'a leftover modules folder counted as a kernel'

kernels 7.3.6-300.fc45.x86_64 7.3.7-200.fc45.x86_64
out="$(RPM_LINES="$fedora" "$check" "$modules" 2>&1)" && fail 'two kernels passed'
has "$out" 'Expected exactly one kernel'
has "$out" '  7.3.7-200.fc45.x86_64'

kernels
out="$(RPM_LINES="$fedora" "$check" "$modules" 2>&1)" && fail 'an image without a kernel passed'
has "$out" 'found 0.'

kernels 7.3.7-2.cachyos1.fc45.x86_64
out="$(RPM_LINES='' "$check" "$modules" 2>&1)" && fail 'a kernel from another package passed'
has "$out" "Fedora's kernel-core package isn't installed, so 7.3.7-2.cachyos1.fc45.x86_64 is another kernel."

kernels 7.3.6-ogc3.1.fc45.x86_64
out="$(RPM_LINES=$'The Linux Community and OGC maintainer(s)\t7.3.6-ogc3.1.fc45.x86_64' "$check" "$modules" 2>&1)" && fail "another vendor's kernel-core passed"
has "$out" 'comes from The Linux Community and OGC maintainer(s), not from Fedora.'

kernels 7.3.7-200.fc45.x86_64
out="$(RPM_LINES="$fedora" "$check" "$modules" 2>&1)" && fail 'a kernel that is not the package passed'
has "$out" 'is 7.3.7-200.fc45.x86_64, but kernel-core is 7.3.6-300.fc45.x86_64.'

kernels 7.3.6-300.fc45.x86_64
out="$(RPM_LINES="$fedora"$'\n'$'Fedora Project\t7.3.7-200.fc45.x86_64' "$check" "$modules" 2>&1)" && fail 'two kernel-core packages passed'
has "$out" 'Expected one kernel-core package'

printf 'kernel check tests passed\n'
