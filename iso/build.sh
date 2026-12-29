#!/usr/bin/bash
# Prepare a published Monolith image as a transient titanoboa live root.
# Based on titanoboa's examples/zirconium/src/build.sh.
set -exo pipefail

{ export PS4='+( ${BASH_SOURCE}:${LINENO} ): ${FUNCNAME[0]:+${FUNCNAME[0]}(): }'; } 2>/dev/null

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# livesys/dracut expects writable sysctls.
mount -o remount,rw /proc/sys || true

dnf install -y dracut-live livesys-scripts grub2-efi-x64-cdboot jq

# titanoboa copies this initramfs verbatim, so add live support here.
kernel=$(kernel-install list --json pretty | jq -r '.[] | select(.has_kernel == true) | .version')
DRACUT_NO_XATTR=1 dracut -v --force --zstd --reproducible --no-hostonly \
    --add "dmsquash-live dmsquash-live-autooverlay" \
    "/usr/lib/modules/${kernel}/initramfs.img" "${kernel}"

# Select the livesys session from the image's VARIANT_ID.
variant_id=$(. /usr/lib/os-release && echo "${VARIANT_ID:-}")
if ! [ -d /usr/libexec/livesys/sessions.d ] || ! grep -qs . "/usr/libexec/livesys/sessions.d/livesys-${variant_id}"; then
    echo "no livesys session script for VARIANT_ID='${variant_id}'" >&2
    ls /usr/libexec/livesys/sessions.d >&2 || true
    exit 1
fi
sed -i "s/^livesys_session=.*/livesys_session=${variant_id}/" /etc/sysconfig/livesys
systemctl enable livesys.service livesys-late.service

# Fedora's COSMIC session pins COSMIC Store to the dock. Monolith doesn't have
# that app, and COSMIC keeps showing a pin whose app is missing.
if [ "${variant_id}" = cosmic ]; then
    sed -i '/com\.system76\.CosmicStore/d' /usr/libexec/livesys/sessions.d/livesys-cosmic
fi

# Live sessions forget dismissals on every boot; keep Monolith News manual there.
rm -f /etc/xdg/autostart/monolith-news.desktop

# Match Fedora live media's passwordless liveuser polkit rule.
mkdir -p /etc/polkit-1/rules.d
cat > /etc/polkit-1/rules.d/50-liveuser.rules << 'EOF'
polkit.addRule(function(action, subject) {
    if (subject.user === "liveuser") {
        return polkit.Result.YES;
    }
});
EOF

# Anaconda WebUI launches Firefox internally, so add it to the live layer only.
dnf install -qy anaconda-live anaconda-webui firefox rsync \
    libblockdev-btrfs libblockdev-lvm libblockdev-dm
mkdir -p /var/lib/rpm-state   # anaconda-webui expects this to exist

# Anaconda counts 500 MB for an image it downloads, so it would erase a disk that is
# far too small. An edition takes 14 GB and its Flatpaks up to 9, and an update can
# need as much as the edition again. Anaconda adds a quarter for the file system,
# which makes it ask for 40 GB.
payload=$(python3 -c 'import pyanaconda; print(pyanaconda.__path__[0])')/modules/payloads/source/rpm_ostree/rpm_ostree.py
grep -F 'Size("500 MB")' "$payload"
sed -i 's/Size("500 MB")/Size("32 GB")/' "$payload"

# Anaconda gives up when the download stops, with the disk erased. Try it again.
rm /usr/libexec/libostree/ext/ostree-container
install -m0755 "$SCRIPT_DIR/ostree-container" /usr/libexec/libostree/ext/ostree-container
ostree container image --help

# Anaconda profile keyed to our os-release ID (recipe sets ID=monolith).
mkdir -p /etc/anaconda/profile.d
cat >/etc/anaconda/profile.d/monolith.conf <<'EOF'
[Profile]
profile_id = monolith

[Profile Detection]
os_id = monolith

[Storage]
default_scheme = BTRFS
btrfs_compression = zstd:1

[Bootloader]
efi_dir = fedora
menu_auto_hide = True
EOF

# Install the source image from the registry; it is not embedded in the ISO.
: "${INSTALL_IMAGEREF:=ghcr.io/monolithlinux/kde:latest}"
kickstart=/usr/share/anaconda/interactive-defaults.ks
sed "s|@IMAGE@|${INSTALL_IMAGEREF}|g" "$SCRIPT_DIR/install.ks" >"$kickstart"
# The installer ISO carries no Flatpaks.
: "${FLATPAKS:=yes}"
if [ "$FLATPAKS" = yes ]; then
    cat "$SCRIPT_DIR/flatpaks.ks" >>"$kickstart"
fi

# Anaconda runs systemd-tmpfiles with --root=/mnt/sysroot. Since systemd 262
# that fails when /mnt is a symlink, as it is in the image, and the install
# stops there. Fedora's own live media have a real /mnt.
if [ -L /mnt ]; then
    rm /mnt
    mkdir -m 0755 /mnt
fi

# Materialize /opt links normally created by boot-time tmpfiles.
if [ -d /usr/lib/opt ]; then
    mkdir -p /var/opt
    for d in /usr/lib/opt/*/; do
        ln -sfn "$d" "/var/opt/$(basename "$d")"
    done
fi

# Pre-stage the image's configured system Flatpaks.
if [ "$FLATPAKS" = yes ]; then
    /usr/libexec/bluebuild/default-flatpaks/system-flatpak-setup
fi

# Stage Fedora's bootupd EFI payload where titanoboa expects them.
mkdir -p /boot/efi
cp -av /usr/lib/efi/*/*/EFI /boot/efi/
cp -v /boot/efi/EFI/fedora/grubx64.efi /boot/efi/EFI/BOOT/fbx64.efi
# While a Secure Boot key waits to be confirmed, a computer starts this program first,
# from the ISO as well. Without it there, the ISO wouldn't start.
cp -v /boot/efi/EFI/fedora/mm*.efi /boot/efi/EFI/BOOT/

# Give bootc install enough temporary space in the live environment.
cat >/etc/systemd/system/var-tmp.mount <<'EOF'
[Unit]
Description=Larger tmpfs for /var/tmp on the live system

[Mount]
What=tmpfs
Where=/var/tmp
Type=tmpfs
Options=size=50%%,nr_inodes=1m

[Install]
WantedBy=local-fs.target
EOF
systemctl enable var-tmp.mount

# titanoboa label and GRUB configuration.
mkdir -p /usr/lib/bootc-image-builder
cp "$SCRIPT_DIR/iso.yaml" /usr/lib/bootc-image-builder/iso.yaml
