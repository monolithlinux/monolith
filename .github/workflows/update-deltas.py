#!/usr/bin/env python3
"""Make the small update that leads from one build to the next.

An update downloads every layer the computer doesn't have yet, and all of it,
even when one small file in it changed. A delta holds only what differs
between two builds. oci-delta makes it, and on a computer it puts the new
layers together from the delta and the files that are already there.

Once a build of main is published, each edition gets a delta that leads to it:

    update-deltas.py make EDITION FOLDER    make it and try it out
    update-deltas.py push EDITION FOLDER    sign it and push it

The delta that starts at a build is tagged delta-from-<that build's digest>.
So a computer finds the next one with the digest of the build it runs, and one
that is some builds behind follows them one after the other.

make follows them too, from the build of the day before, and starts where they
stop short of `latest`. Normally that is the day before's build, and a second
build on one day goes on from the first. A day without a delta leaves a gap
that stays: computers on an older build download the layers instead.

The delta is signed with Monolith's key, so make only takes builds that are
signed with it. It then puts the new layers together from the delta, as a
computer would, and compares every one of them with the signed build.

Nothing waits for a delta. A computer that finds none downloads the layers.
On a computer, monolith-delta.service looks for them before every update
(files/system/usr/libexec/libostree/ext/ostree-monolith-delta).

A pull request that changes how deltas are made makes one between the two
newest builds and pushes it as pr-N-delta, where no computer looks.
"""

import argparse
import gzip
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import time

sys.dont_write_bytecode = True


def neighbour(name):
    """Load a script from this file's folder."""
    path = Path(__file__).resolve().parent / name
    spec = importlib.util.spec_from_file_location(path.stem.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# It has the registry, Monolith's key and the signature rule of a computer.
images = neighbour("image-tags.py")
Problem = images.Problem

SOURCE = "io.github.containers.delta.source"  # oci-delta's names for the two builds
TARGET = "io.github.containers.delta.target"
TOOL = "localhost/monolith-oci-delta"
DAYS = 14  # how far back to look for the build before latest
NOTHING = gzip.compress(bytes(10240), mtime=0)  # a layer without files


def manifest(reference):
    """The digest and the manifest REFERENCE has in the registry. Raises Missing when it isn't there."""
    try:
        raw = images.skopeo("inspect", "--raw", f"docker://{reference}")
    except images.Missing:
        raise
    except Problem as problem:
        raise Problem(f"Could not read {reference} from the registry: {problem}") from problem
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    if "@" in reference and reference.split("@")[1] != digest:
        raise Problem(f"The registry sent {digest} for {reference}.")
    return digest, json.loads(raw)


def build(repository, tag):
    """The digest and the manifest of the build TAG names.

    A tag names a list with one image in it. A computer remembers the image's
    digest and not the list's, so a build goes by that one here.
    """
    try:
        digest, found = manifest(f"{repository}:{tag}")
        if "manifests" in found:
            ours = [entry["digest"] for entry in found["manifests"]
                    if entry.get("platform", {}).get("architecture") == "amd64"]
            if len(ours) != 1:
                raise Problem(f"{repository}:{tag} has {len(ours)} images for amd64, not one.")
            digest, found = manifest(f"{repository}@{ours[0]}")
    except images.Missing:
        raise Problem(f"The registry has no {repository}:{tag}, or not all of it.") from None
    return digest, found


def day_before(repository, latest):
    """The last build that was published on a day before LATEST's."""
    listed = json.loads(images.skopeo("list-tags", f"docker://{repository}"))["Tags"]
    seen = False
    for day in sorted((tag for tag in listed if re.fullmatch(r"\d{8}", tag)), reverse=True)[:DAYS]:
        digest, _ = build(repository, day)
        if digest == latest:
            seen = True
        elif seen:
            return digest
    raise Problem(f"The last {DAYS} dated builds of {repository} don't show which one came before latest.")


def following(repository, digest, rule):
    """The build the delta from the build DIGEST leads to, or None when there is no delta to use."""
    tag = f"{repository}:{chain_tag(digest)}"
    try:
        delta, found = manifest(tag)
    except images.Missing:
        return None
    if images.refusal(f"{repository}@{delta}", rule) is not None:
        print(f"{tag} is not signed with Monolith's key. It gets replaced.")
        return None
    return found.get("annotations", {}).get(TARGET)


def chain_end(repository, latest, rule):
    """The build at which the deltas stop short of LATEST, or None when they lead to it."""
    digest = day_before(repository, latest)
    passed = []
    while digest and digest not in passed:
        if digest == latest:
            return None
        passed.append(digest)
        digest = following(repository, digest, rule)
    return passed[-1]


def chain_tag(digest):
    return f"delta-from-{digest.removeprefix('sha256:')}"


def pull_request():
    """The number of the pull request this run belongs to, or None."""
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        return None
    found = re.fullmatch(r"refs/pull/(\d+)/merge", os.environ.get("GITHUB_REF", ""))
    if not found:
        raise Problem(f"{os.environ.get('GITHUB_REF')!r} doesn't name a pull request.")
    return found[1]


def blob(layout, digest):
    """Where the OCI layout in the folder LAYOUT keeps the blob DIGEST."""
    return layout / "blobs/sha256" / digest.removeprefix("sha256:")


def content(layout):
    """The digest and the manifest of the one image in the folder LAYOUT."""
    (entry,) = json.loads((layout / "index.json").read_text())["manifests"]
    return entry["digest"], json.loads(blob(layout, entry["digest"]).read_text())


def settings(layout):
    """What is noted about the image in the folder LAYOUT: its labels, its age and what its layers hold."""
    return json.loads(blob(layout, content(layout)[1]["config"]["digest"]).read_text())


def fetch(image, layers, unchanged, layout, rule):
    """Copy IMAGE to the folder LAYOUT without its UNCHANGED layers, which come out empty.

    That is most of the image, and oci-delta would unpack all of it once for
    every layer that did change. skopeo doesn't download a layer that is in the
    folder already, and of that one it only looks at the size. So files of the
    right size stand in for those layers during the copy, and layers without
    files afterwards.

    skopeo applies the signature rule before it copies anything. It can't keep
    the signature in a folder, which is all that --remove-signatures says.
    """
    print(f"Getting the layers of {image} that changed.")
    blob(layout, "").mkdir(parents=True)
    left_out = [layer for layer in layers if layer["digest"] in unchanged]
    for layer in left_out:
        with open(blob(layout, layer["digest"]), "wb") as file:
            file.truncate(layer["size"])
    try:
        images.skopeo(*rule, "copy", "--preserve-digests", "--remove-signatures",
                      f"docker://{image}", f"oci:{layout}")
    except Problem as problem:
        raise Problem(f"Could not copy {image}: {problem}") from problem
    for layer in left_out:
        blob(layout, layer["digest"]).write_bytes(NOTHING)


def unpack(layers, layout, folder):
    """Put the files of LAYERS into FOLDER, where oci-delta looks for what a computer has.

    Only files matter to it. A second name of a file is one as well, but a layer
    also has second names of symbolic links.
    """
    folder.mkdir()
    for layer in layers:
        with tarfile.open(blob(layout, layer["digest"])) as archive:
            for entry in archive:
                if entry.isfile() or (entry.islnk() and (folder / entry.linkname).is_file()):
                    archive.extract(entry, folder, filter="data")


def podman(*arguments, tries=1):
    """Run podman. What it prints goes to the run's log as it comes."""
    for attempt in range(tries):
        if attempt:
            time.sleep(images.PAUSE)
        try:
            done = subprocess.run(["podman", *arguments], stdin=subprocess.DEVNULL, check=False)
        except OSError as failure:
            raise Problem(f"podman could not be started: {failure}") from failure
        if done.returncode == 0:
            return
    raise Problem(f"podman {arguments[0]} ended with exit code {done.returncode}. The log above has its reason.")


def install_oci_delta(fedora, folder):
    """Get oci-delta from the Fedora release the image is made of, in a container."""
    folder.mkdir()
    (folder / "Containerfile").write_text(f"FROM quay.io/fedora/fedora:{fedora}\n"
                                          "RUN dnf -y install oci-delta && rpm -q oci-delta\n")
    podman("build", "--tag", TOOL, str(folder), tries=images.TRIES)


def oci_delta(folder, *arguments):
    """Run oci-delta with FOLDER as /work. Without SYS_ADMIN it tries to enter a user namespace first."""
    podman("run", "--rm", "--network", "none", "--cap-add", "SYS_ADMIN",
           "--volume", f"{folder}:/work", "--volume", f"{folder / 'tmp'}:/var/tmp",
           TOOL, "oci-delta", *arguments)


def compare(rebuilt, new, had):
    """Stop unless REBUILT has every layer of the build NEW that isn't in HAD, byte for byte.

    oci-delta checks the layers it puts together, but not the ones it stored
    whole. A computer believes a signed delta, so all of them are checked here.
    """
    _, wanted = content(new)
    _, made = content(rebuilt)
    if made["config"] != wanted["config"]:
        raise Problem(f"The delta leads to another image: {made['config']} and not {wanted['config']}.")
    checked = 0
    for layer, expected in zip(made["layers"], settings(new)["rootfs"]["diff_ids"], strict=True):
        if expected in had:
            continue
        try:
            with gzip.open(blob(rebuilt, layer["digest"])) as file:
                actual = "sha256:" + hashlib.file_digest(file, "sha256").hexdigest()
        except (OSError, EOFError) as error:
            raise Problem(f"The layer {expected} can't be read after the update: {error}") from error
        if actual != expected:
            raise Problem(f"The layer {expected} came out as {actual}.")
        checked += 1
    return checked


def make(edition, folder):
    """Make the delta that is missing before EDITION's latest, as FOLDER/delta."""
    repository = f"{images.REGISTRY}/{edition}"
    folder = folder.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "tmp").mkdir()
    with tempfile.TemporaryDirectory(prefix="monolith-delta-") as scratch:
        rule = images.signature_rule(Path(scratch), repository)
        latest, new = build(repository, "latest")
        start = day_before(repository, latest) if pull_request() else chain_end(repository, latest, rule)
        if start is None:
            print(f"{edition}: the deltas already lead to latest. Nothing to do.")
            return
        _, old = manifest(f"{repository}@{start}")
        unchanged = {layer["digest"] for layer in old["layers"]} & {layer["digest"] for layer in new["layers"]}
        fetch(f"{repository}@{start}", old["layers"], unchanged, folder / "old", rule)
        fetch(f"{repository}@{latest}", new["layers"], unchanged, folder / "new", rule)

    had, has = settings(folder / "old"), settings(folder / "new")
    release = str(has["config"].get("Labels", {}).get(images.VERSION_LABEL, "")).split(".")[0]
    if not release.isdigit():
        raise Problem(f"{repository}:latest doesn't name its Fedora release in {images.VERSION_LABEL}.")
    install_oci_delta(release, folder / "tool")
    # One file at a time, because comparing one of the browsers alone takes 6 GB of memory.
    # The limit it lifts is there to save that memory, and would send the browsers whole.
    oci_delta(folder, "create", "--statistics", "--jobs", "1", "--max-bsdiff-size", "0",
              "oci:/work/old", "oci:/work/new", "oci:/work/untried")

    unpack([layer for layer in old["layers"] if layer["digest"] not in unchanged], folder / "old", folder / "files")
    oci_delta(folder, "apply", "--quiet", "--directory", "/work/files", "oci:/work/untried", "oci:/work/rebuilt")
    checked = compare(folder / "rebuilt", folder / "new", set(had["rootfs"]["diff_ids"]))
    _, delta = content(folder / "untried")
    if (delta["annotations"].get(SOURCE), delta["annotations"].get(TARGET)) != (start, latest):
        raise Problem(f"The delta says it leads from {delta['annotations'].get(SOURCE)} "
                      f"to {delta['annotations'].get(TARGET)}.")
    (folder / "untried").rename(folder / "delta")

    whole = sum(layer["size"] for layer in new["layers"] if layer["digest"] not in unchanged)
    small = sum(layer["size"] for layer in delta["layers"])
    before, after = (image["created"][:16].replace("T", " ") for image in (had, has))
    said = (f"{edition}: {small / 1e6:.0f} MB instead of {whole / 1e6:.0f} MB, "
            f"from the build of {before} UTC to the one of {after} UTC.")
    print(f"{said} All {checked} changed layers came out right.")
    images.tell("GITHUB_STEP_SUMMARY", said)


def push(edition, folder):
    """Sign the delta `make` left in FOLDER and push it."""
    layout = folder.resolve() / "delta"
    if not layout.is_dir():
        print(f"{edition}: no delta was made, so there is none to push.")
        return
    number = pull_request()
    if number is None and os.environ.get("GITHUB_REF") != images.MAIN:
        raise Problem(f"Only main pushes deltas. This is {os.environ.get('GITHUB_REF')}.")
    key = os.environ.pop("SIGNING_KEY", "")
    if not key:
        raise Problem("There is no key to sign the delta with, and no computer takes an unsigned one.")
    repository = f"{images.REGISTRY}/{edition}"
    digest, delta = content(layout)
    target = f"{repository}:{f'pr-{number}-delta' if number else chain_tag(delta['annotations'][SOURCE])}"
    with tempfile.TemporaryDirectory(prefix="monolith-delta-") as scratch:
        rule = images.signature_rule(Path(scratch), repository)
        private = Path(scratch, "cosign.key")
        private.touch(mode=0o600)
        private.write_text(key)
        password = Path(scratch, "password")  # the key has none
        password.touch()
        try:
            # The second half of the rule says that signatures are kept in the registry.
            images.skopeo("--insecure-policy", *rule[rule.index("--registries.d"):], "copy", "--preserve-digests",
                          "--sign-by-sigstore-private-key", str(private), "--sign-passphrase-file", str(password),
                          f"oci:{layout}", f"docker://{target}")
        except Problem as problem:
            raise Problem(f"Could not push {target}: {problem}") from problem
        there = images.digest_of(target)
        if there != digest:
            raise Problem(f"{target} is {there} after the push, not {digest}.")
        refused = images.refusal(f"{repository}@{digest}", rule)
        if refused is not None:
            raise Problem(f"A Monolith computer would refuse {target}: {refused}.")
    print(f"{target} is now {digest}, signed with Monolith's key.")
    images.tell("GITHUB_STEP_SUMMARY", f"\nPushed as `{target}`.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Make the small update that leads from one build to the next.")
    parser.add_argument("command", choices=("make", "push"))
    parser.add_argument("edition")
    parser.add_argument("folder", type=Path)
    arguments = parser.parse_args(argv)
    try:
        {"make": make, "push": push}[arguments.command](arguments.edition, arguments.folder)
    except Problem as problem:
        # GitHub shows an ::error:: line on the run's front page.
        print(f"::error::{problem}" if os.environ.get("GITHUB_ACTIONS") else f"update-deltas.py: {problem}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
