# vim: set ft=make :
# Setting up an account, Secure Boot and disk unlocking.

alias monolith-adopt := adopt

# Give an older account Monolith's default settings
[group('Setup')]
adopt:
    #!/usr/bin/bash
    set -euo pipefail
    # Copy defaults missed by accounts created before rebasing to Monolith.
    shopt -s dotglob globstar nullglob
    for src in /etc/skel/**/*; do
        [ -f "$src" ] || continue
        rel="${src#/etc/skel/}"
        dest="$HOME/$rel"
        if [ ! -e "$dest" ]; then
            install -Dm0644 "$src" "$dest"
            echo "Installed $rel"
        fi
    done
    # Rebuild stale pre-rebase font caches.
    rm -rf "$HOME/.cache/fontconfig"
    fc-cache -rf >/dev/null 2>&1
    echo "Rebuilt the user font cache."
    echo "Done. Log out and back in so running apps pick everything up."

alias enroll-monolith-secure-boot-key := enroll-secure-boot-key

# Let Secure Boot trust the NVIDIA editions' key
[group('Setup')]
enroll-secure-boot-key:
    "$MONOLITH_LIBEXEC/enroll-secure-boot-key"

# Unlock your encrypted disk with the TPM at boot
[group('Setup')]
setup-luks-tpm-unlock:
    sudo /usr/libexec/luks-enable-tpm2-autounlock

# Stop unlocking your encrypted disk with the TPM
[group('Setup')]
remove-luks-tpm-unlock:
    sudo /usr/libexec/luks-disable-tpm2-autounlock
