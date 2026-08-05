#!/usr/bin/env python3
"""Session context-cost governor.

Reads a Claude Code session transcript and reports what the session has cost
in cache rebuilds, context size, and — when billing mode allows it — money.
Recommends a handoff when a session has become both expensive and drifted off
the task it started on.

It makes no model call, starts no process, and writes nothing outside its own
output. A detector whose purpose is reducing spend cannot bill per turn to do
it, and a detector that blocks work over its own input is worse than none.

Schema provenance
-----------------
Every field read below was confirmed against a real transcript at
~/.claude/projects/<slug>/<session-uuid>.jsonl rather than assumed:

  type=assistant, isSidechain=false, message.usage.{input_tokens, output_tokens,
  cache_read_input_tokens, cache_creation_input_tokens},
  message.usage.cache_creation.{ephemeral_5m_input_tokens,
  ephemeral_1h_input_tokens}, message.model, timestamp (ISO-8601 with 'Z'),
  message.content[].{type=tool_use, name, input.file_path}
  type=ai-title -> aiTitle, type=last-prompt -> lastPrompt

`cache_read_input_tokens` is per API call and is NOT cumulative; totals are sums.

Deliberately NOT relied on, because it could not be confirmed from available
transcripts:

  * the shape of a turn with isSidechain=true (subagent turns). Such turns are
    excluded when the flag is truthy; the exclusion is the safe direction because
    a subagent carries its own context and would inflate this session's totals.
  * tool-input key names for tools absent from the observed data (Grep, Glob,
    NotebookEdit, ...). Path extraction reads `file_path` where present and
    ignores tools that do not carry it, so an unknown tool contributes nothing
    rather than a wrong path.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime

# Confirmed against the settings.json schema: hook stdin carries session_id,
# tool_name, tool_input, and tool_response. A transcript path is NOT part of
# that payload, so the transcript is located from session_id instead.
#
# The projects root is documented indirectly but unambiguously: the
# autoMemoryDirectory setting defaults to
# ~/.claude/projects/<sanitized-cwd>/memory/. The sanitisation rule itself is
# not documented, so it is not reconstructed — the session file is found by
# searching one level down for <session_id>.jsonl.
DEFAULT_PROJECTS_ROOT = os.path.join(
    os.path.expanduser("~"), ".claude", "projects"
)

# Cache multipliers are uniform across models: reads bill at 0.1x the model's
# input rate, 5-minute-TTL writes at 1.25x, 1-hour-TTL writes at 2x.
CACHE_READ_MULTIPLIER = 0.1
CACHE_WRITE_5M_MULTIPLIER = 1.25
CACHE_WRITE_1H_MULTIPLIER = 2.0

# USD per million tokens, (input, output). Only models whose rates are
# documented appear here. An unlisted model reports tokens with no dollar
# figure rather than a guessed one — a wrong price is worse than no price.
MODEL_RATES = {
    "claude-fable-5": (10.00, 50.00),
    "claude-mythos-5": (10.00, 50.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-opus-4-7": (5.00, 25.00),
    "claude-opus-4-6": (5.00, 25.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-haiku-4-5": (1.00, 5.00),
}

# Sonnet 5 carries introductory pricing through 2026-08-31; after that it bills
# at the standard rate. Both are documented, so both are recorded.
SONNET_5_INTRO_RATES = (2.00, 10.00)
SONNET_5_STANDARD_RATES = (3.00, 15.00)
SONNET_5_INTRO_UNTIL = "2026-08-31"

# A turn whose cache write covers at least this fraction of its own context
# rewrote the prefix from cold rather than appending to a warm one. Derived
# from the observed distribution over 210 real turns, which is sharply bimodal:
# 152 turns below 0.05 (warm append) against 25 at or above 0.50, the latter
# clustering at 0.91-0.93 (full-prefix rewrite). The valley between 0.25-0.50
# and 0.50-0.95 puts this boundary in empty space rather than mid-population.
REBUILD_RATIO = 0.5

DRIFT_WINDOW_TURNS = 5

DEFAULTS = {
    "maxCacheRebuilds": 8,
    "maxContextTokens": 200000,
    "maxCostUsd": 8.00,
    "driftThreshold": 0.6,
    "minTurnsBeforeDrift": 6,
    "action": "warn",
}


def load_model_rates(config_path=None):
    """Built-in rates, overlaid with any the operator has configured.

    Models ship and are repriced constantly, so a table baked into this file
    goes stale. `modelRates` in the preferences file adds a new model or
    corrects an existing one without editing code. A malformed entry is
    dropped rather than half-applied — a wrong price is worse than no price.
    """
    rates = dict(MODEL_RATES)
    if config_path is None:
        config_path = os.path.join(
            os.path.expanduser("~"), ".config", "codex-claude-skills",
            "preferences.json",
        )
    try:
        with open(config_path, "r", encoding="utf-8") as handle:
            config = json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return rates
    if not isinstance(config, dict):
        return rates
    configured = config.get("modelRates")
    if not isinstance(configured, dict):
        return rates
    for name, entry in configured.items():
        if not isinstance(name, str) or not isinstance(entry, dict):
            continue
        pair = []
        for field in ("input", "output"):
            value = entry.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                pair = None
                break
            if value < 0:
                pair = None
                break
            pair.append(float(value))
        if pair:
            rates[name] = (pair[0], pair[1])
    return rates


def _rates(model, today, table=None):
    table = MODEL_RATES if table is None else table
    if model in table:
        return table[model]
    if model == "claude-sonnet-5":
        return (
            SONNET_5_INTRO_RATES
            if today <= SONNET_5_INTRO_UNTIL
            else SONNET_5_STANDARD_RATES
        )
    return None


@dataclass
class Turn:
    model: str
    timestamp: str
    input_tokens: int
    output_tokens: int
    cache_read: int
    cache_write_5m: int
    cache_write_1h: int
    paths: list = field(default_factory=list)

    @property
    def context(self) -> int:
        """Prompt size for this call: everything billed as input."""
        return (
            self.input_tokens
            + self.cache_read
            + self.cache_write_5m
            + self.cache_write_1h
        )

    @property
    def is_rebuild(self) -> bool:
        written = self.cache_write_5m + self.cache_write_1h
        ctx = self.context
        return bool(ctx) and (written / ctx) >= REBUILD_RATIO


@dataclass
class Signals:
    turns: int = 0
    rebuilds: int = 0
    peak_context: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    cost_usd: float | None = None
    marginal_read_usd: float | None = None
    unpriced_models: list = field(default_factory=list)
    drift: float | None = None
    idle_gap_seconds: float | None = None
    title: str = ""
    models: list = field(default_factory=list)


def _parse_timestamp(value: str):
    """Parse the transcript's ISO-8601 'Z' timestamps. Returns None on anything
    unexpected; a bad timestamp costs one idle-gap reading, never the run."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def load_turns(path):
    """Read a transcript. Returns (turns, title). Malformed lines are skipped.

    Only assistant messages that carry a usage block are turns; those are the
    billed API calls. Sidechain (subagent) turns are excluded.
    """
    turns = []
    title = ""
    try:
        handle = open(path, "r", encoding="utf-8")
    except OSError:
        return [], ""
    with handle:
        for line in handle:
            try:
                record = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if not isinstance(record, dict):
                continue

            if record.get("type") == "ai-title":
                candidate = record.get("aiTitle")
                if isinstance(candidate, str) and candidate.strip():
                    title = candidate.strip()
                continue

            if record.get("type") != "assistant" or record.get("isSidechain"):
                continue
            message = record.get("message")
            if not isinstance(message, dict):
                continue
            usage = message.get("usage")
            if not isinstance(usage, dict):
                continue

            creation = usage.get("cache_creation")
            if not isinstance(creation, dict):
                creation = {}

            billed = (
                _int(usage.get("input_tokens"))
                + _int(usage.get("output_tokens"))
                + _int(usage.get("cache_read_input_tokens"))
                + _int(usage.get("cache_creation_input_tokens"))
            )
            if billed == 0:
                # Not an API call. Claude Code emits locally-generated assistant
                # records that carry a usage block of all zeros — the observed
                # instance has model "<synthetic>" and the text "API Error:
                # Connection closed mid-response." Gating on zero tokens rather
                # than on that model name also excludes any other zero-cost
                # marker without hardcoding a name that was never documented.
                continue

            paths = []
            for block in message.get("content") or []:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                block_input = block.get("input")
                if not isinstance(block_input, dict):
                    continue
                # Tools without a file_path (Bash, Skill, AskUserQuestion) and
                # tools whose key names are unconfirmed contribute nothing.
                file_path = block_input.get("file_path")
                if isinstance(file_path, str) and file_path:
                    paths.append(file_path)

            turns.append(
                Turn(
                    model=message.get("model") or "",
                    timestamp=record.get("timestamp") or "",
                    input_tokens=_int(usage.get("input_tokens")),
                    output_tokens=_int(usage.get("output_tokens")),
                    cache_read=_int(usage.get("cache_read_input_tokens")),
                    cache_write_5m=_int(
                        creation.get("ephemeral_5m_input_tokens")
                    ),
                    cache_write_1h=_int(
                        creation.get("ephemeral_1h_input_tokens")
                    ),
                    paths=paths,
                )
            )
    return turns, title


def _int(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    if value < 0:
        return 0
    return int(value)


def path_drift(turns) -> float | None:
    """Jaccard distance between the file sets of the first and last windows.

    Returns None when either window touched no files; an undefined signal must
    never fire a recommendation.
    """
    with_paths = [turn for turn in turns if turn.paths]
    if len(with_paths) < 2 * DRIFT_WINDOW_TURNS:
        return None
    early = {p for turn in with_paths[:DRIFT_WINDOW_TURNS] for p in turn.paths}
    late = {p for turn in with_paths[-DRIFT_WINDOW_TURNS:] for p in turn.paths}
    if not early or not late:
        return None
    union = early | late
    if not union:
        return None
    return 1.0 - (len(early & late) / len(union))


def compute(turns, title="", today=None, rates=None) -> Signals:
    today = today or datetime.now().strftime("%Y-%m-%d")
    rate_table = MODEL_RATES if rates is None else rates
    signals = Signals(turns=len(turns), title=title)
    if not turns:
        return signals

    cost = 0.0
    priced_any = False
    unpriced = set()
    models = set()
    last_read_rate = None

    for turn in turns:
        signals.input_tokens += turn.input_tokens
        signals.output_tokens += turn.output_tokens
        signals.cache_read += turn.cache_read
        signals.cache_write_5m += turn.cache_write_5m
        signals.cache_write_1h += turn.cache_write_1h
        signals.peak_context = max(signals.peak_context, turn.context)
        if turn.is_rebuild:
            signals.rebuilds += 1
        if turn.model:
            models.add(turn.model)

        rates = _rates(turn.model, today, rate_table)
        if rates is None:
            if turn.model:
                unpriced.add(turn.model)
            continue
        priced_any = True
        in_rate, out_rate = rates
        last_read_rate = in_rate * CACHE_READ_MULTIPLIER / 1_000_000
        cost += (
            turn.input_tokens * in_rate
            + turn.output_tokens * out_rate
            + turn.cache_read * in_rate * CACHE_READ_MULTIPLIER
            + turn.cache_write_5m * in_rate * CACHE_WRITE_5M_MULTIPLIER
            + turn.cache_write_1h * in_rate * CACHE_WRITE_1H_MULTIPLIER
        ) / 1_000_000

    signals.models = sorted(models)
    signals.unpriced_models = sorted(unpriced)
    if priced_any:
        signals.cost_usd = round(cost, 2)
        if last_read_rate:
            # What one more turn costs in cache reads alone at the current
            # context. This is the number that makes the cost of continuing
            # legible; a token count does not.
            signals.marginal_read_usd = round(
                signals.peak_context * last_read_rate, 2
            )

    signals.drift = path_drift(turns)

    first = _parse_timestamp(turns[-1].timestamp)
    if first is not None and len(turns) >= 2:
        previous = _parse_timestamp(turns[-2].timestamp)
        if previous is not None:
            signals.idle_gap_seconds = max(
                0.0, (first - previous).total_seconds()
            )
    return signals


def decide(signals: Signals, config, billing="unknown"):
    """Return (should_recommend, reasons). Expensive AND drifted, never either
    alone: a long session on one task is the cache working correctly, and an
    early topic switch is cheap."""
    reasons = []

    expensive = False
    if signals.rebuilds >= config["maxCacheRebuilds"]:
        expensive = True
        reasons.append(
            "%d cache rebuilds (threshold %d)"
            % (signals.rebuilds, config["maxCacheRebuilds"])
        )
    if signals.peak_context >= config["maxContextTokens"]:
        expensive = True
        reasons.append(
            "context reached %s tokens (threshold %s)"
            % (f"{signals.peak_context:,}", f"{config['maxContextTokens']:,}")
        )
    # Dollar thresholds apply only under API billing. Under a plan the figure is
    # notional and would fire on spend that never happened.
    if (
        billing == "api"
        and signals.cost_usd is not None
        and signals.cost_usd >= config["maxCostUsd"]
    ):
        expensive = True
        reasons.append(
            "$%.2f spent (threshold $%.2f)"
            % (signals.cost_usd, config["maxCostUsd"])
        )

    if not expensive:
        return False, []
    if signals.turns < config["minTurnsBeforeDrift"]:
        return False, []
    if signals.drift is None:
        return False, []
    if signals.drift < config["driftThreshold"]:
        return False, []

    reasons.append(
        "file drift %.2f (threshold %.2f)"
        % (signals.drift, config["driftThreshold"])
    )
    return True, reasons


def render_text(signals: Signals, recommend, reasons, billing) -> str:
    lines = []
    if signals.title:
        lines.append("Session: %s" % signals.title)
    lines.append(
        "Turns: %d   Rebuilds: %d   Peak context: %s tokens"
        % (signals.turns, signals.rebuilds, f"{signals.peak_context:,}")
    )
    lines.append(
        "Cache: %s read, %s written (5m) %s written (1h)"
        % (
            f"{signals.cache_read:,}",
            f"{signals.cache_write_5m:,}",
            f"{signals.cache_write_1h:,}",
        )
    )
    lines.append(
        "Output: %s tokens   Input: %s tokens"
        % (f"{signals.output_tokens:,}", f"{signals.input_tokens:,}")
    )

    if signals.cost_usd is not None:
        if billing == "plan":
            lines.append(
                "Cost: $%.2f API-equivalent (not charged on a plan)"
                % signals.cost_usd
            )
        elif billing == "api":
            lines.append("Cost: $%.2f" % signals.cost_usd)
        else:
            lines.append(
                "Cost: $%.2f at API rates (billing mode undeclared)"
                % signals.cost_usd
            )
        if signals.marginal_read_usd:
            lines.append(
                "Each further turn re-reads the context for about $%.2f"
                % signals.marginal_read_usd
            )
    if signals.unpriced_models:
        # Name the remedy, not just the gap: models ship faster than this table
        # is updated, and the operator can supply the rate themselves.
        lines.append(
            "No published rate for: %s — reporting tokens only."
            % ", ".join(signals.unpriced_models)
        )
        lines.append(
            "  Add it to modelRates in ~/.config/codex-claude-skills/"
            "preferences.json:"
        )
        lines.append(
            '  "modelRates": { "%s": { "input": 0.00, "output": 0.00 } }'
            % signals.unpriced_models[0]
        )
    if signals.drift is not None:
        lines.append("File drift: %.2f" % signals.drift)
    else:
        lines.append("File drift: undefined (too few file-touching turns)")

    if recommend:
        lines.append("")
        lines.append("RECOMMEND HANDOFF")
        for reason in reasons:
            lines.append("  - %s" % reason)
        lines.append("")
        lines.append(
            "This session has grown expensive and moved off its original files."
        )
        lines.append(
            "Cost grows with the square of session length, so handing off now "
            "saves more than handing off later."
        )
        lines.append(
            "Run /session-handoff (Claude) or $session-handoff (Codex) to write"
        )
        lines.append(
            "a resumable record, then start a fresh session from its activation"
        )
        lines.append("prompt.")
    return "\n".join(lines)


def resolve_transcript(hook_input, projects_root=None):
    """Locate the transcript for a hook payload, or return None.

    Prefers an explicit path if a payload ever supplies one — honouring it costs
    nothing and cannot mislead — and otherwise searches one level below the
    projects root for <session_id>.jsonl.
    """
    if projects_root is None:
        projects_root = DEFAULT_PROJECTS_ROOT
    if not isinstance(hook_input, dict):
        return None

    explicit = hook_input.get("transcript_path")
    if isinstance(explicit, str) and explicit and os.path.isfile(explicit):
        return explicit

    session_id = hook_input.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return None
    # A session id is an identifier, never a path fragment. Reject anything
    # that could climb out of the projects root.
    if os.sep in session_id or "/" in session_id or session_id in (".", ".."):
        return None

    pattern = os.path.join(projects_root, "*", "%s.jsonl" % session_id)
    for candidate in sorted(glob.glob(pattern)):
        if os.path.isfile(candidate):
            return candidate
    return None


def run_hook(args, config):
    """Hook entry point. Always prints one JSON object and always exits 0.

    A cost detector must not be able to block a turn, so there is no path here
    that returns non-zero or emits malformed output.
    """
    payload = {}
    try:
        raw = sys.stdin.read()
    except (OSError, UnicodeDecodeError):
        raw = ""
    try:
        hook_input = json.loads(raw) if raw.strip() else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        hook_input = {}

    transcript = resolve_transcript(hook_input, args.projects_root)
    if transcript:
        turns, title = load_turns(transcript)
        signals = compute(
            turns, title, today=args.today,
            rates=load_model_rates(args.rates_config),
        )
        recommend, reasons = decide(signals, config, args.billing)
        if recommend:
            payload = {
                # hookEventName is required by the settings schema; echo the
                # event this invocation was configured for.
                "hookSpecificOutput": {
                    "hookEventName": args.hook,
                    "additionalContext": render_text(
                        signals, recommend, reasons, args.billing
                    ),
                },
                "suppressOutput": True,
            }

    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="session-governor",
        description=(
            "Report a Claude Code session's context cost and recommend a "
            "handoff when it has become both expensive and off-task. Makes no "
            "model call."
        ),
    )
    parser.add_argument(
        "--transcript", help="session transcript .jsonl path"
    )
    parser.add_argument(
        "--hook",
        metavar="EVENT",
        help=(
            "run as a Claude Code hook for EVENT (for example UserPromptSubmit "
            "or PreCompact): read the hook payload on stdin, locate the "
            "transcript from its session_id, and emit hookSpecificOutput"
        ),
    )
    parser.add_argument(
        "--projects-root",
        default=DEFAULT_PROJECTS_ROOT,
        help="root holding per-project transcript directories",
    )
    parser.add_argument(
        "--billing",
        choices=("api", "plan", "unknown"),
        default="unknown",
        help="billing mode; dollar thresholds apply only to 'api'",
    )
    parser.add_argument(
        "--format", choices=("text", "json"), default="text", dest="output"
    )
    parser.add_argument("--max-cache-rebuilds", type=int)
    parser.add_argument("--max-context-tokens", type=int)
    parser.add_argument("--max-cost-usd", type=float)
    parser.add_argument("--drift-threshold", type=float)
    parser.add_argument("--min-turns-before-drift", type=int)
    parser.add_argument(
        "--rates-config",
        help=(
            "JSON file whose modelRates block adds or corrects model prices "
            "(default: the user preferences file)"
        ),
    )
    parser.add_argument(
        "--today", help=argparse.SUPPRESS  # test hook for dated pricing
    )
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)

    config = dict(DEFAULTS)
    for flag, key in (
        ("max_cache_rebuilds", "maxCacheRebuilds"),
        ("max_context_tokens", "maxContextTokens"),
        ("max_cost_usd", "maxCostUsd"),
        ("drift_threshold", "driftThreshold"),
        ("min_turns_before_drift", "minTurnsBeforeDrift"),
    ):
        value = getattr(args, flag, None)
        if value is not None:
            config[key] = value

    if args.hook:
        return run_hook(args, config)

    if not args.transcript:
        build_parser().error("either --transcript or --hook EVENT is required")

    turns, title = load_turns(args.transcript)
    signals = compute(
        turns, title, today=args.today,
        rates=load_model_rates(args.rates_config),
    )
    recommend, reasons = decide(signals, config, args.billing)

    if args.output == "json":
        payload = {
            "turns": signals.turns,
            "rebuilds": signals.rebuilds,
            "peak_context_tokens": signals.peak_context,
            "input_tokens": signals.input_tokens,
            "output_tokens": signals.output_tokens,
            "cache_read_tokens": signals.cache_read,
            "cache_write_5m_tokens": signals.cache_write_5m,
            "cache_write_1h_tokens": signals.cache_write_1h,
            "drift": signals.drift,
            "idle_gap_seconds": signals.idle_gap_seconds,
            "models": signals.models,
            "unpriced_models": signals.unpriced_models,
            "billing": args.billing,
            "title": signals.title,
            "recommend_handoff": recommend,
            "reasons": reasons,
        }
        # Under a plan the figure is an equivalent, never an amount charged, and
        # it is named so that no consumer can mistake one for the other.
        key = "notional_usd" if args.billing == "plan" else "actual_usd"
        payload[key] = signals.cost_usd
        payload["marginal_read_usd"] = signals.marginal_read_usd
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(render_text(signals, recommend, reasons, args.billing))

    # Exit 0 whether or not a handoff is recommended: this is advice, not a
    # gate. A non-zero exit would let a hook turn advice into a blocked turn.
    return 0


if __name__ == "__main__":
    sys.exit(main())
