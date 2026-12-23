#!/usr/bin/env python3
"""update-deltas.py, against a made-up registry.

The script makes the small update that leads from one build to the next. Here
skopeo and podman are stand-ins over a registry that is a folder, so the tests
can sign, break and leave out things and see what the script makes of it. The
last tests read the workflows that run it.

    python3 tests/update-deltas.py
"""

import contextlib
import gzip
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


script = load("update_deltas", WORKFLOWS / "update-deltas.py")
script.images.PAUSE = 0

KDE = "ghcr.io/monolithlinux/kde"
SOURCE, TARGET = "io.github.containers.delta.source", "io.github.containers.delta.target"

# skopeo, as the script uses it. What it does that matters here is what the real one did in a trial
# with a registry, cosign's signatures and the real oci-delta:
#   - a copy into a folder takes a file that is there already for the layer it is named after, and
#     only looks at its size;
#   - it checks the signature of the image it copies before it copies anything;
#   - it can't put a signature into a folder, and stops unless it is told to leave it out;
#   - a push gives the tag to the delta first and signs it afterwards;
#   - a signature only goes to the registry when registries.d says so.
SKOPEO = r'''#!PYTHON
import hashlib, json, os, pathlib, socket, sys

root = pathlib.Path(os.environ["FAKE_REGISTRY"])
argv = sys.argv[1:]
state = json.loads((root / "state.json").read_text())
state["calls"].append(argv)


def leave(code=0, message=""):
    (root / "state.json").write_text(json.dumps(state))
    if message:
        sys.stderr.write('time="2026-12-23T04:14:31Z" level=fatal msg="%s"\n' % message.replace('"', '\\"'))
    sys.exit(code)


def trouble(what):
    left = state["trouble"].get(what, 0)
    if left > 0:
        state["trouble"][what] = left - 1
    return left != 0


def option(name):
    return argv[argv.index(name) + 1] if name in argv else None


def find(reference):
    name = reference.removeprefix("docker://")
    if "@" in name:
        repository, digest = name.split("@")
    else:
        repository, tag = name.rsplit(":", 1)
        digest = state["tags"].get(repository, {}).get(tag)
    if trouble("read:" + name):
        leave(1, "pinging container registry ghcr.io: dial tcp: i/o timeout")
    if digest is None or not (root / digest[7:]).exists():
        leave(2, 'Error parsing image name "%s": reading manifest: manifest unknown' % reference)
    return repository, digest


def attachments(repository):
    folder = option("--registries.d")
    text = "".join(open(os.path.join(folder, name)).read() for name in os.listdir(folder)) if folder else ""
    return "%s:\n    use-sigstore-attachments: true" % repository in text


def refused(repository, digest):
    """Why the rule the call was given refuses the manifest DIGEST, or None."""
    if "--insecure-policy" in argv:
        return None
    policy = json.load(open(option("--policy")))
    wanted, = policy.get("transports", {}).get("docker", {}).get(repository) or policy["default"]
    if wanted["type"] != "sigstoreSigned" or wanted["signedIdentity"] != {"type": "matchRepository"}:
        return "rejected by policy"
    key = state["signed"].get(digest)
    if key is None or not attachments(repository):
        return "A signature was required, but no signature exists"
    if key != "monolith" or wanted["keyPath"] != state["key"]:
        return "cryptographic signature verification failed"
    return None


if argv[0] == "list-tags":
    repository = argv[1].removeprefix("docker://")
    print(json.dumps({"Repository": repository, "Tags": sorted(state["tags"].get(repository, {}))}))
elif argv[0] == "inspect":
    assert "--raw" in argv
    text = (root / find(argv[-1])[1][7:]).read_text()
    sys.stdout.write(text + " " if trouble("other bytes") else text)
elif "experimental-image-proxy" in argv:
    connection = socket.socket(fileno=int(option("--sockfd")))
    while request := connection.recv(32 * 1024):
        request = json.loads(request)
        if request["method"] == "Shutdown":
            break
        answer = {"success": True, "value": 1, "error": ""}
        if request["method"] == "OpenImage":
            why = refused(*find(request["args"][0]))
            answer.update(success=why is None, error=why or "")
        connection.send(json.dumps(answer).encode())
elif "copy" in argv and argv[-1].startswith("oci:"):
    repository, digest = find(argv[-2])
    why = refused(repository, digest)
    if why:
        leave(1, "Source image rejected: " + why)
    layout = pathlib.Path(argv[-1].removeprefix("oci:"))
    if digest in state["signed"] and "--remove-signatures" not in argv:
        leave(1, "Can not copy signatures to oci:%s" % layout)
    blobs = layout / "blobs/sha256"
    blobs.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((root / digest[7:]).read_text())
    for blob in [manifest["config"], *manifest["layers"]]:
        target = blobs / blob["digest"][7:]
        if target.exists():
            if target.stat().st_size != blob["size"]:
                leave(1, "Manifest bytes would change, but we are instructed to preserve digests")
            continue
        state["downloaded"].append(blob["digest"])
        target.write_bytes((root / blob["digest"][7:]).read_bytes())
    if trouble("copy"):
        leave(1, "reading blob: unexpected EOF")
    (blobs / digest[7:]).write_bytes((root / digest[7:]).read_bytes())
    (layout / "index.json").write_text(json.dumps({"schemaVersion": 2, "manifests": [{"digest": digest}]}))
elif "copy" in argv:
    layout, name = pathlib.Path(argv[-2].removeprefix("oci:")), argv[-1].removeprefix("docker://")
    repository, tag = name.rsplit(":", 1)
    if trouble("push"):
        leave(1, "writing blob: received unexpected HTTP status: 503")
    entry, = json.loads((layout / "index.json").read_text())["manifests"]
    for blob in (layout / "blobs/sha256").iterdir():
        (root / blob.name).write_bytes(blob.read_bytes())
    state["tags"].setdefault(repository, {})[tag] = entry["digest"]
    if trouble("sign"):
        leave(1, "writing signatures: received unexpected HTTP status: 503")
    private = option("--sign-by-sigstore-private-key")
    if private and option("--sign-passphrase-file") and attachments(repository):
        state["key files"].append([oct(os.stat(private).st_mode & 0o777), private])
        state["signed"][entry["digest"]] = open(private).read()
else:
    leave(64, "the stand-in has no %s" % " ".join(argv))
leave()
'''

# podman with an oci-delta of its own. Its deltas are the layer packed with the help of one file the
# computer has, so putting a layer together fails without that file or with another one.
PODMAN = r'''#!PYTHON
import gzip, hashlib, io, json, os, pathlib, sys, tarfile, zlib

root = pathlib.Path(os.environ["FAKE_REGISTRY"])
argv = sys.argv[1:]
state = json.loads((root / "state.json").read_text())
state["podman"].append(argv)
wrong = state["trouble"].get("podman " + (argv[0] if argv[0] == "build" else argv[argv.index("oci-delta") + 1]), 0)
if wrong > 0:
    state["trouble"]["podman " + argv[0]] = wrong - 1
if argv[0] == "build":
    state["containerfile"] = (pathlib.Path(argv[-1]) / "Containerfile").read_text()
(root / "state.json").write_text(json.dumps(state))
if wrong or argv[0] == "build":
    sys.exit(125 if wrong else 0)
mounts = {}
while "--volume" in argv:
    at = argv.index("--volume")
    host, inside = argv[at + 1].split(":")
    mounts[inside] = pathlib.Path(host)
    del argv[at:at + 2]
assert mounts["/var/tmp"].is_dir()
paths = [mounts["/work"] / part.split("/work/")[1] for part in argv if "/work/" in part]


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def read(layout, digest):
    return (layout / "blobs/sha256" / digest[7:]).read_bytes()


def open_layout(layout):
    entry, = json.loads((layout / "index.json").read_text())["manifests"]
    manifest = json.loads(read(layout, entry["digest"]))
    return entry["digest"], manifest


def write(layout, data):
    (layout / "blobs/sha256").mkdir(parents=True, exist_ok=True)
    (layout / "blobs/sha256" / sha(data)[7:]).write_bytes(data)
    return {"digest": sha(data), "size": len(data)}


def finish(layout, manifest):
    (layout / "index.json").write_text(json.dumps({"manifests": [write(layout, json.dumps(manifest).encode())]}))


def packed(data, helper):
    pack = zlib.compressobj(zdict=helper)
    return pack.compress(data) + pack.flush()


if "create" in argv:
    old, new, out = paths
    (before, old_manifest), (after, new_manifest) = open_layout(old), open_layout(new)
    had = json.loads(read(old, old_manifest["config"]["digest"]))["rootfs"]["diff_ids"]
    want = json.loads(read(new, new_manifest["config"]["digest"]))["rootfs"]["diff_ids"]
    files = {}
    for layer in old_manifest["layers"]:
        with tarfile.open(fileobj=io.BytesIO(read(old, layer["digest"]))) as archive:
            files |= {entry.name: archive.extractfile(entry).read() for entry in archive
                      if entry.isfile() or (entry.islnk() and archive.getmember(entry.linkname).isfile())}
    layers = [{**write(out, json.dumps(new_manifest).encode()), "content": "image-manifest"},
              {**write(out, read(new, new_manifest["config"]["digest"])), "content": "image-config"}]
    for layer, content in zip(new_manifest["layers"], want):
        if content in had:
            continue
        data = gzip.decompress(read(new, layer["digest"]))
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            helper = next((name for name in reversed(archive.getnames()) if name in files), None)
        body = packed(data, files[helper]) if helper else read(new, layer["digest"])
        layers.append({**write(out, body), "to": layer["digest"], "with": helper})
    lie = state["trouble"].get("target")
    finish(out, {"annotations": {"SOURCE": before, "TARGET": lie or after}, "layers": layers})
else:
    files, delta, out = paths
    _, delta_manifest = open_layout(delta)
    manifest = json.loads(read(delta, delta_manifest["layers"][0]["digest"]))
    changed = {layer["to"]: layer for layer in delta_manifest["layers"][2:]}
    for layer in manifest["layers"]:
        if layer["digest"] in changed:
            found = changed[layer["digest"]]
            data = read(delta, found["digest"])
            if found["with"]:
                data = gzip.compress(zlib.decompressobj(zdict=(files / found["with"]).read_bytes()).decompress(data))
            elif state["trouble"].get("whole"):
                data = gzip.compress(b"something else")
            layer.update(write(out, data[:len(data) // 2] if state["trouble"].get("short") else data))
    if state["trouble"].get("config"):
        manifest["config"]["digest"] = "sha256:" + "0" * 64
    finish(out, manifest)
'''.replace("SOURCE", SOURCE).replace("TARGET", TARGET)


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def layer(files, links=()):
    """A layer with FILES (name: content, or (mode, content)) and hard links."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        for name, given in files.items():
            mode, data = given if isinstance(given, tuple) else (0o644, given)
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode = len(data), mode
            archive.addfile(entry, io.BytesIO(data))
        for name, target in links:
            entry = tarfile.TarInfo(name)
            entry.type, entry.linkname, entry.mode = tarfile.LNKTYPE, target, 0o644
            archive.addfile(entry)
        # A symbolic link that leads out of the layer, a second name for it (Bluetooth's service has one)
        # and a folder nobody may write to.
        for name, kind, target in (("etc/link", tarfile.SYMTYPE, "/usr/lib/somewhere"),
                                   ("etc/link-again", tarfile.LNKTYPE, "etc/link"), ("usr/lib/closed", tarfile.DIRTYPE, "")):
            entry = tarfile.TarInfo(name)
            entry.type, entry.linkname, entry.mode = kind, target, 0o555
            archive.addfile(entry)
    return raw.getvalue()


STABLE = [layer({f"usr/lib/stable-{number}": bytes([number]) * 3000}) for number in range(5)]
PROGRAM = random.Random(1).randbytes(20_000)


def edition(number, *more):
    """The layers of a build: five that never change and three that differ in every build."""
    program = PROGRAM[:9000] + b"%d" % number + PROGRAM[9000:]
    return [*STABLE,
            layer({"usr/bin/program": (0o755, program)}),
            layer({"usr/share/one": program[6000:12000]}, links=[("usr/share/two", "usr/share/one")]),
            layer({f"usr/lib/new-in-{number}": b"build %d" % number}),
            *more]


class Registry:
    """The made-up registry behind the stand-ins, and the script's surroundings on a runner."""

    def __init__(self, test):
        self.folder = Path(tempfile.mkdtemp(prefix="update-deltas-test-"))
        test.addCleanup(shutil.rmtree, self.folder, True)
        programs = self.folder / "bin"
        programs.mkdir()
        for name, text in (("skopeo", SKOPEO), ("podman", PODMAN)):
            (programs / name).write_text(text.replace("PYTHON", sys.executable))
            (programs / name).chmod(0o755)
        self.root = self.folder / "registry"
        self.root.mkdir()
        self.summary = self.folder / "summary"
        self.runs = 0
        self.state = {"calls": [], "podman": [], "tags": {}, "signed": {}, "trouble": {}, "downloaded": [],
                      "key files": [], "key": str(script.images.KEY)}
        # Only the stand-ins are on PATH: the runner has a real skopeo and a real podman.
        self.environment = {
            "PATH": str(programs), "FAKE_REGISTRY": str(self.root), "TMPDIR": tempfile.gettempdir(),
            "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main", "GITHUB_STEP_SUMMARY": str(self.summary),
        }

    def put(self, data):
        (self.root / sha(data)[7:]).write_bytes(data)
        return {"digest": sha(data), "size": len(data)}

    def publish(self, layers, *tags, repository=KDE, signed="monolith", version="45.20261220.0", platforms=("amd64",)):
        """Put a build into the registry under TAGS. Returns the digest a computer remembers."""
        blobs = [self.put(gzip.compress(data, mtime=0)) for data in layers]
        config = self.put(json.dumps({
            "created": "2026-12-21T14:32:10.5Z", "config": {"Labels": {"org.opencontainers.image.version": version}},
            "rootfs": {"diff_ids": [sha(data) for data in layers]}}).encode())
        image = self.put(json.dumps({"config": config, "layers": blobs}).encode())
        entries = [{**image, "platform": {"architecture": name}} for name in platforms]
        # A list of its own for every publish, as each build has.
        self.runs += 1
        listed = self.put(json.dumps({"manifests": entries, "made-up": self.runs}).encode())
        for digest in (image["digest"], listed["digest"]):
            if signed:
                self.state["signed"][digest] = signed
        self.state["tags"].setdefault(repository, {}).update(dict.fromkeys(tags, listed["digest"]))
        return image["digest"]

    def trouble(self, what, value=-1):
        """Make something go wrong. See the stand-ins for what can."""
        self.state["trouble"][what] = value

    def run(self, command, folder, name="kde", **environment):
        """Run update-deltas.py. Returns its exit code and what it printed."""
        (self.root / "state.json").write_text(json.dumps(self.state))
        with tempfile.TemporaryFile("w+") as printed:
            surroundings = {**self.environment, **environment}
            with mock.patch.dict(os.environ, surroundings, clear=True), contextlib.redirect_stdout(printed), \
                    contextlib.redirect_stderr(printed):
                code = script.main([command, name, str(folder)])
            printed.seek(0)
            said = printed.read()
        self.state = json.loads((self.root / "state.json").read_text())
        return code, said

    def both(self, name="kde", key="monolith", **environment):
        """make, then push, as the two steps of a run. Returns the exit code and what they printed."""
        self.runs += 1
        folder = self.folder / f"work-{self.runs}"
        code, said = self.run("make", folder, name, **environment)
        if code == 0:
            code, more = self.run("push", folder, name, SIGNING_KEY=key, **environment)
            said += more
        return code, said

    def tags(self, repository=KDE):
        return dict(self.state["tags"].get(repository, {}))

    def deltas(self, repository=KDE):
        """{source: target} for every delta a computer would find and accept."""
        found = {}
        for tag, digest in self.tags(repository).items():
            if tag.startswith("delta-from-") and self.state["signed"].get(digest) == "monolith":
                notes = json.loads((self.root / digest[7:]).read_text())["annotations"]
                assert notes[SOURCE] == "sha256:" + tag.removeprefix("delta-from-")
                found[notes[SOURCE]] = notes[TARGET]
        return found


class Deltas(unittest.TestCase):
    def setUp(self):
        self.registry = Registry(self)

    def days(self, *numbers):
        """Publish a build for each day of December in NUMBERS, the last as latest. Returns their digests."""
        return [self.registry.publish(edition(number), f"202612{number}", *(["latest"] if number == numbers[-1] else []))
                for number in numbers]

    def assert_refused(self, code, said, *words):
        self.assertEqual(code, 1, said)
        for word in words:
            self.assertIn(word, said)
        self.assertEqual(self.registry.deltas(), {})
        self.assertNotIn("Traceback", said)


class Make(Deltas):
    def test_the_newest_build_gets_a_delta_from_the_day_before(self):
        old, new = self.days(20, 21)
        code, said = self.registry.both()
        self.assertEqual(code, 0, said)
        self.assertEqual(self.registry.deltas(), {old: new})
        self.assertIn("All 3 changed layers came out right.", said)
        self.assertIn("from the build of 2026-12-21 14:32 UTC to the one of 2026-12-21 14:32 UTC", said)
        self.assertRegex(self.registry.summary.read_text(), r"^kde: \d+ MB instead of \d+ MB, .*\n\nPushed as `.*:delta-from-")

    def test_only_layers_that_changed_are_downloaded(self):
        self.days(20, 21)
        self.registry.both()
        kept = {sha(gzip.compress(data, mtime=0)) for data in STABLE}
        self.assertEqual(kept & set(self.registry.state["downloaded"]), set())
        # Each build's settings and its three layers.
        self.assertEqual(len(self.registry.state["downloaded"]), 8)

    def test_the_tag_names_the_build_by_the_digest_a_computer_remembers(self):
        old, _ = self.days(20, 21)
        self.registry.both()
        self.assertIn(f"delta-from-{old[7:]}", self.registry.tags())
        self.assertNotEqual(self.registry.tags()["20261220"], old)      # that is the list's

    def test_a_second_run_has_nothing_to_do(self):
        self.days(20, 21)
        self.registry.both()
        before = self.registry.tags()
        self.registry.state["podman"].clear()
        code, said = self.registry.both()
        self.assertEqual(code, 0)
        self.assertIn("the deltas already lead to latest. Nothing to do.", said)
        self.assertIn("no delta was made, so there is none to push", said)
        self.assertEqual((self.registry.tags(), self.registry.state["podman"]), (before, []))

    def test_every_day_adds_one_step(self):
        first, second = self.days(20, 21)
        self.registry.both()
        third = self.registry.publish(edition(22), "20261222", "latest")
        self.registry.both()
        self.assertEqual(self.registry.deltas(), {first: second, second: third})

    def test_a_second_build_on_one_day_goes_on_from_the_first(self):
        first, second = self.days(20, 21)
        self.registry.both()
        third = self.registry.publish(edition(22), "20261221", "latest")
        code, said = self.registry.both()
        self.assertEqual(code, 0, said)
        self.assertEqual(self.registry.deltas(), {first: second, second: third})

    def test_a_cancelled_run_is_made_up_for_on_the_same_day(self):
        first, _ = self.days(20, 21)
        third = self.registry.publish(edition(22), "20261221", "latest")
        self.registry.both()
        self.assertEqual(self.registry.deltas(), {first: third})

    def test_after_a_day_without_a_delta_it_goes_on_from_that_day(self):
        _, second, third = self.days(20, 21, 22)
        self.registry.both()
        self.assertEqual(self.registry.deltas(), {second: third})

    def test_a_day_whose_build_never_became_latest_is_passed_over(self):
        # publish sets the day's tag before latest, and can fail between the two.
        old, new = self.days(20, 21)
        self.registry.publish(edition(22), "20261222")
        self.registry.both()
        self.assertEqual(self.registry.deltas(), {old: new})

    def test_other_tags_are_not_days(self):
        # Two of these come between the 19th and the 21st in the order of the alphabet.
        old, new = self.days(19, 21)
        self.registry.publish(edition(30), "20261220-45", "2026122", "45", "pr-80-45", "132c165-45")
        self.registry.both()
        self.assertEqual(self.registry.deltas(), {old: new})

    def test_an_unsigned_delta_does_not_count(self):
        # A push gives the tag away before it signs, so a run that dies in between leaves one of these.
        old, new = self.days(20, 21)
        self.registry.trouble("sign")
        code, said = self.registry.both()
        self.assertEqual(code, 1)
        self.assertIn("Could not push", said)
        self.assertIn(f"delta-from-{old[7:]}", self.registry.tags())
        self.assertEqual(self.registry.deltas(), {})
        self.registry.trouble("sign", 0)
        code, said = self.registry.both()
        self.assertEqual(code, 0, said)
        self.assertIn("is not signed with Monolith's key. It gets replaced.", said)
        self.assertEqual(self.registry.deltas(), {old: new})

    def test_deltas_that_lead_in_a_circle_are_mended(self):
        # The last one before the circle closes gets a new delta, which takes the place of its old one.
        circle = {"first": "second", "second": "third", "third": "first"}
        with mock.patch.object(script, "day_before", return_value="first"), \
                mock.patch.object(script, "following", side_effect=lambda _, digest, __: circle[digest]):
            self.assertEqual(script.chain_end(KDE, "latest", []), "third")

    def test_no_earlier_build(self):
        self.registry.publish(edition(21), "20261221", "latest")
        code, said = self.registry.both()
        self.assert_refused(code, said, "don't show which one came before latest")

    def test_each_edition_has_its_own(self):
        self.days(20, 21)
        nvidia = "ghcr.io/monolithlinux/kde-nvidia"
        old = self.registry.publish(edition(30), "20261220", repository=nvidia)
        new = self.registry.publish(edition(31), "20261221", "latest", repository=nvidia)
        code, said = self.registry.both("kde-nvidia")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.registry.deltas(nvidia), {old: new})
        self.assertEqual(self.registry.deltas(), {})

    def test_oci_delta_comes_from_the_fedora_the_image_is_made_of(self):
        self.registry.publish(edition(20), "20261220")
        self.registry.publish(edition(21), "20261221", "latest", version="46.20270420.0")
        code, said = self.registry.both()
        self.assertEqual(code, 0, said)
        self.assertTrue(self.registry.state["containerfile"].startswith("FROM quay.io/fedora/fedora:46\nRUN dnf -y install oci-delta"))

    def test_oci_delta_runs_without_the_network_and_with_room_for_large_files(self):
        self.days(20, 21)
        self.registry.both()
        build, create, apply = self.registry.state["podman"]
        self.assertEqual(build[0], "build")
        for call in (create, apply):
            self.assertEqual(call[call.index("--network") + 1], "none")
            self.assertEqual(call[call.index("--cap-add") + 1], "SYS_ADMIN")
        self.assertEqual(create[create.index("--jobs") + 1], "1")
        self.assertEqual(create[create.index("--max-bsdiff-size") + 1], "0")


class Trust(Deltas):
    """The delta is signed, so what goes into it has to be as good as a signed build."""

    def test_an_unsigned_build_gets_no_delta(self):
        for unsigned in ("old", "new"):
            for key in (None, "somebody else"):
                with self.subTest(unsigned=unsigned, key=key):
                    self.setUp()
                    self.registry.publish(edition(20), "20261220", signed=key if unsigned == "old" else "monolith")
                    self.registry.publish(edition(21), "20261221", "latest", signed=key if unsigned == "new" else "monolith")
                    code, said = self.registry.both()
                    self.assert_refused(code, said, "Could not copy", "signature")
                    self.assertEqual(self.registry.state["podman"], [])

    def test_the_rule_is_the_one_of_a_computer(self):
        self.days(20, 21)
        self.registry.state["key"] = "/somebody/elses/cosign.pub"
        code, said = self.registry.both()
        self.assert_refused(code, said, "cryptographic signature verification failed")

    def test_a_layer_that_was_stored_whole_is_checked_too(self):
        # oci-delta itself copies such a layer without a look at what is in it.
        self.days(20, 21)
        self.registry.trouble("whole")
        code, said = self.registry.both()
        self.assert_refused(code, said, "came out as")

    def test_a_layer_that_cannot_be_read_stops_it(self):
        self.days(20, 21)
        self.registry.trouble("short")
        code, said = self.registry.both()
        self.assert_refused(code, said, "can't be read after the update")

    def test_a_delta_that_leads_to_another_image_stops_it(self):
        self.days(20, 21)
        self.registry.trouble("config")
        code, said = self.registry.both()
        self.assert_refused(code, said, "The delta leads to another image")

    def test_a_delta_that_names_another_build_stops_it(self):
        self.days(20, 21)
        self.registry.trouble("target", "sha256:" + "1" * 64)
        code, said = self.registry.both()
        self.assert_refused(code, said, "The delta says it leads from")

    def test_oci_delta_failing_stops_it(self):
        for command in ("create", "apply"):
            with self.subTest(command=command):
                self.setUp()
                self.days(20, 21)
                self.registry.trouble(f"podman {command}")
                code, said = self.registry.both()
                self.assert_refused(code, said, "podman run ended with exit code 125")

    def test_a_delta_that_failed_its_check_is_not_there_to_push(self):
        self.days(20, 21)
        self.registry.trouble("whole")
        folder = self.registry.folder / "work"
        code, _ = self.registry.run("make", folder)
        self.assertEqual(code, 1)
        code, said = self.registry.run("push", folder, SIGNING_KEY="monolith")
        self.assertEqual(code, 0)
        self.assertIn("none to push", said)
        self.assertEqual(self.registry.deltas(), {})

    def test_an_image_for_another_computer_is_not_taken(self):
        for platforms in (("arm64",), ("amd64", "amd64"), ()):
            with self.subTest(platforms=platforms):
                self.setUp()
                self.registry.publish(edition(20), "20261220")
                self.registry.publish(edition(21), "20261221", "latest", platforms=platforms)
                code, said = self.registry.both()
                self.assert_refused(code, said, "images for amd64, not one")

    def test_a_build_without_its_fedora_release_is_refused(self):
        self.registry.publish(edition(20), "20261220")
        self.registry.publish(edition(21), "20261221", "latest", version="rawhide")
        code, said = self.registry.both()
        self.assert_refused(code, said, "doesn't name its Fedora release")


class Push(Deltas):
    def test_the_key_is_only_ever_in_a_file_nobody_else_can_read(self):
        self.days(20, 21)
        self.registry.both()
        (mode, path), = self.registry.state["key files"]
        self.assertEqual(mode, "0o600")
        self.assertFalse(os.path.exists(path))
        self.assertNotIn("monolith", [part for call in self.registry.state["calls"] for part in call])

    def test_without_a_key_nothing_is_pushed(self):
        self.days(20, 21)
        code, said = self.registry.both(key="")
        self.assert_refused(code, said, "There is no key to sign the delta with")
        self.assertFalse(any(tag.startswith("delta-") for tag in self.registry.tags()))

    def test_a_delta_no_computer_would_take_is_an_error(self):
        self.days(20, 21)
        code, said = self.registry.both(key="somebody else")
        self.assert_refused(code, said, "A Monolith computer would refuse", "verification failed")

    def test_only_main_pushes(self):
        self.days(20, 21)
        for surroundings in ({"GITHUB_REF": "refs/heads/some-branch"}, {"GITHUB_REF": "refs/tags/main"},
                             {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/some-branch"}):
            with self.subTest(surroundings=surroundings):
                code, said = self.registry.both(**surroundings)
                self.assert_refused(code, said, "Only main pushes deltas")
        self.assertFalse(any(tag.startswith("delta-") for tag in self.registry.tags()))

    def test_a_pull_request_makes_one_that_no_computer_looks_for(self):
        old, new = self.days(20, 21)
        self.registry.both()
        before = self.registry.tags()
        # Also when the deltas are complete: it's there to try the script.
        code, said = self.registry.both(GITHUB_EVENT_NAME="pull_request", GITHUB_REF="refs/pull/91/merge")
        self.assertEqual(code, 0, said)
        after = self.registry.tags()
        self.assertEqual(set(after) - set(before), {"pr-91-delta"})
        self.assertEqual({tag: after[tag] for tag in before}, before)
        notes = json.loads((self.registry.root / after["pr-91-delta"][7:]).read_text())["annotations"]
        self.assertEqual((notes[SOURCE], notes[TARGET]), (old, new))

    def test_a_pull_request_without_a_number_is_refused(self):
        self.days(20, 21)
        code, said = self.registry.both(GITHUB_EVENT_NAME="pull_request", GITHUB_REF="refs/heads/main")
        self.assert_refused(code, said, "doesn't name a pull request")

    def test_what_fails_once_is_tried_again(self):
        old, new = self.days(20, 21)
        for what in ("copy", "push", f"read:{KDE}:latest", f"read:{KDE}@{old}", "podman build"):
            self.registry.trouble(what, 1)
        code, said = self.registry.both()
        self.assertEqual(code, 0, said)
        self.assertEqual(self.registry.deltas(), {old: new})

    def test_a_registry_that_cannot_be_read_stops_it(self):
        self.days(20, 21)
        self.registry.trouble(f"read:{KDE}:latest")
        code, said = self.registry.both()
        self.assert_refused(code, said, f"Could not read {KDE}:latest from the registry", "i/o timeout")

    def test_a_registry_that_sends_something_else_stops_it(self):
        self.days(20, 21)
        self.registry.trouble("other bytes")
        code, said = self.registry.both()
        self.assert_refused(code, said, "The registry sent sha256:")

    def test_a_problem_is_one_line_github_shows_on_the_run(self):
        self.registry.publish(edition(21), "20261221", "latest")
        code, said = self.registry.both(GITHUB_ACTIONS="true")
        self.assertEqual(code, 1)
        self.assertTrue(said.startswith("::error::"), said)
        self.assertEqual(said.count("\n"), 1)


def job(workflow, name):
    """The lines of one job. The files are read by their indentation, because the runner's Python has no YAML reader."""
    lines = (WORKFLOWS / workflow).read_text().splitlines()
    start = lines.index(f"  {name}:")
    end = next((number for number in range(start + 1, len(lines))
                if lines[number].startswith("  ") and not lines[number].startswith("   ") and lines[number].strip()
                and not lines[number].lstrip().startswith("#")), len(lines))
    return lines[start:end]


def steps(lines):
    """{name: text} of a job's named steps."""
    found, name = {}, None
    for line in lines:
        if line.startswith("      - "):
            name = line.removeprefix("      - name: ") if line.startswith("      - name: ") else None
        if name:
            found[name] = found.get(name, "") + line + "\n"
    return found


class Workflow(unittest.TestCase):
    def test_every_edition_gets_deltas(self):
        done = subprocess.run(["bash", str(WORKFLOWS / "pick-editions.sh"), "all"], capture_output=True, text=True, check=True)
        self.assertIn(f"        edition: [{', '.join(done.stdout.split())}]", job("update-deltas.yml", "delta"))

    def test_a_published_build_of_main_starts_them(self):
        called = job("build.yml", "deltas")
        self.assertIn("    needs: publish", called)
        self.assertIn("    uses: ./.github/workflows/update-deltas.yml", called)
        start = called.index("    if: >-")
        self.assertEqual(" ".join(line.strip() for line in called[start + 1:start + 3]),
                         "${{ !cancelled() && github.event_name != 'pull_request' && github.ref == 'refs/heads/main' "
                         "&& (needs.publish.result == 'success' || needs.publish.result == 'failure') }}")
        self.assertIn("  workflow_call:", (WORKFLOWS / "update-deltas.yml").read_text().splitlines())

    def test_nothing_waits_for_them_and_no_run_fails_for_them(self):
        for line in (WORKFLOWS / "build.yml").read_text().splitlines():
            if line.strip().startswith("needs:"):
                self.assertNotIn("deltas", line)
        self.assertIn("    continue-on-error: ${{ github.event_name != 'pull_request' }}", job("update-deltas.yml", "delta"))

    def test_the_step_that_makes_the_delta_has_no_secrets(self):
        found = steps(job("update-deltas.yml", "delta"))
        make, push = found["Make the delta and try it out"], found["Sign and push the delta"]
        self.assertIn('update-deltas.py make "${{ matrix.edition }}" "${RUNNER_TEMP}/delta"', make)
        self.assertIn('update-deltas.py push "${{ matrix.edition }}" "${RUNNER_TEMP}/delta"', push)
        self.assertLess(list(found).index("Make the delta and try it out"), list(found).index("Sign and push the delta"))
        text = (WORKFLOWS / "update-deltas.yml").read_text()
        self.assertEqual((text.count("secrets."), text.count("github.token")), (1, 1))
        self.assertIn("          SIGNING_KEY: ${{ secrets.SIGNING_SECRET }}\n", push)
        self.assertIn("          TOKEN: ${{ github.token }}\n", push)

    def test_a_pull_request_that_changes_them_tries_them(self):
        text = (WORKFLOWS / "update-deltas.yml").read_text()
        self.assertIn("  pull_request:\n    paths:\n      - .github/workflows/update-deltas.yml\n"
                      "      - .github/workflows/update-deltas.py\n", text)

    def test_ci_runs_these_tests(self):
        self.assertIn("        run: python3 tests/update-deltas.py", job("build.yml", "test"))

    def test_the_script_leaves_nothing_beside_it(self):
        self.assertFalse((WORKFLOWS / "__pycache__").exists())


if __name__ == "__main__":
    unittest.main()
