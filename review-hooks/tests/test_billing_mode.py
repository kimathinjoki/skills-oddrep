"""Declared billing mode: api, plan, unknown.

`credential_scope` answers whose account pays. `billing` answers what the
unit is, and the two are independent. Under `api` dollars are real and
enforced. Under `plan` dollars are notional: they cannot block anything, so
the enforceable unit becomes calls inside the reset window.

The mode is never inferred. `unknown` is the default and fails closed on the
paid path, matching the posture the gate already takes for an unnamed
reviewer model and for personal quota.
"""

import json
import os
import time
import unittest

from gate_test_util import (
    GateTestCase,
    SAFE_RESULT,
    result_script,
)


class BillingTestCase(GateTestCase):
    def ledger_path(self):
        return os.path.join(
            self.repo, "ai-reviews", "spend", "ledger.jsonl"
        )

    def ledger_entries(self):
        try:
            with open(self.ledger_path(), "r", encoding="utf-8") as handle:
                return [json.loads(l) for l in handle if l.strip()]
        except OSError:
            return []

    def seed_ledger(self, entries):
        path = self.ledger_path()
        self.write_file(
            path, "".join(json.dumps(e, sort_keys=True) + "\n" for e in entries)
        )

    def reviewable(self):
        base = self.git_out("rev-parse", "HEAD")
        head = self.commit_change()
        return base, head


class TestUnknownFailsClosed(BillingTestCase):
    def test_undeclared_mode_refuses_before_any_paid_call(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing=None)
        base, head = self.reviewable()

        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(review.returncode, 2, review.stdout)
        self.assertIn("AI_REVIEW_BILLING_MODE", review.stderr)
        self.assertEqual(
            self.call_count(), 0, "an undeclared billing mode must not spend"
        )

    def test_refusal_is_recorded_with_its_own_reason_code(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing=None)
        base, head = self.reviewable()
        self.run_gate("review", "--base", base, "--head", head)

        record = self.latest_run_record()
        self.assertEqual(
            record["decision"]["reason_code"], "billing_mode_undeclared"
        )

    def test_explicit_unknown_is_the_same_refusal(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing="unknown")
        base, head = self.reviewable()

        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(review.returncode, 2, review.stdout)
        self.assertEqual(self.call_count(), 0)

    def test_unpaid_commands_still_work_undeclared(self):
        """Failing closed applies to the paid path, not to the whole tool."""
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing=None)
        stats = self.run_gate("cache", "stats")
        self.assertEqual(stats.returncode, 0, stats.stderr)

    def test_an_unrecognised_mode_is_a_validation_error(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing="maybe")
        base, head = self.reviewable()

        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(review.returncode, 2, review.stdout)
        self.assertIn("AI_REVIEW_BILLING_MODE", review.stderr)
        self.assertEqual(self.call_count(), 0)


class TestApiModeUnchanged(BillingTestCase):
    """Under `api`, every existing behavior must hold exactly as before."""

    def test_api_review_caches_and_ledgers_real_dollars(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing="api")
        base, head = self.reviewable()

        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(review.returncode, 0, review.stderr)
        self.assertEqual(self.call_count(), 1)
        self.assertEqual(len(self.cache_entries()), 1)

        entries = self.ledger_entries()
        self.assertTrue(entries)
        for entry in entries:
            self.assertIn("actual_usd", entry)
            self.assertNotIn(
                "notional_usd", entry, "api spend is real, not notional"
            )

    def test_api_mode_still_refuses_on_the_dollar_window(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing="api", extra="\n".join([
            "AI_REVIEW_ROLLING_SPEND_LIMIT_USD=1.00",
            "AI_REVIEW_MAX_BUDGET_USD=0.50",
            "",
        ]))
        self.seed_ledger([{
            "timestamp": time.time() - 60,
            "run_id": "prior",
            "assigned_usd": 0.90,
            "actual_usd": 0.90,
        }])
        base, head = self.reviewable()

        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(review.returncode, 2, review.stdout)
        self.assertIn("rolling spend ledger", review.stderr)
        self.assertEqual(
            self.latest_run_record()["decision"]["reason_code"], "spend_limit"
        )
        self.assertEqual(self.call_count(), 0)

    def test_api_mode_rejects_a_call_limit_rather_than_ignoring_it(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(
            fake, billing="api", extra="AI_REVIEW_ROLLING_CALL_LIMIT=5\n"
        )
        base, head = self.reviewable()

        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(review.returncode, 2, review.stdout)
        self.assertIn("AI_REVIEW_ROLLING_CALL_LIMIT", review.stderr)


class TestPlanMode(BillingTestCase):
    def test_plan_records_notional_spend_not_actual(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing="plan")
        base, head = self.reviewable()

        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(review.returncode, 0, review.stderr)
        self.assertEqual(self.call_count(), 1)

        entries = self.ledger_entries()
        self.assertTrue(entries)
        for entry in entries:
            self.assertIn("notional_usd", entry)
            self.assertNotIn(
                "actual_usd", entry,
                "a plan charges no dollars; recording actual_usd would lie",
            )

    def test_plan_never_refuses_on_notional_dollars(self):
        """Dollars under a plan are inert: they set no threshold."""
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing="plan", extra="\n".join([
            "AI_REVIEW_MAX_BUDGET_USD=0.50",
            "",
        ]))
        self.seed_ledger([{
            "timestamp": time.time() - 60,
            "run_id": "prior-%d" % i,
            "assigned_usd": 50.0,
            "notional_usd": 50.0,
        } for i in range(20)])
        base, head = self.reviewable()

        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(review.returncode, 0, review.stderr)
        self.assertEqual(self.call_count(), 1)

    def test_plan_with_a_dollar_limit_is_a_validation_error(self):
        """An operator who sets a dollar cap under a plan believes they have one."""
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(
            fake,
            billing="plan",
            extra="AI_REVIEW_ROLLING_SPEND_LIMIT_USD=5.00\n",
        )
        base, head = self.reviewable()

        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(review.returncode, 2, review.stdout)
        self.assertIn("AI_REVIEW_ROLLING_SPEND_LIMIT_USD", review.stderr)
        self.assertIn("plan", review.stderr)
        self.assertEqual(self.call_count(), 0)

    def test_plan_refuses_on_the_call_window_as_quota_window(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing="plan", extra="\n".join([
            "AI_REVIEW_ROLLING_CALL_LIMIT=2",
            "AI_REVIEW_ROLLING_SPEND_WINDOW_HOURS=24",
            "",
        ]))
        now = time.time()
        self.seed_ledger([
            {
                "timestamp": now - 60 * (i + 1),
                "run_id": "prior-%d" % i,
                "assigned_usd": 0.1,
                "notional_usd": 0.1,
            }
            for i in range(2)
        ])
        base, head = self.reviewable()

        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(review.returncode, 2, review.stdout)
        self.assertEqual(
            self.latest_run_record()["decision"]["reason_code"], "quota_window"
        )
        self.assertEqual(self.call_count(), 0)
        # The refusal must be denominated in calls, not dollars.
        self.assertNotIn("rolling spend ledger", review.stderr)

    def test_plan_call_window_ignores_calls_outside_the_window(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing="plan", extra="\n".join([
            "AI_REVIEW_ROLLING_CALL_LIMIT=2",
            "AI_REVIEW_ROLLING_SPEND_WINDOW_HOURS=24",
            "",
        ]))
        now = time.time()
        self.seed_ledger([
            {
                "timestamp": now - 48 * 3600 - i,
                "run_id": "old-%d" % i,
                "assigned_usd": 0.1,
                "notional_usd": 0.1,
            }
            for i in range(9)
        ])
        base, head = self.reviewable()

        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(review.returncode, 0, review.stderr)
        self.assertEqual(self.call_count(), 1)

    def test_plan_without_a_call_limit_has_no_window_ceiling(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing="plan")
        now = time.time()
        self.seed_ledger([
            {
                "timestamp": now - 60,
                "run_id": "prior-%d" % i,
                "assigned_usd": 0.1,
                "notional_usd": 0.1,
            }
            for i in range(50)
        ])
        base, head = self.reviewable()

        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(review.returncode, 0, review.stderr)
        self.assertEqual(self.call_count(), 1)

    def test_plan_counts_one_call_per_run_not_per_ledger_line(self):
        """A reservation plus its settlement is one call, not two."""
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing="plan", extra="\n".join([
            "AI_REVIEW_ROLLING_CALL_LIMIT=2",
            "",
        ]))
        now = time.time()
        self.seed_ledger([
            {
                "timestamp": now - 120,
                "run_id": "one",
                "assigned_usd": 0.1,
                "notional_usd": None,
            },
            {
                "timestamp": now - 60,
                "run_id": "one",
                "assigned_usd": 0.1,
                "notional_usd": 0.1,
            },
        ])
        base, head = self.reviewable()

        review = self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(review.returncode, 0, review.stderr)
        self.assertEqual(self.call_count(), 1)

    def test_plan_records_the_declared_mode_in_evidence(self):
        fake = self.write_fake_bin(result_script(SAFE_RESULT))
        self.write_profile(fake, billing="plan")
        base, head = self.reviewable()
        self.run_gate("review", "--base", base, "--head", head)
        self.assertEqual(self.latest_run_record()["billing_mode"], "plan")


if __name__ == "__main__":
    unittest.main()
