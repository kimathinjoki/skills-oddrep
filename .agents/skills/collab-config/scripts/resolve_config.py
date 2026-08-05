#!/usr/bin/env python3
"""Resolve bundle configuration for a skill.

Skills ask this for a resolved value and never read the configuration file,
name a model, or merge precedence themselves. That is what keeps model choice,
billing, and budgets out of every individual skill prompt.

Two precedence classes, with opposite winners, because collapsing them into one
order is what makes a single rule wrong:

  spend-authorizing (billing, budgets, provider, model)
      repository may narrow, never widen — nothing checked into a repository
      should authorize spending against a personal account.

  process policy (testPolicy, peerAudit)
      repository may tighten beyond the operator's preference — a repository is
      entitled to demand stricter review of its own code.

A value that is absent at every level stays absent. The resolver never invents
a model, so an unconfigured field falls through to the CLI's own default.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

POLICY_STATES = ("required", "offer", "off")
POLICY_DEFAULTS = {"testPolicy": "required", "peerAudit": "offer"}
# Ordered loosest to strictest, so "tighten only" is a comparison.
POLICY_RANK = {"off": 0, "offer": 1, "required": 2}

# Numeric spend controls a repository may only lower.
BUDGET_KEYS = ("maxCostUsd", "maxCacheRebuilds", "maxContextTokens")

RESOLVED_FIELDS = ("provider", "model", "effort", "sandbox", "mode")

# Provider-neutral primary skill name -> the provider-linked name kept as a
# permanent alias. A name carrying a provider becomes false the moment the
# operator reroutes that role: `codex-review` running on Claude reads as a
# bug. The old names never expire, so existing habits and existing
# preferences.json files keep resolving.
SKILL_ALIASES = {
    "implementation": "codex-implementation",
    "peer-review": "codex-review",
    "computer-use": "codex-computer-use",
    "frontend": "delegate-frontend-to-claude",
    "route-subagents": "route-codex-subagents",
}

# Which role each bundled skill needs. The bundle knows this about its own
# skills, so an operator configuring a role by name does not have to wire every
# skill to it by hand. A skill entry may override with an explicit "role".
DEFAULT_SKILL_ROLES = {
    "implementation": "implementer",
    "peer-review": "adversarial-review",
    "computer-use": "computer-use",
    "frontend": "frontend-implement",
    "ui-nitpicker": "design-engineer",
    "deliberate-with-peer": "peer",
    # No role was ever configured for this one, so it fell back to a role
    # sharing its name. Stated explicitly rather than left to the fallback,
    # because the alias below must land on the same role and the fallback
    # would give each name a role of its own.
    "route-subagents": "route-subagents",
}

# Each alias resolves through the same role as its primary, so a reroute made
# on the role moves both names at once. Derived rather than written out, so the
# two can never drift apart.
for _primary, _alias in SKILL_ALIASES.items():
    DEFAULT_SKILL_ROLES[_alias] = DEFAULT_SKILL_ROLES[_primary]


class PolicyError(Exception):
    """Configuration is invalid, or a repository tried to widen a spend control."""


def _load_one(path):
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, UnicodeDecodeError) as error:
        raise PolicyError("cannot read %s: %s" % (path, error))
    except json.JSONDecodeError as error:
        # Refuse rather than silently ignoring: a config that looks applied but
        # is not is worse than one that fails loudly.
        raise PolicyError("invalid JSON in %s: %s" % (path, error))
    if not isinstance(value, dict):
        raise PolicyError("configuration root must be an object: %s" % path)
    return value


def merge(user, repo):
    """Merge repository policy onto user preferences under the two rules."""
    if not repo:
        return json.loads(json.dumps(user))
    result = json.loads(json.dumps(user))

    for key, repo_value in repo.items():
        if key == "session":
            target = result.setdefault("session", {})
            for budget, value in (repo_value or {}).items():
                current = target.get(budget)
                if (
                    budget in BUDGET_KEYS
                    and isinstance(current, (int, float))
                    and isinstance(value, (int, float))
                    and value > current
                ):
                    raise PolicyError(
                        "repository policy may not raise %s: user %s, "
                        "repository %s" % (budget, current, value)
                    )
                target[budget] = value
            continue

        if key == "providers":
            target = result.setdefault("providers", {})
            for provider, settings in (repo_value or {}).items():
                existing = target.setdefault(provider, {})
                for field, value in (settings or {}).items():
                    if (
                        field == "billing"
                        and existing.get("billing")
                        and existing["billing"] != value
                    ):
                        raise PolicyError(
                            "repository policy may not change declared billing "
                            "for %s: user %s, repository %s"
                            % (provider, existing["billing"], value)
                        )
                    existing[field] = value
            continue

        if key in POLICY_DEFAULTS:
            user_state = (result.get(key) or {}).get(
                "policy", POLICY_DEFAULTS[key]
            )
            repo_state = (repo_value or {}).get("policy", user_state)
            for state in (user_state, repo_state):
                if state not in POLICY_STATES:
                    raise PolicyError(
                        "%s.policy must be one of %s, got %r"
                        % (key, ", ".join(POLICY_STATES), state)
                    )
            # Tighten only: a repository cannot relax the operator's choice.
            strictest = max((user_state, repo_state), key=POLICY_RANK.get)
            result[key] = {"policy": strictest}
            continue

        result[key] = repo_value
    return result


def load_config(user_path=None, repo_path=None):
    if user_path is None:
        user_path = os.path.join(
            os.path.expanduser("~"),
            ".config",
            "codex-claude-skills",
            "preferences.json",
        )
    return merge(_load_one(user_path), _load_one(repo_path))


def resolve_policy(config, key):
    if key not in POLICY_DEFAULTS:
        raise PolicyError("unknown policy: %s" % key)
    state = (config.get(key) or {}).get("policy", POLICY_DEFAULTS[key])
    if state not in POLICY_STATES:
        raise PolicyError(
            "%s.policy must be one of %s, got %r"
            % (key, ", ".join(POLICY_STATES), state)
        )
    return state


def skill_counterpart(skill_name):
    """The other name for one skill: primary -> alias, alias -> primary."""
    if skill_name in SKILL_ALIASES:
        return SKILL_ALIASES[skill_name]
    for primary, alias in SKILL_ALIASES.items():
        if alias == skill_name:
            return primary
    return None


def resolve_skill(config, skill_name):
    """Walk skill -> role -> provider. Absent stays absent."""
    skills = config.get("skills") or {}
    roles = config.get("roles") or {}
    providers = config.get("providers") or {}

    # An alias and its primary are one skill under two names, so a per-skill
    # override written against either name applies to both. Without this, a
    # preferences.json keyed on `codex-review` would be silently ignored the
    # first time someone typed `peer-review`.
    skill_entry = skills.get(skill_name)
    if not isinstance(skill_entry, dict):
        skill_entry = skills.get(skill_counterpart(skill_name))
    if not isinstance(skill_entry, dict):
        skill_entry = {}

    # A skill may name its role; otherwise use the bundle's own mapping, and
    # fall back to a role sharing the skill's name for skills added later.
    role_name = skill_entry.get(
        "role", DEFAULT_SKILL_ROLES.get(skill_name, skill_name)
    )
    role_entry = roles.get(role_name)
    if not isinstance(role_entry, dict):
        role_entry = {}

    resolved = {}
    for field in RESOLVED_FIELDS:
        resolved[field] = skill_entry.get(field, role_entry.get(field))

    provider_entry = providers.get(resolved["provider"])
    if not isinstance(provider_entry, dict):
        provider_entry = {}

    for field in ("model", "effort"):
        if resolved[field] is None:
            resolved[field] = provider_entry.get(field)

    # Billing belongs to the provider and is never inferred from anything else.
    resolved["billing"] = provider_entry.get("billing", "unknown")
    resolved["skill"] = skill_name
    return resolved


def build_parser():
    parser = argparse.ArgumentParser(
        prog="resolve-config",
        description=(
            "Resolve bundle configuration. Skills call this instead of reading "
            "preferences.json or naming a model directly."
        ),
    )
    parser.add_argument("--user-config")
    parser.add_argument("--repo-config")
    parser.add_argument("--skill", help="resolve provider/model/effort for a skill")
    parser.add_argument(
        "--policy", choices=tuple(POLICY_DEFAULTS), help="print one policy state"
    )
    parser.add_argument(
        "--show", action="store_true", help="print the merged configuration"
    )
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not (args.skill or args.policy or args.show):
        parser.error("pass --skill, --policy, or --show")
    try:
        config = load_config(args.user_config, args.repo_config)
        if args.policy:
            print(resolve_policy(config, args.policy))
        elif args.skill:
            print(json.dumps(resolve_skill(config, args.skill), indent=2, sort_keys=True))
        else:
            print(json.dumps(config, indent=2, sort_keys=True))
    except PolicyError as error:
        print("error: %s" % error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
