#!/usr/bin/env bash
# Start a build in a VM before any computer gets it.
#
#     boot-check.sh EDITION DIGEST
#
# Installs ghcr.io/monolithlinux/EDITION@DIGEST to a disk file with bootc and
# starts that disk in QEMU, through UEFI and GRUB, to the login screen. KDE is
# started a second time as a fresh install, which brings up its first-run
# wizard. COSMIC sets up each account at its first login instead.
#
# When everything came up, the job output named after the edition is set to the
# digest, and image-tags.py publishes nothing without it. A start that fails is
# tried once more, because a VM on a busy runner can have a bad minute. A build
# that only comes up the second time passes, with a warning on the run.
#
# boot-check-guest.sh runs inside the VM and decides what "came up" means. The
# VM has no network and no graphics card. So this doesn't try NVIDIA's driver,
# Secure Boot or an update from an older build.
#
# It only reads from the registry. Pictures and logs go to boot-check/.
set -euo pipefail

edition=${1:?usage: boot-check.sh EDITION DIGEST} digest=${2-}
image=ghcr.io/monolithlinux/$edition@$digest
here=$(cd "$(dirname "$0")" && pwd)
work=${BOOT_CHECK_WORK:-${RUNNER_TEMP:-/tmp}/boot-check} # the disk file, about 15 GB
out=${BOOT_CHECK_OUT:-$PWD/boot-check}
limit=${BOOT_CHECK_LIMIT:-300} # seconds one start may take; a good one needs about 100
kvm=${BOOT_CHECK_KVM:-/dev/kvm}
ovmf=${BOOT_CHECK_OVMF:-/usr/share/OVMF}
disk=$work/disk.raw

stop() {
  echo "::error::$*"
  exit 1
}

# GitHub's runners have KVM, but only root may open it until this rule is in.
# Without KVM a start would take so long that it says nothing about the build.
prepare() {
  echo 'KERNEL=="kvm", GROUP="kvm", MODE="0666", OPTIONS+="static_node=kvm"' |
    sudo tee /etc/udev/rules.d/99-kvm4all.rules
  sudo udevadm control --reload-rules
  sudo udevadm trigger --name-match=kvm
  sudo udevadm settle
  [ -r "$kvm" ] && [ -w "$kvm" ] || stop "This runner has no usable $kvm, so $edition couldn't be started."
  sudo apt-get update -q
  sudo apt-get install -y -q --no-install-recommends qemu-system-x86 ovmf
}

pull() {
  sudo timeout 20m podman pull --quiet --retry 5 --retry-delay 10s "$image" || stop "Could not pull $image."
}

# bootc's documented call for a disk file. This is the slow part: 5 to 15
# minutes, depending on the machine GitHub hands out. The console arguments
# bring the kernel's messages to the serial port. Without the last one a first
# start stops to ask for a language and a time zone.
install() {
  local try loop
  for try in 1 2; do
    rm -f "$disk"
    truncate -s 40G "$disk"
    if sudo timeout 25m podman run --rm --privileged --pid=host --ipc=host \
      --security-opt label=type:unconfined_t \
      -v /dev:/dev -v /var/lib/containers:/var/lib/containers -v "$work:/output" \
      "$image" bootc install to-disk --generic-image --via-loopback --filesystem ext4 --wipe \
      --karg console=tty0 --karg console=ttyS0,115200 --karg systemd.firstboot=off \
      /output/disk.raw; then return; fi
    # udev can be too slow to report the new partitions.
    for loop in $(sudo losetup -n -O NAME -j "$disk"); do sudo losetup -d "$loop" || true; done
    sudo udevadm settle || true
  done
  stop "bootc could not install $image to a disk."
}

# A picture of the VM's screen as NAME.png. Prints how many colors are on it.
picture() {
  python3 -B - "$1" <<'EOF'
import json, socket, sys

qemu = socket.socket(socket.AF_UNIX)
qemu.settimeout(30)
qemu.connect("qmp.sock")
lines = qemu.makefile("rw")


def ask(command, **arguments):
    lines.write(json.dumps({"execute": command, "arguments": arguments}) + "\n")
    lines.flush()
    while True:  # events can come first
        reply = json.loads(lines.readline())
        if "error" in reply:
            sys.exit(reply["error"]["desc"])
        if "return" in reply:
            return


lines.readline()  # QEMU's greeting
ask("qmp_capabilities")
ask("screendump", filename=sys.argv[1] + ".png", format="png")
ask("screendump", filename="screen.ppm")
with open("screen.ppm", "rb") as file:  # P6, "width height", 255, then three bytes a pixel
    for _ in range(3):
        file.readline()
    pixels = file.read()
print(len({pixels[i:i + 3] for i in range(0, len(pixels), 3)}))
EOF
}

# Start the installed disk once: PATH is login or wizard. Every start begins
# from the disk as bootc left it. Sets `reason` and returns 1 when it didn't
# come up.
start() {
  local path=$1 try=$2
  local logs=$out/$path-$try run=$work/$path-$try
  mkdir -p "$logs" "$run"
  cd "$run"

  # The check and what starts it are systemd credentials, handed over as SMBIOS
  # strings. The file /etc/plasma-setup-done is what a set up computer has.
  cat >unit <<EOF
[Unit]
Description=Monolith boot check
ConditionPathExists=!/etc/initrd-release

[Service]
Type=exec
LoadCredential=monolith.boot-check
Environment=BOOT_PATH=$path
ExecStart=/bin/bash %d/monolith.boot-check
EOF
  printf '[Unit]\nWants=monolith-boot-check.service\n' >wants
  echo 'f /etc/plasma-setup-done' >set-up
  local credential credentials=(
    "systemd.extra-unit.monolith-boot-check.service=unit"
    "systemd.unit-dropin.multi-user.target~boot-check=wants"
    "monolith.boot-check=$here/boot-check-guest.sh"
  )
  [ "$path" = wizard ] || credentials+=("tmpfiles.extra=set-up")

  cp "$ovmf/OVMF_VARS_4M.fd" vars.fd
  truncate -s 1G data.img # the VM writes its logs here
  local args=(
    -machine "q35,accel=kvm" -cpu host -smp 4 -m 6G -nic none -no-reboot
    -display none -vga none -device virtio-vga
    -serial "file:$logs/serial.log" -monitor none -qmp "unix:qmp.sock,server=on,wait=off"
    -drive "if=pflash,format=raw,readonly=on,file=$ovmf/OVMF_CODE_4M.fd"
    -drive "if=pflash,format=raw,file=vars.fd"
    -drive "if=none,id=system,format=raw,file=$disk,snapshot=on,cache=unsafe"
    -device "virtio-blk-pci,drive=system,bootindex=1"
    -drive "if=none,id=data,format=raw,file=data.img"
    -device "virtio-blk-pci,drive=data,serial=bootcheck"
  )
  for credential in "${credentials[@]}"; do
    args+=(-smbios "type=11,value=io.systemd.credential.binary:${credential%%=*}=$(base64 -w0 "${credential#*=}")")
  done

  echo "Starting $edition, $path, try $try."
  touch "$logs/serial.log"
  TMPDIR=$work qemu-system-x86_64 "${args[@]}" >"$logs/qemu.log" 2>&1 &
  local qemu=$! colors="" ended="" verdict=""
  local deadline=$((SECONDS + limit))
  while kill -0 "$qemu" 2>/dev/null; do
    if [ -z "$colors" ] && grep -a -q 'BOOT-CHECK: phase=end' "$logs/serial.log"; then
      colors=$(picture screen 2>>"$logs/qemu.log") || colors=none
    fi
    if ((SECONDS >= deadline)); then
      ended="the VM was still going after $limit seconds"
      [ -n "$colors" ] || picture screen >/dev/null 2>>"$logs/qemu.log" || true
      kill "$qemu" || true
      break
    fi
    sleep 1
  done
  wait "$qemu" || ended=${ended:-"QEMU ended with $?"}
  mv screen.png "$logs/" 2>/dev/null || true
  tar -xf data.img -C "$logs" 2>/dev/null || true
  cd "$here"

  tr -d '\r' <"$logs/serial.log" | grep -a -o 'BOOT-CHECK: .*' | cut -d' ' -f2- | tee "$logs/found.txt" || true
  # The file comes first: the kernel can write into a line on the serial port.
  verdict=$(cat "$logs/signals.txt" "$logs/found.txt" 2>/dev/null | sed -n 's/^verdict=//p' | head -n 1)
  case $verdict in
    PASS)
      # Programs that run in front of a black screen are no login screen. The
      # text console has a handful of colors, a desktop thousands.
      case $colors in
        "" | none) reason="there is no picture of the screen" ;;
        *) if ((colors > 16)); then reason=""; else reason="the screen is empty"; fi ;;
      esac
      ;;
    FAIL*) reason=${verdict#FAIL } ;;
    *)
      reason="it never got as far as the check"
      [ ! -s "$logs/found.txt" ] || reason="the check in the VM didn't finish"
      reason+=${ended:+, $ended}
      tail -n 40 "$logs/serial.log" "$logs/qemu.log"
      ;;
  esac
  echo "${screens[$path]}: ${reason:-came up}"
  [ -z "$reason" ]
}

if [ -z "$digest" ]; then
  echo "The build of $edition didn't finish, so there is nothing to start."
  exit 0
fi
mkdir -p "$work" "$out"
for part in prepare pull install; do
  echo "::group::$part"
  SECONDS=0
  "$part"
  echo "::endgroup::"
  echo "$part took $SECONDS seconds."
done

declare -A screens=([login]="Login screen" [wizard]="First-run wizard")
paths=(login)
[[ $edition == cosmic* ]] || paths+=(wizard)
reason=""
for path in "${paths[@]}"; do
  if ! start "$path" 1; then
    first=$reason
    if ! start "$path" 2; then
      stop "$edition doesn't start. ${screens[$path]}: $reason. The pictures and logs are in boot-check-$edition, at the bottom of the run's page."
    fi
    echo "::warning::$edition only came up at the second try. ${screens[$path]}, first try: $first."
  fi
done

echo "$edition came up."
echo "$edition=$digest" >>"${GITHUB_OUTPUT:-/dev/null}"
