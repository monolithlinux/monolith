#!/usr/bin/env python3
"""Helium is the default browser in every place where Monolith names a browser.

/etc/xdg/mimeapps.list says which browser opens links and web pages. The KDE
panel and start menu pin a browser first, and so does the COSMIC dock. All of
them have to name the same browser. The image build also asks the finished
image which browser it would use; that part of recipes/common.yml runs here
against a stand-in for the image's `gio`.
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
MIMEAPPS = ROOT / "files/system/etc/xdg/mimeapps.list"
KDE_LAYOUT = ROOT / ("files/kde/usr/share/plasma/layout-templates/"
                     "org.kde.plasma.desktop.defaultPanel/contents/layout.js")
COSMIC_DOCK = ROOT / "files/cosmic/usr/share/cosmic/com.system76.CosmicAppList/v1/favorites"
COMMON = ROOT / "recipes/common.yml"
COSMIC = ROOT / "recipes/cosmic.yml"

BROWSER = "helium.desktop"
OTHER = "brave-origin-nightly.desktop"
# What a desktop looks up when it opens a link or a saved web page.
WEB_TYPES = ["text/html", "application/xhtml+xml", "x-scheme-handler/http", "x-scheme-handler/https"]
DESKTOPS = ["KDE", "COSMIC"]

# Runs the panel template the way Plasma does on a first login and prints what
# it wrote into each widget's settings.
RUN_LAYOUT = """
const written = {};
function widget(name) {
    return {currentConfigGroup: [], writeConfig(key, value) { (written[name] = written[name] || {})[key] = value; }};
}
const context = {
    Panel: function () { this.screen = 0; this.formFactor = "horizontal"; this.addWidget = widget; },
    gridUnit: 18, languageId: "en", screenGeometry: () => ({width: 1920, height: 1080}),
};
require("vm").runInNewContext(require("fs").readFileSync(process.argv[1], "utf8"), context);
process.stdout.write(JSON.stringify(written));
"""

# Answers like the image's `gio mime TYPE`, from a table of the test's own.
FAKE_GIO = """#!%s
import json, os, sys
with open(os.environ["ANSWERS"], encoding="utf-8") as handle:
    answers = json.load(handle)
if sys.argv[1:2] != ["mime"] or len(sys.argv) != 3:
    sys.exit(2)
kind = sys.argv[2]
answer = answers.get(os.environ.get("XDG_CURRENT_DESKTOP", ""), {}).get(kind)
if answer == "gio fails":
    sys.exit(1)
if answer is None:
    text = "No default applications for \\u201c%%s\\u201d\\n" %% kind
else:
    text = ("Default application for \\u201c%%s\\u201d: %%s\\nRegistered applications:\\n\\t%%s\\n"
            "Recommended applications:\\n\\t%%s\\n" %% (kind, answer, answer, answer))
sys.stdout.buffer.write(text.encode("utf-8"))
"""


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def default_applications(text):
    """A mimeapps.list's [Default Applications] as {type: [launcher entries]}; any other group is refused."""
    found = {}
    group = None
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            group = line
            continue
        kind, equals, value = line.partition("=")
        if group != "[Default Applications]" or not equals or kind in found:
            raise ValueError(f"line {number} is not a new type=program line of [Default Applications]: {line}")
        found[kind] = [entry for entry in value.split(";") if entry]
    return found


def kde_pins():
    """What the panel template gives the task manager and the start menu: (launchers, favorites)."""
    done = subprocess.run(["node", "-e", RUN_LAYOUT, str(KDE_LAYOUT)], capture_output=True, text=True, check=True)
    written = json.loads(done.stdout)
    return (written["org.kde.plasma.icontasks"]["launchers"].split(","),
            written["org.kde.plasma.kickoff"]["favorites"].split(","))


def build_check():
    """The lines of the image build's Helium check that ask for the default browser, as a script."""
    lines = read(COMMON).split("\n")
    starts = [index for index, line in enumerate(lines) if line.lstrip().startswith("for desktop in ")]
    if len(starts) != 1:
        raise ValueError(f"recipes/common.yml has {len(starts)} loops over desktops, not one")
    first = lines[starts[0]]
    indent = first[:len(first) - len(first.lstrip())]
    end = next(index for index in range(starts[0], len(lines)) if lines[index] == indent + "done")
    return "\n".join(line[len(indent):] for line in lines[starts[0]:end + 1]) + "\n"


def loop_words(script, variable):
    """The words a `for VARIABLE in ...; do` line of the script goes through."""
    found = re.search(r"^ *for %s in (.+); do$" % variable, script, re.MULTILINE)
    return found.group(1).split() if found else []


class DefaultBrowser(unittest.TestCase):
    def test_links_and_web_pages_open_in_helium(self):
        self.assertEqual(default_applications(read(MIMEAPPS)), {kind: [BROWSER] for kind in WEB_TYPES})

    def test_the_kde_panel_and_start_menu_pin_it_first(self):
        launchers, favorites = kde_pins()
        self.assertEqual(launchers[0], "applications:" + BROWSER)
        self.assertEqual(favorites[0], BROWSER)
        # The start menu's favorites are the panel's pins, in the same order.
        self.assertEqual(launchers, ["applications:" + entry for entry in favorites])
        self.assertEqual(len(favorites), 5)

    def test_the_cosmic_dock_pins_it_first(self):
        pins = re.findall(r'"([^"]+)"', read(COSMIC_DOCK))
        self.assertEqual(pins[0] + ".desktop", BROWSER)
        self.assertEqual(len(pins), 5)

    def test_the_cosmic_build_looks_for_the_docks_browser(self):
        recipe = read(COSMIC)
        self.assertIn(f"          /usr/share/applications/{BROWSER} \\\n", recipe)
        self.assertIn("        grep -q '\"%s\"' /usr/share/cosmic/com.system76.CosmicAppList/v1/favorites\n"
                      % BROWSER.removesuffix(".desktop"), recipe)


class BuildCheck(unittest.TestCase):
    """The build's question to the image, run against answers made up here."""

    @classmethod
    def setUpClass(cls):
        cls.script = build_check()
        cls.work = Path(tempfile.mkdtemp(prefix="default-browser-test."))
        cls.addClassCleanup(shutil.rmtree, cls.work)
        programs = cls.work / "bin"
        programs.mkdir()
        gio = programs / "gio"
        gio.write_text(FAKE_GIO % sys.executable, encoding="utf-8")
        gio.chmod(0o755)
        # The check's only other program. /usr/bin stays off PATH, so nothing of the runner's own answers.
        (programs / "sed").symlink_to(shutil.which("sed") or "/usr/bin/sed")
        cls.programs = programs

    def run_check(self, answers):
        table = self.work / "answers.json"
        table.write_text(json.dumps(answers), encoding="utf-8")
        return subprocess.run(["/bin/bash", "-c", "set -euo pipefail\n" + self.script], capture_output=True, text=True,
                              env={"PATH": str(self.programs), "ANSWERS": str(table)})

    def as_listed(self):
        """Every desktop answering what Monolith's own list says."""
        listed = {kind: entries[0] for kind, entries in default_applications(read(MIMEAPPS)).items()}
        return {desktop: dict(listed) for desktop in DESKTOPS}

    def test_it_asks_for_the_types_the_list_sets(self):
        self.assertEqual(sorted(loop_words(self.script, "type")), sorted(default_applications(read(MIMEAPPS))))
        self.assertEqual(loop_words(self.script, "desktop"), DESKTOPS)

    def test_it_passes_when_the_image_answers_what_the_list_says(self):
        done = self.run_check(self.as_listed())
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_it_stops_the_build_when_another_browser_answers(self):
        for desktop in DESKTOPS:
            for kind in WEB_TYPES:
                with self.subTest(desktop=desktop, kind=kind):
                    answers = self.as_listed()
                    answers[desktop][kind] = OTHER
                    self.assertNotEqual(self.run_check(answers).returncode, 0)

    def test_it_stops_the_build_when_nothing_answers(self):
        for desktop in DESKTOPS:
            for kind in WEB_TYPES:
                for answer in (None, "gio fails"):
                    with self.subTest(desktop=desktop, kind=kind, answer=answer):
                        answers = self.as_listed()
                        if answer is None:
                            del answers[desktop][kind]
                        else:
                            answers[desktop][kind] = answer
                        self.assertNotEqual(self.run_check(answers).returncode, 0)


if __name__ == "__main__":
    unittest.main()
