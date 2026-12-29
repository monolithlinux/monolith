#!/usr/bin/env bash
set -euo pipefail

root="${1:-}"
repository=pop-os/cosmic-theme-bundles
revision=c5eb213bb254737c3136c68a6dc32c64269e8c29
checksum=78d5e3ee8c27f4e912ea37ad0b41ad950033482106aec1325f05c8e932aabadd
license_dir="$root/usr/share/licenses/cosmic-theme-bundles"

# COSMIC 1.12 moved its default wallpaper into this package, next to the
# themes that Settings and the setup at the first login offer. Fedora doesn't
# have the package yet, and without it a new account gets a plain grey
# desktop. Once Fedora's own is in the image, there is nothing to do here.
if rpm -q cosmic-theme-bundles; then
  echo "cosmic-theme-bundles is installed as a package; this script can go."
  exit 0
fi

temporary_dir="$(mktemp -d)"
trap 'rm -rf -- "$temporary_dir"' EXIT

download() {
  curl --fail --location --silent --show-error --retry 3 --output "$2" "$1"
}

archive="$temporary_dir/bundles.tar.gz"
download "https://codeload.github.com/$repository/tar.gz/$revision" "$archive"
printf '%s  %s\n' "$checksum" "$archive" | sha256sum --check --status
tar --extract --gzip --file="$archive" --directory="$temporary_dir" \
  --strip-components=1 --no-same-owner
resources="$temporary_dir/resources"

# The pictures are in Git LFS. In the archive each one is a short text that
# names the checksum of the real file.
for picture in "$resources"/backgrounds/*; do
  picture_checksum="$(sed -n 's/^oid sha256:\([0-9a-f]\{64\}\)$/\1/p' "$picture")"
  test -n "$picture_checksum"
  download "https://media.githubusercontent.com/media/$repository/$revision/resources/backgrounds/${picture##*/}" "$picture"
  printf '%s  %s\n' "$picture_checksum" "$picture" | sha256sum --check --status
done

# Where upstream's `just install` puts them.
find "$resources" -type d -exec chmod 0755 {} +
find "$resources" -type f -exec chmod 0644 {} +
install -d "$root/usr/share/cosmic" "$root/usr/share/backgrounds/cosmic" "$root/usr/share/icons" "$license_dir"
cp --recursive "$resources/default_schema/." "$root/usr/share/cosmic/"
cp --recursive "$resources/backgrounds/." "$root/usr/share/backgrounds/cosmic/"
cp --recursive "$resources/icons/." "$root/usr/share/icons/"

install -m0644 "$temporary_dir/COPYING" "$temporary_dir/LICENSE.md" "$temporary_dir/debian/copyright" "$license_dir/"
printf '%s\n' \
  'Cosmic Theme Bundles by System76: themes, wallpapers and icons' \
  "https://github.com/$repository" \
  "Commit: $revision" \
  "Archive SHA256: $checksum" \
  'License: CC BY-SA 4.0 for the wallpapers and icons, see COPYING; GPL-3.0 for the rest, see LICENSE.md.' \
  'The authors are listed in copyright. Nothing was changed.' \
  > "$license_dir/SOURCE"
