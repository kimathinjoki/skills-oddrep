"""Tests for the session-governor hook configurator.

Written before the implementation. No test touches a real ~/.claude — every
function under test takes an explicit settings path.

The settings shape asserted here is the one confirmed from the settings.json
schema: hooks.<Event> is an array of groups, each group has an optional matcher
and a required `hooks` array of entries, and a command entry requires
type == "command" and a command string.
"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

BUNDLE_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BUNDLE_ROOT / ".claude" / "skills" / "collab-config" / "scripts"))

import configure_session_governor as csg  # noqa: E402

CONFIGURATOR = BUNDLE_ROOT / ".claude" / "skills" / "collab-config" / "scripts" / "configure_session_governor.py"


def _read(path):
    return pathlib.Path(path).read_text(encoding="utf-8")


def temp_settings(data=None):
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8"
    )
    with handle:
        if data is not None:
            handle.write(json.dumps(data))
    if data is None:
        os.unlink(handle.name)
    return handle.name


class ScopeResolution(unittest.TestCase):
    def test_each_scope_maps_to_its_documented_file(self):
        home = "/home/someone"
        project = "/work/repo"
        self.assertEqual(
            csg.settings_path_for("user", home, project),
            os.path.join(home, ".claude", "settings.json"),
        )
        self.assertEqual(
            csg.settings_path_for("project", home, project),
            os.path.join(project, ".claude", "settings.json"),
        )
        self.assertEqual(
            csg.settings_path_for("project-local", home, project),
            os.path.join(project, ".claude", "settings.local.json"),
        )

    def test_unknown_scope_is_rejected(self):
        with self.assertRaises(ValueError):
            csg.settings_path_for("everywhere", "/h", "/p")


class Enable(unittest.TestCase):
    def test_hook_entry_matches_the_confirmed_schema(self):
        entry = csg.governor_hook_entry("/x/session_governor.py", "plan")
        self.assertEqual(entry["type"], "command")
        self.assertIn("session_governor.py", entry["command"])
        self.assertIsInstance(entry.get("timeout"), (int, float))

    def test_enabling_creates_the_event_groups(self):
        settings = csg.enable({}, "/x/session_governor.py", ["UserPromptSubmit"], "plan")
        groups = settings["hooks"]["UserPromptSubmit"]
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]["hooks"]), 1)
        self.assertEqual(groups[0]["hooks"][0]["type"], "command")

    def test_unrelated_settings_are_preserved(self):
        before = {
            "theme": "dark",
            "permissions": {"allow": ["Bash(git *)"]},
            "preferredNotifChannel": "terminal_bell",
        }
        after = csg.enable(
            before, "/x/session_governor.py", ["UserPromptSubmit"], "plan"
        )
        self.assertEqual(after["theme"], "dark")
        self.assertEqual(after["permissions"]["allow"], ["Bash(git *)"])
        self.assertEqual(after["preferredNotifChannel"], "terminal_bell")

    def test_existing_hooks_on_the_same_event_are_kept(self):
        before = {
            "hooks": {
                "UserPromptSubmit": [
                    {"hooks": [{"type": "command", "command": "echo mine"}]}
                ],
                "PostToolUse": [
                    {
                        "matcher": "Write|Edit",
                        "hooks": [{"type": "command", "command": "prettier"}],
                    }
                ],
            }
        }
        after = csg.enable(
            before, "/x/session_governor.py", ["UserPromptSubmit"], "plan"
        )
        commands = [
            entry["command"]
            for group in after["hooks"]["UserPromptSubmit"]
            for entry in group["hooks"]
        ]
        self.assertIn("echo mine", commands)
        self.assertTrue(any("session_governor.py" in c for c in commands))
        # An unrelated event is untouched.
        self.assertEqual(
            after["hooks"]["PostToolUse"][0]["hooks"][0]["command"], "prettier"
        )

    def test_enabling_twice_does_not_duplicate(self):
        once = csg.enable({}, "/x/session_governor.py", ["UserPromptSubmit"], "plan")
        twice = csg.enable(
            once, "/x/session_governor.py", ["UserPromptSubmit"], "plan"
        )
        commands = [
            entry["command"]
            for group in twice["hooks"]["UserPromptSubmit"]
            for entry in group["hooks"]
            if "session_governor.py" in entry["command"]
        ]
        self.assertEqual(len(commands), 1)

    def test_multiple_events_are_registered_independently(self):
        settings = csg.enable(
            {},
            "/x/session_governor.py",
            ["UserPromptSubmit", "PreCompact", "SessionStart"],
            "api",
        )
        for event in ("UserPromptSubmit", "PreCompact", "SessionStart"):
            self.assertIn(event, settings["hooks"])

    def test_billing_mode_reaches_the_command(self):
        api = csg.enable({}, "/x/g.py", ["UserPromptSubmit"], "api")
        command = api["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
        self.assertIn("api", command)


class Disable(unittest.TestCase):
    def test_only_the_governor_entry_is_removed(self):
        settings = {
            "theme": "dark",
            "hooks": {
                "UserPromptSubmit": [
                    {"hooks": [{"type": "command", "command": "echo mine"}]}
                ]
            },
        }
        enabled = csg.enable(settings, "/x/session_governor.py", ["UserPromptSubmit"], "plan")
        disabled = csg.disable(enabled)
        commands = [
            entry["command"]
            for group in disabled["hooks"].get("UserPromptSubmit", [])
            for entry in group["hooks"]
        ]
        self.assertEqual(commands, ["echo mine"])
        self.assertEqual(disabled["theme"], "dark")

    def test_disabling_when_absent_is_a_no_op(self):
        before = {"theme": "dark"}
        self.assertEqual(csg.disable(before), before)

    def test_emptied_event_key_is_removed_entirely(self):
        enabled = csg.enable({}, "/x/session_governor.py", ["PreCompact"], "plan")
        disabled = csg.disable(enabled)
        self.assertNotIn("PreCompact", disabled.get("hooks", {}))


class LoadAndWrite(unittest.TestCase):
    def test_missing_file_loads_as_empty(self):
        path = temp_settings(None)
        self.assertEqual(csg.load_settings(path), {})

    def test_invalid_json_is_refused(self):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        )
        with handle:
            handle.write("{not json")
        self.addCleanup(os.unlink, handle.name)
        with self.assertRaises(csg.ConfigError):
            csg.load_settings(handle.name)

    def test_non_object_root_is_refused(self):
        path = temp_settings([1, 2, 3])
        self.addCleanup(os.unlink, path)
        with self.assertRaises(csg.ConfigError):
            csg.load_settings(path)

    def test_symlinked_settings_file_is_refused(self):
        real = temp_settings({"theme": "dark"})
        self.addCleanup(os.unlink, real)
        link = real + ".link"
        os.symlink(real, link)
        self.addCleanup(os.unlink, link)
        with self.assertRaises(csg.ConfigError):
            csg.write_settings(link, {"theme": "light"})

    def test_write_is_atomic_and_leaves_no_temp_files(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(
            lambda: __import__("shutil").rmtree(directory, ignore_errors=True)
        )
        path = os.path.join(directory, "settings.json")
        csg.write_settings(path, {"theme": "dark"})
        self.assertEqual(json.loads(_read(path))["theme"], "dark")
        self.assertEqual(os.listdir(directory), ["settings.json"])

    def test_write_creates_missing_parent_directories(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(
            lambda: __import__("shutil").rmtree(directory, ignore_errors=True)
        )
        path = os.path.join(directory, ".claude", "settings.json")
        csg.write_settings(path, {"a": 1})
        self.assertTrue(os.path.isfile(path))


class Status(unittest.TestCase):
    def test_status_lists_registered_events(self):
        settings = csg.enable(
            {}, "/x/session_governor.py", ["UserPromptSubmit", "PreCompact"], "plan"
        )
        self.assertEqual(
            sorted(csg.enabled_events(settings)),
            ["PreCompact", "UserPromptSubmit"],
        )

    def test_status_of_empty_settings_is_empty(self):
        self.assertEqual(csg.enabled_events({}), [])

    def test_foreign_hooks_are_not_reported_as_ours(self):
        settings = {
            "hooks": {
                "UserPromptSubmit": [
                    {"hooks": [{"type": "command", "command": "echo other"}]}
                ]
            }
        }
        self.assertEqual(csg.enabled_events(settings), [])


class CommandLine(unittest.TestCase):
    def _run(self, *args, stdin=""):
        return subprocess.run(
            [sys.executable, str(CONFIGURATOR), *args],
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_dry_run_writes_nothing(self):
        path = temp_settings({"theme": "dark"})
        self.addCleanup(os.unlink, path)
        before = _read(path)
        result = self._run(
            "--settings", path, "--enable", "--events", "UserPromptSubmit",
            "--dry-run",
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(_read(path), before)

    def test_enable_then_status_then_disable(self):
        path = temp_settings({"theme": "dark"})
        self.addCleanup(os.unlink, path)

        self.assertEqual(
            self._run(
                "--settings", path, "--enable", "--events", "UserPromptSubmit"
            ).returncode,
            0,
        )
        status = self._run("--settings", path, "--status")
        self.assertIn("UserPromptSubmit", status.stdout)

        self.assertEqual(
            self._run("--settings", path, "--disable").returncode, 0
        )
        after = self._run("--settings", path, "--status")
        self.assertNotIn("UserPromptSubmit", after.stdout)
        self.assertEqual(json.loads(_read(path))["theme"], "dark")

    def test_unknown_event_is_rejected_before_writing(self):
        path = temp_settings({"theme": "dark"})
        self.addCleanup(os.unlink, path)
        before = _read(path)
        result = self._run(
            "--settings", path, "--enable", "--events", "NotAnEvent"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(_read(path), before)

    def test_non_interactive_without_flags_does_not_guess(self):
        # No TTY and no --enable/--disable/--status: refuse rather than pick.
        path = temp_settings({"theme": "dark"})
        self.addCleanup(os.unlink, path)
        before = _read(path)
        result = self._run("--settings", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(_read(path), before)


class InteractiveMenu(unittest.TestCase):
    """Drives the menu with scripted answers instead of a pty."""

    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(
            lambda: __import__("shutil").rmtree(self.directory, ignore_errors=True)
        )
        self.args = csg.build_parser().parse_args(
            ["--project-root", self.directory]
        )

    def _drive(self, answers):
        from unittest import mock

        supplied = list(answers)

        def fake_input(_prompt=""):
            if not supplied:
                raise EOFError
            return supplied.pop(0)

        with mock.patch("builtins.input", fake_input):
            with mock.patch("sys.stdout"):
                code = csg.interactive(self.args, "/x/session_governor.py")
        return code

    def test_enable_project_local_with_default_events(self):
        # enable, project-local, <default events>, plan
        code = self._drive(["1", "3", "", "1"])
        self.assertEqual(code, 0)
        path = os.path.join(
            self.directory, ".claude", "settings.local.json"
        )
        settings = json.loads(_read(path))
        self.assertEqual(
            sorted(csg.enabled_events(settings)),
            sorted(csg.DEFAULT_EVENTS),
        )
        command = settings["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
        self.assertIn("--billing plan", command)

    def test_explicit_event_selection_is_honoured(self):
        # enable, project-local, only SessionStart (option 3), api
        code = self._drive(["1", "3", "3", "2"])
        self.assertEqual(code, 0)
        settings = json.loads(
            _read(os.path.join(self.directory, ".claude", "settings.local.json"))
        )
        self.assertEqual(csg.enabled_events(settings), ["SessionStart"])
        command = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        self.assertIn("--billing api", command)

    def test_status_action_writes_nothing(self):
        code = self._drive(["3", "3"])  # status, project-local
        self.assertEqual(code, 0)
        self.assertFalse(
            os.path.exists(
                os.path.join(self.directory, ".claude", "settings.local.json")
            )
        )

    def test_invalid_then_valid_choice_is_recoverable(self):
        code = self._drive(["9", "banana", "1", "3", "", "1"])
        self.assertEqual(code, 0)
        self.assertTrue(
            os.path.exists(
                os.path.join(self.directory, ".claude", "settings.local.json")
            )
        )


if __name__ == "__main__":
    unittest.main()
