"""Cache administration: stats, explain, prune.

The evidence store grows on every run, including refusals, and nothing
reclaims it. These tests pin the one property that makes reclamation safe:
pruning must never delete evidence that a live pointer depends on, because
the gate would then silently re-buy a review it already paid for.

Reachability roots are exactly the three pointer stores — `cache/`,
`state/`, and `acks/` — via their `report_path`. `latest.md` is a rendered
copy that no code reads back, so it retains nothing.
"""

import json
import os
import re
import time
import unittest

from gate_test_util import (
    BLOCKING_RESULT,
    GateTestCase,
    SAFE_RESULT,
    result_script,
)


class CacheAdminTestCase(GateTestCase):
    def ai_dir(self, *parts):
        return os.path.join(self.repo, "ai-reviews", *parts)

    def plant_orphan_run(self, run_id="20200101T000000Z-1-orphan"):
        """An evidence directory that no pointer store references."""
        run_dir = self.ai_dir("runs", run_id)
        os.makedirs(run_dir, exist_ok=True)
        self.write_file(
            os.path.join(run_dir, "report.md"),
            "# Aggregate review run %s\n\nDecision: **INCONCLUSIVE**\n" % run_id,
        )
        self.write_file(
            os.path.join(run_dir, "run.json"),
            json.dumps({"run_id": run_id, "invocation": "check-push"}) + "\n",
        )
        return run_id

    def ledger_path(self):
        return self.ai_dir("spend", "ledger.jsonl")

    def write_ledger(self, entries):
        self.write_file(
            self.ledger_path(),
            "".join(json.dumps(e, sort_keys=True) + "\n" for e in entries),
        )

    def ledger_lines(self):
        try:
            with open(self.ledger_path(), "r", encoding="utf-8") as handle:
                return [line for line in handle if line.strip()]
        except OSError:
            return []

    def reviewed_once(self, result=SAFE_RESULT):
        """Produce one real cached decision and return (base, head)."""
        fake = self.write_fake_bin(result_script(result))
        self.write_profile(fake)
        base = self.git_out("rev-parse", "HEAD")
        head = self.commit_change()
        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertIn(review.returncode, (0, 1), review.stderr)
        self.assertEqual(self.call_count(), 1)
        return base, head


class TestCacheStats(CacheAdminTestCase):
    def test_stats_separates_retained_from_reclaimable_and_mutates_nothing(self):
        self.reviewed_once()
        orphan = self.plant_orphan_run()
        before = sorted(self.run_dirs())

        stats = self.run_gate("cache", "stats")
        self.assertEqual(stats.returncode, 0, stats.stderr)
        self.assertIn("runs", stats.stdout)
        self.assertRegex(stats.stdout, r"retained[^\n]*1")
        self.assertRegex(stats.stdout, r"reclaimable[^\n]*1")
        self.assertEqual(sorted(self.run_dirs()), before)
        self.assertIn(orphan, self.run_dirs())

    def test_stats_on_an_empty_store_succeeds(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake)
        stats = self.run_gate("cache", "stats")
        self.assertEqual(stats.returncode, 0, stats.stderr)


class TestCacheExplain(CacheAdminTestCase):
    def test_explain_names_the_pointer_that_retains_a_run(self):
        self.reviewed_once()
        retained = self.run_dirs()[-1]

        explain = self.run_gate("cache", "explain")
        self.assertEqual(explain.returncode, 0, explain.stderr)
        self.assertIn(retained, explain.stdout)
        # It must say *which* store keeps it alive, not merely that it is
        # retained; an unexplained retention cannot be audited.
        self.assertRegex(explain.stdout, r"(?i)cache")
        self.assertRegex(explain.stdout, r"(?i)state")

    def test_explain_marks_an_unreferenced_run_reclaimable(self):
        self.reviewed_once()
        orphan = self.plant_orphan_run()

        explain = self.run_gate("cache", "explain")
        self.assertEqual(explain.returncode, 0, explain.stderr)
        line = [l for l in explain.stdout.splitlines() if orphan in l]
        self.assertTrue(line, explain.stdout)
        self.assertRegex(line[0], r"(?i)reclaimable|orphan|unreferenced")


class TestCachePrune(CacheAdminTestCase):
    def test_prune_reports_without_deleting_until_confirmed(self):
        self.reviewed_once()
        orphan = self.plant_orphan_run()

        dry = self.run_gate("cache", "prune")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn(orphan, self.run_dirs(), "prune deleted without --yes")
        self.assertRegex(dry.stdout, r"(?i)dry run|--yes|would")

        confirmed = self.run_gate("cache", "prune", "--yes")
        self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
        self.assertNotIn(orphan, self.run_dirs())

    def test_prune_keeps_the_run_a_live_cache_entry_points_at(self):
        """The money-losing trap: a pruned report forces a re-buy."""
        base, head = self.reviewed_once()

        prune = self.run_gate("cache", "prune", "--yes")
        self.assertEqual(prune.returncode, 0, prune.stderr)

        verify = self.run_gate(
            "check-push",
            "--updates-file", self.updates_file(head, base),
            "--mode", "verify",
        )
        self.assertEqual(verify.returncode, 0, verify.stderr)
        self.assertIn("cache hit", verify.stdout)
        self.assertEqual(
            self.call_count(), 1, "prune destroyed a paid-for decision"
        )

    def test_prune_keeps_the_run_branch_state_points_at(self):
        self.reviewed_once()
        state_files = os.listdir(self.ai_dir("state"))
        self.assertTrue(state_files)
        with open(
            self.ai_dir("state", state_files[0]), encoding="utf-8"
        ) as handle:
            referenced = json.load(handle)["report_path"]

        prune = self.run_gate("cache", "prune", "--yes")
        self.assertEqual(prune.returncode, 0, prune.stderr)
        self.assertTrue(
            os.path.exists(referenced),
            "prune broke branch state, which re-reviews on digest mismatch",
        )

    def test_prune_keeps_the_run_an_acknowledgement_points_at(self):
        base, head = self.reviewed_once(BLOCKING_RESULT)
        blocked = self.run_gate(
            "check-push", "--updates-file", self.updates_file(head, base)
        )
        self.assertEqual(blocked.returncode, 1)
        match = re.search(r"--report (\S+)", blocked.stderr)
        self.assertIsNotNone(match, blocked.stderr)
        ack = self.run_gate(
            "acknowledge", "--report", match.group(1), "--reason", "TICKET-99"
        )
        self.assertEqual(ack.returncode, 0, ack.stderr)

        prune = self.run_gate("cache", "prune", "--yes")
        self.assertEqual(prune.returncode, 0, prune.stderr)

        # The acknowledgement reads run.json next to the report, so both
        # files must survive for the human decision to keep holding.
        accepted = self.run_gate(
            "check-push", "--updates-file", self.updates_file(head, base)
        )
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertEqual(
            self.call_count(), 1, "prune voided a human acknowledgement"
        )

    def test_prune_refuses_when_a_pointer_store_is_unreadable(self):
        """Unreadable pointers mean unknown reachability; delete nothing."""
        self.reviewed_once()
        orphan = self.plant_orphan_run()
        cache_files = self.cache_entries()
        self.assertTrue(cache_files)
        self.write_file(
            self.ai_dir("cache", cache_files[0]), "{ this is not json"
        )

        prune = self.run_gate("cache", "prune", "--yes")
        self.assertEqual(prune.returncode, 2, prune.stdout)
        self.assertIn(orphan, self.run_dirs())
        self.assertRegex(prune.stderr, r"(?i)unreadable|cannot|refus")


class TestLedgerCompaction(CacheAdminTestCase):
    """`spend/ledger.jsonl` is re-read whole on every reserve.

    Compaction may only drop entries that can no longer change a window
    total. Dropping an in-window charge understates spend and lets the
    gate overspend its rolling limit.
    """

    def spend_profile(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, extra="\n".join([
            "AI_REVIEW_ROLLING_SPEND_LIMIT_USD=1.00",
            "AI_REVIEW_ROLLING_SPEND_WINDOW_HOURS=24",
            "AI_REVIEW_MAX_BUDGET_USD=0.50",
            "",
        ]))
        return fake

    def test_compaction_preserves_spend_inside_the_window(self):
        self.spend_profile()
        now = time.time()
        stale = [
            {
                "timestamp": now - 96 * 3600 - i,
                "run_id": "stale-%d" % i,
                "assigned_usd": 0.25,
                "actual_usd": 0.25,
            }
            for i in range(40)
        ]
        fresh = [{
            "timestamp": now - 60,
            "run_id": "fresh-1",
            "assigned_usd": 0.90,
            "actual_usd": 0.90,
        }]
        self.write_ledger(stale + fresh)
        base = self.git_out("rev-parse", "HEAD")
        head = self.commit_change()

        before = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(before.returncode, 2, before.stdout)
        self.assertIn("rolling spend ledger", before.stderr)

        prune = self.run_gate("cache", "prune", "--yes")
        self.assertEqual(prune.returncode, 0, prune.stderr)
        self.assertLess(
            len(self.ledger_lines()), 41, "ledger was not compacted"
        )

        after = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(
            after.returncode, 2,
            "compaction dropped in-window spend and unblocked the limit",
        )
        self.assertIn("rolling spend ledger", after.stderr)
        self.assertEqual(self.call_count(), 0)

    def test_compaction_drops_entries_outside_the_window(self):
        self.spend_profile()
        now = time.time()
        self.write_ledger([
            {
                "timestamp": now - 96 * 3600 - i,
                "run_id": "stale-%d" % i,
                "assigned_usd": 0.90,
                "actual_usd": 0.90,
            }
            for i in range(30)
        ])

        prune = self.run_gate("cache", "prune", "--yes")
        self.assertEqual(prune.returncode, 0, prune.stderr)
        self.assertEqual(
            self.ledger_lines(), [],
            "entries older than the window can never affect a total",
        )

    def test_compaction_keeps_an_unsettled_reservation_in_the_window(self):
        self.spend_profile()
        now = time.time()
        self.write_ledger([{
            "timestamp": now - 120,
            "run_id": "in-flight",
            "assigned_usd": 0.90,
            "actual_usd": None,
        }])

        prune = self.run_gate("cache", "prune", "--yes")
        self.assertEqual(prune.returncode, 0, prune.stderr)
        self.assertEqual(
            len(self.ledger_lines()), 1,
            "an unsettled reservation is the conservative charge; keep it",
        )


if __name__ == "__main__":
    unittest.main()
