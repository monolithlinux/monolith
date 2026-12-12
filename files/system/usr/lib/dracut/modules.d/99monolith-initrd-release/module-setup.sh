#!/usr/bin/bash
# Keep the base image's date out of the initramfs.
#
# dracut copies /etc/os-release into the initramfs as usr/lib/initrd-release.
# On Monolith two of its lines name the Fedora base image the build started
# from, and that image's version has its date in it:
#
#     OSTREE_VERSION="45.20261208.0"
#     VERSION="45.20261208.0 (Kinoite) dracut-111-5.fc45"
#
# Fedora builds a new base every day, so every build's initramfs was a
# different file, and every update downloaded all 260 MB of it again, also
# when nothing else in it had changed.
#
# This module runs after dracut's own have written the file. It puts the
# Fedora release where the dated version stood and takes OSTREE_VERSION out,
# which leaves what a Fedora without ostree has there:
#
#     VERSION="45 (Kinoite) dracut-111-5.fc45"
#
# Only the initramfs's copy changes; /etc/os-release on the installed system
# still names the base. The recipes run check-initramfs-date.py on the result.

# 0 puts the module into every initramfs.
check() {
    return 0
}

depends() {
    return 0
}

install() {
    # initdir is dracut's: the folder it puts the initramfs together in.
    # shellcheck disable=SC2154
    local release="$initdir/usr/lib/initrd-release"
    local dated fedora line text=""

    [[ -f $release ]] || return 0
    # shellcheck disable=SC1090
    dated=$(. "$release" && printf '%s' "${OSTREE_VERSION-}")
    # shellcheck disable=SC1090
    fedora=$(. "$release" && printf '%s' "${VERSION_ID-}")
    [[ -n $dated ]] || return 0

    while IFS= read -r line || [[ -n $line ]]; do
        [[ $line == OSTREE_VERSION=* ]] && continue
        text+="${line//"$dated"/"$fedora"}"$'\n'
    done < "$release"
    # Written into the same file, so its mode stays.
    printf '%s' "$text" > "$release"
}
