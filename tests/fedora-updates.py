#!/usr/bin/env python3
"""wait-for-fedora-updates.py and check-fedora-updates.py, with stand-ins for dnf5 and rpm.

The stand-in dnf5 plays Fedora's mirrors. A test says what each draw gives
(today's list of updates, yesterday's, a failure), and the stand-in puts that
list where dnf keeps a repository's list, with Fedora's mirror list beside
it. The stand-in rpm prints a made-up `rpm -qa` list.

    python3 tests/fedora-updates.py
"""

import ast
import hashlib
import importlib.machinery
import os
import re
import subprocess
import sys
import tempfile
import time
import types
import unittest

sys.dont_write_bytecode = True

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WAIT = os.path.join(REPO, "files/scripts/wait-for-fedora-updates.py")
CHECK = os.path.join(REPO, "files/scripts/check-fedora-updates.py")


def read(path, mode="r"):
    with open(path, mode) as f:
        return f.read()


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(data, bytes) else "w") as f:
        f.write(data)


def load(path):
    """A build script as a module, to read its settings."""
    loader = importlib.machinery.SourceFileLoader(os.path.basename(path)[:-3].replace("-", "_"), path)
    module = types.ModuleType(loader.name)
    loader.exec_module(module)
    return module


def repomd(revision):
    """The top file of a list of updates. Fedora numbers each list by the second it was made."""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<repomd xmlns="http://linux.duke.edu/metadata/repo">\n'
            f"  <revision>{revision}</revision>\n  <data type=\"primary\">\n"
            f'    <location href="repodata/{revision}-primary.xml.zck"/>\n  </data>\n</repomd>\n').encode()


LISTS = {"today": repomd(1797035329), "yesterday": repomd(1796948929), "older": repomd(1796862529)}
MADE = {"today": "made 2026-12-12 00:28 UTC", "yesterday": "made 2026-12-11 00:28 UTC",
        "older": "made 2026-12-10 00:28 UTC"}


def named(day):
    """A list as check-fedora-updates.py names it."""
    return f"{MADE[day]}, checksum {hashlib.sha256(LISTS[day]).hexdigest()[:12]}"


def hashes(data, indent):
    return "".join(f'{indent}<hash type="{kind}">{hashlib.new(kind, data, usedforsecurity=False).hexdigest()}</hash>\n'
                   for kind in ("md5", "sha1", "sha256", "sha512"))


def mirror_list(current, older=()):
    """Fedora's mirror list as dnf keeps it: the current list first, then the older ones it still accepts."""
    text = ('<?xml version="1.0" encoding="utf-8"?>\n<metalink version="3.0" xmlns="http://www.metalinker.org/" '
            'type="dynamic" generator="mirrormanager" xmlns:mm0="http://fedorahosted.org/mirrormanager">\n'
            ' <files>\n  <file name="repomd.xml">\n   <mm0:timestamp>1797038497</mm0:timestamp>\n'
            "   <size>7051</size>\n   <verification>\n" + hashes(LISTS[current], "    ") + "   </verification>\n")
    if older:
        text += "   <mm0:alternates>\n"
        for day in older:
            text += ("    <mm0:alternate>\n      <mm0:timestamp>1796952573</mm0:timestamp>\n      <size>7051</size>\n"
                     "      <verification>\n" + hashes(LISTS[day], "       ") +
                     "      </verification>\n    </mm0:alternate>\n")
        text += "   </mm0:alternates>\n"
    return text + ('   <resources maxconnections="1">\n    <url protocol="https" type="https" location="US" '
                   'preference="100">https://mirror.example/updates/45/Everything/x86_64/repodata/repomd.xml</url>\n'
                   "   </resources>\n  </file>\n </files>\n</metalink>\n")


# What Fedora's mirror list says on a day. "nohash" is today's without a sha256 for the current list.
MIRROR_LISTS = {"today": mirror_list("today", ["yesterday", "older"]), "yesterday": mirror_list("yesterday", ["older"])}
MIRROR_LISTS["nohash"] = re.sub(r'\n *<hash type="sha256">[0-9a-f]+</hash>', "", MIRROR_LISTS["today"], count=1)

FOLDER = "updates-0123456789abcdef"

# One line of the plan per call, the last one again and again: "LIST [MIRROR LIST]", "fail", "fail-quietly" or
# "nothing". LIST is the day whose list this draw gives; MIRROR LIST the day of the mirror list that comes with it
# (today's unless it says otherwise), or "none".
FAKE_DNF = """#!{python}
import os, shutil, sys
with open(os.environ["DNF_CALLS"], "a") as calls:
    calls.write(" ".join(sys.argv[1:]) + "\\n")
with open(os.environ["DNF_PLAN"]) as plan:
    steps = [step for step in plan.read().split("\\n") if step]
if len(steps) > 1:
    with open(os.environ["DNF_PLAN"], "w") as plan:
        plan.write("\\n".join(steps[1:]) + "\\n")
day, _, mirror_list = steps[0].partition(" ")
if day == "fail":
    print("Updating and loading repositories:", file=sys.stderr)
    print('Failed to download metadata (metalink: "https://mirrors.fedoraproject.org/metalink?repo=updates-released-'
          'f45&arch=x86_64") for repository "updates": Status code: 503', file=sys.stderr)
    sys.exit(1)
if day == "fail-quietly":
    sys.exit(3)
if day != "nothing":
    folder = os.path.join(os.environ["DNF_CACHE"], "{folder}")
    os.makedirs(os.path.join(folder, "repodata"), exist_ok=True)
    shutil.copy(os.path.join(os.environ["DNF_LISTS"], day + ".repomd.xml"), os.path.join(folder, "repodata/repomd.xml"))
    if mirror_list == "none":
        if os.path.exists(os.path.join(folder, "metalink.xml")):
            os.remove(os.path.join(folder, "metalink.xml"))
    else:
        shutil.copy(os.path.join(os.environ["DNF_LISTS"], (mirror_list or "today") + ".metalink.xml"),
                    os.path.join(folder, "metalink.xml"))
print("Updating and loading repositories:")
print("Repositories loaded.")
print("Metadata cache created.")
"""

FAKE_RPM = """#!{python}
import os, sys
with open(os.environ["RPM_CALLS"], "a") as calls:
    calls.write(" ".join(sys.argv[1:]) + "\\n")
if os.environ.get("RPM_FAILS"):
    print("error: cannot open Packages database", file=sys.stderr)
    sys.exit(1)
with open(os.environ["RPM_LIST"]) as packages:
    sys.stdout.write(packages.read())
"""

FEDORA = "Fedora Project"
# name.arch: (epoch:version-release, vendor), as the image has them right after the first upgrade.
IMAGE = {
    "glibc.x86_64": ("0:2.44-3.fc45", FEDORA),
    "glib2.x86_64": ("0:2.90.1-1.fc45", FEDORA),
    "dbus-libs.x86_64": ("1:1.16.4-2.fc45", FEDORA),
    "kf6-kcoreaddons.x86_64": ("0:6.32.0-1.fc45", FEDORA),
    "breeze-icon-theme.noarch": ("0:6.32.0-1.fc45", FEDORA),
    "kate.x86_64": ("0:26.08.3-1.fc45", FEDORA),
    "libva.x86_64": ("0:2.24.1-2.fc45", FEDORA),
    "mesa-dri-drivers.x86_64": ("0:26.2.7-1.fc45", FEDORA),
    "noopenh264.x86_64": ("0:2.6.0-5.fc45", FEDORA),
    "brave-origin-nightly.x86_64": ("0:1.102.46-1", "Brave Software, Inc."),
}
FEDORAS = 9
# rpm lists the keys it trusts as packages, all under one name.
KEYS = [("gpg-pubkey.(none)", "0:4f50a6114cd5c6976a7f1179655a4b02f577861e-6888bc98", "(none)"),
        ("gpg-pubkey.(none)", "0:0c5d0f470484ae2fc40a9b6597f3008993e8909b-66d42b2c", "(none)")]


def image(changes=None, without=(), extra=()):
    """`rpm -qa` rows: IMAGE with CHANGES ({name.arch: version or (version, vendor)}), WITHOUT some, plus EXTRA rows."""
    rows = []
    for name, (version, vendor) in IMAGE.items():
        if name in without:
            continue
        change = (changes or {}).get(name)
        if isinstance(change, str):
            version = change
        elif change:
            version, vendor = change
        rows.append((name, version, vendor))
    return rows + KEYS + list(extra)


def lines(rows):
    return "".join(f"{name}\t{version}\t{vendor}\n" for name, version, vendor in rows)


class Build:
    """A made-up build: its root folder, stand-ins for dnf5 and rpm, and what they were asked."""

    def __init__(self, case):
        folder = tempfile.TemporaryDirectory()
        case.addCleanup(folder.cleanup)
        self.root = os.path.join(folder.name, "root")
        self.cache = os.path.join(self.root, "var/cache/libdnf5")
        self.notes = os.path.join(self.root, "var/lib/monolith-build")
        os.makedirs(self.cache)
        os.makedirs(os.path.join(self.root, "var/lib"))
        self.empty = os.path.join(folder.name, "empty")
        os.mkdir(self.empty)
        programs, lists = os.path.join(folder.name, "bin"), os.path.join(folder.name, "lists")
        for day, data in LISTS.items():
            write(os.path.join(lists, day + ".repomd.xml"), data)
        for day, text in MIRROR_LISTS.items():
            write(os.path.join(lists, day + ".metalink.xml"), text)
        for name, text in (("dnf5", FAKE_DNF), ("rpm", FAKE_RPM)):
            write(os.path.join(programs, name), text.replace("{python}", sys.executable).replace("{folder}", FOLDER))
            os.chmod(os.path.join(programs, name), 0o755)
        # The stand-ins are the only programs there are. The clock is not UTC, as on a developer's computer.
        self.env = {"PATH": programs, "TZ": "America/Chicago", "DNF_CACHE": self.cache, "DNF_LISTS": lists,
                    "DNF_CALLS": os.path.join(folder.name, "dnf-calls"), "DNF_PLAN": os.path.join(folder.name, "plan"),
                    "RPM_CALLS": os.path.join(folder.name, "rpm-calls"), "RPM_LIST": os.path.join(folder.name, "rpm")}
        self.draws("today")
        self.rpm_lists(image())

    def draws(self, *plan):
        """What dnf gets each time it fetches the list."""
        write(self.env["DNF_PLAN"], "\n".join(plan) + "\n")

    def dnf_has(self, day, folder=FOLDER, mirror_list="today"):
        """Put a day's list where dnf keeps it, as a dnf step of the build would."""
        write(os.path.join(self.cache, folder, "repodata/repomd.xml"), LISTS[day])
        write(os.path.join(self.cache, folder, "metalink.xml"), MIRROR_LISTS[mirror_list])
        return os.path.join(self.cache, folder, "repodata/repomd.xml")

    def rpm_lists(self, rows):
        write(self.env["RPM_LIST"], rows if isinstance(rows, str) else lines(rows))

    def calls(self, program):
        path = self.env["DNF_CALLS" if program == "dnf5" else "RPM_CALLS"]
        return read(path).splitlines() if os.path.exists(path) else []

    def run(self, script, *args, **env):
        return subprocess.run([sys.executable, "-B", script, *args], capture_output=True, text=True,
                              env={**self.env, **env})

    def wait(self, *args, **env):
        # Without the pause between tries, unless a test asks for one: a script that never finds the current
        # list should fail its tests, not hold them up for ten minutes each.
        return self.run(WAIT, "--root", self.root, "--pause", "0", *args, **env)

    def note(self, **env):
        return self.run(CHECK, "--note", "--root", self.root, **env)

    def check(self, **env):
        return self.run(CHECK, "--root", self.root, **env)

    def noted(self):
        return sorted(os.listdir(self.notes)) if os.path.isdir(self.notes) else None


ANOTHER = "and Fedora's mirror list names another one as current"


class Waiting(unittest.TestCase):
    def setUp(self):
        self.build = Build(self)

    def test_the_current_list_at_the_first_draw(self):
        ran = self.build.wait()
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        self.assertEqual(ran.stdout, f"Fedora's updates: dnf has the current list {MADE['today']}.\n")
        self.assertEqual(len(self.build.calls("dnf5")), 1)

    def test_what_it_asks_dnf_for(self):
        # Fedora's updates only, from a mirror and not from what dnf kept, with the file names a later step
        # needs, and as a failure when the repository can't be read.
        self.build.wait()
        self.assertEqual(self.build.calls("dnf5"), [
            "makecache --refresh --repo updates --setopt=optional_metadata_types=filelists "
            "--setopt=updates.skip_if_unavailable=False"])

    def test_a_mirror_that_lags_is_asked_again(self):
        self.build.draws("yesterday", "older", "today")
        ran = self.build.wait()
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        self.assertEqual(ran.stdout.splitlines(), [
            f"Fedora's updates: dnf got the list {MADE['yesterday']}, {ANOTHER}. Asking again, try 2 of 40.",
            f"Fedora's updates: dnf got the list {MADE['older']}, {ANOTHER}. Asking again, try 3 of 40.",
            f"Fedora's updates: dnf has the current list {MADE['today']}. It took 3 tries: the mirrors dnf drew "
            "before had an older one."])
        self.assertEqual(len(self.build.calls("dnf5")), 3)
        self.assertEqual(read(os.path.join(self.build.cache, FOLDER, "repodata/repomd.xml"), "rb"), LISTS["today"])

    def test_after_the_last_try_the_build_goes_on_with_the_older_list(self):
        self.build.draws("yesterday")
        ran = self.build.wait("--tries", "3")
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        said = ran.stdout.splitlines()
        self.assertEqual(len(said), 3, said)
        self.assertTrue(said[1].endswith("Asking again, try 3 of 3."), said)
        self.assertEqual(said[2], f"warning: Fedora's updates: after 3 tries dnf got the list {MADE['yesterday']}, "
                         f"{ANOTHER}. The build goes on with the list dnf has. check-fedora-updates.py stops it at "
                         "the end if dnf has another one by then.")
        self.assertEqual(len(self.build.calls("dnf5")), 3)

    def test_it_pauses_between_tries(self):
        self.build.draws("yesterday", "yesterday", "today")
        start = time.monotonic()
        ran = self.build.wait("--pause", "0.3")
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertGreaterEqual(time.monotonic() - start, 0.6)

    def test_left_alone_it_asks_for_about_ten_minutes(self):
        script = load(WAIT)
        self.assertTrue(540 <= (script.TRIES - 1) * script.PAUSE <= 660, (script.TRIES, script.PAUSE))

    def test_an_older_list_the_mirror_list_still_accepts_is_not_the_current_one(self):
        # Today's mirror list names yesterday's and the older list's checksums too.
        for day in ("yesterday", "older"):
            with self.subTest(day):
                self.build.draws(day)
                ran = self.build.wait("--tries", "1")
                self.assertEqual(ran.returncode, 0, ran.stderr)
                self.assertTrue(ran.stdout.startswith("warning: Fedora's updates: after 1 try dnf got the list "
                                                      f"{MADE[day]}"), ran.stdout)

    def test_a_mirror_list_that_is_behind_itself_cant_be_seen(self):
        # Fedora's mirror list learns of a new list some time after the first mirrors have it. Until then
        # yesterday's is the current one for every computer that asks. check-fedora-updates.py is for that.
        self.build.draws("yesterday yesterday")
        ran = self.build.wait()
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        self.assertEqual(ran.stdout, f"Fedora's updates: dnf has the current list {MADE['yesterday']}.\n")
        self.assertEqual(len(self.build.calls("dnf5")), 1)

    def test_a_fetch_that_fails_is_tried_again(self):
        self.build.draws("fail", "today")
        ran = self.build.wait()
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        self.assertEqual(ran.stdout.splitlines(), [
            'Fedora\'s updates: dnf could not fetch the list (Failed to download metadata (metalink: "https://'
            'mirrors.fedoraproject.org/metalink?repo=updates-released-f45&arch=x86_64") for repository "updates": '
            "Status code: 503). Asking again, try 2 of 40.",
            f"Fedora's updates: dnf has the current list {MADE['today']}. It took 2 tries."])

    def test_a_failure_that_says_nothing(self):
        self.build.draws("fail-quietly", "today")
        ran = self.build.wait()
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertIn("dnf could not fetch the list (exit status 3). Asking again", ran.stdout)

    def test_the_build_stops_when_the_list_never_comes(self):
        self.build.draws("fail")
        ran = self.build.wait("--tries", "3")
        self.assertEqual(ran.returncode, 1)
        self.assertEqual(ran.stdout.count("Asking again"), 2)
        self.assertEqual(ran.stderr.count("\n"), 1, ran.stderr)
        self.assertTrue(ran.stderr.startswith("Fedora's updates: after 3 tries dnf could not fetch the list ("))
        self.assertTrue(ran.stderr.endswith("Status code: 503). Without the list nothing can be upgraded.\n"))
        self.assertEqual(len(self.build.calls("dnf5")), 3)

    def test_an_older_list_and_then_failures_let_the_build_go_on(self):
        self.build.draws("yesterday", "fail")
        ran = self.build.wait("--tries", "2")
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        last = ran.stdout.splitlines()[-1]
        self.assertTrue(last.startswith("warning: Fedora's updates: after 2 tries dnf could not fetch the list ("))
        self.assertTrue(last.endswith("The build goes on with the list dnf has. check-fedora-updates.py stops it at "
                                      "the end if dnf has another one by then."))

    def test_no_list_where_it_looks_is_said_once(self):
        # Another dnf may keep its lists elsewhere. Asking again would not change that.
        cases = {"nothing": "dnf keeps no list at all", "today none": "a repository without a mirror list",
                 "today nohash": "a mirror list without a sha256"}
        for plan, what in cases.items():
            with self.subTest(what):
                build = Build(self)
                build.draws(plan)
                ran = build.wait()
                self.assertEqual((ran.returncode, ran.stderr), (0, ""))
                self.assertEqual(ran.stdout, "Fedora's updates: dnf fetched the list, but which one it has can't be "
                                 "told: it keeps no list of the updates repository with a mirror list beside it "
                                 "under /var/cache/libdnf5. The build goes on. check-fedora-updates.py stops it at "
                                 "the end if a later step changes packages that were already upgraded.\n")
                self.assertEqual(len(build.calls("dnf5")), 1)

    def test_the_list_dnf_fetched_last_is_the_one_that_counts(self):
        # A folder from another address of the repository, left by an earlier build on the same computer.
        old = self.build.dnf_has("today", folder="updates-ffffffffffffffff")
        os.utime(old, (1700000000, 1700000000))
        self.build.draws("yesterday")
        ran = self.build.wait("--tries", "1")
        self.assertTrue(ran.stdout.startswith("warning: Fedora's updates: after 1 try dnf got the list "
                                              f"{MADE['yesterday']}"), ran.stdout + ran.stderr)

        build = Build(self)
        old = build.dnf_has("yesterday", folder="updates-ffffffffffffffff")
        os.utime(old, (1700000000, 1700000000))
        ran = build.wait()
        self.assertEqual(ran.stdout, f"Fedora's updates: dnf has the current list {MADE['today']}.\n")

    def test_the_archive_of_updates_is_another_repository(self):
        self.build.dnf_has("today", folder="updates-archive-0123456789abcdef")
        self.build.draws("nothing")
        ran = self.build.wait()
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertIn("which one it has can't be told", ran.stdout)

    def test_without_dnf_the_build_stops(self):
        ran = self.build.wait(PATH=self.build.empty)
        self.assertEqual(ran.returncode, 1)
        self.assertEqual(ran.stdout, "")
        self.assertTrue(ran.stderr.startswith("Fedora's updates: dnf5 can't be run ("), ran.stderr)

    def test_bad_arguments(self):
        for args in (["--tries"], ["--tries", "0"], ["--tries", "some"], ["--pause", "-1"], ["--often", "3"],
                     ["3"]):
            with self.subTest(args):
                ran = self.build.wait(*args)
                self.assertEqual(ran.returncode, 2)
                self.assertEqual(ran.stderr, "usage: wait-for-fedora-updates.py [--root DIR] [--tries N] "
                                 "[--pause SECONDS]\n")
        self.assertEqual(self.build.calls("dnf5"), [])


class Noting(unittest.TestCase):
    def setUp(self):
        self.build = Build(self)

    def test_it_writes_down_the_packages_and_dnfs_list(self):
        self.build.dnf_has("today")
        ran = self.build.note()
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        self.assertEqual(ran.stdout, f"Fedora's updates: wrote down the versions of Fedora's {FEDORAS} packages after "
                         f"the first upgrade, and which list of updates dnf has ({named('today')}).\n")
        self.assertEqual(self.build.noted(), ["packages-after-first-upgrade", "updates-list-after-first-upgrade"])
        self.assertEqual(read(os.path.join(self.build.notes, "packages-after-first-upgrade")), lines(image()))
        self.assertEqual(read(os.path.join(self.build.notes, "updates-list-after-first-upgrade")),
                         named("today") + "\n")

    def test_what_it_asks_rpm_for(self):
        self.build.note()
        self.assertEqual(self.build.calls("rpm"),
                         [r"-qa --queryformat %{NAME}.%{ARCH}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{VENDOR}\n"])

    def test_without_a_list_from_dnf_it_writes_down_the_packages_only(self):
        write(os.path.join(self.build.notes, "updates-list-after-first-upgrade"), "left from an earlier try\n")
        ran = self.build.note()
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        self.assertEqual(ran.stdout, f"Fedora's updates: wrote down the versions of Fedora's {FEDORAS} packages after "
                         "the first upgrade, and no list of updates, because dnf keeps none under "
                         "/var/cache/libdnf5.\n")
        self.assertEqual(self.build.noted(), ["packages-after-first-upgrade"])

    def test_a_second_note_replaces_the_first(self):
        self.build.dnf_has("yesterday")
        self.build.note()
        self.build.dnf_has("today")
        self.build.rpm_lists(image({"kate.x86_64": "0:26.12.0-1.fc45"}))
        self.assertEqual(self.build.note().returncode, 0)
        self.assertIn("kate.x86_64\t0:26.12.0-1.fc45\t", read(os.path.join(self.build.notes,
                                                                             "packages-after-first-upgrade")))
        self.assertEqual(read(os.path.join(self.build.notes, "updates-list-after-first-upgrade")),
                         named("today") + "\n")

    def test_the_build_stops_when_rpm_cant_list_the_packages(self):
        ran = self.build.note(RPM_FAILS="1")
        self.assertEqual((ran.returncode, ran.stdout), (1, ""))
        self.assertEqual(ran.stderr, "Fedora's updates can't be checked: rpm could not list the packages (error: "
                         "cannot open Packages database).\n")
        self.assertIsNone(self.build.noted())

        ran = self.build.note(PATH=self.build.empty)
        self.assertEqual(ran.returncode, 1)
        self.assertTrue(ran.stderr.startswith("Fedora's updates can't be checked: rpm can't be run ("), ran.stderr)

    def test_the_build_stops_when_the_list_makes_no_sense(self):
        cases = {lines([row for row in image() if row[2] != FEDORA]): 'rpm lists no package whose vendor is "Fedora '
                 'Project", so there is nothing to compare later',
                 lines(image()) + "kate.x86_64\t0:26.08.3-1.fc45\n": "rpm's list has a line that isn't a package, "
                 "a version and a vendor: 'kate.x86_64\\t0:26.08.3-1.fc45'",
                 "": 'rpm lists no package whose vendor is "Fedora Project", so there is nothing to compare later'}
        for text, why in cases.items():
            with self.subTest(why):
                build = Build(self)
                build.rpm_lists(text)
                ran = build.note()
                self.assertEqual((ran.returncode, ran.stdout), (1, ""))
                self.assertEqual(ran.stderr, f"Fedora's updates can't be checked: {why}.\n")
                self.assertIsNone(build.noted())


SAME_LIST = ("A later step changed them, though dnf has the same list of updates as at the first upgrade. If a step "
             "of the recipe is meant to, it belongs before `check-fedora-updates.py --note` in common.yml. If not, "
             "run the build again.")
EITHER_LIST = ("What was installed after the first upgrade can come from either list, so the image can have parts of "
               "two days' updates. Run the build again.")


class Checking(unittest.TestCase):
    def setUp(self):
        self.build = Build(self)
        self.build.dnf_has("today")
        self.assertEqual(self.build.note().returncode, 0)

    def passes(self, rows):
        self.build.rpm_lists(rows)
        ran = self.build.check()
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        return ran.stdout

    def stops(self, rows):
        self.build.rpm_lists(rows)
        ran = self.build.check()
        self.assertEqual((ran.returncode, ran.stdout), (1, ""), ran.stderr)
        return ran.stderr.splitlines()

    def test_nothing_changed(self):
        said = self.passes(image())
        self.assertEqual(said, f"Fedora's updates: dnf still has the list it had at the first upgrade "
                         f"({named('today')}), and none of Fedora's {FEDORAS} packages from then changed version.\n")

    def test_it_takes_its_notes_away_when_it_passes(self):
        self.passes(image())
        self.assertIsNone(self.build.noted())

    def test_notes_that_arent_its_own_stay(self):
        write(os.path.join(self.build.notes, "something-else"), "kept\n")
        self.passes(image())
        self.assertEqual(self.build.noted(), ["something-else"])

    def test_what_the_recipe_does_on_purpose_passes(self):
        self.passes(image(
            changes={"libva.x86_64": ("0:2.24.1-3.fc45", "negativo17.org"),       # replaced from another repository
                     "mesa-dri-drivers.x86_64": ("0:26.2.8-1.fc45", "Terra"),
                     "brave-origin-nightly.x86_64": "0:1.102.47-1"},              # not Fedora's to begin with
            without=["noopenh264.x86_64", "kate.x86_64"],                          # removed
            extra=[("openh264.x86_64", "0:2.6.0-3.fc45", FEDORA),                 # installed later
                   ("glib2.i686", "0:2.90.1-1.fc45", FEDORA),
                   ("fish.x86_64", "0:4.9.3-2.fc45", FEDORA),
                   ("kernel-cachyos.x86_64", "0:7.3.8-1.fc45", "Fedora Copr - user bieszczaders")]))

    def test_a_package_that_moved_on_stops_the_build(self):
        said = self.stops(image({"kate.x86_64": "0:26.12.0-1.fc45", "kf6-kcoreaddons.x86_64": "0:6.33.0-1.fc45"}))
        self.assertEqual(said, ["Fedora's updates: 2 packages of Fedora's changed version after the first upgrade:",
                                "  kate.x86_64  26.08.3-1.fc45 -> 26.12.0-1.fc45",
                                "  kf6-kcoreaddons.x86_64  6.32.0-1.fc45 -> 6.33.0-1.fc45",
                                SAME_LIST])

    def test_the_notes_stay_when_it_stops(self):
        self.stops(image({"kate.x86_64": "0:26.12.0-1.fc45"}))
        self.assertEqual(self.build.noted(), ["packages-after-first-upgrade", "updates-list-after-first-upgrade"])

    def test_one_package_is_enough(self):
        said = self.stops(image({"glibc.x86_64": "0:2.44-4.fc45"}))
        self.assertEqual(said[:2], ["Fedora's updates: 1 package of Fedora's changed version after the first upgrade:",
                                    "  glibc.x86_64  2.44-3.fc45 -> 2.44-4.fc45"])

    def test_a_step_back_counts_as_well(self):
        said = self.stops(image({"kate.x86_64": "0:26.08.2-1.fc45"}))
        self.assertEqual(said[1], "  kate.x86_64  26.08.3-1.fc45 -> 26.08.2-1.fc45")

    def test_an_epoch_is_shown_unless_it_is_zero(self):
        said = self.stops(image({"dbus-libs.x86_64": "1:1.16.6-1.fc45"}))
        self.assertEqual(said[1], "  dbus-libs.x86_64  1:1.16.4-2.fc45 -> 1:1.16.6-1.fc45")

    def test_a_long_list_is_cut_short(self):
        more = [(f"kf6-part{number:02d}.x86_64", "0:6.32.0-1.fc45", FEDORA) for number in range(25)]
        self.build.rpm_lists(image(extra=more))
        self.assertEqual(self.build.note().returncode, 0)
        said = self.stops(image(extra=[(name, "0:6.33.0-1.fc45", vendor) for name, _, vendor in more]))
        self.assertEqual(said[0], "Fedora's updates: 25 packages of Fedora's changed version after the first upgrade:")
        self.assertEqual(said[1], "  kf6-part00.x86_64  6.32.0-1.fc45 -> 6.33.0-1.fc45")
        self.assertEqual(said[20:], ["  kf6-part19.x86_64  6.32.0-1.fc45 -> 6.33.0-1.fc45", "  and 5 more", SAME_LIST])

    def test_a_package_installed_in_two_versions(self):
        both = [("kernel-core.x86_64", "0:7.3.5-200.fc45", FEDORA), ("kernel-core.x86_64", "0:7.3.6-200.fc45", FEDORA)]
        self.build.rpm_lists(image(extra=both))
        self.assertEqual(self.build.note().returncode, 0)
        said = self.stops(image(extra=both + [("kernel-core.x86_64", "0:7.3.7-200.fc45", FEDORA)]))
        self.assertEqual(said[1], "  kernel-core.x86_64  7.3.5-200.fc45, 7.3.6-200.fc45 -> 7.3.7-200.fc45")
        # One of the two going away is a removal.
        self.passes(image(extra=both[1:]))

    def test_another_list_stops_the_build_though_no_package_changed(self):
        # A later step drew a mirror that had today's list after the first upgrade used yesterday's, and what it
        # installed needed no upgrade of anything that was there.
        build = Build(self)
        build.dnf_has("yesterday")
        self.assertEqual(build.note().returncode, 0)
        build.dnf_has("today")
        build.rpm_lists(image(extra=[("fish.x86_64", "0:4.9.3-2.fc45", FEDORA)]))
        ran = build.check()
        self.assertEqual((ran.returncode, ran.stdout), (1, ""))
        self.assertEqual(ran.stderr.splitlines(), [
            "Fedora's updates: dnf's list of updates changed during the build. At the first upgrade it had the list "
            f"{named('yesterday')}. Now it has the list {named('today')}.", EITHER_LIST])
        self.assertEqual(build.noted(), ["packages-after-first-upgrade", "updates-list-after-first-upgrade"])

    def test_a_list_that_went_back_a_day_stops_it_too(self):
        # The first upgrade had today's list, and a later step drew a mirror that lags.
        self.build.dnf_has("yesterday")
        said = self.stops(image())
        self.assertEqual(said, [
            "Fedora's updates: dnf's list of updates changed during the build. At the first upgrade it had the list "
            f"{named('today')}. Now it has the list {named('yesterday')}.", EITHER_LIST])

    def test_another_list_and_packages_that_moved_on(self):
        self.build.dnf_has("yesterday")
        said = self.stops(image({"kate.x86_64": "0:26.12.0-1.fc45"}))
        self.assertEqual(len(said), 4, said)
        self.assertTrue(said[0].startswith("Fedora's updates: dnf's list of updates changed during the build."))
        self.assertEqual(said[1:], ["Fedora's updates: 1 package of Fedora's changed version after the first upgrade:",
                                    "  kate.x86_64  26.08.3-1.fc45 -> 26.12.0-1.fc45", EITHER_LIST])

    def test_the_same_list_fetched_again_passes(self):
        again = self.build.dnf_has("today")
        os.utime(again, (1900000000, 1900000000))
        self.passes(image())

    def test_the_list_dnf_fetched_last_is_the_one_that_counts(self):
        # A folder from another address of the repository, left by an earlier build on the same computer.
        old = self.build.dnf_has("yesterday", folder="updates-ffffffffffffffff")
        os.utime(old, (1700000000, 1700000000))
        self.passes(image())

    def test_the_archive_of_updates_is_another_repository(self):
        other = self.build.dnf_has("older", folder="updates-archive-0123456789abcdef")
        os.utime(other, (1900000000, 1900000000))
        self.passes(image())

    def test_no_list_was_written_down(self):
        build = Build(self)
        self.assertEqual(build.note().returncode, 0)
        build.dnf_has("today")
        ran = build.check()
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        self.assertEqual(ran.stdout, f"Fedora's updates: none of Fedora's {FEDORAS} packages from the first upgrade "
                         "changed version. Which list of updates dnf had could not be compared: none was written "
                         "down at the first upgrade.\n")
        self.assertIsNone(build.noted())

    def test_dnf_keeps_no_list_at_the_end(self):
        os.remove(os.path.join(self.build.cache, FOLDER, "repodata/repomd.xml"))
        said = self.passes(image())
        self.assertEqual(said, f"Fedora's updates: none of Fedora's {FEDORAS} packages from the first upgrade changed "
                         "version. Which list of updates dnf had could not be compared: dnf keeps none now.\n")

    def test_packages_that_moved_on_when_the_lists_cant_be_compared(self):
        os.remove(os.path.join(self.build.cache, FOLDER, "repodata/repomd.xml"))
        said = self.stops(image({"kate.x86_64": "0:26.12.0-1.fc45"}))
        self.assertEqual(said[2:], ["A later step changed them. Most likely it read another list of Fedora's updates "
                                    "than the first upgrade did: run the build again. If a step of the recipe is "
                                    "meant to change them, it belongs before `check-fedora-updates.py --note` in "
                                    "common.yml."])

    def test_without_the_note_the_build_stops(self):
        build = Build(self)
        build.dnf_has("today")
        ran = build.check()
        self.assertEqual((ran.returncode, ran.stdout), (1, ""))
        self.assertEqual(ran.stderr, "Fedora's updates can't be checked: there is no list of packages from the first "
                         "upgrade. common.yml's first module has to run `check-fedora-updates.py --note` right "
                         "after its `dnf5 -y upgrade`.\n")

    def test_the_build_stops_when_rpm_cant_list_the_packages(self):
        ran = self.build.check(RPM_FAILS="1")
        self.assertEqual((ran.returncode, ran.stdout), (1, ""))
        self.assertEqual(ran.stderr, "Fedora's updates can't be checked: rpm could not list the packages (error: "
                         "cannot open Packages database).\n")
        self.assertEqual(self.build.noted(), ["packages-after-first-upgrade", "updates-list-after-first-upgrade"])

    def test_a_note_that_makes_no_sense_stops_the_build(self):
        cases = {"brave-origin-nightly.x86_64\t0:1.102.46-1\tBrave Software, Inc.\n": "the list from the first "
                 'upgrade names no package whose vendor is "Fedora Project"',
                 "kate.x86_64 0:26.08.3-1.fc45 Fedora Project\n": "The list from the first upgrade has a line that "
                 "isn't a package, a version and a vendor: 'kate.x86_64 0:26.08.3-1.fc45 Fedora Project'"}
        for text, why in cases.items():
            with self.subTest(why):
                write(os.path.join(self.build.notes, "packages-after-first-upgrade"), text)
                ran = self.build.check()
                self.assertEqual((ran.returncode, ran.stdout), (1, ""))
                self.assertEqual(ran.stderr, f"Fedora's updates can't be checked: {why}.\n")

    def test_bad_arguments(self):
        for args in (["--often"], ["--root"], ["--root", self.build.root, "more"], ["--note", "--often"],
                     ["--root", self.build.root, "--note"]):
            with self.subTest(args):
                ran = self.build.run(CHECK, *args)
                self.assertEqual((ran.returncode, ran.stdout), (2, ""))
                self.assertEqual(ran.stderr, "usage: check-fedora-updates.py [--note] [--root DIR]\n")
        self.assertEqual(len(self.build.calls("rpm")), 1)


class WholeBuilds(unittest.TestCase):
    """Both scripts in the order a build runs them."""

    def test_the_build_of_2026_12_12(self):
        # Its first draw was yesterday's list. Now the second draw gives today's, before anything is upgraded.
        build = Build(self)
        build.draws("yesterday", "today")
        self.assertEqual(build.wait().returncode, 0)
        self.assertEqual(build.note().returncode, 0)
        build.rpm_lists(image(extra=[("plasma-oxygen.x86_64", "0:6.8.4-2.fc45", FEDORA)]))
        ran = build.check()
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        self.assertIn(named("today"), ran.stdout)

    def test_every_mirror_lags_and_a_later_step_draws_one_that_doesnt(self):
        build = Build(self)
        build.draws("yesterday")
        ran = build.wait("--tries", "2")
        self.assertEqual(ran.returncode, 0)
        self.assertIn("warning:", ran.stdout)
        self.assertEqual(build.note().returncode, 0)
        # A dnf module's `makecache --refresh` draws a mirror that has today's list, and the next install
        # upgrades what it needs.
        build.dnf_has("today")
        build.rpm_lists(image({"kf6-kcoreaddons.x86_64": "0:6.33.0-1.fc45"},
                              extra=[("plasma-oxygen.x86_64", "0:6.8.4-2.fc45", FEDORA)]))
        ran = build.check()
        self.assertEqual(ran.returncode, 1)
        self.assertIn(f"At the first upgrade it had the list {named('yesterday')}. Now it has the list "
                      f"{named('today')}.", ran.stderr)
        self.assertIn("  kf6-kcoreaddons.x86_64  6.32.0-1.fc45 -> 6.33.0-1.fc45\n", ran.stderr)


class Wiring(unittest.TestCase):
    def test_the_first_step_waits_then_upgrades_then_writes_it_down(self):
        text = read(os.path.join(REPO, "recipes/common.yml"))
        first = text[text.index("\n  - type:") + 1:]
        first = first[:first.index("\n  - type:", 1)]
        wait = '        "$CONFIG_DIRECTORY/scripts/wait-for-fedora-updates.py"\n'
        upgrade = "        dnf5 -y upgrade "
        note = '        "$CONFIG_DIRECTORY/scripts/check-fedora-updates.py" --note\n'
        for line in (wait, upgrade, note):
            self.assertEqual(text.count(line), 1, line)
            self.assertEqual(first.count(line), 1, line)
        self.assertLess(first.index("        set -euxo pipefail\n"), first.index(wait))
        self.assertLess(first.index(wait), first.index(upgrade))
        self.assertLess(first.index(upgrade), first.index(note))
        # Nothing asks dnf for anything before the wait.
        self.assertNotIn("dnf", "".join(line for line in first[:first.index(wait)].splitlines(True)
                                        if not line.lstrip().startswith("#")))

    def test_every_edition_checks_after_its_last_package_change(self):
        recipes = sorted(name for name in os.listdir(os.path.join(REPO, "recipes")) if name.startswith("recipe-"))
        self.assertGreaterEqual(len(recipes), 4, recipes)
        for recipe in recipes:
            text = read(os.path.join(REPO, "recipes", recipe))
            self.assertEqual(text.count("check-fedora-updates.py"), 1, recipe)
            # First among the checks: it says why, where another check would only say what.
            self.assertIn("  - type: script\n    scripts:\n      - check-fedora-updates.py\n", text, recipe)
            after = text[text.index("      - check-fedora-updates.py\n"):]
            self.assertNotIn("from-file:", after, recipe)
            self.assertEqual(set(re.findall(r"(?m)^  - type: (\S+)$", after)) - {"initramfs", "script", "signing"},
                             set(), recipe)
            for word in ("dnf", "rpm-ostree", "snippets:"):
                self.assertNotIn(word, after, recipe)

    def test_the_build_can_run_them(self):
        for script in (WAIT, CHECK):
            self.assertTrue(read(script).startswith("#!/usr/bin/python3\n"), script)
            self.assertTrue(os.access(script, os.X_OK), script)

    def test_they_import_only_what_leaves_the_image_alone(self):
        # As root, Python writes byte code beside a module it has none for, and that would end up in the image.
        # These modules come with byte code that is current.
        allowed = {"glob", "hashlib", "os", "re", "subprocess", "sys", "time"}
        for script in (WAIT, CHECK):
            imported = set()
            for node in ast.walk(ast.parse(read(script))):
                if isinstance(node, ast.Import):
                    imported.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    imported.add(node.module)
            self.assertEqual(imported - allowed, set(), script)

    def test_running_them_leaves_nothing_beside_the_scripts(self):
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(WAIT), "__pycache__")))

    def test_both_look_for_dnfs_list_in_the_same_place(self):
        wait, check = load(WAIT), load(CHECK)
        self.assertEqual((wait.CACHE, wait.FOLDER), (check.CACHE, check.FOLDER))
        # BlueBuild empties /var when the build is done, should the check never get to its notes.
        self.assertTrue(check.NOTES.startswith("var/"), check.NOTES)

    def test_ci_runs_these_tests(self):
        self.assertIn("        run: python3 tests/fedora-updates.py\n",
                      read(os.path.join(REPO, ".github/workflows/build.yml")))


if __name__ == "__main__":
    unittest.main()
