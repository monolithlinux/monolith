#!/usr/bin/env bash
# Tests for files/scripts/install-nvidia-kernel.sh, which gives the NVIDIA
# editions Universal Blue's kernel and NVIDIA driver. Nothing is fetched or
# installed here: skopeo, rpm, dnf5, sbverify and depmod are stand-ins, and
# the image is a folder (MONOLITH_BUILD_ROOT).
#
# skopeo "copies" a made-up image whose package files hold the line rpm prints
# for them. dnf5 writes down what it was asked to do and makes the kernel's
# and the module's files appear. sbverify isn't there until dnf5 "installs"
# sbsigntools.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
script="$repo_root/files/scripts/install-nvidia-kernel.sh"
shipped_key="$repo_root/files/system/etc/pki/akmods/certs/akmods-ublue.der"
bash="$(command -v bash)"
test_root="$(mktemp -d)"
trap 'rm -rf "$test_root"' EXIT
bin="$test_root/bin" root="$test_root/root" box="$test_root/box" log="$test_root/log"
mkdir -p "$bin" "$log" "$test_root/tmp"

fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
has() { grep -qF -- "$2" <<<"$1" || fail "expected '$2' in:"$'\n'"$1"; }
lacks() { ! grep -qF -- "$2" <<<"$1" || fail "didn't expect '$2' in:"$'\n'"$1"; }

# The script and its stand-ins get these programs and no others, so nothing
# that happens to be installed where the tests run can answer for a stand-in.
for tool in bash python3 openssl tar gzip sha256sum sed tr mktemp mv rm cp cat chmod mkdir basename sort grep cut; do
    ln -s "$(command -v "$tool")" "$bin/$tool"
done

kver=7.3.6-ogc3.1.fc45.x86_64
driver=620.73.04
# The cosign.pub of ublue-os/main, ublue-os/akmods and ublue-os/bazzite.
cosign_sha256=af78ecfda6eb21c35195af3739341715e9cfc3f2f5911dd9c10b0670547bf6e8

cat >"$bin/skopeo" <<EOF
#!/bin/bash
printf 'skopeo %s\n' "\$*" >>"$log/calls"
while [ \$# -gt 0 ]; do
    case "\$1" in
        --policy) cp "\$2" "$log/policy.json"; shift ;;
        --registries.d) cp "\$2"/*.yaml "$log/registries.yaml"; shift ;;
        dir:*) destination="\${1#dir:}" ;;
    esac
    shift
done
cp "\$(python3 -c 'import json, sys; print(next(iter(json.load(open(sys.argv[1]))["transports"]["docker"].values()))[0]["keyPath"])' "$log/policy.json")" "$log/cosign.pub"
if [ -n "\${SKOPEO_FAILS-}" ]; then
    echo 'Source image rejected: None of the signatures were accepted' >&2
    exit 1
fi
mkdir -p "\$destination"
tar -C "$box" -czf "\$destination/layer" .
digest="\$(sha256sum "\$destination/layer" | cut -d' ' -f1)"
mv "\$destination/layer" "\$destination/\$digest"
printf '{"layers": [{"digest": "sha256:%s"}]}\n' "\$digest" >"\$destination/manifest.json"
EOF
# rpm answers from the list of installed packages, "NAME.ARCH EPOCH:VERSION-RELEASE".
cat >"$bin/rpm" <<EOF
#!/bin/bash
printf 'rpm %s\n' "\$*" >>"$log/calls"
case "\$1" in
    -E) echo "\${FEDORA-45}" ;;
    --erase)
        grep -q "^\$2\\.[a-z0-9_]* " "$test_root/installed" || { echo "error: package \$2 is not installed" >&2; exit 1; }
        sed -i "/^\$2\\.[a-z0-9_]* /d" "$test_root/installed" ;;
    -qp) cat "\${@: -1}" ;;
    -qa)
        shift 3
        for pattern in "\$@"; do
            while read -r label _; do
                # shellcheck disable=SC2254
                case "\${label%.*}" in \$pattern) echo "\${label%.*}" ;; esac
            done <"$test_root/installed"
        done ;;
    -q)
        if [ "\$3" = '%{VERSION}' ]; then
            line="\$(grep -m1 "^\$4\\.[a-z0-9_]* " "$test_root/installed")" || exit 1
            version="\${line#*:}"
            printf '%s' "\${version%-*}"
        else
            grep -m1 "^\$4 " "$test_root/installed" || { echo "package \$4 is not installed"; exit 1; }
        fi ;;
    *) echo "unexpected: rpm \$*" >&2; exit 2 ;;
esac
EOF
cat >"$bin/dnf5" <<EOF
#!/bin/bash
printf 'dnf5 %s\n' "\$*" >>"$log/calls"
case " \$* " in
    *" versionlock add "*) exit 0 ;;
    *" install "*" sbsigntools "*) cp "$test_root/sbverify" "$bin/sbverify"; exit 0 ;;
    *" remove --no-autoremove sbsigntools "*) rm "$bin/sbverify"; exit 0 ;;
    *" remove "*) echo "unexpected: dnf5 \$*" >&2; exit 2 ;;
esac
modules="\$MONOLITH_BUILD_ROOT/usr/lib/modules"
for argument in "\$@"; do
    case "\$argument" in
        *.rpm) ;;
        *) continue ;;
    esac
    read -r label version <"\$argument"
    # A repository can hold a newer build of a package than the image does.
    [ "\${label%.*}" != "\${DNF_PREFERS-}" ] || version="3:999-1.fc45"
    printf '%s %s\n' "\$label" "\$version" >>"$test_root/installed"
    case "\$(basename "\$argument")" in
        kernel-core-*)
            mkdir -p "\$modules/\${version#*:}.\${label##*.}" \${EXTRA_KERNEL:+"\$modules/\$EXTRA_KERNEL"}
            echo kernel >"\$modules/\${version#*:}.\${label##*.}/vmlinuz"
            hooks="\$MONOLITH_BUILD_ROOT/usr/lib/kernel/install.d"
            cat "\$hooks/05-rpmostree.install" "\$hooks/50-dracut.install" >"$log/hooks-during-install"
            [ -x "\$hooks/05-rpmostree.install" ] && [ -x "\$hooks/50-dracut.install" ] &&
                echo 'both can run' >>"$log/hooks-during-install" ;;
        kmod-nvidia-*)
            [ -n "\${NO_MODULE-}" ] || for kernel in "\$modules"/*/; do
                mkdir -p "\${kernel}extra/nvidia"
                echo module >"\${kernel}extra/nvidia/nvidia.ko.xz"
            done ;;
    esac
done
exit 0
EOF
cat >"$test_root/sbverify" <<EOF
#!/bin/bash
printf 'sbverify %s\n' "\$*" >>"$log/calls"
[ -z "\${SBVERIFY_FAILS-}" ] || { echo 'Signature verification failed'; exit 1; }
echo 'Signature verification OK'
EOF
cat >"$bin/depmod" <<EOF
#!/bin/bash
printf 'depmod %s\n' "\$*" >>"$log/calls"
EOF
chmod +x "$bin"/skopeo "$bin"/rpm "$bin"/dnf5 "$bin"/depmod "$test_root/sbverify"

# package FOLDER NAME ARCH VERSION [FILE]: a package file in the made-up image.
package() {
    mkdir -p "$box/$1"
    printf '%s.%s %s\n' "$2" "$3" "$4" >"$box/$1/${5:-$2-${4#*:}.$3.rpm}"
}
# image: what Universal Blue's image holds, and a computer's image before the
# script runs: Fedora's kernel, kernel-install's two hooks and the key.
image() {
    local name
    rm -rf "$box" "$root" "${log:?}"/* "$bin/sbverify" "${test_root:?}/tmp"/*
    for name in kernel kernel-core kernel-devel kernel-devel-matched kernel-modules; do
        package kernel-rpms "$name" x86_64 "0:${kver%.x86_64}" "$name-$kver.rpm"
    done
    package rpms/kmods kmod-nvidia x86_64 "3:$driver-1.fc45" "kmod-nvidia-$kver-$driver-1.fc45.x86_64.rpm"
    printf 'DIST_ARCH="fc45.x86_64"\nKERNEL_VERSION=%s\nKMOD_REPO=nvidia\nNVIDIA_AKMOD_VERSION=%s-1\n' "$kver" "$driver" \
        >"$box/rpms/kmods/nvidia-vars"
    for name in libnvidia-fbc nvidia-driver nvidia-driver-common nvidia-driver-cuda nvidia-driver-cuda-libs \
        nvidia-driver-libs nvidia-libXNVCtrl nvidia-modprobe nvidia-persistenced nvidia-settings nvidia-xconfig \
        xorg-x11-nvidia; do
        package rpms/nvidia "$name" x86_64 "3:$driver-1.fc45"
    done
    for name in libnvidia-fbc nvidia-driver-common nvidia-driver-cuda-libs nvidia-driver-libs; do
        package rpms/nvidia "$name" i686 "3:$driver-1.fc45"
    done
    package rpms/nvidia nvidia-kmod-common noarch "3:$driver-2.fc45"
    package rpms/ublue-os ublue-os-nvidia-addons noarch 0:0.15-2.fc45
    echo '#!/bin/sh' >"$box/rpms/ublue-os/nvidia-install.sh"

    mkdir -p "$root/etc/pki/akmods/certs" "$root/usr/lib/kernel/install.d" \
        "$root/usr/lib/modules/7.3.6-300.fc45.x86_64"
    cp "$shipped_key" "$root/etc/pki/akmods/certs/akmods-ublue.der"
    echo "the base image's 05" >"$root/usr/lib/kernel/install.d/05-rpmostree.install"
    echo "the base image's 50" >"$root/usr/lib/kernel/install.d/50-dracut.install"
    echo "Fedora's kernel" >"$root/usr/lib/modules/7.3.6-300.fc45.x86_64/vmlinuz"
    for name in kernel kernel-core kernel-modules kernel-modules-core kernel-modules-extra; do
        printf '%s.x86_64 0:7.3.6-300.fc45\n' "$name"
    done >"$test_root/installed"
}
# run: the script's output; its exit status is the function's.
run() {
    MONOLITH_BUILD_ROOT="$root" TMPDIR="$test_root/tmp" PATH="$bin" "$bash" "$script" 2>&1
}
calls() { cat "$log/calls" 2>/dev/null || true; }
# untouched: the script stopped before it changed anything in the image.
untouched() {
    lacks "$(calls)" 'rpm --erase'
    lacks "$(calls)" 'dnf5'
    [ "$(cat "$root/usr/lib/modules/7.3.6-300.fc45.x86_64/vmlinuz")" = "Fedora's kernel" ] || fail "Fedora's kernel is gone"
    [ "$(cat "$root/usr/lib/kernel/install.d/05-rpmostree.install")" = "the base image's 05" ] || fail 'a hook was changed'
    [ -z "$(ls -A "$test_root/tmp")" ] || fail "scratch files were left: $(ls -A "$test_root/tmp")"
}

# The whole run --------------------------------------------------------------
image
out="$(run)" || fail "the install failed: $out"
has "$out" "Kernel $kver with NVIDIA driver $driver, from ghcr.io/ublue-os/akmods-nvidia-open:ogc-45."
has "$out" 'Signature verification OK'
has "$out" "  rpms/kmods/kmod-nvidia-$kver-$driver-1.fc45.x86_64.rpm"
all="$(calls)"

# The image comes in under a policy that refuses everything but Universal
# Blue's signature on that one repository.
has "$all" 'copy --retry-times 3 docker://ghcr.io/ublue-os/akmods-nvidia-open:ogc-45 dir:'
python3 - "$log/policy.json" <<'EOF' || fail "the signature policy isn't strict: $(cat "$log/policy.json")"
import json, sys
with open(sys.argv[1]) as handle:
    policy = json.load(handle)
assert policy["default"] == [{"type": "reject"}], policy
assert list(policy["transports"]) == ["docker"], policy
(scope, rules), = policy["transports"]["docker"].items()
assert scope == "ghcr.io/ublue-os/akmods-nvidia-open", scope
(rule,) = rules
assert rule["type"] == "sigstoreSigned" and rule["signedIdentity"] == {"type": "matchRepository"}, rule
assert set(rule) == {"type", "keyPath", "signedIdentity"}, rule
EOF
[ "$(sha256sum "$log/cosign.pub" | cut -d' ' -f1)" = "$cosign_sha256" ] || fail "the image key isn't Universal Blue's cosign.pub"
has "$(cat "$log/registries.yaml")" '  ghcr.io/ublue-os/akmods-nvidia-open:'
has "$(cat "$log/registries.yaml")" 'use-sigstore-attachments: true'

# Fedora's kernel goes before Universal Blue's comes, with the hooks quiet.
order="$(grep -n -E '^(skopeo|rpm --erase|dnf5|sbverify|depmod)' <<<"$all")"
expected="2:skopeo
3:rpm --erase kernel --nodeps
4:rpm --erase kernel-core --nodeps
5:rpm --erase kernel-modules --nodeps
6:rpm --erase kernel-modules-core --nodeps
7:rpm --erase kernel-modules-extra --nodeps
8:dnf5 -y install --nogpgcheck
9:dnf5 versionlock add kernel kernel-core kernel-modules
10:dnf5 -y install --setopt=install_weak_deps=False sbsigntools
11:sbverify --cert
12:dnf5 -y remove --no-autoremove sbsigntools
13:dnf5 --enable-repo=terra-mesa -y install --nogpgcheck"
[ "$(sed -E 's/^(2:skopeo|8:dnf5 -y install --nogpgcheck|11:sbverify --cert|13:dnf5 --enable-repo=terra-mesa -y install --nogpgcheck).*/\1/' <<<"$order" | head -n 12)" = "$expected" ] ||
    fail "unexpected order:"$'\n'"$order"
[ "$(cat "$log/hooks-during-install")" = $'#!/bin/sh\nexit 0\n#!/bin/sh\nexit 0\nboth can run' ] ||
    fail "kernel-install's hooks weren't quiet while the kernel went in: $(cat "$log/hooks-during-install")"
kernel_install="$(grep '^dnf5 -y install --nogpgcheck' <<<"$all")"
for name in kernel kernel-core kernel-modules; do
    has "$kernel_install" "/kernel-rpms/$name-$kver.rpm"
done
lacks "$kernel_install" kernel-devel
has "$all" "sbverify --cert $test_root/tmp/"
has "$all" "/ublue.pem $root/usr/lib/modules/$kver/vmlinuz"
[ ! -e "$bin/sbverify" ] || fail 'sbsigntools stayed in the image'

# The module and the driver's programs come from the image in one transaction,
# and only the packages Monolith had before.
driver_install="$(grep '^dnf5 --enable-repo=terra-mesa' <<<"$all")"
[ "$(wc -l <<<"$driver_install")" = 1 ] || fail "expected one driver transaction: $driver_install"
has "$driver_install" "/rpms/kmods/kmod-nvidia-$kver-$driver-1.fc45.x86_64.rpm"
for file in nvidia-driver-$driver-1.fc45.x86_64 nvidia-driver-libs-$driver-1.fc45.x86_64 \
    nvidia-driver-libs-$driver-1.fc45.i686 nvidia-driver-common-$driver-1.fc45.x86_64 \
    nvidia-driver-common-$driver-1.fc45.i686 nvidia-driver-cuda-libs-$driver-1.fc45.x86_64 \
    nvidia-kmod-common-$driver-2.fc45.noarch nvidia-libXNVCtrl-$driver-1.fc45.x86_64 \
    nvidia-modprobe-$driver-1.fc45.x86_64 nvidia-settings-$driver-1.fc45.x86_64; do
    has "$driver_install" "/rpms/nvidia/$file.rpm"
done
has "$driver_install" ' mesa-libGL.i686 mesa-libEGL.i686'
[ "$(grep -o '\.rpm' <<<"$driver_install" | wc -l)" = 11 ] || fail "expected eleven package files: $driver_install"
for other in libnvidia-fbc nvidia-driver-cuda-6 nvidia-driver-cuda-libs-$driver-1.fc45.i686 nvidia-persistenced \
    nvidia-xconfig xorg-x11-nvidia ublue-os-nvidia-addons; do
    lacks "$driver_install" "$other"
done
has "$all" "depmod -a $kver"
has "$all" 'dnf5 versionlock add kmod-nvidia nvidia-driver nvidia-driver-common nvidia-driver-cuda-libs nvidia-driver-libs nvidia-kmod-common nvidia-libXNVCtrl nvidia-modprobe nvidia-settings'

# Afterwards the image has the one kernel, its hooks back, and no scratch files.
[ "$(ls "$root/usr/lib/modules")" = "$kver" ] || fail "kernels afterwards: $(ls "$root/usr/lib/modules")"
[ "$(cat "$root/usr/lib/kernel/install.d/05-rpmostree.install")" = "the base image's 05" ] || fail 'hook 05 was not put back'
[ "$(cat "$root/usr/lib/kernel/install.d/50-dracut.install")" = "the base image's 50" ] || fail 'hook 50 was not put back'
[ "$(ls "$root/usr/lib/kernel/install.d")" = $'05-rpmostree.install\n50-dracut.install' ] || fail 'a hook backup was left'
[ -z "$(ls -A "$test_root/tmp")" ] || fail "scratch files were left: $(ls -A "$test_root/tmp")"

# sbverify that is already there is used, and stays.
image
cp "$test_root/sbverify" "$bin/sbverify"
out="$(run)" || fail "the install failed with sbverify present: $out"
lacks "$(calls)" sbsigntools
has "$(calls)" 'sbverify --cert'
[ -x "$bin/sbverify" ] || fail 'removed an sbverify the script did not install'

# A kernel that splits its modules the way Fedora's does.
image
package kernel-rpms kernel-modules-core x86_64 "0:${kver%.x86_64}" "kernel-modules-core-$kver.rpm"
package kernel-rpms kernel-modules-extra x86_64 "0:${kver%.x86_64}" "kernel-modules-extra-$kver.rpm"
out="$(run)" || fail "the install failed with split modules: $out"
has "$(calls)" "/kernel-rpms/kernel-modules-extra-$kver.rpm"
has "$(calls)" 'dnf5 versionlock add kernel kernel-core kernel-modules kernel-modules-core kernel-modules-extra'

# Stops before the image changes ------------------------------------------------
image
rm "$root/etc/pki/akmods/certs/akmods-ublue.der"
out="$(run)" && fail 'ran without the Secure Boot key'
has "$out" "The Secure Boot key is missing: $root/etc/pki/akmods/certs/akmods-ublue.der"
lacks "$(calls)" skopeo
untouched

image
out="$(FEDORA='%fedora' run)" && fail 'ran without knowing the Fedora release'
has "$out" "Couldn't read the Fedora release: %fedora"
untouched

# An image without Universal Blue's signature is refused by skopeo.
image
out="$(SKOPEO_FAILS=1 run)" && fail 'used an image skopeo refused'
has "$out" 'Source image rejected'
untouched

image
rm "$box/rpms/kmods/nvidia-vars"
out="$(run)" && fail 'ran without nvidia-vars'
has "$out" "Universal Blue's image has no rpms/kmods/nvidia-vars."
untouched

image
# A version that is really a command is refused as text and never run.
# shellcheck disable=SC2016
printf 'KERNEL_VERSION=$(touch %s)\n' "$test_root/ran" >"$box/rpms/kmods/nvidia-vars"
out="$(run)" && fail 'took a kernel version that is not one'
has "$out" "Couldn't read the kernel's version from nvidia-vars"
[ ! -e "$test_root/ran" ] || fail 'the text in nvidia-vars was run'
untouched

for name in kernel kernel-core kernel-modules; do
    image
    rm "$box/kernel-rpms/$name-$kver.rpm"
    out="$(run)" && fail "ran without the $name package"
    has "$out" "Universal Blue's image has no kernel-rpms/$name-$kver.rpm."
    untouched
done

# The module has to be the one built for the image's kernel.
image
mv "$box/rpms/kmods/kmod-nvidia-$kver-$driver-1.fc45.x86_64.rpm" \
    "$box/rpms/kmods/kmod-nvidia-7.3.5-ogc2.1.fc45.x86_64-$driver-1.fc45.x86_64.rpm"
out="$(run)" && fail 'took a module built for another kernel'
has "$out" "Expected one kmod-nvidia-$kver package (x86_64) in Universal Blue's image, found 0."
untouched

image
rm "$box/rpms/nvidia/nvidia-settings-$driver-1.fc45.x86_64.rpm"
out="$(run)" && fail 'ran without a driver package'
has "$out" "Expected one nvidia-settings package (x86_64 noarch) in Universal Blue's image, found 0."
untouched

image
package rpms/nvidia nvidia-driver x86_64 "3:620.80-1.fc45"
out="$(run)" && fail 'ran with two builds of a driver package'
has "$out" "Expected one nvidia-driver package (x86_64 noarch) in Universal Blue's image, found 2."
untouched

image
rm "$box/rpms/nvidia/nvidia-driver-libs-$driver-1.fc45.i686.rpm"
out="$(run)" && fail 'ran without the 32-bit libraries'
has "$out" "Expected one nvidia-driver-libs package (i686) in Universal Blue's image, found 0."
untouched

# Stops the build afterwards -------------------------------------------------
image
out="$(SBVERIFY_FAILS=1 run)" && fail 'kept a kernel sbverify refused'
has "$out" "The kernel isn't signed with the key in $root/etc/pki/akmods/certs/akmods-ublue.der, so Secure Boot would refuse it."
lacks "$(calls)" terra-mesa

image
out="$(EXTRA_KERNEL=7.3.7-200.fc45.x86_64 run)" && fail 'two kernels passed'
has "$out" "Expected the one kernel $kver in $root/usr/lib/modules, found: 7.3.6-ogc3.1.fc45.x86_64 7.3.7-200.fc45.x86_64"

# dnf must install the image's packages, not a newer build from a repository.
image
out="$(DNF_PREFERS=nvidia-driver-libs run)" && fail 'a driver package from a repository passed'
has "$out" "Expected nvidia-driver-libs.x86_64 3:$driver-1.fc45 from Universal Blue's image, but the image has: nvidia-driver-libs.x86_64 3:999-1.fc45"

image
out="$(NO_MODULE=1 run)" && fail 'passed without the module'
has "$out" "NVIDIA's module isn't in $root/usr/lib/modules/$kver/extra/nvidia after the install."

printf 'NVIDIA kernel install tests passed\n'
