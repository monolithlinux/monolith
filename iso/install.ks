# What the installer does. build.sh fills in the image's address; on the installer
# ISO, monolith-installer does that for the edition that was picked. The image
# isn't on the ISO: the installer downloads it.
ostreecontainer --url=@IMAGE@ --transport=registry --no-signature-verification

# Use the signed origin after installation.
%post --erroronfail --log=/tmp/monolith-origin.log
sed -i 's|^container-image-reference=.*|container-image-reference=ostree-image-signed:docker://@IMAGE@|' \
    /ostree/deploy/*/deploy/*.origin || true
%end
