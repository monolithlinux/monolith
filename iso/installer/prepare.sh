#!/usr/bin/bash
# First half of the installer ISO's live system: take Fedora Kinoite, leave out
# what nobody needs for an installation, and give it Monolith's name, looks and
# signing key. iso/build.sh comes next, as for the other ISOs, then finish.sh.
set -exo pipefail

repo=/src

# Neither Monolith nor the apps it comes with are on this ISO, and Fedora's own
# extras stay out too: the file has to be under 2 GiB, the most GitHub takes for
# a release. That only concerns the live desktop. What ends up on the disk is
# Monolith's image, which the installer downloads whole.
unneeded=(
    # The app store, the welcome tour and small apps.
    plasma-discover-libs plasma-welcome
    kwrite kcharselect filelight kdebugsettings kde-connect krfb krdp
    # Mail and calendar storage, with its database server.
    akonadi-server mariadb-server mariadb mariadb-backup
    # A second browser engine, next to Firefox, which draws the installer.
    qt6-qtwebengine qt6-qtpdf
    # Printing, scanning, media players' codecs.
    cups gutenprint hplip libgs vlc-libs intel-mediasdk intel-vpl-gpu-rt
    # Typing Chinese, Japanese and Korean, and picking emoji. Their text still
    # shows: Noto Sans CJK stays.
    ibus cldr-emoji-annotation unicode-ucd
    google-noto-serif-cjk-vf-fonts google-noto-sans-mono-cjk-vf-fonts
    # Tools for developers and administrators.
    buildah toolbox gdb-headless cpp python3-botocore qemu-user-static-aarch64
    git-core-doc man-db man-pages words
    # Screen sharing for older apps. Its invisible window is in the middle of the
    # screen, and KWin moves the edition window aside so as not to cover it.
    xwaylandvideobridge
    # Wallpapers besides Fedora's own, and Firefox in other languages. The
    # installer brings its translations along.
    plasma-workspace-wallpapers fedora-workstation-backgrounds firefox-langpacks
)
dnf -y remove "${unneeded[@]}"
# Fedora's KDE live system draws the installer with this instead of Firefox, and
# it would bring Qt's browser engine back.
mkdir -p /etc/dnf/libdnf5.conf.d
printf '[main]\nexcludepkgs=slitherer\n' >/etc/dnf/libdnf5.conf.d/90-monolith-installer.conf

# Documentation, a second copy of the package list, the desktop's wallpaper in all
# sizes but one, and the desktop's translations: the live desktop is in English.
# The ones the installer reads stay.
rm -rf /usr/share/doc /usr/share/info /usr/share/man \
    /usr/lib/sysimage/rpm-ostree-base-db
find /usr/share/wallpapers/Next -name '*.png' ! -name 5120x2880.png -delete
find /usr/share/locale -name '*.mo' \
    ! -name 'anaconda*' ! -name 'blivet*' ! -name 'iso_*' ! -name 'libpwquality*' \
    ! -name 'xkeyboard-config*' -delete

# The first system the computer starts (the initramfs) shows the startup screen
# through the firmware's own graphics. The big graphics drivers come from the ISO
# a moment later. Read by the dracut call in build.sh.
printf 'omit_drivers+=" amdgpu i915 nouveau radeon xe "\n' >/etc/dracut.conf.d/90-monolith-installer.conf

# The name: build.sh and the installer read it here. The variant picks the live
# session of Fedora's KDE spin.
release() {
    sed -i "/^$1=/d" /usr/lib/os-release
    printf '%s="%s"\n' "$1" "$2" >>/usr/lib/os-release
}
release NAME Monolith
release PRETTY_NAME Monolith
release ID monolith
release ID_LIKE fedora
release VARIANT Installer
release VARIANT_ID kde
release LOGO monolith-logo-icon
release DEFAULT_HOSTNAME monolith
release HOME_URL https://github.com/monolithlinux/monolith
release DOCUMENTATION_URL https://github.com/monolithlinux/monolith
release SUPPORT_URL https://github.com/monolithlinux/monolith/issues
release BUG_REPORT_URL https://github.com/monolithlinux/monolith/issues

# The looks: Monolith's icons and startup screen, and Breeze Dark as on the KDE
# editions.
dnf -y install plymouth-plugin-script
cp -a "$repo"/files/system/usr/share/icons/hicolor /usr/share/icons/
cp -a "$repo"/files/system/usr/share/pixmaps/monolith /usr/share/pixmaps/
cp -a "$repo"/files/system/usr/share/plymouth/themes/monolith /usr/share/plymouth/themes/
install -Dm0644 "$repo"/files/system/etc/plymouth/plymouthd.conf /etc/plymouth/plymouthd.conf
for icon in /usr/share/icons/hicolor/*/apps/monolith-logo.png; do
    install -Dm0644 "$icon" "${icon%apps/monolith-logo.png}places/start-here-monolith.png"
done
gtk-update-icon-cache -f /usr/share/icons/hicolor
kwriteconfig6 --file /etc/xdg/kdeglobals --group KDE --key LookAndFeelPackage org.kde.breezedark.desktop
# The live system's user has no password, so there is nothing to lock.
kwriteconfig6 --file /etc/xdg/kscreenlockerrc --group Daemon --key Autolock --type bool false
kwriteconfig6 --file /etc/xdg/kscreenlockerrc --group Daemon --key LockOnResume --type bool false
# The KDE editions' panel, with the live system's own apps pinned to it.
python3 - "$repo"/files/kde <<'EOF'
import sys

path = "/usr/share/plasma/layout-templates/org.kde.plasma.desktop.defaultPanel/contents/layout.js"
with open(sys.argv[1] + path, encoding="utf-8") as edition:
    panel, _ = edition.read().split("// Monolith KDE pins", 1)
apps = ("liveinst", "org.mozilla.firefox", "org.kde.dolphin", "org.kde.konsole", "systemsettings")
pins = ",".join(f"applications:{app}.desktop" for app in apps)
favorites = ",".join(f"{app}.desktop" for app in apps)
with open(path, "w", encoding="utf-8") as live:
    live.write(panel + f'''tasks.currentConfigGroup = ["General"]
tasks.writeConfig("launchers", "{pins}")
kickoff.currentConfigGroup = ["General"]
kickoff.writeConfig("icon", "start-here-monolith")
kickoff.writeConfig("favorites", "{favorites}")
''')
EOF

# Only take images signed with Monolith's key, as an installed Monolith does. The
# installer downloads through skopeo, which reads these files.
install -Dm0644 "$repo"/cosign.pub /etc/pki/containers/monolith.pub
mkdir -p /etc/containers/registries.d
printf 'docker:\n  ghcr.io/monolithlinux:\n    use-sigstore-attachments: true\n' \
    >/etc/containers/registries.d/monolith.yaml
python3 - <<'EOF'
import json

with open("/usr/share/containers/policy.json", encoding="utf-8") as shipped:
    policy = json.load(shipped)
policy["transports"].setdefault("docker", {})["ghcr.io/monolithlinux"] = [{
    "type": "sigstoreSigned",
    "keyPath": "/etc/pki/containers/monolith.pub",
    "signedIdentity": {"type": "matchRepository"},
}]
with open("/etc/containers/policy.json", "w", encoding="utf-8") as ours:
    json.dump(policy, ours, indent=4)
    ours.write("\n")
EOF
