#!/usr/bin/bash
# Second half of the installer ISO's live system, after iso/build.sh installed
# Fedora's installer: put Monolith's edition window in front of it.
set -exo pipefail

src=/src/iso/installer

# PyQt6 draws the window. No weak dependencies: they are for developers.
dnf -y install --setopt=install_weak_deps=False python3-pyqt6-base
install -m0755 "$src/monolith-installer" /usr/bin/

# What the window writes for the installer, and the key it hands over when
# Secure Boot is on.
share=/usr/share/monolith-installer
mkdir -p "$share"
cat "$src/../install.ks" "$src/secure-boot.ks" >"$share/install.ks"
install -m0644 /src/files/system/etc/pki/akmods/certs/akmods-monolith.der "$share/"

# Fedora's live session puts liveinst.desktop on the desktop, in the menu and in
# the panel. Have all of them open the edition window, and open it once when the
# desktop starts. The window class in it is the installer's own, so that its
# window gets Monolith's icon too.
install -m0644 "$src/liveinst.desktop" /usr/share/applications/liveinst.desktop
install -m0644 "$src/liveinst.desktop" /etc/xdg/autostart/monolith-installer.desktop
desktop-file-validate /usr/share/applications/liveinst.desktop

# The ISO's label and boot menu, instead of the ones build.sh put there.
cp "$src/iso.yaml" /usr/lib/bootc-image-builder/iso.yaml

# Stop the build when something went missing along with what prepare.sh removed,
# or when something it removed came back.
rpm -q anaconda-live anaconda-webui firefox plasma-desktop plasma-login-manager \
    plasma-nm konsole dolphin NetworkManager-wifi skopeo bootc mokutil
for name in slitherer qt6-qtwebengine xwaylandvideobridge; do
    if rpm -q "$name"; then exit 1; fi
done
test -x /usr/libexec/libostree/ext/ostree-container
python3 -B -c 'import PyQt6.QtWidgets'
for edition in kde kde-nvidia cosmic cosmic-nvidia; do
    root=$(mktemp -d)
    mkdir -p "$root$share" "$root/usr/share/anaconda" "$root/usr/lib"
    cp "$share/install.ks" "$root$share/"
    cp /usr/lib/os-release "$root/usr/lib/"
    MONOLITH_INSTALLER_ROOT="$root" /usr/bin/monolith-installer --use "$edition"
    # Fedora's own reader has to understand what the window writes.
    python3 -B - "$root/usr/share/anaconda/interactive-defaults.ks" "$edition" <<'EOF'
import sys

from pykickstart.parser import KickstartParser
from pykickstart.version import makeVersion

kickstart = KickstartParser(makeVersion())
kickstart.readKickstart(sys.argv[1])
assert kickstart.handler.ostreecontainer.url == f"ghcr.io/monolithlinux/{sys.argv[2]}:latest"
EOF
    rm -rf "$root"
done

# What dnf leaves behind would only make the ISO bigger.
dnf clean all
rm -rf /var/cache/libdnf5 /var/lib/dnf /var/log/dnf5.log*
