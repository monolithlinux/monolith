#!/bin/bash
# The part of the boot check that runs inside the VM, as root.
#
# boot-check.sh hands this file to the VM as a systemd credential, so the image
# isn't changed. It starts with multi-user.target and runs even when the desktop
# never comes up. What it finds goes to the serial port, one line each:
#
#     BOOT-CHECK: name=value
#
# The last line is the verdict, PASS or FAIL with the reasons. Then the VM turns
# itself off.
#
# A login service that runs proves little. On 1 November 2026 KDE's was active,
# had a session open and never restarted, and the screen stayed black:
# kwin_wayland, which draws everything, had died on a missing symbol. So this
# looks for the programs behind the screen, twice, to see that they stay.
set -u

path=${BOOT_PATH:-login}           # login: a computer that is set up. wizard: a fresh install.
limit=${GRAPHICAL_LIMIT:-120}      # seconds to wait for graphical.target; a good start needs about 30
settle=${SETTLE:-30}               # then this long before the first look; a crash needs time to show
again=${AGAIN:-20}                 # and this long before the second
serial=${SERIAL:-/dev/ttyS0}
data=${DATA_DISK:-/dev/disk/by-id/virtio-bootcheck}
found=${FOUND:-/run/monolith-boot-check}
os_release=${OS_RELEASE:-/usr/lib/os-release}
mkdir -p "$found"

# Who shows the first screen: the user it runs as, the program that draws and
# the program that is the login screen or KDE's first-run wizard.
case $(sed -n 's/^VARIANT_ID=//p' "$os_release" | tr -d '"') in
  cosmic*) user=cosmic-greeter compositor=cosmic-comp screen=cosmic-greeter ;;
  *) user=plasmalogin compositor=kwin_wayland screen=plasma-login-greeter ;;
esac
if [ "$path" = wizard ]; then user=plasma-setup screen=plasma-setup; fi

say() {
  echo "$1" >>"$found/signals.txt"
  echo "BOOT-CHECK: $1" >>"$serial"
}
# Nothing may hang here: a broken system is what this is looking for.
run() { timeout 20 "$@" 2>/dev/null; }
save() { timeout 60 "${@:2}" >"$found/$1" 2>&1; }
uptime_s() { cut -d. -f1 /proc/uptime; }
list() { paste -sd, -; }
# The process IDs of one of the user's programs. The kernel cuts names at 15.
pids() { run pgrep -u "$user" -x "${1:0:15}" | sort -n | list; }

say "path=$path"
say "kernel=$(uname -r)"

SECONDS=0
until [ "$(run systemctl is-active graphical.target)" = active ] || ((SECONDS >= limit)); do
  sleep 2
done
graphical=$(run systemctl is-active graphical.target)
say "graphical_target=${graphical:-unknown}"
say "up_after=$(uptime_s)"

sleep "$settle"
compositor_before=$(pids "$compositor") screen_before=$(pids "$screen")
sleep "$again"
compositor_after=$(pids "$compositor") screen_after=$(pids "$screen")
say "$compositor=${compositor_before:-none}/${compositor_after:-none}"
say "$screen=${screen_before:-none}/${screen_after:-none}"

manager=$(run systemctl show -P ActiveState display-manager.service)
restarts=$(run systemctl show -P NRestarts display-manager.service)
say "display_manager=${manager:-unknown}, restarts=${restarts:-unknown}"

# A user's own service manager counts as a session of class "manager".
session=no
for id in $(run loginctl list-sessions --no-legend | awk '{print $1}'); do
  [ "$(run loginctl show-session "$id" -P Name)" = "$user" ] || continue
  case $(run loginctl show-session "$id" -P Class) in manager*) ;; *) session=yes ;; esac
done
say "session_of_$user=$session"

boot=$(tr -d - </proc/sys/kernel/random/boot_id)
crashed=$(run coredumpctl list -F COREDUMP_EXE "_BOOT_ID=$boot" | sed 's|.*/||' | sort -u)
say "crashed=$(echo "${crashed:-none}" | list)"
units=$(run systemctl list-units --failed --no-legend --plain | awk '{print $1}')
say "failed_units=$(echo "${units:-none}" | list)"

save journal.txt journalctl -b --no-pager
save units.txt systemctl list-units --all --no-pager
save processes.txt ps -eo pid,user,etimes,args
save crashes.txt coredumpctl info --no-pager

reasons=()
stays() { # PROGRAM BEFORE AFTER
  if [ -z "$2$3" ]; then
    reasons+=("$1 is not running")
  elif [ "$2" != "$3" ]; then
    reasons+=("$1 does not keep running")
  fi
}
[ "$graphical" = active ] || reasons+=("graphical.target is ${graphical:-unknown}")
[ "$manager" = active ] || reasons+=("the login service is ${manager:-unknown}")
[ "$restarts" = 0 ] || reasons+=("the login service restarted (${restarts:-unknown})")
[ "$session" = yes ] || reasons+=("$user has no session")
stays "$compositor" "$compositor_before" "$compositor_after"
stays "$screen" "$screen_before" "$screen_after"
for program in $crashed; do
  case $program in "$compositor" | "$screen") reasons+=("$program crashed") ;; esac
done
verdict=PASS
((${#reasons[@]} == 0)) || verdict="FAIL $(printf '%s; ' "${reasons[@]}" | sed 's/; $//')"

say "phase=end" # boot-check.sh takes its last picture now
sleep 8

# The files leave through the VM's second disk, as a tar stream. The verdict
# goes in too, in case the serial port loses a line.
echo "verdict=$verdict" >>"$found/signals.txt"
if [ -e "$data" ]; then tar -C "$found" -cf "$data" . 2>/dev/null; sync; fi
echo "BOOT-CHECK: verdict=$verdict" >>"$serial"
systemctl --no-block poweroff
