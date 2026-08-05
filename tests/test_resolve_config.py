"""Tests for the configuration resolver.

Written before the implementation.

The resolver is the piece that makes `preferences.json` do something: skills ask
for a resolved value by skill name and never read the file, name a model, or
merge precedence themselves.
"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

BUNDLE_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = BUNDLE_ROOT / ".claude" / "skills" / "collab-config" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import resolve_config as rc  # noqa: E402

RESOLVER = SCRIPTS / "resolve_config.py"


def write_json(data):
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8"
    )
    with handle:
        json.dump(data, handle)
    return handle.name


BASE = {
    "version": 2,
    "providers": {
        "claude": {"billing": "plan", "model": "claude-opus-5"},
        "codex": {"billing": "api", "model": "gpt-5.6-sol", "effort": "high"},
    },
    "roles": {"adversarial-review": {"provider": "codex", "sandbox": "read-only"}},
    "skills": {
        "codex-review": {},
        "ui-nitpicker": {"provider": "claude", "model": "claude-fable-5"},
    },
    "testPolicy": {"policy": "required"},
    "peerAudit": {"policy": "offer"},
}


class Walk(unittest.TestCase):
    """skill -> role -> provider -> nothing. A value is never invented."""

    def test_skill_override_wins(self):
        resolved = rc.resolve_skill(BASE, "ui-nitpicker")
        self.assertEqual(resolved["provider"], "claude")
        self.assertEqual(resolved["model"], "claude-fable-5")

    def test_provider_default_fills_an_unset_model(self):
        # codex-review has an empty skill entry and a role naming codex.
        resolved = rc.resolve_skill(BASE, "codex-review")
        self.assertEqual(resolved["provider"], "codex")
        self.assertEqual(resolved["model"], "gpt-5.6-sol")
        self.assertEqual(resolved["effort"], "high")

    def test_role_supplies_fields_the_skill_omits(self):
        resolved = rc.resolve_skill(BASE, "codex-review")
        self.assertEqual(resolved["sandbox"], "read-only")

    def test_two_skills_on_one_provider_keep_distinct_models(self):
        config = json.loads(json.dumps(BASE))
        config["skills"]["codex-implementation"] = {
            "provider": "claude",
            "model": "claude-opus-5",
        }
        a = rc.resolve_skill(config, "ui-nitpicker")
        b = rc.resolve_skill(config, "codex-implementation")
        self.assertEqual(a["provider"], b["provider"])
        self.assertNotEqual(a["model"], b["model"])

    def test_unknown_skill_resolves_to_nothing_invented(self):
        resolved = rc.resolve_skill(BASE, "not-a-skill")
        self.assertIsNone(resolved["model"])
        self.assertIsNone(resolved["provider"])

    def test_billing_comes_from_the_resolved_provider(self):
        self.assertEqual(rc.resolve_skill(BASE, "codex-review")["billing"], "api")
        self.assertEqual(rc.resolve_skill(BASE, "ui-nitpicker")["billing"], "plan")

    def test_absent_billing_is_unknown_not_assumed(self):
        config = {"providers": {"claude": {}}, "skills": {"x": {"provider": "claude"}}}
        self.assertEqual(rc.resolve_skill(config, "x")["billing"], "unknown")


class Precedence(unittest.TestCase):
    """Spend-authorizing settings: repository may narrow, never widen.
    Process policy: repository may tighten beyond the operator's preference."""

    def test_repository_may_lower_a_budget(self):
        merged = rc.merge(
            {"session": {"maxCostUsd": 20.0}}, {"session": {"maxCostUsd": 5.0}}
        )
        self.assertEqual(merged["session"]["maxCostUsd"], 5.0)

    def test_repository_may_not_raise_a_budget(self):
        with self.assertRaises(rc.PolicyError) as caught:
            rc.merge(
                {"session": {"maxCostUsd": 5.0}}, {"session": {"maxCostUsd": 50.0}}
            )
        # The error must name the key and both values, not clamp silently.
        message = str(caught.exception)
        self.assertIn("maxCostUsd", message)
        self.assertIn("5.0", message)
        self.assertIn("50.0", message)

    def test_repository_may_not_change_declared_billing(self):
        with self.assertRaises(rc.PolicyError):
            rc.merge(
                {"providers": {"claude": {"billing": "plan"}}},
                {"providers": {"claude": {"billing": "api"}}},
            )

    def test_repository_may_tighten_process_policy(self):
        merged = rc.merge(
            {"testPolicy": {"policy": "off"}}, {"testPolicy": {"policy": "required"}}
        )
        self.assertEqual(merged["testPolicy"]["policy"], "required")

    def test_repository_may_not_loosen_process_policy(self):
        merged = rc.merge(
            {"testPolicy": {"policy": "required"}}, {"testPolicy": {"policy": "off"}}
        )
        self.assertEqual(merged["testPolicy"]["policy"], "required")

    def test_user_only_config_passes_through(self):
        self.assertEqual(rc.merge(BASE, {})["testPolicy"]["policy"], "required")


class Policies(unittest.TestCase):
    def test_documented_defaults_apply_when_absent(self):
        self.assertEqual(rc.resolve_policy({}, "testPolicy"), "required")
        self.assertEqual(rc.resolve_policy({}, "peerAudit"), "offer")

    def test_configured_value_wins(self):
        self.assertEqual(rc.resolve_policy(BASE, "peerAudit"), "offer")
        self.assertEqual(
            rc.resolve_policy({"testPolicy": {"policy": "off"}}, "testPolicy"), "off"
        )

    def test_invalid_policy_value_is_refused(self):
        with self.assertRaises(rc.PolicyError):
            rc.resolve_policy({"testPolicy": {"policy": "sometimes"}}, "testPolicy")


class Loading(unittest.TestCase):
    def test_missing_files_yield_documented_defaults(self):
        config = rc.load_config("/nonexistent/user.json", "/nonexistent/repo.json")
        self.assertEqual(rc.resolve_policy(config, "testPolicy"), "required")

    def test_version_1_config_still_loads(self):
        # The pre-existing four-key shape must keep working.
        path = write_json(
            {"claude": {"model": "claude-fable-5"}, "peerAudit": {"policy": "off"}}
        )
        self.addCleanup(os.unlink, path)
        config = rc.load_config(path, None)
        self.assertEqual(rc.resolve_policy(config, "peerAudit"), "off")

    def test_invalid_json_is_refused_not_ignored(self):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        )
        with handle:
            handle.write("{oops")
        self.addCleanup(os.unlink, handle.name)
        with self.assertRaises(rc.PolicyError):
            rc.load_config(handle.name, None)


class CommandLine(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run(
            [sys.executable, str(RESOLVER), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_resolving_a_skill_prints_json(self):
        path = write_json(BASE)
        self.addCleanup(os.unlink, path)
        result = self._run("--user-config", path, "--skill", "ui-nitpicker")
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["model"], "claude-fable-5")

    def test_policy_lookup_prints_the_bare_value(self):
        path = write_json(BASE)
        self.addCleanup(os.unlink, path)
        result = self._run("--user-config", path, "--policy", "testPolicy")
        self.assertEqual(result.stdout.strip(), "required")

    def test_a_widening_repository_override_fails_loudly(self):
        user = write_json({"session": {"maxCostUsd": 5.0}})
        repo = write_json({"session": {"maxCostUsd": 99.0}})
        self.addCleanup(os.unlink, user)
        self.addCleanup(os.unlink, repo)
        result = self._run("--user-config", user, "--repo-config", repo, "--show")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("maxCostUsd", result.stderr)


if __name__ == "__main__":
    unittest.main()
