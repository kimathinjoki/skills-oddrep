"""Tests for the session context-cost governor.

Fixtures are synthetic and mirror only fields confirmed present in a real
Claude Code transcript. No test reads a live transcript, so the suite is
deterministic and runs offline.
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

import session_governor as sg  # noqa: E402

GOVERNOR = BUNDLE_ROOT / ".claude" / "skills" / "collab-config" / "scripts" / "session_governor.py"


def turn(
    *,
    model="claude-opus-5",
    timestamp="2026-08-04T02:00:00.000Z",
    inp=1,
    out=100,
    read=0,
    write5m=0,
    write1h=0,
    paths=(),
    sidechain=False,
):
    """One assistant record in the confirmed transcript shape."""
    content = [{"type": "text", "text": "hello"}]
    for path in paths:
        content.append(
            {
                "type": "tool_use",
                "name": "Read",
                "input": {"file_path": path},
            }
        )
    return {
        "type": "assistant",
        "isSidechain": sidechain,
        "timestamp": timestamp,
        "message": {
            "model": model,
            "content": content,
            "usage": {
                "input_tokens": inp,
                "output_tokens": out,
                "cache_read_input_tokens": read,
                "cache_creation_input_tokens": write5m + write1h,
                "cache_creation": {
                    "ephemeral_5m_input_tokens": write5m,
                    "ephemeral_1h_input_tokens": write1h,
                },
            },
        },
    }


def write_transcript(records):
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".jsonl", delete=False, encoding="utf-8"
    )
    with handle:
        for record in records:
            handle.write(json.dumps(record) + "\n")
    return handle.name


class TranscriptParsing(unittest.TestCase):
    def test_only_billed_assistant_turns_count(self):
        path = write_transcript(
            [
                {"type": "mode", "mode": "default", "sessionId": "x"},
                {"type": "user", "message": {"content": "hi"}},
                turn(),
                # Confirmed real case: a locally generated record with all-zero
                # usage and model "<synthetic>" is not an API call.
                turn(model="<synthetic>", inp=0, out=0),
                turn(),
                {"type": "assistant", "message": {"model": "x"}},  # no usage
                turn(sidechain=True),  # subagent turn
                "not json at all",
            ]
        )
        self.addCleanup(os.unlink, path)
        turns, _ = sg.load_turns(path)
        self.assertEqual(len(turns), 2)

    def test_ai_title_is_captured(self):
        path = write_transcript(
            [{"type": "ai-title", "aiTitle": "Fix the parser", "sessionId": "x"}, turn()]
        )
        self.addCleanup(os.unlink, path)
        _, title = sg.load_turns(path)
        self.assertEqual(title, "Fix the parser")

    def test_unreadable_transcript_yields_nothing(self):
        turns, title = sg.load_turns("/nonexistent/path.jsonl")
        self.assertEqual((turns, title), ([], ""))

    def test_negative_and_non_numeric_usage_is_clamped(self):
        record = turn()
        record["message"]["usage"]["output_tokens"] = -5
        record["message"]["usage"]["input_tokens"] = "many"
        record["message"]["usage"]["cache_read_input_tokens"] = 10
        path = write_transcript([record])
        self.addCleanup(os.unlink, path)
        turns, _ = sg.load_turns(path)
        self.assertEqual(turns[0].output_tokens, 0)
        self.assertEqual(turns[0].input_tokens, 0)


class RebuildDetection(unittest.TestCase):
    def test_warm_append_is_not_a_rebuild(self):
        # The observed warm case: a small write against a large read.
        self.assertFalse(turn_obj(read=100_000, write5m=3_000).is_rebuild)

    def test_full_prefix_rewrite_is_a_rebuild(self):
        # The observed cold case clustered at ratio 0.91-0.93.
        self.assertTrue(turn_obj(read=17_078, write5m=174_070).is_rebuild)

    def test_zero_context_is_not_a_rebuild(self):
        self.assertFalse(turn_obj(inp=0, read=0, write5m=0).is_rebuild)


def turn_obj(**kwargs):
    path = write_transcript([turn(**kwargs)])
    try:
        turns, _ = sg.load_turns(path)
    finally:
        os.unlink(path)
    return turns[0]


class Pricing(unittest.TestCase):
    def test_known_model_is_priced(self):
        turns, _ = load([turn(out=1_000_000)])
        signals = sg.compute(turns, today="2026-08-04")
        # 1M output tokens on Opus 5 at $25/MTok.
        self.assertAlmostEqual(signals.cost_usd, 25.00, places=2)

    def test_cache_multipliers(self):
        turns, _ = load([turn(inp=0, out=0, read=1_000_000)])
        signals = sg.compute(turns, today="2026-08-04")
        # Cache read is 0.1x of $5/MTok.
        self.assertAlmostEqual(signals.cost_usd, 0.50, places=2)

        turns, _ = load([turn(inp=0, out=0, write5m=1_000_000)])
        signals = sg.compute(turns, today="2026-08-04")
        # 5-minute-TTL write is 1.25x of $5/MTok.
        self.assertAlmostEqual(signals.cost_usd, 6.25, places=2)

        turns, _ = load([turn(inp=0, out=0, write1h=1_000_000)])
        signals = sg.compute(turns, today="2026-08-04")
        # 1-hour-TTL write is 2x of $5/MTok.
        self.assertAlmostEqual(signals.cost_usd, 10.00, places=2)

    def test_unknown_model_reports_tokens_without_a_price(self):
        turns, _ = load([turn(model="some-future-model", out=1_000_000)])
        signals = sg.compute(turns, today="2026-08-04")
        self.assertIsNone(signals.cost_usd)
        self.assertEqual(signals.unpriced_models, ["some-future-model"])
        self.assertEqual(signals.output_tokens, 1_000_000)

    def test_sonnet_5_introductory_rate_is_date_dependent(self):
        turns, _ = load([turn(model="claude-sonnet-5", inp=0, out=1_000_000)])
        intro = sg.compute(turns, today="2026-08-04").cost_usd
        standard = sg.compute(turns, today="2026-09-01").cost_usd
        self.assertAlmostEqual(intro, 10.00, places=2)
        self.assertAlmostEqual(standard, 15.00, places=2)


def load(records):
    path = write_transcript(records)
    try:
        return sg.load_turns(path)
    finally:
        os.unlink(path)


class Drift(unittest.TestCase):
    def test_same_files_throughout_is_zero_drift(self):
        turns, _ = load([turn(paths=["a.py", "b.py"]) for _ in range(12)])
        self.assertAlmostEqual(sg.path_drift(turns), 0.0, places=6)

    def test_disjoint_file_sets_are_maximal_drift(self):
        early = [turn(paths=["a.py"]) for _ in range(5)]
        late = [turn(paths=["z.py"]) for _ in range(5)]
        turns, _ = load(early + late)
        self.assertAlmostEqual(sg.path_drift(turns), 1.0, places=6)

    def test_drift_is_undefined_without_enough_file_turns(self):
        turns, _ = load([turn() for _ in range(20)])
        self.assertIsNone(sg.path_drift(turns))


class Decision(unittest.TestCase):
    def setUp(self):
        self.config = dict(sg.DEFAULTS)

    def _signals(self, **kwargs):
        signals = sg.Signals(turns=50)
        for key, value in kwargs.items():
            setattr(signals, key, value)
        return signals

    def test_expensive_but_on_task_does_not_fire(self):
        # The case that must never fire: a long session on one feature is the
        # cache working correctly.
        signals = self._signals(rebuilds=40, peak_context=900_000, drift=0.0)
        fires, _ = sg.decide(signals, self.config, "api")
        self.assertFalse(fires)

    def test_drifted_but_cheap_does_not_fire(self):
        signals = self._signals(rebuilds=0, peak_context=1_000, drift=1.0)
        fires, _ = sg.decide(signals, self.config, "api")
        self.assertFalse(fires)

    def test_expensive_and_drifted_fires(self):
        signals = self._signals(rebuilds=20, peak_context=500_000, drift=0.9)
        fires, reasons = sg.decide(signals, self.config, "api")
        self.assertTrue(fires)
        self.assertTrue(any("rebuild" in r for r in reasons))

    def test_undefined_drift_never_fires(self):
        signals = self._signals(rebuilds=99, peak_context=999_999, drift=None)
        fires, _ = sg.decide(signals, self.config, "api")
        self.assertFalse(fires)

    def test_early_session_never_fires(self):
        signals = sg.Signals(turns=2)
        signals.rebuilds = 99
        signals.drift = 1.0
        fires, _ = sg.decide(signals, self.config, "api")
        self.assertFalse(fires)

    def test_dollar_threshold_is_inert_under_a_plan(self):
        # Cost alone crosses; rebuilds and context do not.
        signals = self._signals(
            rebuilds=0, peak_context=1_000, cost_usd=500.0, drift=1.0
        )
        self.assertTrue(sg.decide(signals, self.config, "api")[0])
        self.assertFalse(sg.decide(signals, self.config, "plan")[0])


class CommandLine(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run(
            [sys.executable, str(GOVERNOR), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_plan_mode_labels_cost_as_an_equivalent(self):
        path = write_transcript([turn(out=1_000_000)])
        self.addCleanup(os.unlink, path)
        result = self._run("--transcript", path, "--billing", "plan")
        self.assertEqual(result.returncode, 0)
        self.assertIn("API-equivalent", result.stdout)
        self.assertIn("not charged on a plan", result.stdout)

    def test_json_names_the_cost_field_by_billing_mode(self):
        path = write_transcript([turn(out=1000)])
        self.addCleanup(os.unlink, path)

        plan = json.loads(
            self._run("--transcript", path, "--billing", "plan", "--format", "json").stdout
        )
        self.assertIn("notional_usd", plan)
        self.assertNotIn("actual_usd", plan)

        api = json.loads(
            self._run("--transcript", path, "--billing", "api", "--format", "json").stdout
        )
        self.assertIn("actual_usd", api)
        self.assertNotIn("notional_usd", api)

    def test_exit_is_zero_even_when_recommending(self):
        early = [turn(paths=["a.py"], read=17_078, write5m=174_070) for _ in range(6)]
        late = [turn(paths=["z.py"], read=17_078, write5m=174_070) for _ in range(6)]
        path = write_transcript(early + late)
        self.addCleanup(os.unlink, path)
        result = self._run("--transcript", path, "--billing", "api")
        self.assertIn("RECOMMEND HANDOFF", result.stdout)
        # Advice, not a gate: a non-zero exit would let a hook block the turn.
        self.assertEqual(result.returncode, 0)

    def test_missing_transcript_exits_zero_and_says_nothing_alarming(self):
        result = self._run("--transcript", "/nonexistent.jsonl")
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("RECOMMEND HANDOFF", result.stdout)


class ConfigurableRates(unittest.TestCase):
    """Models ship and get repriced constantly. A hardcoded table goes stale,
    so operators must be able to add or correct a rate without editing code."""

    def _rates_file(self, data):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        )
        with handle:
            json.dump(data, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_a_new_model_can_be_priced_by_configuration(self):
        path = self._rates_file(
            {"modelRates": {"claude-opus-6": {"input": 4.0, "output": 20.0}}}
        )
        rates = sg.load_model_rates(path)
        turns, _ = load([turn(model="claude-opus-6", inp=0, out=1_000_000)])
        signals = sg.compute(turns, today="2026-08-05", rates=rates)
        self.assertAlmostEqual(signals.cost_usd, 20.00, places=2)
        self.assertEqual(signals.unpriced_models, [])

    def test_configuration_can_correct_a_builtin_rate(self):
        path = self._rates_file(
            {"modelRates": {"claude-opus-5": {"input": 6.0, "output": 30.0}}}
        )
        rates = sg.load_model_rates(path)
        turns, _ = load([turn(inp=0, out=1_000_000)])
        self.assertAlmostEqual(
            sg.compute(turns, today="2026-08-05", rates=rates).cost_usd,
            30.00,
            places=2,
        )

    def test_builtin_rates_survive_when_config_adds_one(self):
        path = self._rates_file(
            {"modelRates": {"future-model": {"input": 1.0, "output": 2.0}}}
        )
        rates = sg.load_model_rates(path)
        self.assertIn("claude-opus-5", rates)
        self.assertIn("future-model", rates)

    def test_malformed_rate_entries_are_ignored_not_guessed(self):
        path = self._rates_file(
            {
                "modelRates": {
                    "bad-a": {"input": "free"},
                    "bad-b": {"output": 5.0},
                    "bad-c": {"input": -1.0, "output": 2.0},
                    "good": {"input": 1.0, "output": 2.0},
                }
            }
        )
        rates = sg.load_model_rates(path)
        for name in ("bad-a", "bad-b", "bad-c"):
            self.assertNotIn(name, rates)
        self.assertIn("good", rates)

    def test_missing_or_invalid_config_falls_back_to_builtins(self):
        self.assertIn("claude-opus-5", sg.load_model_rates("/nonexistent.json"))
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        )
        with handle:
            handle.write("{broken")
        self.addCleanup(os.unlink, handle.name)
        self.assertIn("claude-opus-5", sg.load_model_rates(handle.name))

    def test_cli_accepts_a_rates_config(self):
        path = self._rates_file(
            {"modelRates": {"claude-opus-6": {"input": 4.0, "output": 20.0}}}
        )
        transcript = write_transcript(
            [turn(model="claude-opus-6", inp=0, out=1_000_000)]
        )
        self.addCleanup(os.unlink, transcript)
        result = subprocess.run(
            [
                sys.executable, str(GOVERNOR),
                "--transcript", transcript,
                "--rates-config", path,
                "--billing", "api",
            ],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("$20.00", result.stdout)


class TranscriptResolution(unittest.TestCase):
    """The hook payload is confirmed to carry session_id, tool_name, tool_input,
    and tool_response. It does NOT document a transcript path, so the transcript
    is located from session_id under the projects root instead of assumed."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(
            lambda: __import__("shutil").rmtree(self.root, ignore_errors=True)
        )

    def _seed(self, slug, session_id):
        project = pathlib.Path(self.root) / slug
        project.mkdir(parents=True, exist_ok=True)
        target = project / f"{session_id}.jsonl"
        target.write_text(json.dumps(turn()) + "\n", encoding="utf-8")
        return str(target)

    def test_session_id_is_resolved_under_the_projects_root(self):
        expected = self._seed("-Users-someone-code-myrepo", "abc-123")
        found = sg.resolve_transcript({"session_id": "abc-123"}, self.root)
        self.assertEqual(found, expected)

    def test_explicit_path_is_preferred_when_supplied(self):
        # Not documented today, but if a future payload supplies it, use it
        # rather than searching. Honouring it costs nothing and cannot mislead.
        direct = self._seed("-Users-someone-code-other", "zzz-999")
        self._seed("-Users-someone-code-myrepo", "abc-123")
        found = sg.resolve_transcript(
            {"session_id": "abc-123", "transcript_path": direct}, self.root
        )
        self.assertEqual(found, direct)

    def test_unknown_session_resolves_to_nothing(self):
        self._seed("-Users-someone-code-myrepo", "abc-123")
        self.assertIsNone(
            sg.resolve_transcript({"session_id": "not-here"}, self.root)
        )

    def test_missing_session_id_resolves_to_nothing(self):
        self.assertIsNone(sg.resolve_transcript({}, self.root))

    def test_absent_projects_root_resolves_to_nothing(self):
        self.assertIsNone(
            sg.resolve_transcript(
                {"session_id": "abc-123"}, "/nonexistent/projects/root"
            )
        )

    def test_session_id_is_not_used_as_a_path_fragment(self):
        # A session_id containing path separators must not escape the root.
        self._seed("-Users-someone-code-myrepo", "abc-123")
        self.assertIsNone(
            sg.resolve_transcript(
                {"session_id": "../../etc/passwd"}, self.root
            )
        )


class HookMode(unittest.TestCase):
    """Hook contract: exit 0 always, and inject via hookSpecificOutput with a
    hookEventName, which the settings schema requires."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(
            lambda: __import__("shutil").rmtree(self.root, ignore_errors=True)
        )

    def _seed_session(self, session_id, records):
        project = pathlib.Path(self.root) / "-project"
        project.mkdir(parents=True, exist_ok=True)
        target = project / f"{session_id}.jsonl"
        with target.open("w", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record) + "\n")

    def _run_hook(self, payload, *extra):
        return subprocess.run(
            [
                sys.executable,
                str(GOVERNOR),
                "--hook",
                "UserPromptSubmit",
                "--projects-root",
                self.root,
                *extra,
            ],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
        )

    def _drifted_expensive(self):
        early = [
            turn(paths=["a.py"], read=17_078, write5m=174_070) for _ in range(6)
        ]
        late = [
            turn(paths=["z.py"], read=17_078, write5m=174_070) for _ in range(6)
        ]
        return early + late

    def test_recommendation_is_injected_with_the_event_name(self):
        self._seed_session("s1", self._drifted_expensive())
        result = self._run_hook({"session_id": "s1"}, "--billing", "api")
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        specific = payload["hookSpecificOutput"]
        self.assertEqual(specific["hookEventName"], "UserPromptSubmit")
        self.assertIn("additionalContext", specific)
        self.assertIn("handoff", specific["additionalContext"].lower())

    def test_event_name_echoes_the_requested_event(self):
        self._seed_session("s1", self._drifted_expensive())
        result = subprocess.run(
            [
                sys.executable,
                str(GOVERNOR),
                "--hook",
                "PreCompact",
                "--projects-root",
                self.root,
                "--billing",
                "api",
            ],
            input=json.dumps({"session_id": "s1"}),
            capture_output=True,
            text=True,
            check=False,
        )
        payload = json.loads(result.stdout)
        self.assertEqual(
            payload["hookSpecificOutput"]["hookEventName"], "PreCompact"
        )

    def test_quiet_session_injects_nothing(self):
        self._seed_session("s2", [turn(paths=["a.py"]) for _ in range(12)])
        result = self._run_hook({"session_id": "s2"}, "--billing", "api")
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout or "{}")
        self.assertNotIn("hookSpecificOutput", payload)

    def test_malformed_stdin_exits_zero_and_injects_nothing(self):
        result = subprocess.run(
            [
                sys.executable,
                str(GOVERNOR),
                "--hook",
                "UserPromptSubmit",
                "--projects-root",
                self.root,
            ],
            input="this is not json",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("hookSpecificOutput", result.stdout)

    def test_unresolvable_transcript_exits_zero_and_injects_nothing(self):
        result = self._run_hook({"session_id": "missing"})
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("hookSpecificOutput", result.stdout)

    def test_hook_output_is_always_valid_json(self):
        self._seed_session("s2", [turn(paths=["a.py"]) for _ in range(12)])
        for payload in ({"session_id": "s2"}, {"session_id": "gone"}, {}):
            result = self._run_hook(payload)
            json.loads(result.stdout)  # raises if not valid JSON


if __name__ == "__main__":
    unittest.main()
