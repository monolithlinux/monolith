
# With Secure Boot on, a computer only starts what it trusts, and it doesn't know
# the key Monolith's kernel is signed with. Hand it over the way `monolith
# enroll-secure-boot-key` does. The next start asks about it on a blue screen,
# which the edition window told people to expect.
%post --nochroot --log=/tmp/monolith-secure-boot.log
set -x
if mokutil --sb-state | grep -q 'SecureBoot enabled'; then
    mokutil --timeout -1
    printf 'monolith\nmonolith\n' | mokutil --import /usr/share/monolith-installer/akmods-monolith.der
    # The program with the blue screen. Some computers start a disk from this folder.
    cp -n /mnt/sysimage/boot/efi/EFI/fedora/mm*.efi /mnt/sysimage/boot/efi/EFI/BOOT/
fi
%end
