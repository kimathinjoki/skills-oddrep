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
sys.path.insert(0, str(BUNDLE_ROOT / "scripts"))

import session_governor as sg  # noqa: E402

GOVERNOR = BUNDLE_ROOT / "scripts" / "session_governor.py"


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


if __name__ == "__main__":
    unittest.main()
