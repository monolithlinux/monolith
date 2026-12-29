
# Best-effort copy of pre-staged Flatpaks; first boot remains the fallback.
%post --nochroot --log=/tmp/monolith-flatpak-copy.log
set -x
for base in /mnt/sysroot /mnt/sysimage; do
    [ -d "$base/ostree/deploy" ] || continue
    tgt=$(ls -d "$base"/ostree/deploy/*/deploy/*.0/var/lib 2>/dev/null | head -1)
    [ -n "$tgt" ] || continue
    rsync -aAXUH --filter='-x security.selinux' /var/lib/flatpak "$tgt/" && break
done
%end
