#!/usr/bin/env python3
"""Offline checks for Monolith News feeds, read state, the login check, and the window's colors.

The window is drawn with Qt through PySide6 or PyQt6, whichever a computer has. CI's
runner has neither, so the tests that open a window only run where one is installed.
Where both are, NEWS_TEST_QT=PySide6 or NEWS_TEST_QT=PyQt6 picks one: the other is
hidden from the tests and from the app. Run them once with each.
"""

import ast
import configparser
import datetime
import importlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import traceback
import types
import unittest
from unittest import mock
import urllib.error

sys.dont_write_bytecode = True


ROOT = Path(__file__).resolve().parents[1]
# Monolith News is in the layer every edition gets.
SHARED = ROOT / "files/system"
APP = SHARED / "usr/bin/monolith-news"
LOGIN_ENTRY = SHARED / "etc/xdg/autostart/monolith-news.desktop"
CHECK = ROOT / "files/scripts/check-monolith-news.py"
BINDINGS = ("PySide6", "PyQt6")
# QPalette::ColorRole in Qt 6.6 and later, without NoRole.
QT_PALETTE_ROLES = {
    "WindowText", "Button", "Light", "Midlight", "Dark", "Mid", "Text", "BrightText", "ButtonText",
    "Base", "Window", "Shadow", "Highlight", "HighlightedText", "Link", "LinkVisited",
    "AlternateBase", "ToolTipBase", "ToolTipText", "PlaceholderText", "Accent",
}
# What the window builds from QtWidgets and from its own classes that isn't a widget.
NOT_WIDGETS = {"QApplication", "QVBoxLayout", "QHBoxLayout", "FlowLayout", "QListWidgetItem",
               "QSizePolicy", "NewsDelegate", "Bridge"}
UTC = datetime.timezone.utc
WANTED_QT = os.environ.get("NEWS_TEST_QT")
if WANTED_QT in BINDINGS:
    for other in BINDINGS:
        if other != WANTED_QT:
            sys.modules[other] = None


def find_qt():
    """The binding the window tests run on, in the order the app looks for one."""
    for name in BINDINGS:
        try:
            return name, *(importlib.import_module(f"{name}.{part}")
                           for part in ("QtCore", "QtGui", "QtWidgets"))
        except ImportError:
            continue
    return None, None, None, None


QT, QtCore, QtGui, QtWidgets = find_qt()
NO_QT = "neither PySide6 nor PyQt6 is installed"


def load_app(name, path=APP):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def entry(identifier, date="2026-01-01", title="Title", body="Body.", links=None, **fields):
    """Return one [[announcements]] table; date is raw TOML so tests can pass date-times."""
    lines = ["[[announcements]]", f"id = {json.dumps(identifier)}", f"date = {date}",
             f"title = {json.dumps(title)}", f"body = {json.dumps(body)}"]
    # JSON strings, numbers, and arrays are also valid TOML values.
    lines.extend(f"{key} = {json.dumps(value)}" for key, value in fields.items())
    if links is not None:
        tables = (f"{{ label = {json.dumps(label)}, url = {json.dumps(url)} }}" for label, url in links)
        lines.append(f"links = [{', '.join(tables)}]")
    return "\n".join(lines) + "\n\n"


def feed(*entries):
    return "".join(entries).encode()


class NewsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="monolith news ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = {
            "HOME": str(self.root / "home with spaces"),
            "XDG_STATE_HOME": str(self.root / "state with spaces"),
            "XDG_CACHE_HOME": str(self.root / "cache with spaces"),
            "XDG_CONFIG_HOME": str(self.root / "config with spaces"),
            "XDG_RUNTIME_DIR": str(self.root / "runtime with spaces"),
        }
        patch = mock.patch.dict(os.environ, self.env)
        patch.start()
        self.addCleanup(patch.stop)
        # Nothing here may open a real window.
        os.environ.pop("DISPLAY", None)
        os.environ.pop("WAYLAND_DISPLAY", None)
        self.app = load_app("monolith_news_test")
        self.gui = mock.Mock(return_value=0)
        self.app.run_gui = self.gui
        self.responses = []
        self.opener = self.patch("urllib.request.urlopen", side_effect=self.respond)
        self.sleep = self.patch("time.sleep")
        # Keep expected warnings out of the test output.
        self.patch("sys.stderr", new_callable=io.StringIO)
        self.state = Path(self.env["XDG_STATE_HOME"]) / "monolith/news/state.json"
        self.cache = Path(self.env["XDG_CACHE_HOME"]) / "monolith/news/announcements.toml"
        self.override = Path(self.env["XDG_CONFIG_HOME"]) / "autostart/monolith-news.desktop"

    def patch(self, target, **kwargs):
        patcher = mock.patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def respond(self, request, timeout):
        self.assertEqual(request.full_url, self.app.FEED_URL)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return io.BytesIO(response)

    def check_gui(self, **wanted):
        given = dict(self.gui.call_args.kwargs)
        self.assertIsInstance(given.pop("computer"), self.app.Computer)
        self.assertEqual(given, wanted)

    def login(self, *responses):
        """Run the login check; return (ids, source, dismissed) for an opened window, else None."""
        self.responses = list(responses)
        for recorder in (self.gui, self.opener, self.sleep):
            recorder.reset_mock()
        self.assertEqual(self.app.main(["--autostart"]), 0)
        self.assertEqual(self.responses, [])
        if not self.gui.called:
            return None
        result, state = self.gui.call_args.args
        self.check_gui(refresh=False, record=True)
        return [announcement.id for announcement in result.announcements], result.source, state.dismissed

    def test_repository_feed_is_valid(self):
        self.assertEqual(self.app.parse_feed((ROOT / "news/announcements.toml").read_bytes())[1], [])

    def test_new_ids_reopen_but_edits_stay_dismissed(self):
        original = feed(entry("a", "2026-01-01", title="First", body="Body."))
        self.assertEqual(self.login(original), (["a"], "network", set()))
        self.app.save_state({"a"}, set())
        self.assertIsNone(self.login(original))
        edited = entry("a", "2026-05-01", title="Edited", body="New body.",
                       links=[("Details", "https://example.com/details")])
        self.assertIsNone(self.login(feed(edited)))
        self.assertEqual(self.login(feed(entry("b", "2026-06-01"), edited)), (["b", "a"], "network", {"a"}))
        # Dismissals accumulate, so ids missing from the current feed stay dismissed.
        self.app.save_state({"b"}, set())
        self.assertIsNone(self.login(feed(entry("b", "2026-06-01"), edited)))

    def test_dismissals_are_per_user(self):
        data = feed(entry("a"))
        self.assertEqual(self.login(data), (["a"], "network", set()))
        self.app.save_state({"a"}, set())
        self.assertIsNone(self.login(data))
        other = self.root / "second user"
        with mock.patch.dict(os.environ, {"HOME": str(other / "home"), "XDG_STATE_HOME": str(other / "state")}):
            self.assertEqual(self.login(data), (["a"], "network", set()))

    def test_offline_login_retries_then_uses_cache(self):
        offline = [urllib.error.URLError("offline")] * self.app.LOGIN_ATTEMPTS
        retries = [mock.call(self.app.LOGIN_RETRY_SECONDS)] * (self.app.LOGIN_ATTEMPTS - 1)
        # Without a saved feed there is nothing to show.
        self.assertIsNone(self.login(*offline))
        self.assertEqual(self.opener.call_count, self.app.LOGIN_ATTEMPTS)
        self.assertEqual(self.sleep.call_args_list, retries)
        self.assertEqual(self.login(feed(entry("a"))), (["a"], "network", set()))
        self.assertEqual(self.login(*offline), (["a"], "cache", set()))
        self.assertEqual(self.opener.call_count, self.app.LOGIN_ATTEMPTS)
        self.assertEqual(self.sleep.call_args_list, retries)

    def test_network_recovery_during_retries(self):
        data = feed(entry("a"))
        offline = urllib.error.URLError("offline")
        self.assertEqual(self.login(offline, offline, data), (["a"], "network", set()))
        self.assertEqual(self.sleep.call_count, 2)
        self.assertEqual(self.cache.read_bytes(), data)

    def test_http_error_is_not_retried(self):
        missing = urllib.error.HTTPError(self.app.FEED_URL, 404, "Not Found", {}, None)
        self.assertIsNone(self.login(missing))
        self.assertEqual(self.opener.call_count, 1)
        self.sleep.assert_not_called()

    def test_bad_download_keeps_last_good_cache(self):
        good = feed(entry("a"))
        self.assertEqual(self.login(good), (["a"], "network", set()))
        # Valid TOML if cut to the size limit, so only the size check can reject it.
        oversized = good + b"#" * (self.app.MAX_FEED_BYTES + 1 - len(good))
        downloads = {
            "invalid TOML": b"not toml [",
            "oversized": oversized,
            "no announcements array": b'title = "Monolith"\n',
        }
        for name, data in downloads.items():
            with self.subTest(name):
                self.assertEqual(self.login(data), (["a"], "cache", set()))
                self.assertEqual(self.cache.read_bytes(), good)

    def test_invalid_entries_are_skipped_and_order_is_newest_first(self):
        docs = ("Docs", "https://example.com/docs")
        announcements, problems = self.app.parse_feed(feed(
            entry("x", "2026-01-01"),
            entry("Bad ID"),
            entry("y", "2026-03-01"),
            # A rejected entry must not claim the id of a later valid one.
            entry("z", "2026-03-01T10:00:00Z"),
            entry("z", "2026-03-01"),
            entry("two-lines", title="First line\nSecond line"),
            entry("plain-http", links=[("Docs", "http://example.com/docs")]),
            entry("four-links", links=[docs] * 4),
            entry("x", "2026-02-01"),
            entry("two-line-category", category="Gaming\nNews"),
            entry("long-category", category="x" * 25),
            entry("path-not-list", install_path="monolith"),
            entry("path-number", install_path=["monolith", 3]),
            entry("long-path", install_path=["step"] * 6),
            entry("two-line-note", note="Reboot\nfirst."),
            entry("since-a-day").replace("body", "since = 2026-01-01\nbody"),
            entry("since-no-zone").replace("body", "since = 2026-01-01T10:00:00\nbody"),
        ))
        self.assertEqual([(a.id, a.date) for a in announcements], [
            ("y", datetime.date(2026, 3, 1)),
            ("z", datetime.date(2026, 3, 1)),
            ("x", datetime.date(2026, 1, 1)),
        ])
        self.assertEqual(len(problems), 14)
        for problem, index in zip(problems, (2, 4, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17)):
            self.assertTrue(problem.startswith(f"announcement {index}: "), problem)

    def test_optional_display_fields(self):
        announcements, problems = self.app.parse_feed(feed(
            entry("full", category=" Gaming ", install_path=["monolith", " Gaming ", "r2modman"],
                  note=" Reboot first. "),
            entry("bare"),
        ))
        self.assertEqual(problems, [])
        full, bare = announcements
        self.assertEqual((full.category, full.install_path, full.note),
                         ("Gaming", ("monolith", "Gaming", "r2modman"), "Reboot first."))
        self.assertEqual((bare.category, bare.install_path, bare.note), (None, (), None))

    def test_corrupt_state_is_replaced(self):
        self.state.parent.mkdir(parents=True)
        corrupt = {
            "not JSON": "not json",
            "read is not a list": json.dumps({"version": 1, "dismissed": ["a"], "read": "a"}),
        }
        for name, text in corrupt.items():
            with self.subTest(name):
                self.state.write_text(text)
                self.assertEqual(self.login(feed(entry("a"))), (["a"], "network", set()))
        self.app.save_state({"a"}, set())
        self.assertEqual(json.loads(self.state.read_text()),
                         {"version": 1, "dismissed": ["a"], "read": []})

    def test_read_state_merges_and_starts_from_older_dismissals(self):
        # Older releases saved only dismissals, after showing every announcement in full.
        self.state.parent.mkdir(parents=True)
        self.state.write_text(json.dumps({"version": 1, "dismissed": ["a"]}))
        self.assertEqual(self.app.load_state(), self.app.NewsState(frozenset({"a"}), frozenset({"a"})))
        # Saving adds to what is stored and never prunes it.
        self.app.save_state({"b"}, {"c"})
        self.assertEqual(json.loads(self.state.read_text()),
                         {"version": 1, "dismissed": ["a", "b"], "read": ["a", "c"]})
        # Once read state is stored, dismissing no longer marks announcements read.
        self.app.save_state({"d"}, set())
        self.assertEqual(self.app.load_state(),
                         self.app.NewsState(frozenset({"a", "b", "d"}), frozenset({"a", "c"})))

    def test_login_switch_override(self):
        self.assertTrue(self.app.login_check_enabled())
        self.app.set_login_check(False)
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        self.assertEqual(parser.read(self.override, encoding="utf-8"), [str(self.override)])
        self.assertEqual(parser["Desktop Entry"]["Hidden"], "true")
        # Plasma's Autostart page runs this copy once re-enabled, so it must match the system entry.
        system = LOGIN_ENTRY.read_text()
        self.assertEqual(self.override.read_text(), system + "Hidden=true\n")
        self.assertFalse(self.app.login_check_enabled())
        self.assertIsNone(self.login())
        self.opener.assert_not_called()
        # Plasma's Autostart page re-enables an entry by deleting its Hidden key.
        self.override.write_text(self.override.read_text().replace("Hidden=true\n", ""))
        self.assertTrue(self.app.login_check_enabled())
        self.app.set_login_check(False)
        self.app.set_login_check(True)
        self.assertFalse(self.override.exists())

    def test_login_entry_is_the_same_on_every_desktop(self):
        # What starts login entries starts one that names desktops on those only.
        for where, entry_text in (("the system entry", LOGIN_ENTRY.read_text()),
                                  ("the user's copy", self.app.LOGIN_OVERRIDE)):
            self.assertNotRegex(entry_text, r"(?m)^(OnlyShowIn|NotShowIn)\s*=", where)
        # One copy of the program and its launchers, where every edition gets them.
        copies = sorted(str(path.relative_to(ROOT)) for path in (ROOT / "files").rglob("monolith-news*")
                        if "__pycache__" not in path.parts)
        self.assertEqual(copies, ["files/system/etc/xdg/autostart/monolith-news.desktop",
                                  "files/system/usr/bin/monolith-news",
                                  "files/system/usr/share/applications/monolith-news.desktop"])
        # The launchers' icon comes with them, in the sizes the build checks.
        icons = sorted(int(path.parts[-3].split("x")[0])
                       for path in (SHARED / "usr/share/icons/hicolor").glob("*/apps/monolith-logo.png"))
        self.assertEqual(icons, [16, 22, 24, 32, 36, 48, 96])
        for launcher in (LOGIN_ENTRY, SHARED / "usr/share/applications/monolith-news.desktop"):
            self.assertIn("\nIcon=monolith-logo\n", launcher.read_text(), launcher.name)

    def test_every_edition_opens_the_window_in_its_build(self):
        recipes = sorted((ROOT / "recipes").glob("recipe-*.yml"))
        self.assertGreaterEqual(len(recipes), 2)
        for recipe in recipes:
            with self.subTest(recipe.name):
                text = recipe.read_text(encoding="utf-8")
                # The check comes after the last package change, so before the initramfs.
                self.assertRegex(text, r"(?ms)^  - type: script\n    scripts:\n(?:      - \S+\n)*"
                                       r"      - check-monolith-news\.py\n.*^  - type: initramfs$")
                # A Qt for Python is among the packages the edition installs.
                parts = re.findall(r"(?m)^  - from-file: (\S+)$", text)
                installed = "".join((ROOT / "recipes" / part).read_text(encoding="utf-8") for part in parts)
                self.assertRegex(installed, r"(?m)^        - python3-(pyside6|pyqt6-base)$")

    def fake_qt(self, name, signal):
        """Stand-ins for a binding's modules, as sys.modules entries."""
        package = types.ModuleType(name)
        modules = {name: package}
        for part in ("QtCore", "QtGui", "QtNetwork", "QtWidgets"):
            modules[f"{name}.{part}"] = module = types.ModuleType(f"{name}.{part}")
            setattr(package, part, module)
        setattr(package.QtCore, signal, f"{name}'s signal class")
        return modules

    def test_qt_comes_from_pyside6_or_else_from_pyqt6(self):
        pyside, pyqt = self.fake_qt("PySide6", "Signal"), self.fake_qt("PyQt6", "pyqtSignal")
        neither = dict.fromkeys(BINDINGS)
        default = sys.__excepthook__
        with mock.patch.object(sys, "excepthook", default):
            with mock.patch.dict(sys.modules, pyside | pyqt):
                qt = self.app.load_qt()
                self.assertEqual((qt.name, qt.Signal), ("PySide6", "PySide6's signal class"))
                for part in ("QtCore", "QtGui", "QtNetwork", "QtWidgets"):
                    self.assertIs(getattr(qt, part), pyside[f"PySide6.{part}"])
                # PySide6 prints an error raised in a handler and carries on by itself.
                self.assertIs(sys.excepthook, default)
            with mock.patch.dict(sys.modules, neither | pyqt):
                qt = self.app.load_qt()
                self.assertEqual((qt.name, qt.Signal), ("PyQt6", "PyQt6's signal class"))
                for part in ("QtCore", "QtGui", "QtNetwork", "QtWidgets"):
                    self.assertIs(getattr(qt, part), pyqt[f"PyQt6.{part}"])
                # PyQt6 ends the program on such an error unless the program reports it.
                self.assertIs(sys.excepthook, traceback.print_exception)
            with mock.patch.dict(sys.modules, neither):
                with self.assertRaisesRegex(ImportError, r"\AMonolith News needs PySide6 or PyQt6\. "
                                                         r"PySide6: .+\. PyQt6: .+\.\Z"):
                    self.app.load_qt()

        # Whoever reports errors already keeps doing it.
        def other_hook(*error):
            del error

        with mock.patch.object(sys, "excepthook", other_hook), mock.patch.dict(sys.modules, neither | pyqt):
            self.app.load_qt()
            self.assertIs(sys.excepthook, other_hook)

    def test_only_the_loader_names_a_qt_binding(self):
        # Anything else that did would work with one binding and not the other.
        source = APP.read_text(encoding="utf-8")
        tree = ast.parse(source)
        loader = next(node for node in ast.walk(tree)
                      if isinstance(node, ast.FunctionDef) and node.name == "load_qt")
        lines = source.splitlines()
        outside = "\n".join(lines[:loader.lineno - 1] + lines[loader.end_lineno:])
        for name in (*BINDINGS, "pyqtSignal", "QtCore.Signal", "shiboken", "sip"):
            self.assertNotRegex(outside, rf"\b{name}\b")
        imported = sorted(node.module for node in ast.walk(loader) if isinstance(node, ast.ImportFrom))
        self.assertEqual(imported, ["PyQt6", "PySide6"])
        # Both window builders ask the loader.
        callers = sorted(node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                         and any(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                                 and call.func.id == "load_qt" for call in ast.walk(node)))
        self.assertEqual(callers, ["run_gui", "widget_classes"])

    def test_preview_leaves_user_state_untouched(self):
        path = self.root / "preview feed.toml"
        path.write_bytes(feed(entry("a", "2026-01-01"), entry("b", "2026-02-01")))
        self.assertEqual(self.app.main(["--preview", str(path)]), 0)
        result, state = self.gui.call_args.args
        self.assertEqual([announcement.id for announcement in result.announcements], ["b", "a"])
        self.assertEqual(state, self.app.NewsState(frozenset(), frozenset()))
        self.check_gui(refresh=False, record=False)
        self.opener.assert_not_called()
        for variable in ("XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME"):
            self.assertFalse(Path(self.env[variable]).exists(), variable)
        path.write_text("not toml [")
        self.gui.reset_mock()
        self.assertEqual(self.app.main(["--preview", str(path)]), 1)
        self.gui.assert_not_called()

    def test_palette_has_a_color_for_every_role(self):
        # A role the table leaves out would follow the desktop's color scheme.
        self.assertEqual(set(self.app.PALETTE), QT_PALETTE_ROLES)
        self.assertLessEqual(set(self.app.PALETTE_UNFOCUSED), QT_PALETTE_ROLES)
        for role, color in [*self.app.PALETTE.items(), *self.app.PALETTE_UNFOCUSED.items()]:
            self.assertRegex(color, r"\A#[0-9a-f]{6}\Z", role)

    def test_every_widget_is_created_with_the_palette(self):
        tree = ast.parse(APP.read_text(encoding="utf-8"))
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        widgets = []
        bare = []
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in ("QtWidgets", "ui")
                    and node.func.attr not in NOT_WIDGETS):
                continue
            created = f"{node.func.value.id}.{node.func.attr}() on line {node.lineno}"
            widgets.append(created)
            parent = parents[node]
            if not (isinstance(parent, ast.Call) and isinstance(parent.func, ast.Name)
                    and parent.func.id == "themed" and parent.args[:1] == [node]):
                bare.append(created)
        # The scan found the window's widgets, and each one is themed(...)'s first argument.
        self.assertGreater(len(widgets), 10)
        self.assertEqual(bare, [], "wrap these in themed(...), or add a class that isn't a widget "
                                   "to NOT_WIDGETS")
        # Nothing else sets a palette, so no widget gets colors that skip the table.
        setters = [node.lineno for node in ast.walk(tree)
                   if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                   and node.func.attr == "setPalette"]
        self.assertEqual(len(setters), 1, setters)
        themed = next(node for node in ast.walk(tree)
                      if isinstance(node, ast.FunctionDef) and node.name == "themed")
        self.assertTrue(themed.lineno < setters[0] <= themed.end_lineno)

    def test_focus_frame_takes_the_selection_color(self):
        # Breeze builds this widget itself, so only the style sheet can reach it.
        self.assertIn(f"QFocusFrame {{ selection-background-color: {self.app.Color.SELECTION}; }}",
                      self.app.STYLESHEET)


def deployment(version_day, digest="sha256:aa", tag="latest", image="ghcr.io/monolithlinux/kde", **more):
    built = datetime.datetime(2026, 12, version_day, 12, tzinfo=UTC)
    return {"container-image-reference": f"ostree-image-signed:docker://{image}:{tag}",
            "container-image-reference-digest": digest, "timestamp": int(built.timestamp()), **more}


class ComputerTests(unittest.TestCase):
    """What the window makes of rpm-ostree, the catalog and a running update."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="monolith news computer ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        patch = mock.patch.dict(os.environ, {
            "HOME": str(self.root), "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_RUNTIME_DIR": str(self.root / "run"), "PATH": str(self.root / "bin")})
        patch.start()
        self.addCleanup(patch.stop)
        (self.root / "bin").mkdir()
        self.app = load_app("monolith_news_computer_test")

    def program(self, name, text):
        path = self.root / "bin" / name
        path.write_text(f"#!/bin/bash\n{text}\n", encoding="utf-8")
        path.chmod(0o755)

    def read(self, *deployments, newest=("sha256:aa",), days=None, transaction=None):
        return self.app.read_status({"deployments": list(deployments), "transaction": transaction},
                                    None if newest is None else frozenset(newest), days)

    def test_every_state(self):
        here, new = deployment(15, booted=True), deployment(29, "sha256:bb")
        say = self.app.panel_for
        cases = (
            (self.read(here), "current", "Up to date", "You're on the Dec 15 build.", ["check"]),
            (self.read(here, newest=("sha256:bb",)), "available", "Update available",
             "You're on the Dec 15 build.", ["update"]),
            (self.read(new, here), "restart", "Ready to restart", "Dec 29 build downloaded.", ["restart"]),
            (self.read(here, newest=None), "offline", "Couldn't check for updates",
             "You're on the Dec 15 build.", ["check"]),
            (self.read(here, days=6), "current", "Up to date", "You're on the Dec 15 build.", ["check"]),
            (self.read(here, days=7), "apps", "Time to update your apps",
             "The last full update was 7 days ago.", ["update"]),
            (self.read(deployment(15, tag="20261215", booted=True), newest=("sha256:bb",)), "paused",
             "Updates are paused", "You went back to the Dec 15 build.", ["resume"]),
            (self.read(here, transaction=["AutomaticUpdateTrigger", ":1.4", "/"]), "busy",
             "Updating in the background", "The daily update is running.", []),
            (self.read(here, transaction=["PkgChange", ":1.4", "/"]), "busy",
             "Updating in the background", "Another update is running.", []),
            (self.read(deployment(29, tag="20261110"), here), "restart", "Ready to restart",
             "Your next restart switches to another build.", ["restart"]),
            (self.read(deployment(15), here), "restart", "Ready to restart",
             "A change to your system is waiting.", ["restart"]),
            (self.read(deployment(15, image="ghcr.io/ublue-os/bazzite", booted=True)), "unknown",
             "Update everything", "Monolith, your apps and your tools.", ["update"]),
            (self.read(), "unknown", "Update everything", "Monolith, your apps and your tools.", ["update"]),
        )
        for status, state, title, text, actions in cases:
            with self.subTest(state=state, text=text):
                panel = say(status)
                self.assertEqual((status.state, panel.title, panel.text), (state, title, text))
                self.assertEqual([action for action, _label, _main in panel.buttons], actions)
        for broken in (None, [], {"deployments": None}, {"deployments": ["x"]}):
            self.assertEqual(self.app.read_status(broken, None, None).state, "unknown")

    def test_a_layered_computer_goes_by_its_base_image(self):
        layered = deployment(20, booted=True, **{"base-timestamp": deployment(15)["timestamp"]})
        self.assertEqual(self.read(layered).running.day, "Dec 15")

    def test_a_run_and_how_it_ended(self):
        say, run = self.app.panel_for, self.app.Run
        status = self.read(deployment(15, booted=True), newest=("sha256:bb",))
        going = say(status, run(True, "run", "flatpak", "Flatpaks", 2, 4, 0.6))
        self.assertEqual((going.title, going.text, going.progress, going.sun, going.buttons),
                         ("Updating Flatpaks", "Step 2 of 4. You can keep working.", 0.6, 0.6, ()))
        self.assertEqual(say(status, run(True)).text, "Getting ready.")
        self.assertEqual(say(status, run(True, "run", "firmware", "Firmware", 4, 4)).title, "Checking firmware")
        one = say(status, ended=run(False, "done", failed=(("Monolith", "No connection"),)))
        self.assertEqual((one.title, one.text), ("Update didn't finish", "Monolith: No connection"))
        two = say(status, ended=run(False, "done", failed=(("Monolith", "x"), ("Flatpaks", "y"))))
        self.assertEqual(two.text, "Monolith and Flatpaks didn't update.")
        self.assertEqual(say(status, ended=run(False, "run")).title, "Update stopped")
        self.assertEqual(say(status, ended=run(False, "done")).title, "Update available")
        # A build that waits still wants its restart when something else failed.
        waiting = self.read(deployment(29, "sha256:bb"), deployment(15, booted=True))
        after = say(waiting, ended=run(False, "done", failed=(("Flatpaks", "y"),)))
        self.assertEqual((after.title, after.text),
                         ("Ready to restart", "Dec 29 build downloaded. Flatpaks didn't update."))
        self.assertEqual([b[0] for b in say(waiting, asking=True).buttons], ["later", "reboot"])

    def test_where_an_announcement_belongs(self):
        def story(day, since=None):
            data = entry("a", f"2026-12-{day:02}")
            if since:
                data = data.replace("body", f"since = {since}\nbody")
            return self.app.parse_feed(feed(data))[0][0]

        here, new = deployment(15, booted=True), deployment(20, "sha256:bb")
        status = self.read(new, here)
        for announcement, place in ((story(14), "here"), (story(15), "here"), (story(16), "restart"),
                                    (story(20), "restart"), (story(21), "next"),
                                    # A time decides where the day alone can't.
                                    (story(15, "2026-12-15T11:59:00Z"), "here"),
                                    (story(15, "2026-12-15T12:01:00Z"), "restart")):
            self.assertEqual(self.app.where(announcement, status), place)
        self.assertEqual(self.app.where(story(14), None), "")
        self.assertEqual(self.app.where(story(14), self.app.Status("unknown")), "")
        # An evening in Chicago is the next day in UTC.
        late = {**here, "timestamp": int(datetime.datetime(2026, 12, 16, 3, tzinfo=UTC).timestamp())}
        self.assertEqual(self.app.where(story(16), self.read(late)), "next")

    def test_only_update_hints_are_left_out(self):
        for note in ("Not there yet? Update Monolith and reboot first.",
                     "Don't see System tools yet? Update Monolith and restart first."):
            self.assertRegex(note, self.app.UPDATE_HINT)
        self.assertNotRegex("Update Monolith and reboot first. Then sign in again.", self.app.UPDATE_HINT)

    def test_the_newest_build_is_looked_up_once(self):
        status = json.dumps({"deployments": [deployment(15, booted=True)]})
        self.program("rpm-ostree", f"echo '{status}'")
        self.program("skopeo", f"""echo x >>'{self.root}/asked'; echo '{{"manifests": [{{"digest": "sha256:aa"}}]}}'""")
        computer = self.app.Computer()
        self.assertEqual([computer.status(check).state for check in (True, False, True)], ["current"] * 3)
        self.assertEqual((self.root / "asked").read_text(), "x\nx\n")
        self.program("skopeo", """echo '{"manifests": [{"digest": "sha256:bb"}]}'""")
        self.assertEqual(computer.status(True).state, "available")
        self.program("skopeo", "exit 1")
        self.assertEqual(computer.status(True).state, "offline")
        # The full update's record is the updater's own.
        self.assertIn('"monolith/update-reminder/last-update"',
                      (SHARED / "usr/libexec/monolith/update").read_text(encoding="utf-8"))

    def test_terminals(self):
        computer = self.app.Computer()
        self.assertIsNone(computer.terminal())
        self.assertFalse(computer.in_terminal("true"))
        self.program("cosmic-term", "")
        self.assertEqual(computer.terminal()[:2], ["cosmic-term", "-e"])
        # What it runs gets its words unharmed, and waits for Enter.
        ran = subprocess.run(["/bin/bash", *computer.terminal()[3:], "/bin/echo", "a b", "$c"], input="\n",
                             capture_output=True, text=True, check=False)
        self.assertEqual(ran.stdout, "a b $c\n\nPress Enter to close this window.")
        self.program("ghostty", "")
        self.assertEqual(computer.terminal(), ["ghostty", "--wait-after-command=true", "-e"])

    def test_the_updaters_progress_file(self):
        """The updater writes it and News reads it, so try the two together."""
        self.assertIsNone(self.app.Computer.run())
        (self.root / "run").mkdir()
        updater = load_app("monolith_update_for_news", SHARED / "usr/libexec/monolith/update")
        session = updater.Session(updater.Log(None))
        session.found = [updater.System(), updater.Firmware()]
        session.step, session.phase = session.found[0], "run"
        session.step.state, session.step.fraction = "running", 0.5
        follow = updater.Follow(session)
        follow.tell(force=True)
        # News asks from another process, so here the lock is asked for by one.
        code = ("import importlib.machinery as m, importlib.util as u, sys\nsys.dont_write_bytecode = True\n"
                f"l = m.SourceFileLoader('n', {str(APP)!r}); n = u.module_from_spec(u.spec_from_loader('n', l))\n"
                "sys.modules['n'] = n; l.exec_module(n); r = n.Computer.run()\n"
                "print(r.alive, r.phase, r.step, r.title, r.number, r.count, r.progress, r.failed)")

        def news():
            return subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True,
                                  check=True).stdout.strip()

        self.assertEqual(news(), "True run system Monolith 1 2 0.4 ()")
        session.step.state, session.step.result = "done", updater.Result(updater.FAIL, "No connection")
        session.step, session.phase = None, "done"
        follow.close()
        self.assertEqual(news(), "False done   0 2 0.8 (('Monolith', 'No connection'),)")
        (self.root / "run/monolith-update/progress.json").write_text("{")
        self.assertIsNone(self.app.Computer.run())


@unittest.skipIf(QT is None, NO_QT)
class WindowTests(unittest.TestCase):
    """Build the real window off screen and read back every widget's palette."""

    BODY = "A paragraph with **bold**, `code` and [a link](https://example.com/).\n\n- a bullet"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="monolith news window ")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        env = {name: str(root / name) for name in (
            "HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR")}
        env["QT_QPA_PLATFORM"] = "offscreen"
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.app = load_app("monolith_news_window_test")
        self.qt = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["monolith-news-test"])
        self.roles = [role for role in QtGui.QPalette.ColorRole
                      if role.name not in ("NoRole", "NColorRoles")]
        self.groups = [QtGui.QPalette.ColorGroup.Active, QtGui.QPalette.ColorGroup.Inactive,
                       QtGui.QPalette.ColorGroup.Disabled]
        self.addCleanup(self.close_windows)

    def close_windows(self):
        """No test's window is left for the next test to find."""
        for widget in self.qt.topLevelWidgets():
            widget.close()
            widget.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete.value)
        self.qt.processEvents()

    def window(self):
        found = [widget for widget in self.qt.topLevelWidgets() if widget.objectName() == "newsWindow"]
        self.assertEqual(len(found), 1)
        return found[0]

    def system_palette(self, color):
        palette = QtGui.QPalette()
        for role in self.roles:
            palette.setColor(role, QtGui.QColor(color))
        return palette

    def colors(self, widgets):
        return [{(group.name, role.name): widget.palette().color(group, role).name()
                 for group in self.groups for role in self.roles} for widget in widgets]

    def check_window(self):
        """Stands in for QApplication.exec: the window is built and shown, look at it."""
        window = self.window()
        news_list = window.findChild(QtWidgets.QListWidget)

        def widgets():
            return [window, *window.findChildren(QtWidgets.QWidget)]

        def assert_all_roles_set():
            for widget in widgets():
                unset = [f"{group.name} {role.name}" for group in self.groups for role in self.roles
                         if not widget.palette().isBrushSet(group, role)]
                self.assertEqual(unset, [], f"{widget.metaObject().className()} leaves these roles "
                                            "to the desktop's color scheme")

        assert_all_roles_set()
        body = window.findChild(QtWidgets.QTextBrowser)
        active, inactive = self.groups[:2]
        role = QtGui.QPalette.ColorRole
        self.assertEqual(body.palette().color(active, role.Text).name(), self.app.Color.BODY)
        self.assertEqual(body.palette().color(active, role.Highlight).name(), self.app.Color.SELECTION)
        self.assertEqual(body.palette().color(inactive, role.Highlight).name(),
                         self.app.Color.SELECTION_UNFOCUSED)
        self.assertEqual(body.viewport().palette().color(active, role.Window).name(),
                         self.app.Color.WINDOW)
        self.assertEqual(news_list.viewport().palette().color(active, role.Base).name(),
                         self.app.Color.SIDEBAR)
        reading = window.findChild(QtWidgets.QScrollArea)
        self.assertEqual(reading.viewport().palette().color(active, role.Window).name(),
                         self.app.Color.GUTTER)
        # Breeze outlines a body that Tab moved to with a QFocusFrame it builds like this.
        frame = QtWidgets.QFocusFrame(body)
        frame.setWidget(body)
        frame.ensurePolished()
        self.assertEqual(frame.palette().color(active, role.Highlight).name(),
                         self.app.Color.SELECTION)
        frame.setWidget(None)
        frame.setParent(None)
        # The desktop's color scheme changes while the window is open.
        before = widgets()
        colors = self.colors(before)
        QtWidgets.QApplication.setPalette(self.system_palette("#00ff00"))
        QtCore.QCoreApplication.sendEvent(self.qt, QtCore.QEvent(QtCore.QEvent.Type.ApplicationPaletteChange))
        self.qt.processEvents()
        self.assertEqual(self.colors(before), colors)
        # Opening another announcement replaces the article's widgets with new ones.
        news_list.setCurrentRow(1)
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete.value)
        self.qt.processEvents()
        self.assertEqual([view.toPlainText() for view in window.findChildren(QtWidgets.QTextBrowser)],
                         ["Second body."])
        assert_all_roles_set()
        self.checked = True
        return 0

    def test_no_widget_takes_colors_from_the_system_palette(self):
        announcements, problems = self.app.parse_feed(feed(
            entry("a", "2026-02-01", body=self.BODY, category="Gaming", note="A note.",
                  install_path=["monolith", "Gaming"], links=[("Docs", "https://example.com/docs")]),
            entry("b", "2026-01-01", body="Second body.")))
        self.assertEqual(problems, [])
        QtWidgets.QApplication.setPalette(self.system_palette("#ff00ff"))
        self.checked = False
        with mock.patch.object(QtWidgets.QApplication, "exec", lambda *args: self.check_window()):
            # "cache" also shows the note about saved announcements.
            code = self.app.run_gui(self.app.FeedResult(tuple(announcements), "cache"),
                                    self.app.NewsState(frozenset(), frozenset()),
                                    refresh=False, record=False)
        self.assertEqual(code, 0)
        self.assertTrue(self.checked)
        # This Qt has the roles that the test without Qt expects the table to have.
        self.assertEqual({role.name for role in self.roles}, QT_PALETTE_ROLES)
        # The window was drawn with the binding these tests looked at.
        self.assertEqual(self.app.load_qt().name, QT)

    def turn_until(self, done, seconds=20):
        """Let Qt's event loop go round until DONE() holds."""
        loop = QtCore.QEventLoop()
        timer = QtCore.QTimer()
        timer.timeout.connect(lambda: done() and loop.quit())
        timer.start(10)
        QtCore.QTimer.singleShot(seconds * 1000, loop.quit)
        loop.exec()
        timer.stop()
        self.assertTrue(done(), "it never got there")

    def test_an_update_from_the_button_to_the_restart(self):
        app = self.app
        day = datetime.datetime(2026, 1, 15, 12, tzinfo=UTC)
        old = app.Build("ghcr.io/monolithlinux/kde", "latest", "sha256:aa", day)
        new = app.Build("ghcr.io/monolithlinux/kde", "latest", "sha256:bb", day + datetime.timedelta(days=30))
        did = []

        class Computer:
            """A computer that does what it's told and writes it down."""
            now, going, terminal_ok = app.Status("available", old), None, True
            apps = {"Sidra": ("sidra", "not installed")}

            def status(self, check):
                return self.now

            def run(self):
                return self.going

            def catalog(self):
                return dict(self.apps)

            def terminal(self):
                return ["ghostty"]

            def in_terminal(self, *command):
                did.append(command[1:])
                return True

            def update(self):
                did.append("update")
                return types.SimpleNamespace(poll=lambda: None)

            def restart(self):
                did.append("reboot")
                return True

        computer = Computer()
        announcements, problems = app.parse_feed(feed(
            entry("a", "2026-02-01", title="New", note="Not there yet? Update Monolith and reboot first.",
                  install_path=["monolith", "Media", "Sidra"]),
            entry("b", "2026-01-01", title="Old")))
        self.assertEqual(problems, [])

        def drive():
            window = self.window()
            rows = window.findChild(QtWidgets.QListWidget)

            def says():
                return (window.findChild(QtWidgets.QLabel, "panelTitle").text(),
                        window.findChild(QtWidgets.QLabel, "panelText").text())

            def button(text):
                return next((b for b in window.findChildren(QtWidgets.QAbstractButton)
                             if b.text() == text and b.isVisible()), None)

            def titles():
                return [rows.item(row).text() for row in range(rows.count())]

            def labels():
                return [w.text() for w in window.findChildren(QtWidgets.QLabel) if w.isVisible()]

            self.turn_until(lambda: rows.count() == 4 and button("Install"))
            self.assertEqual(titles(), ["In your next update", "New", "On this computer", "Old"])
            self.assertEqual(rows.currentRow(), 1)
            # The list says it comes with an update, so the note doesn't.
            self.assertFalse([text for text in labels() if "reboot first" in text])
            # A heading can't be picked, and the arrow keys pass it.
            self.assertFalse(rows.item(2).flags())
            button("Install").click()
            button("Update").click()
            self.assertEqual(says(), ("Updating", "Getting ready."))
            self.assertIsNone(button("Update"))
            computer.going = app.Run(True, "run", "flatpak", "Flatpaks", 2, 4, 0.5)
            self.turn_until(lambda: says()[0] == "Updating Flatpaks")
            computer.now = app.Status("restart", old, new)
            computer.going = app.Run(False, "done", count=4, progress=1.0)
            self.turn_until(lambda: button("Restart to finish"))
            self.assertEqual(titles()[0], "After you restart")
            self.assertIsNotNone(button("What changed"))
            # The link doesn't narrow the words beside the logo.
            self.assertGreater(window.findChild(QtWidgets.QLabel, "panelTitle").width(), 170)
            for text in ("Restart to finish", "Later", "Restart to finish", "Restart"):
                self.turn_until(lambda text=text: button(text))
                button(text).click()
            self.turn_until(lambda: "reboot" in did)
            self.assertEqual(did, [("install", "sidra"), "update", "reboot"])
            # An announcement picked by hand stays open when the list changes.
            rows.setCurrentRow(3)
            computer.now = app.Status("current", new)
            computer.going = app.Run(True, "run", "system", "Monolith", 1, 4, 0.1)
            self.turn_until(lambda: says()[0] == "Updating Monolith")
            computer.going = app.Run(False, "done")
            self.turn_until(lambda: says()[0] == "Up to date")
            self.assertEqual((titles(), rows.currentRow()), (["On this computer", "New", "Old"], 2))
            window.close()
            return 0

        with mock.patch.object(QtWidgets.QApplication, "exec", lambda *args: drive()):
            code = app.run_gui(app.FeedResult(tuple(announcements), "network"),
                               app.NewsState(frozenset(), frozenset()),
                               refresh=False, record=False, computer=computer)
        self.assertEqual(code, 0)

    def test_an_error_in_a_handler_leaves_the_window_open(self):
        # PySide6 prints the error and carries on. PyQt6 ends the program unless the
        # program reports errors itself, which would take the window away mid-read.
        announcements, _ = self.app.parse_feed(feed(entry("a")))
        seen = {}

        def raise_in_a_handler():
            window = self.window()

            def broken():
                raise RuntimeError("raised on purpose")

            QtCore.QTimer.singleShot(0, broken)
            loop = QtCore.QEventLoop()
            QtCore.QTimer.singleShot(100, loop.quit)
            loop.exec()
            seen["open"] = window.isVisible()
            return 0

        printed = io.StringIO()
        with mock.patch.object(QtWidgets.QApplication, "exec", lambda *args: raise_in_a_handler()), \
                mock.patch("sys.stderr", printed):
            code = self.app.run_gui(self.app.FeedResult(tuple(announcements), "network"),
                                    self.app.NewsState(frozenset(), frozenset()),
                                    refresh=False, record=False)
        self.assertEqual((code, seen), (0, {"open": True}))
        self.assertIn("RuntimeError: raised on purpose", printed.getvalue())


class BuildCheckTests(unittest.TestCase):
    """check-monolith-news.py, which opens the window while an image is built."""

    def run_check(self, *arguments, hide=(), env=None):
        # Started as the build starts it, but with the named bindings hidden.
        hidden = sorted(set(hide) | ({name for name in BINDINGS if name != QT} if QT else set()))
        code = ("import runpy, sys\n"
                "sys.dont_write_bytecode = True\n"
                f"for name in {hidden!r}:\n"
                "    sys.modules[name] = None\n"
                f"sys.argv = {[str(CHECK), *map(str, arguments)]!r}\n"
                "runpy.run_path(sys.argv[0], run_name='__main__')\n")
        return subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True,
                              timeout=300, check=False, stdin=subprocess.DEVNULL,
                              env={**os.environ, **(env or {})})

    def test_without_qt_the_check_says_what_is_missing(self):
        result = self.run_check(SHARED, hide=BINDINGS)
        self.assertEqual((result.returncode, result.stdout), (1, ""), result.stderr)
        self.assertRegex(result.stderr, r"\Acheck-monolith-news: Monolith News needs PySide6 or PyQt6\. "
                                        r"PySide6: .+\. PyQt6: .+\.\n\Z")

    def test_a_missing_program_is_named(self):
        with tempfile.TemporaryDirectory(prefix="monolith news check ") as empty:
            result = self.run_check(empty, hide=BINDINGS)
        self.assertEqual((result.returncode, result.stdout), (1, ""), result.stderr)
        self.assertRegex(result.stderr, r"\Acheck-monolith-news: .*usr/bin/monolith-news can't be read: ")

    def test_a_window_that_never_opens_ends_the_check(self):
        # The check with its five minutes cut to two seconds, on a program that hangs.
        code = ("import importlib.machinery, importlib.util, sys\n"
                "sys.dont_write_bytecode = True\n"
                f"loader = importlib.machinery.SourceFileLoader('check', {str(CHECK)!r})\n"
                "check = importlib.util.module_from_spec(importlib.util.spec_from_loader('check', loader))\n"
                "loader.exec_module(check)\n"
                "check.TIME_LIMIT = 2\n"
                "sys.exit(check.main(sys.argv[1:]))\n")
        with tempfile.TemporaryDirectory(prefix="monolith news check ") as root:
            stuck = Path(root) / "usr/bin/monolith-news"
            stuck.parent.mkdir(parents=True)
            stuck.write_text("import time\n\n\ndef load_qt():\n    time.sleep(600)\n", encoding="utf-8")
            # Ended that way, the check can't remove its temporary folder, so it gets
            # this test's folder to make it in.
            result = subprocess.run([sys.executable, "-B", "-c", code, root], capture_output=True, text=True,
                                    timeout=60, check=False, stdin=subprocess.DEVNULL,
                                    env={**os.environ, "TMPDIR": root})
            left = [path.name for path in Path(root).glob("monolith-news-check-*")]
        self.assertEqual(len(left), 1, left)
        self.assertEqual((result.returncode, result.stdout), (1, ""), result.stderr)
        self.assertIn("Timeout (0:00:02)!", result.stderr)
        self.assertRegex(result.stderr, r"line \d+ in load_qt\n")
        # Five minutes when the build runs it.
        self.assertEqual(load_app("monolith_news_check_limit", CHECK).TIME_LIMIT, 300)

    def test_the_checks_announcements_use_every_part(self):
        check = load_app("monolith_news_check_test", CHECK)
        app = load_app("monolith_news_check_app")
        announcements, problems = app.parse_feed(check.FEED)
        self.assertEqual(problems, [])
        full, plain = announcements
        self.assertTrue(all((full.category, full.install_path, full.note, full.links)))
        for part in ("**bold**", "`code`", "](https://", "\n- "):
            self.assertIn(part, full.body)
        self.assertEqual((plain.category, plain.install_path, plain.note, plain.links), (None, (), None, ()))
        self.assertEqual(check.FONTS, ("IBM Plex Sans", "IBM Plex Mono"))

    @unittest.skipIf(QT is None, NO_QT)
    def test_the_check_opens_the_window(self):
        result = self.run_check(SHARED)
        # An image has the fonts; a computer with Qt may not.
        if result.returncode == 1 and "Qt doesn't find IBM Plex" in result.stderr:
            self.skipTest("the IBM Plex fonts are not installed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, rf"\AMonolith News: the window opens with {QT} [0-9.]+ on Qt [0-9.]+, "
                                        r"in IBM Plex Sans and IBM Plex Mono\.\n\Z")

    @unittest.skipIf(QT is None, NO_QT)
    def test_the_check_fails_without_the_fonts(self):
        # A font setup that has no fonts at all: Qt then draws with whatever it can.
        with tempfile.TemporaryDirectory(prefix="monolith news check ") as folder:
            setup = Path(folder) / "fonts.conf"
            setup.write_text('<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n'
                             f"<fontconfig><cachedir>{folder}/cache</cachedir></fontconfig>\n",
                             encoding="utf-8")
            result = self.run_check(SHARED, env={"FONTCONFIG_FILE": str(setup)})
        self.assertEqual((result.returncode, result.stdout), (1, ""), result.stderr)
        self.assertIn("check-monolith-news: Qt doesn't find IBM Plex Sans and IBM Plex Mono, "
                      "which Monolith News is set in.\n", result.stderr)

    @unittest.skipIf(QT is None, NO_QT)
    def test_the_check_fails_when_the_window_breaks(self):
        source = APP.read_text(encoding="utf-8")
        # (what the check says, the program's line, the broken line)
        breakages = (
            # An error while painting: both bindings report it and carry on.
            ("RuntimeError: broken while painting",
             "            painter.scale(scale, scale)\n",
             "            raise RuntimeError('broken while painting')\n"),
            # An error before the window is up.
            ("RuntimeError: broken before the window",
             '    app.setDesktopFileName("monolith-news")\n',
             "    raise RuntimeError('broken before the window')\n"),
            # A window that follows the desktop's colors.
            ("wasn't painted in its own colors",
             "    \"Window\": Color.WINDOW, \"WindowText\"", "    \"Window\": \"#123456\", \"WindowText\""),
            # A reading pane that stays empty.
            ("showed other text than the announcements'",
             "            self.setDocument(document)\n",
             "            self.setDocument(document)\n            document.clear()\n            chips = ()\n"),
            # A list that doesn't open what is picked.
            ("showed other text than the announcements'",
             "    news_list.currentRowChanged.connect(selected)\n", "    del selected\n"),
            ("listed 1 of 2 announcements",
             "        rows = headed(feed.announcements)\n", "        rows = headed(feed.announcements[:1])\n"),
            # A panel that never hears from the computer.
            ("didn't show the computer's updates",
             "        status = found or Status(\"unknown\")\n", "        status = Status(\"unknown\")\n"),
        )
        for message, old, new in breakages:
            with self.subTest(new.strip().splitlines()[-1].strip()), \
                    tempfile.TemporaryDirectory(prefix="monolith news check ") as root:
                self.assertEqual(source.count(old), 1, old)
                broken = Path(root) / "usr/bin/monolith-news"
                broken.parent.mkdir(parents=True)
                broken.write_text(source.replace(old, new), encoding="utf-8")
                result = self.run_check(root)
                self.assertEqual((result.returncode, result.stdout), (1, ""), result.stderr)
                self.assertIn(message, result.stderr)
                self.assertTrue(result.stderr.startswith("check-monolith-news: ")
                                or result.stderr.startswith("Error calling Python override"), result.stderr)


if __name__ == "__main__":
    unittest.main()
