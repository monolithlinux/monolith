#!/usr/bin/env bash
# Let everyone read the initramfs. BlueBuild's step leaves it readable by root
# only, and oci-delta passes over such a file: every change to it would send
# all 260 MB again. It has no secrets in it, since anyone can download the
# image. A computer that builds an initramfs of its own keeps that one closed.
#
#   open-initramfs.sh [ROOT]
set -euo pipefail

chmod 0644 "${1-}"/usr/lib/modules/*/initramfs.img
