#!/usr/bin/env python3
"""ostree-monolith-delta, which fetches what changed in the next build, and the
service around it.

skopeo, ostree, oci-delta, rpm-ostree and mount are stand-ins over a made-up
registry and a made-up computer. PATH holds nothing else, so a test can't touch
the machine it runs on. The last tests read the files that start the program.

    python3 tests/monolith-delta.py
"""
import configparser
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
SYSTEM = ROOT / "files/system"
PROGRAM = SYSTEM / "usr/libexec/libostree/ext/ostree-monolith-delta"
UNITS = SYSTEM / "usr/lib/systemd/system"
KDE = "ghcr.io/monolithlinux/kde"
FOLLOWS = f"ostree-image-signed:docker://{KDE}:latest"
NOTE = "io.github.containers.delta."
MB = 1_000_000

# The programs, as far as this uses them. What they do that matters here is
# what the real ones did with real builds:
#   - skopeo checks the signature before it copies anything, can't keep one in a
#     folder and stops unless it is told to leave it out;
#   - oci-delta needs the build the delta starts at, and tells builds apart by
#     the digest of their settings;
#   - the layers oci-delta makes are packed anew, so they have other digests.
TOOLS = r'''#!PYTHON
import hashlib, json, os, pathlib, shutil, sys, time

world = pathlib.Path(os.environ["WORLD"])
state = json.loads((world / "state.json").read_text())
name, argv = pathlib.Path(sys.argv[0]).name, sys.argv[1:]
trouble = state["trouble"]


def leave(out="", error="", code=0):
    fresh = json.loads((world / "state.json").read_text())
    fresh.update(images=state["images"], layers=state["layers"], calls=fresh["calls"] + [[name, *argv]])
    (world / "state.json").write_text(json.dumps(fresh))
    sys.stdout.write(out)
    sys.stderr.write(error)
    sys.exit(code)


def digest(text):
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


if name == "rpm-ostree" and argv == ["status", "--json"]:
    leave(json.dumps(state["status"]))

if name == "mount":
    leave()

if name == "skopeo" and argv[:4] == ["--command-timeout", "1m", "inspect", "--raw"]:
    asked = argv[4].removeprefix("docker://")
    if "offline" in trouble:
        leave(error='level=fatal msg="pinging container registry ghcr.io: no such host"\n', code=1)
    found = asked.split("@")[1] if "@" in asked else state["tags"].get(asked)
    if found not in state["manifests"]:
        leave(error='level=fatal msg="reading manifest: manifest unknown"\n', code=1)
    leave(state["manifests"][found])

if name == "skopeo" and argv[0] == "copy":
    source, folder = argv[-2].split("@")[1], pathlib.Path(argv[-1].removeprefix("oci:"))
    if source not in state["signed"]:
        leave(error="Source image rejected: A signature was required, but no signature exists\n", code=1)
    if "--remove-signatures" not in argv:
        leave(error="Can not copy signatures to oci: Cannot determine canonical Docker reference\n", code=1)
    folder.mkdir()
    size = sum(layer["size"] for layer in json.loads(state["manifests"][source])["layers"])
    # Sparse files, so that a download has its real size.
    with open(folder / "part", "wb") as part:
        for share in (0.3, 0.7):
            part.truncate(int(size * share))
            time.sleep(0.12)
        if "stalls" in trouble:
            time.sleep(30)
        if "breaks off" in trouble:
            leave(error="unexpected EOF\n", code=1)
        part.truncate(size)
        time.sleep(0.12)
    (folder / "manifest").write_text(state["manifests"][source])
    leave()

if name == "oci-delta" and argv[0] == "apply":
    repo, folder, made = argv[2], argv[3].removeprefix("oci:"), pathlib.Path(argv[4].removeprefix("oci:"))
    notes = json.loads(pathlib.Path(folder, "manifest").read_text())["annotations"]
    if notes["io.github.containers.delta.source-config"] not in [image["config"] for image in state["images"].values()]:
        leave(error="no ostree ref found with config digest\n", code=1)
    if "gets stuck" in trouble:
        time.sleep(30)
    if "doesn't fit" in trouble:
        leave(error="layer reconstruction failed: digest mismatch\n", code=1)
    target = json.loads(state["manifests"][notes["io.github.containers.delta.target"]])
    layers = [layer["digest"] if layer["digest"] in state["layers"] else digest("anew " + layer["digest"])
              for layer in target["layers"]]
    made.mkdir()
    (made / "index.json").write_text(json.dumps({"config": target["config"]["digest"], "layers": layers}))
    leave()

if name == "ostree" and argv[0] == "refs":
    leave("".join("ostree/container/blob/%s\n" % layer.replace(":", "_3A_") for layer in state["layers"]))

if name == "ostree" and argv[:3] == ["container", "image", "list"]:
    leave("".join(image + "\n" for image in state["images"]))

if name == "ostree" and argv[:3] == ["container", "image", "metadata"]:
    leave(json.dumps({"config": {"digest": state["images"][argv[-1]]["config"]}}))

if name == "ostree" and argv[:3] == ["container", "image", "remove"]:
    for image in argv[5:]:
        del state["images"][image]
    leave()

if name == "ostree" and argv[:3] == ["container", "image", "pull"]:
    image = argv[-1].removeprefix("ostree-unverified-image:")
    state["imports"] = sum(call[1:4] == ["container", "image", "pull"] for call in state["calls"]) + 1
    if "import %d fails" % state["imports"] in trouble:
        leave(error="error: Importing: No space left on device\n", code=1)
    made = json.loads(pathlib.Path(image.removeprefix("oci:"), "index.json").read_text())
    state["images"][image] = {"config": made["config"]}
    state["layers"] += [layer for layer in made["layers"] if layer not in state["layers"]]
    leave()

leave(error="the stand-in for %s doesn't know %r\n" % (name, argv), code=2)
'''


def digest(text):
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


class World:
    """A registry with builds and deltas, and a computer that runs one of them."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="monolith-delta-test."))
        self.bin, self.work, self.report = self.root / "bin", self.root / "work", self.root / "run/report.json"
        self.failed = self.root / "failed"
        self.bin.mkdir()
        self.report.parent.mkdir()
        for name in ("skopeo", "ostree", "oci-delta", "rpm-ostree", "mount"):
            (self.bin / name).write_text(TOOLS.replace("PYTHON", sys.executable, 1))
            (self.bin / name).chmod(0o755)
        (self.root / "repo").mkdir()
        self.builds = {}
        self.state = {"status": {"transaction": None, "deployments": []}, "tags": {}, "manifests": {}, "signed": [],
                      "images": {}, "layers": [], "trouble": [], "calls": []}

    def publish(self, text, *tags, signed=True):
        self.state["manifests"][digest(text)] = text
        self.state["tags"].update({f"{KDE}:{tag}": digest(text) for tag in tags})
        self.state["signed"] += [digest(text)] if signed else []
        return digest(text)

    def build(self, name, **layers):
        """A build with a big layer that never changes and LAYERS, given as what=size in MB."""
        layers = {"base": 5000, **layers}
        self.builds[name] = self.publish(json.dumps({
            "config": {"digest": digest(f"settings of {name}")},
            "layers": [{"digest": digest(f"layer {what}"), "size": size * MB} for what, size in layers.items()]}))
        listed = {"manifests": [{"digest": digest("somewhere else"), "platform": {"architecture": "arm64"}},
                                {"digest": self.builds[name], "platform": {"architecture": "amd64"}}]}
        self.publish(json.dumps(listed), "latest", name)

    def delta(self, old, new, size, signed=True, **notes):
        """The delta from OLD to NEW, SIZE in MB."""
        notes = {"source": self.builds[old], "target": self.builds[new], "source-config": digest(f"settings of {old}"), **notes}
        return self.publish(json.dumps({
            "layers": [{"size": 1 * MB}, {"size": (size - 1) * MB}],
            "annotations": {NOTE + what: value for what, value in notes.items()}}),
            f"delta-from-{self.builds[old].removeprefix('sha256:')}", signed=signed)

    def has(self, *names, follows=FOLLOWS):
        """The computer has these builds, the first one starts next. Its name in the repository is the first one's."""
        for name in reversed(names):
            self.state["layers"] += [layer["digest"] for layer in json.loads(self.state["manifests"][self.builds[name]])["layers"]]
        self.state["images"][f"docker://{KDE}:latest"] = {"config": digest(f"settings of {names[0]}")}
        self.state["status"]["deployments"] = [
            {"container-image-reference": follows, "container-image-reference-digest": self.builds[name]} for name in names]

    def left(self, name, hours):
        """What a run HOURS ago put in is still there."""
        image = f"oci:{self.work}/image-{int(time.time() - hours * 3600)}"
        self.state["images"][image] = {"config": digest(f"settings of {name}")}
        return image

    def start(self, change=(), first=""):
        """Start the program with CHANGE made to its text, after the statement FIRST."""
        text = PROGRAM.read_text()
        for old, new in change:
            assert text.count(old) == 1, old
            text = text.replace(old, new)
        (self.root / "program").write_text(text)
        (self.root / "state.json").write_text(json.dumps(self.state))
        run = f"import os, shutil, sys\n{first}\nexec(compile(open({str(self.root / 'program')!r}).read(), 'program', 'exec'))"
        return subprocess.Popen([sys.executable, "-B", "-c", run], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env={
                                    "PATH": str(self.bin), "WORLD": str(self.root), "LANG": "C.UTF-8",
                                    "MONOLITH_OSTREE_REPO": str(self.root / "repo"), "MONOLITH_DELTA_WORK": str(self.work),
                                    "MONOLITH_DELTA_REPORT": str(self.report), "MONOLITH_DELTA_FAILED": str(self.failed),
                                    "MONOLITH_DELTA_POLL": "0.02"})

    def run(self, **how):
        started = self.start(**how)
        out, error = started.communicate(timeout=60)
        self.state = json.loads((self.root / "state.json").read_text())
        return started.returncode, out, error

    def said(self):
        return json.loads(self.report.read_text())

    def calls(self, *start):
        return [call for call in self.state["calls"] if call[:len(start)] == list(start)]


class Fetching(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(shutil.rmtree, self.w.root, ignore_errors=True)

    def two_builds(self, size=300):
        self.w.build("one", kernel1=600, brave1=200, same=100)
        self.w.build("two", kernel2=620, brave2=210, same=100)
        self.w.has("one")
        return self.w.delta("one", "two", size)

    def none(self, why, **how):
        """The program finds nothing to do, says WHY and leaves everything alone."""
        code, out, error = self.w.run(**how)
        self.assertEqual((code, error), (0, ""))
        self.assertIn(why, out)
        self.assertEqual(self.w.said()["state"], "none")
        self.assertIn(why, self.w.said()["why"])
        self.assertEqual(self.w.calls("skopeo", "copy"), [])
        self.assertEqual(self.w.calls("ostree", "container", "image", "pull"), [])
        return out

    def failed(self, why, pause=False, **how):
        """Something breaks: the program says WHY and cleans up. With PAUSE, it leaves deltas alone for a while."""
        code, _out, error = self.w.run(**how)
        self.assertEqual(self.w.failed.exists(), pause)
        self.assertEqual(code, 1)
        self.assertIn(why, error)
        self.assertIn("The update downloads the layers instead.", error)
        self.assertNotIn("Traceback", error)
        self.assertEqual(self.w.said()["state"], "failed")
        self.assertFalse(self.w.work.exists())

    def test_the_layers_of_the_next_build_get_there(self):
        delta = self.two_builds()
        code, out, error = self.w.run()
        self.assertEqual((code, error), (0, ""))
        self.assertIn("Using deltas: 1 of them, 300 MB, instead of 830 MB.", out)
        self.assertEqual(self.w.said(), {"state": "done", "size": 300 * MB, "instead": 830 * MB})
        self.assertFalse(self.w.failed.exists())
        (copy,) = self.w.calls("skopeo", "copy")
        # By its digest: what was looked at is what gets fetched.
        self.assertEqual(copy[-2:], [f"docker://{KDE}@{delta}", f"oci:{self.w.work}/delta"])
        self.assertIn("--preserve-digests", copy)
        # rpm-ostree recognises the layers by the settings of the build they came with.
        made = [name for name, image in self.w.state["images"].items() if image["config"] == digest("settings of two")]
        self.assertEqual(len(made), 1)
        self.assertRegex(made[0], rf"^oci:{self.w.work}/image-\d+$")
        self.assertFalse(self.w.work.exists())

    def test_a_second_run_has_nothing_to_do(self):
        self.two_builds()
        self.w.run()
        self.w.state["calls"] = []
        self.none("The layers of the newest build are here already.")

    def test_several_builds_behind(self):
        self.w.build("one", kernel1=600)
        self.w.build("two", kernel2=600, brave2=200)
        self.w.build("three", kernel3=900, brave3=200)
        self.w.has("one")
        sizes = [self.w.delta("one", "two", 200), self.w.delta("two", "three", 250)]
        code, out, error = self.w.run()
        self.assertEqual((code, error), (0, ""))
        self.assertIn("Using deltas: 2 of them, 450 MB, instead of 1.1 GB.", out)
        self.assertEqual([call[-2].split("@")[1] for call in self.w.calls("skopeo", "copy")], sizes)
        # Under one name, so the build in between doesn't stay.
        names = {call[-1] for call in self.w.calls("ostree", "container", "image", "pull")}
        self.assertEqual(len(names), 1)
        self.assertEqual(self.w.state["images"][names.pop().removeprefix("ostree-unverified-image:")]["config"],
                         digest("settings of three"))

    def test_it_starts_at_the_newest_build_that_is_here(self):
        self.w.build("one", kernel1=600)
        self.w.build("two", kernel2=600)
        self.w.build("three", kernel3=900)
        self.w.delta("one", "two", 200)
        second = self.w.delta("two", "three", 250)
        with self.subTest("a build waits for a restart"):
            self.w.has("two", "one")
            self.w.run()
            self.assertEqual([call[-2].split("@")[1] for call in self.w.calls("skopeo", "copy")], [second])

    def test_what_an_interrupted_update_left_is_used(self):
        self.w.build("one", kernel1=600)
        self.w.build("two", kernel2=600)
        self.w.build("three", kernel3=900)
        self.w.has("one")
        self.w.delta("one", "two", 200)
        second = self.w.delta("two", "three", 250)
        self.w.left("two", hours=2)
        code, _out, _error = self.w.run()
        self.assertEqual(code, 0)
        self.assertEqual([call[-2].split("@")[1] for call in self.w.calls("skopeo", "copy")], [second])
        self.assertEqual(self.w.calls("ostree", "container", "image", "remove"), [])

    def test_what_no_update_used_goes_away(self):
        self.two_builds()
        # The one of today shows that all of them go.
        old, new = self.w.left("two", hours=24), self.w.left("one", hours=1)
        self.none("The update after the last delta didn't go through")
        (removed,) = self.w.calls("ostree", "container", "image", "remove")
        self.assertEqual(sorted(removed[-2:]), sorted([old, new]))
        self.assertEqual(list(self.w.state["images"]), [f"docker://{KDE}:latest"])
        self.pauses_for_three_days()

    def pauses_for_three_days(self):
        """Deltas are left alone now, and used again after a while."""
        self.assertLess(time.time() - self.w.failed.stat().st_mtime, 60)
        self.w.state.update(calls=[], trouble=[])
        day = 24 * 3600
        os.utime(self.w.failed, (0, time.time() - 3 * day + 60))
        self.none("A delta didn't work out here lately. For three days, updates go without one.")
        os.utime(self.w.failed, (0, time.time() - 3 * day - 60))
        code, _out, _error = self.w.run()
        self.assertEqual((code, self.w.said()["state"]), (0, "done"))

    def test_no_delta(self):
        self.w.build("one", kernel1=600)
        self.w.build("two", kernel2=600)
        self.w.build("three", kernel3=600)
        self.w.has("one")
        with self.subTest("none at all"):
            self.none("No deltas lead from the build on this computer to")
        with self.subTest("the last one is missing"):
            self.w.delta("one", "two", 100)
            self.none("No deltas lead from the build on this computer to")
        with self.subTest("they go round in circles"):
            self.w.delta("two", "one", 100)
            self.none("No deltas lead from the build on this computer to")
        with self.subTest("one starts somewhere else than its tag says"):
            self.w.delta("two", "three", 100, source=digest("another build"))
            self.none("No deltas lead from the build on this computer to")
        with self.subTest("the build it starts at isn't in the repository any more"):
            self.w.delta("two", "three", 100)
            self.w.state["images"] = {}
            self.none("No deltas lead from the build on this computer to")

    def test_nothing_new(self):
        self.two_builds()
        for here in (["two"], ["two", "one"], ["one", "two"]):
            with self.subTest(here):
                self.w.has(*here)
                self.none(f"The newest build of {KDE}:latest is here already.")

    def test_a_delta_has_to_be_worth_the_work(self):
        # The normal download is 830 MB.
        self.two_builds(size=731)
        self.none("The deltas to the newest build don't save enough: 1 of them, 731 MB, instead of 830 MB.")
        self.w.delta("one", "two", 730)
        code, _out, _error = self.w.run()
        self.assertEqual((code, self.w.said()["state"]), (0, "done"))

    def test_each_of_several_has_to_be_worth_the_work(self):
        self.w.build("one", kernel1=600)
        self.w.build("two", kernel2=600)
        self.w.build("three", kernel3=600)
        self.w.has("one")
        self.w.delta("one", "two", 200)
        self.w.delta("two", "three", 201)
        self.none("don't save enough: 2 of them, 401 MB, instead of 600 MB.")

    def test_room_for_the_layers(self):
        self.two_builds()
        free = "shutil.disk_usage = lambda place: type('', (), {'free': %d})"
        self.none("There isn't enough free space to put layers together: 4.1 GB.", first=free % (4149 * MB))
        code, _out, _error = self.w.run(first=free % (4150 * MB))
        self.assertEqual((code, self.w.said()["state"]), (0, "done"))

    def test_other_systems(self):
        self.two_builds()
        for follows in (f"ostree-unverified-registry:{KDE}:latest", "ostree-image-signed:docker://ghcr.io/ublue-os/aurora:latest",
                        f"ostree-image-signed:docker://{KDE}@{self.w.builds['one']}", None):
            with self.subTest(follows):
                self.w.has("one", follows=follows)
                self.none("There are deltas for the signed builds of Monolith only")
        with self.subTest("nothing there"):
            self.w.state["status"]["deployments"] = []
            self.none("There are deltas for the signed builds of Monolith only, not for this system.")
        self.assertEqual(self.w.calls("skopeo"), [])

    def test_a_busy_system_is_left_alone(self):
        self.two_builds()
        self.w.state["status"]["transaction"] = ["Upgrade", ":1.42", "/org/projectatomic/rpmostree1/fedora"]
        self.none("rpm-ostree is busy with something else.")
        self.assertEqual(self.w.calls("skopeo"), [])

    def test_without_a_connection(self):
        self.two_builds()
        self.w.state["trouble"] = ["offline"]
        self.none("The registry didn't say what the newest build is.")

    def test_only_deltas_that_monolith_signed(self):
        self.two_builds()
        self.w.state["signed"] = []
        self.failed("A signature was required, but no signature exists")
        self.assertEqual(self.w.calls("oci-delta"), [])
        self.assertEqual(self.w.calls("ostree", "container", "image", "pull"), [])

    def test_downloads_that_go_wrong(self):
        for trouble, why in (("breaks off", "skopeo stopped with exit 1: unexpected EOF"),
                             ("stalls", "Nothing came in for 0.5 seconds.")):
            with self.subTest(trouble):
                self.two_builds()
                self.w.state["trouble"] = [trouble]
                started = time.monotonic()
                self.failed(why, change=[("STALLED = 120", "STALLED = 0.5")])
                self.assertLess(time.monotonic() - started, 15)
                self.assertEqual(self.w.calls("oci-delta"), [])

    def test_a_delta_that_doesnt_fit(self):
        self.two_builds()
        self.w.state["trouble"] = ["doesn't fit"]
        self.failed("oci-delta stopped with exit 1: layer reconstruction failed: digest mismatch", pause=True)
        self.assertEqual(self.w.calls("ostree", "container", "image", "pull"), [])
        self.pauses_for_three_days()

    def test_a_program_that_gets_stuck(self):
        self.two_builds()
        self.w.state["trouble"] = ["gets stuck"]
        started = time.monotonic()
        self.failed("oci-delta wasn't done after 5 seconds.", pause=True, change=[("STUCK = 3600", "STUCK = 5")])
        self.assertLess(time.monotonic() - started, 25)

    def test_a_full_disk_on_the_way(self):
        self.w.build("one", kernel1=600)
        self.w.build("two", kernel2=600)
        self.w.build("three", kernel3=900)
        self.w.has("one")
        self.w.delta("one", "two", 200)
        self.w.delta("two", "three", 250)
        self.w.state["trouble"] = ["import 2 fails"]
        self.failed("ostree stopped with exit 1: error: Importing: No space left on device", pause=True)
        # What the first one brought stays, and gets used.
        self.assertIn(digest("settings of two"), [image["config"] for image in self.w.state["images"].values()])

    def test_sysroot_is_opened_before_the_first_change(self):
        self.two_builds()
        with self.subTest("it is writable"):
            self.w.run()
            self.assertEqual(self.w.calls("mount"), [])
        read_only = "os.statvfs = lambda place: type('', (), dict(f_flag=os.ST_RDONLY, f_bavail=9**9, f_bfree=9**9, f_blocks=9**9, f_frsize=4096))"
        for left in (False, True):
            with self.subTest("it is read-only", left=left):
                self.setUp()
                self.two_builds()
                if left:
                    self.w.left("two", hours=24)
                self.assertEqual(self.w.run(first=read_only)[::2], (0, ""))
                self.assertEqual(self.w.calls("mount"), [["mount", "-o", "remount,rw", "/sysroot"]])
                changes = [n for n, call in enumerate(self.w.state["calls"]) if {"pull", "remove"} & set(call)]
                self.assertEqual(len(changes), 1)
                self.assertLess(self.w.state["calls"].index(self.w.calls("mount")[0]), changes[0])

    def test_how_far_it_is(self):
        self.w.build("one", kernel1=600)
        self.w.build("two", kernel2=600, brave2=200)
        self.w.build("three", kernel3=900, brave3=200)
        self.w.has("one")
        self.w.delta("one", "two", 200)
        self.w.delta("two", "three", 250)
        # Everything it writes, in order.
        keep = f"_ = os.replace\ndef replace(old, new):\n open({str(self.w.root / 'all')!r}, 'a').write(open(old).read() + '\\n')\n _(old, new)\n" \
               "os.replace = replace\nimport pathlib; pathlib.Path.replace = lambda old, new: os.replace(old, new)"
        code, _out, error = self.w.run(first=keep)
        self.assertEqual((code, error), (0, ""))
        said = [json.loads(line) for line in (self.w.root / "all").read_text().splitlines()]
        order = [said[0]["state"]] + [b["state"] for a, b in zip(said, said[1:]) if a["state"] != b["state"]]
        self.assertEqual(order, ["looking", "fetching", "building", "fetching", "building", "done"])
        received = [one["received"] for one in said if one["state"] == "fetching"]
        self.assertEqual(received, sorted(received), "it never goes back")
        self.assertEqual(received[0], 0)
        self.assertGreater(len(set(received)), 4)
        self.assertLessEqual(received[-1], 450 * MB)
        self.assertTrue(all((one["size"], one["instead"]) == (450 * MB, 1100 * MB) for one in said[1:]))
        self.assertEqual([(one["number"], one["count"]) for one in said if one["state"] == "building"], [(1, 2), (2, 2)])

    def test_a_folder_an_earlier_run_left_is_no_problem(self):
        self.two_builds()
        (self.w.work / "delta").mkdir(parents=True)
        code, _out, _error = self.w.run()
        self.assertEqual((code, self.w.said()["state"]), (0, "done"))


class Files(unittest.TestCase):
    """What starts the program, and that both ends of a delta agree."""

    def unit(self, path):
        found = configparser.ConfigParser(interpolation=None, strict=True)
        found.optionxform = str
        found.read(UNITS / path)
        return found

    def test_the_service_starts_it_through_ostree(self):
        service = self.unit("monolith-delta.service")["Service"]
        # Only what is started through /usr/bin/ostree may write any SELinux label.
        self.assertEqual(shlex.split(service["ExecStart"]), ["/usr/bin/ostree", PROGRAM.name.removeprefix("ostree-")])
        self.assertTrue(os.access(PROGRAM, os.X_OK))
        self.assertEqual(service["Type"], "oneshot")

    def test_what_it_opens_and_downloads_stays_with_it(self):
        service = self.unit("monolith-delta.service")["Service"]
        self.assertEqual((service["PrivateMounts"], service["PrivateTmp"]), ("yes", "yes"))
        text = PROGRAM.read_text()
        self.assertIn('or "/var/tmp/monolith-delta")', text)
        self.assertIn(f'or "/run/{service["RuntimeDirectory"]}/report.json")', text)
        self.assertIn(f'or "/var/lib/{service["StateDirectory"]}/failed")', text)
        self.assertEqual(service["RuntimeDirectoryPreserve"], "yes")
        self.assertIn(f'or "/run/{service["RuntimeDirectory"]}/report.json")', (SYSTEM / "usr/libexec/monolith/update").read_text())

    def test_the_daily_update_starts_it_first(self):
        service = self.unit("rpm-ostreed-automatic.service.d/monolith-delta.conf")["Service"]
        self.assertEqual(service["TimeoutStartSec"], "infinity")
        self.assertTrue(service["ExecStartPre"].startswith("-/bin/bash -c "))
        command = shlex.split(service["ExecStartPre"][1:])
        with tempfile.TemporaryDirectory() as folder:
            for name, body in (("busctl", 'echo "$*" >>"$CALLS"; echo "s \\"$POLICY\\""'), ("systemctl", 'echo "$*" >>"$CALLS"')):
                Path(folder, name).write_text(f"#!/bin/bash\n{body}\n")
                Path(folder, name).chmod(0o755)
            for policy, starts in (("stage", True), ("apply", True), ("check", False), ("none", False), ("", False)):
                with self.subTest(policy):
                    calls = Path(folder, f"calls-{policy}")
                    done = subprocess.run(command, env={"PATH": folder, "CALLS": str(calls), "POLICY": policy}, check=False)
                    asked, *started = calls.read_text().splitlines()
                    self.assertEqual(asked, "get-property org.projectatomic.rpmostree1 /org/projectatomic/rpmostree1/Sysroot "
                                            "org.projectatomic.rpmostree1.Sysroot AutomaticUpdatePolicy")
                    self.assertEqual(started, ["start monolith-delta.service"] if starts else [])
                    self.assertEqual(done.returncode, 0 if starts else 1)

    def test_the_updater_starts_the_same_service(self):
        self.assertIn('DELTA_SERVICE = "monolith-delta.service"', (SYSTEM / "usr/libexec/monolith/update").read_text())

    def test_both_ends_agree_on_the_names(self):
        path = ROOT / ".github/workflows/update-deltas.py"
        spec = importlib.util.spec_from_file_location("update_deltas", path)
        maker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(maker)
        loader = importlib.machinery.SourceFileLoader("monolith_delta", str(PROGRAM))
        ours = importlib.util.module_from_spec(importlib.util.spec_from_loader("monolith_delta", loader))
        loader.exec_module(ours)
        self.assertEqual((ours.NOTE + "source", ours.NOTE + "target"), (maker.SOURCE, maker.TARGET))
        asked = []

        def manifest(reference):
            asked.append(reference)
            raise ours.Failed

        ours.manifest = manifest
        ours.way(KDE, digest("a build"), digest("another"))
        self.assertEqual(asked, [f"{KDE}:{maker.chain_tag(digest('a build'))}"])

    def test_ending_it_early_leaves_no_traceback(self):
        """systemctl stop sends a TERM. The service's own /var/tmp goes with it."""
        w = World()
        self.addCleanup(shutil.rmtree, w.root, ignore_errors=True)
        w.build("one", kernel1=600)
        w.build("two", kernel2=600)
        w.has("one")
        w.delta("one", "two", 200)
        w.state["trouble"] = ["stalls"]
        started = w.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not (w.report.exists() and w.said()["state"] == "fetching"):
            time.sleep(0.02)
        started.send_signal(signal.SIGTERM)
        _out, error = started.communicate(timeout=20)
        self.assertEqual((started.returncode, error), (-signal.SIGTERM, ""))


if __name__ == "__main__":
    unittest.main()
