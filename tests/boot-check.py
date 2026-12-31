#!/usr/bin/env python3
"""The boot check, with stand-ins for everything it can't have here.

boot-check.sh runs on GitHub's runner: it pulls a build, installs it to a disk
file and starts that in QEMU. boot-check-guest.sh runs inside the VM and says
whether the login screen came up. No VM is started here. podman, QEMU, systemctl
and the others are stand-ins that answer the way the real ones did on
31 December 2026, when both were tried on GitHub with the build of 1 November
that never reached its login screen, the fixed one and all four editions.

    python3 tests/boot-check.py
"""

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / ".github/workflows/boot-check.sh"
GUEST = ROOT / ".github/workflows/boot-check-guest.sh"
DIGEST = "sha256:" + "a5" * 32
# Real programs the scripts may use. Nothing else of this computer is on PATH.
BASICS = ("awk base64 bash cat cp cut dirname grep head mkdir mv paste python3 rm sed sort tail tar tee touch tr "
          "truncate uname").split()

# What the stand-ins answer is in the JSON file $FAKE, and so is what they were asked.
STATE = r'''#!PYTHON
import fcntl, json, os, sys


def change(what):
    """Let WHAT look at the state and change it, one process at a time."""
    with open(os.environ["FAKE"], "r+") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        state = json.load(file)
        answer = what(state)
        file.seek(0)
        file.truncate()
        json.dump(state, file)
    return answer
'''

# One program under many names.
STAND_IN = STATE + r'''

name, argv = os.path.basename(sys.argv[0]), sys.argv[1:]
state = change(lambda state: state["calls"].append([name, *argv]) or dict(state))


def answer(text="", code=0):
    if text:
        print(text)
    sys.exit(code)


if name == "timeout":
    argv = argv[1:]
    os.execvp(argv[0], argv)
elif name == "sudo":
    if argv[0] == "tee":  # a rule for udev
        sys.stdin.read()
        answer()
    os.execvp(argv[0], argv)
elif name in ("udevadm", "apt-get", "sync", "journalctl", "ps"):
    pass
elif name == "losetup":
    answer("" if "-d" in argv else "/dev/loop7")

# On the runner.
elif name == "podman":
    if argv[0] == "pull":
        answer("", state["pull"])
    left = change(lambda state: state["install"].pop(0))
    answer("Installation complete!" if left == 0 else "error: Installing to disk", left)

# In the VM.
elif name == "systemctl":
    if argv[0] == "is-active":
        answer(state["graphical"], 0 if state["graphical"] == "active" else 3)
    if argv[:2] == ["show", "-P"]:
        answer(state[argv[2]])
    if "--failed" in argv:
        answer("\n".join(unit + " loaded failed failed Something" for unit in state["failed"]))
elif name == "loginctl":
    if argv[0] == "list-sessions":
        answer("\n".join(f"{number:>3} 966 {user} seat0 1915 {kind} tty1 no -"
                         for number, (user, kind) in enumerate(state["sessions"])))
    answer(state["sessions"][int(argv[1])][{"Name": 0, "Class": 1}[argv[3]]])
elif name == "pgrep":
    # Like the real one: -x compares with the kernel's name for a process, which ends after 15 characters.
    user, wanted = argv[argv.index("-u") + 1], argv[argv.index("-x") + 1]

    def look(state):
        turn = state["looked"][wanted] = state["looked"].get(wanted, -1) + 1
        return state["processes"][min(turn, len(state["processes"]) - 1)]
    found = [str(pid) for owner, program, pid in change(look) if owner == user and program[:15] == wanted]
    answer("\n".join(found), 0 if found else 1)
elif name == "coredumpctl":
    if "COREDUMP_EXE" in argv:
        answer("\n".join(state["crashed"]), 0 if state["crashed"] else 1)
else:
    sys.exit(f"no stand-in for {name}")
'''

# A VM that says what the test wants it to say.
QEMU = STATE + r'''
import io, pathlib, socket, tarfile, threading, time

argv = sys.argv[1:]


def started(state):
    state["starts"].append({"argv": argv, "folder": os.getcwd()})
    return state["vm"][min(len(state["starts"]), len(state["vm"])) - 1]


plan = change(started)
if plan.get("dies"):
    sys.exit("qemu-system-x86_64: failed to initialize kvm: No such device")

serial = open(next(word[5:] for word in argv if word.startswith("file:")), "a")
door = socket.socket(socket.AF_UNIX)
door.bind("qmp.sock")
door.listen()
pictures = threading.Event()


def say(line):
    serial.write(line + "\r\n")
    serial.flush()


def monitor():
    while True:
        connection, _ = door.accept()
        lines = connection.makefile("rw")

        def send(reply):
            lines.write(json.dumps(reply) + "\n")
            lines.flush()
        send({"QMP": {"version": {}, "capabilities": []}})
        for line in lines:
            command = json.loads(line)
            if command["execute"] == "screendump":
                if plan.get("no picture"):
                    send({"error": {"class": "GenericError", "desc": "no surface"}})
                    continue
                name = command["arguments"]["filename"]
                count = plan.get("colors", 59142)
                pixels = b"".join(number.to_bytes(3, "big") for number in range(count))
                pathlib.Path(name).write_bytes(b"P6\n%d 1\n255\n" % count + pixels)
                send({"event": "SOMETHING_ELSE"})
                if name.endswith(".ppm"):
                    pictures.set()
            send({"return": {}})


threading.Thread(target=monitor, daemon=True).start()
say("[    0.000000] Linux version 7.4.0-5.cachyos1.fc45.x86_64")
if plan.get("begins"):
    say("BOOT-CHECK: path=login")
if "verdict" in plan:
    say("BOOT-CHECK: phase=end")
    if not plan.get("no picture"):
        pictures.wait(10)
    if not plan.get("disk loses it"):
        with tarfile.open("data.img", "w") as tar:
            text = ("verdict=" + plan["verdict"] + "\n").encode()
            entry = tarfile.TarInfo("signals.txt")
            entry.size = len(text)
            tar.addfile(entry, io.BytesIO(text))
    if not plan.get("serial loses it"):
        say("BOOT-CHECK: verdict=" + plan.get("serial says", plan["verdict"]))
if plan.get("hangs"):
    time.sleep(60)
'''


class Computer:
    """A folder with the stand-ins, their state and room for what a script writes."""

    def __init__(self, test, **state):
        self.folder = Path(tempfile.mkdtemp(prefix="boot-check-test-"))
        test.addCleanup(shutil.rmtree, self.folder, True)
        programs = self.folder / "bin"
        programs.mkdir()
        for name in BASICS:
            (programs / name).symlink_to(shutil.which(name))
        (programs / "stand-in").write_text(STAND_IN.replace("PYTHON", sys.executable))
        (programs / "qemu-system-x86_64").write_text(QEMU.replace("PYTHON", sys.executable))
        (programs / "sleep").write_text(f"#!{shutil.which('bash')}\nexec {shutil.which('sleep')} 0.02\n")
        for name in ("stand-in", "qemu-system-x86_64", "sleep"):
            (programs / name).chmod(0o755)
        for name in ("apt-get coredumpctl journalctl loginctl losetup pgrep podman ps sudo sync systemctl timeout "
                     "udevadm").split():
            (programs / name).symlink_to("stand-in")
        self.state_file = self.folder / "state.json"
        self.state_file.write_text(json.dumps({"calls": [], "starts": [], "looked": {}, **state}))
        self.environment = {"PATH": str(programs), "FAKE": str(self.state_file), "TMPDIR": str(self.folder)}

    @property
    def state(self):
        return json.loads(self.state_file.read_text())

    def calls(self, name):
        return [call[1:] for call in self.state["calls"] if call[0] == name]

    def run(self, *command, **environment):
        # The scripts' own folder has to stay as it is, so they get one to work in.
        return subprocess.run([str(word) for word in command], cwd=self.folder, text=True, capture_output=True,
                              env={**self.environment, **environment}, timeout=60)


KDE = [["plasmalogin", "kwin_wayland", 2395], ["plasmalogin", "plasma-login-greeter", 2768]]
WIZARD = [["plasma-setup", "kwin_wayland", 2446], ["plasma-setup", "plasma-setup", 3566]]
COSMIC = [["cosmic-greeter", "cosmic-comp", 2022], ["cosmic-greeter", "cosmic-greeter", 2737],
          # Its helper runs as root and is no login screen.
          ["root", "cosmic-greeter-daemon", 1800]]


class Guest(unittest.TestCase):
    """What the part inside the VM makes of a system."""

    def look(self, *processes, variant="kde", path="login", **state):
        """Run it on a system and return its verdict. PROCESSES are what each of its two looks finds."""
        user = processes[0][0][0] if processes and processes[0] else "plasmalogin"
        computer = Computer(self, processes=list(processes) or [KDE], **{
            "graphical": "active", "ActiveState": "active", "NRestarts": "0", "crashed": [],
            "failed": ["efi.automount", "system-flatpak-setup.service"],
            "sessions": [[user, "manager-early"], [user, "greeter"]], **state})
        (computer.folder / "os-release").write_text(f'NAME="Monolith"\nVARIANT="X"\nVARIANT_ID="{variant}"\n')
        (computer.folder / "disk").touch()
        self.done = computer.run("bash", GUEST, BOOT_PATH=path, SERIAL=str(computer.folder / "serial"),
                                 DATA_DISK=str(computer.folder / "disk"), FOUND=str(computer.folder / "found"),
                                 OS_RELEASE=str(computer.folder / "os-release"), GRAPHICAL_LIMIT="1")
        self.assertEqual((self.done.returncode, self.done.stderr), (0, ""))
        self.computer = computer
        self.lines = (computer.folder / "serial").read_text().splitlines()
        # The verdict is the last thing it says, and then the VM goes off.
        self.assertTrue(self.lines[-1].startswith("BOOT-CHECK: verdict="), self.lines)
        self.assertEqual(computer.calls("systemctl")[-1], ["--no-block", "poweroff"])
        return self.lines[-1].removeprefix("BOOT-CHECK: verdict=")

    def test_each_first_screen_passes(self):
        self.assertEqual(self.look(KDE), "PASS")
        self.assertEqual(self.look(COSMIC, variant="cosmic"), "PASS")
        self.assertEqual(self.look(WIZARD, path="wizard", sessions=[["plasma-setup", "user"]]), "PASS")

    def test_the_build_of_1_november_fails(self):
        # Everything systemd says about it is fine. The programs are what's missing.
        verdict = self.look([], crashed=["/usr/libexec/plasma-login-greeter", "/usr/bin/plasma-login-wallpaper"])
        self.assertEqual(verdict, "FAIL kwin_wayland is not running; plasma-login-greeter is not running; "
                                  "plasma-login-greeter crashed")

    def test_its_first_run_wizard_fails_too(self):
        # The login service gave up on the wizard and went on to the login screen, which is just as black.
        verdict = self.look([], path="wizard", sessions=[["plasmalogin", "greeter"]],
                            crashed=["/usr/libexec/plasma-setup", "/usr/bin/plasmashell"])
        self.assertEqual(verdict, "FAIL plasma-setup has no session; kwin_wayland is not running; "
                                  "plasma-setup is not running; plasma-setup crashed")

    def test_a_program_that_is_started_again_and_again_fails(self):
        again = [["plasmalogin", "kwin_wayland", 2395], ["plasmalogin", "plasma-login-greeter", 3001]]
        self.assertEqual(self.look(KDE, again), "FAIL plasma-login-greeter does not keep running")
        self.assertEqual(self.look(KDE, KDE[:1]), "FAIL plasma-login-greeter does not keep running")
        self.assertEqual(self.look([COSMIC[1]], COSMIC, variant="cosmic"), "FAIL cosmic-comp does not keep running")

    def test_somebody_elses_program_is_no_login_screen(self):
        self.assertEqual(self.look([["max", "kwin_wayland", 1], ["max", "plasma-login-greeter", 2]],
                                   sessions=[["plasmalogin", "greeter"]]),
                         "FAIL kwin_wayland is not running; plasma-login-greeter is not running")
        self.assertEqual(self.look(COSMIC[2:], variant="cosmic", sessions=[["cosmic-greeter", "greeter"]]),
                         "FAIL cosmic-comp is not running; cosmic-greeter is not running")

    def test_the_login_service_has_to_run_and_stay(self):
        self.assertEqual(self.look(KDE, ActiveState="failed"), "FAIL the login service is failed")
        self.assertEqual(self.look(KDE, NRestarts="2"), "FAIL the login service restarted (2)")

    def test_the_login_screen_needs_a_session(self):
        # The user's own service manager doesn't count as one.
        for sessions in ([], [["plasmalogin", "manager-early"]], [["max", "user"]]):
            self.assertEqual(self.look(KDE, sessions=sessions), "FAIL plasmalogin has no session")

    def test_a_system_that_never_gets_there_fails_in_time(self):
        self.assertEqual(self.look(KDE, graphical="inactive"), "FAIL graphical.target is inactive")

    def test_other_crashes_and_failed_services_are_only_written_down(self):
        self.assertEqual(self.look(KDE, crashed=["/usr/bin/kdeconnectd"], failed=["thermald.service"]), "PASS")
        self.assertIn("BOOT-CHECK: crashed=kdeconnectd", self.lines)
        self.assertIn("BOOT-CHECK: failed_units=thermald.service", self.lines)

    def test_the_logs_leave_through_the_second_disk(self):
        self.look(KDE)
        listing = subprocess.run(["tar", "-tf", self.computer.folder / "disk"], capture_output=True, text=True)
        self.assertEqual(sorted(listing.stdout.split()), ["./", "./crashes.txt", "./journal.txt", "./processes.txt",
                                                          "./signals.txt", "./units.txt"])
        self.assertIn("verdict=PASS", (self.computer.folder / "found/signals.txt").read_text())


class Host(unittest.TestCase):
    """What the part on GitHub's runner makes of a VM."""

    def check(self, *vm, edition="kde", digest=DIGEST, limit="20", **state):
        """Run it with VMs that behave as planned, one plan for each start; the last goes on for all later ones."""
        computer = Computer(self, **{"pull": 0, "install": [0, 0], "vm": list(vm) or [{"verdict": "PASS"}], **state})
        firmware = computer.folder / "ovmf"
        firmware.mkdir()
        for name in ("OVMF_CODE_4M.fd", "OVMF_VARS_4M.fd"):
            (firmware / name).touch()
        if state.get("kvm", True):
            (computer.folder / "kvm").touch()
        done = computer.run("bash", HOST, edition, digest, BOOT_CHECK_WORK=str(computer.folder / "work"),
                            BOOT_CHECK_OUT=str(computer.folder / "out"), BOOT_CHECK_OVMF=str(firmware),
                            BOOT_CHECK_KVM=str(computer.folder / "kvm"), BOOT_CHECK_LIMIT=limit,
                            GITHUB_OUTPUT=str(computer.folder / "output"))
        self.computer = computer
        self.printed = done.stdout + done.stderr
        output = computer.folder / "output"
        self.output = output.read_text() if output.exists() else ""
        self.starts = computer.state["starts"]
        return done.returncode

    def assert_refused(self, code, reason):
        self.assertEqual(code, 1, self.printed)
        self.assertEqual(self.output, "")
        errors = [line for line in self.printed.splitlines() if line.startswith("::error::")]
        self.assertEqual(len(errors), 1, self.printed)
        self.assertIn(reason, errors[0])

    def credentials(self, start):
        found = {}
        for word in start["argv"]:
            if word.startswith("type=11,value=io.systemd.credential.binary:"):
                name, _, value = word.split(":", 1)[1].partition("=")
                found[name] = base64.b64decode(value).decode()
        return found

    def test_a_good_build_hands_its_digest_on(self):
        self.assertEqual((self.check(), self.output), (0, f"kde={DIGEST}\n"))
        self.assertNotIn("::warning::", self.printed)
        # Pulled by its digest, then installed by the image's own bootc.
        pull, run = self.computer.calls("podman")
        image = f"ghcr.io/monolithlinux/kde@{DIGEST}"
        self.assertEqual((pull[0], pull[-1]), ("pull", image))
        self.assertEqual(run[run.index(image) + 1:run.index(image) + 4], ["bootc", "install", "to-disk"])

    def test_kde_is_started_twice_and_cosmic_once(self):
        for edition, paths in (("kde", ["login", "wizard"]), ("kde-nvidia", ["login", "wizard"]),
                               ("cosmic", ["login"]), ("cosmic-nvidia", ["login"])):
            with self.subTest(edition=edition):
                self.assertEqual(self.check(edition=edition), 0)
                self.assertEqual(self.output, f"{edition}={DIGEST}\n")
                self.assertEqual([Path(start["folder"]).name for start in self.starts], [f"{p}-1" for p in paths])

    def test_the_check_goes_in_without_changing_the_image(self):
        self.check()
        login, wizard = (self.credentials(start) for start in self.starts)
        for credentials, path in ((login, "login"), (wizard, "wizard")):
            self.assertEqual(credentials["monolith.boot-check"], GUEST.read_text())
            self.assertIn(f"Environment=BOOT_PATH={path}\n", credentials["systemd.extra-unit.monolith-boot-check.service"])
            self.assertIn("Wants=monolith-boot-check.service",
                          credentials["systemd.unit-dropin.multi-user.target~boot-check"])
        # Only a computer that is set up has the file that keeps the wizard away.
        self.assertEqual(login["tmpfiles.extra"], "f /etc/plasma-setup-done\n")
        self.assertNotIn("tmpfiles.extra", wizard)
        for start in self.starts:
            words = " ".join(start["argv"])
            for needed in ("accel=kvm", "-nic none", "snapshot=on", "OVMF_CODE_4M.fd"):
                self.assertIn(needed, words)

    def test_a_build_that_fails_twice_is_refused(self):
        code = self.check({"verdict": "FAIL kwin_wayland is not running; plasma-login-greeter is not running"})
        self.assert_refused(code, "kde doesn't start. Login screen: kwin_wayland is not running; "
                                  "plasma-login-greeter is not running.")
        # The wizard isn't tried any more.
        self.assertEqual([Path(start["folder"]).name for start in self.starts], ["login-1", "login-2"])
        self.assertTrue((self.computer.folder / "out/login-2/screen.png").exists())

    def test_a_broken_wizard_is_refused(self):
        code = self.check({"verdict": "PASS"}, {"verdict": "FAIL plasma-setup is not running"})
        self.assert_refused(code, "kde doesn't start. First-run wizard: plasma-setup is not running.")

    def test_a_start_that_fails_once_is_a_warning(self):
        code = self.check({"verdict": "FAIL kwin_wayland does not keep running"}, {"verdict": "PASS"}, edition="cosmic")
        self.assertEqual((code, self.output), (0, f"cosmic={DIGEST}\n"))
        self.assertIn("::warning::cosmic only came up at the second try. Login screen, first try: "
                      "kwin_wayland does not keep running.", self.printed)

    def test_a_black_screen_is_refused_whatever_runs_behind_it(self):
        self.assert_refused(self.check({"verdict": "PASS", "colors": 2}), "Login screen: the screen is empty.")
        # Text on a console isn't a login screen either.
        self.assert_refused(self.check({"verdict": "PASS", "colors": 16}), "Login screen: the screen is empty.")

    def test_without_a_picture_nobody_knows(self):
        self.assert_refused(self.check({"verdict": "PASS", "no picture": True}), "there is no picture of the screen")

    def test_a_vm_that_hangs_is_stopped(self):
        code = self.check({"hangs": True}, limit="2")
        self.assert_refused(code, "it never got as far as the check, the VM was still going after 2 seconds")
        self.assertIn("Linux version 7.4.0", self.printed)

    def test_a_vm_that_stays_on_after_its_verdict_counts(self):
        self.assertEqual(self.check({"verdict": "PASS", "hangs": True}, edition="cosmic", limit="3"), 0)

    def test_a_vm_that_does_not_start_is_refused(self):
        code = self.check({"dies": True})
        self.assert_refused(code, "it never got as far as the check, QEMU ended with 1")
        self.assertIn("failed to initialize kvm", self.printed)

    def test_a_verdict_the_serial_port_lost_is_read_from_the_disk(self):
        self.assertEqual(self.check({"verdict": "PASS", "serial loses it": True}), 0)
        self.assert_refused(self.check({"verdict": "FAIL cosmic-comp crashed", "serial loses it": True},
                                       edition="cosmic"), "cosmic-comp crashed")

    def test_a_verdict_the_disk_lost_is_read_from_the_serial_port(self):
        self.assertEqual(self.check({"verdict": "PASS", "disk loses it": True}), 0)
        self.assert_refused(self.check({"verdict": "FAIL cosmic-comp crashed", "disk loses it": True},
                                       edition="cosmic"), "cosmic-comp crashed")

    def test_a_kernel_message_inside_the_verdict_does_no_harm(self):
        said = "PA[   92.104] usb 1-1: new high-speed USB device number 2"
        self.assertEqual(self.check({"verdict": "PASS", "serial says": said}), 0)
        self.assertNotIn("::warning::", self.printed)

    def test_a_check_that_does_not_finish_is_refused(self):
        code = self.check({"begins": True, "hangs": True}, limit="2")
        self.assert_refused(code, "Login screen: the check in the VM didn't finish, "
                                  "the VM was still going after 2 seconds.")

    def test_an_install_gets_two_tries(self):
        self.assertEqual(self.check(install=[1, 0]), 0)
        self.assertIn(["-d", "/dev/loop7"], self.computer.calls("losetup"))
        self.assert_refused(self.check(install=[1, 1]), f"bootc could not install ghcr.io/monolithlinux/kde@{DIGEST}")
        self.assertEqual(self.starts, [])

    def test_an_image_that_cannot_be_pulled_is_refused(self):
        self.assert_refused(self.check(pull=125), f"Could not pull ghcr.io/monolithlinux/kde@{DIGEST}.")

    def test_a_runner_without_kvm_says_so(self):
        self.assert_refused(self.check(kvm=False), "has no usable")
        self.assertEqual(self.computer.calls("podman"), [])

    def test_a_build_that_did_not_finish_has_nothing_to_start(self):
        self.assertEqual((self.check(digest=""), self.output), (0, ""))
        self.assertIn("The build of kde didn't finish", self.printed)
        self.assertEqual(self.computer.state["calls"], [])


if __name__ == "__main__":
    unittest.main()
