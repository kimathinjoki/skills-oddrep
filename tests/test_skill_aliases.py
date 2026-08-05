"""Provider-neutral skill names, with the provider-linked names as aliases.

Written before the implementation.

A skill name that carries a provider is a lie the moment the operator
reroutes that role somewhere else: `codex-review` running on Claude reads as
a bug. So each routed skill gets a neutral primary name, and the original
`codex-*` name survives as a permanent alias so existing muscle memory and
existing `preferences.json` files keep working.

Both names must resolve to the same role, and therefore to the same
provider, model, and effort. If they ever diverge, the alias silently routes
work somewhere the operator did not choose.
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

# primary (neutral) -> alias (provider-linked), and the tree each lives in.
# Both environments are covered: the Claude tree holds the skills that
# delegate outward to a peer, the Codex tree holds its own counterparts.
ALIAS_PAIRS = {
    "implementation": "codex-implementation",
    "peer-review": "codex-review",
    "computer-use": "codex-computer-use",
    "frontend": "delegate-frontend-to-claude",
    "route-subagents": "route-codex-subagents",
}

CLAUDE_SKILLS = ("implementation", "peer-review", "computer-use")
AGENT_SKILLS = ("frontend", "route-subagents")


def write_json(data):
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8"
    )
    with handle:
        json.dump(data, handle)
    return handle.name


class TestRoleMapping(unittest.TestCase):
    def test_every_alias_maps_to_the_same_role_as_its_primary(self):
        for primary, alias in ALIAS_PAIRS.items():
            with self.subTest(primary=primary):
                self.assertIn(primary, rc.DEFAULT_SKILL_ROLES)
                self.assertIn(alias, rc.DEFAULT_SKILL_ROLES)
                self.assertEqual(
                    rc.DEFAULT_SKILL_ROLES[primary],
                    rc.DEFAULT_SKILL_ROLES[alias],
                    "%s and %s must route identically" % (primary, alias),
                )

    def test_no_primary_name_carries_a_provider(self):
        for primary in ALIAS_PAIRS:
            for token in ("codex", "claude", "openai", "anthropic", "gpt"):
                self.assertNotIn(
                    token, primary,
                    "%r names a provider, defeating the alias" % primary,
                )

    def test_role_names_stay_unchanged(self):
        """Aliasing renames skills, never roles; configs key off roles."""
        self.assertEqual(rc.DEFAULT_SKILL_ROLES["implementation"], "implementer")
        self.assertEqual(
            rc.DEFAULT_SKILL_ROLES["peer-review"], "adversarial-review"
        )
        self.assertEqual(rc.DEFAULT_SKILL_ROLES["computer-use"], "computer-use")
        self.assertEqual(
            rc.DEFAULT_SKILL_ROLES["frontend"], "frontend-implement"
        )
        # This one had no configured role and fell back to its own name.
        # Aliasing must not invent new role vocabulary for it.
        self.assertEqual(
            rc.DEFAULT_SKILL_ROLES["route-subagents"], "route-subagents"
        )


class TestResolvedValuesMatch(unittest.TestCase):
    CONFIG = {
        "version": 2,
        "providers": {
            "claude": {"billing": "plan", "model": "claude-opus-5"},
            "codex": {"billing": "api", "model": "gpt-5.6-sol", "effort": "high"},
        },
        "roles": {
            "implementer": {"provider": "codex"},
            "adversarial-review": {"provider": "codex", "sandbox": "read-only"},
            "computer-use": {"provider": "codex"},
            "frontend-implement": {"provider": "claude"},
        },
        "skills": {},
    }

    def resolve(self, skill, config=None):
        path = write_json(config or self.CONFIG)
        self.addCleanup(os.unlink, path)
        result = subprocess.run(
            [
                sys.executable, str(RESOLVER),
                "--user-config", path,
                "--skill", skill,
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        resolved = json.loads(result.stdout)
        # `skill` echoes the name that was asked for, so it differs by
        # design. Every routing decision below it must not.
        resolved.pop("skill", None)
        return resolved

    def test_alias_resolves_identically_to_its_primary(self):
        for primary, alias in ALIAS_PAIRS.items():
            with self.subTest(primary=primary):
                self.assertEqual(self.resolve(primary), self.resolve(alias))

    def test_an_alias_honours_a_reroute_made_on_the_role(self):
        """Rerouting a role must move both names, or the alias lies."""
        config = json.loads(json.dumps(self.CONFIG))
        config["roles"]["adversarial-review"]["provider"] = "claude"

        primary = self.resolve("peer-review", config)
        alias = self.resolve("codex-review", config)

        self.assertEqual(primary, alias)
        self.assertEqual(alias["provider"], "claude")


class TestSkillDirectories(unittest.TestCase):
    def skill_file(self, tree, name):
        return BUNDLE_ROOT / tree / "skills" / name / "SKILL.md"

    def frontmatter_name(self, path):
        with open(path, "r", encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        self.assertEqual(lines[0], "---", "%s lacks frontmatter" % path)
        for line in lines[1:]:
            if line == "---":
                break
            if line.startswith("name: "):
                return line[len("name: "):].strip()
        self.fail("%s has no name in its frontmatter" % path)

    def test_primary_skills_exist_with_matching_frontmatter(self):
        for tree, names in ((".claude", CLAUDE_SKILLS), (".agents", AGENT_SKILLS)):
            for name in names:
                with self.subTest(tree=tree, name=name):
                    path = self.skill_file(tree, name)
                    self.assertTrue(path.is_file(), "%s is absent" % path)
                    self.assertEqual(self.frontmatter_name(path), name)

    def test_aliases_exist_and_declare_their_own_name(self):
        for tree, names in ((".claude", CLAUDE_SKILLS), (".agents", AGENT_SKILLS)):
            for name in names:
                alias = ALIAS_PAIRS[name]
                with self.subTest(tree=tree, alias=alias):
                    path = self.skill_file(tree, alias)
                    self.assertTrue(path.is_file(), "%s is absent" % path)
                    self.assertEqual(self.frontmatter_name(path), alias)

    def test_each_alias_points_at_its_primary(self):
        """An alias must delegate, not duplicate; two copies drift."""
        for tree, names in ((".claude", CLAUDE_SKILLS), (".agents", AGENT_SKILLS)):
            for name in names:
                alias = ALIAS_PAIRS[name]
                path = self.skill_file(tree, alias)
                with self.subTest(alias=alias):
                    body = path.read_text(encoding="utf-8")
                    self.assertIn(
                        "skills/%s/SKILL.md" % name, body,
                        "%s must name the file it delegates to" % alias,
                    )
                    # A delegating stub, not a second copy of the skill.
                    self.assertLess(
                        len(body), 4000,
                        "%s looks like a duplicate, not an alias" % alias,
                    )

    def test_no_symlinks_in_the_skill_trees(self):
        """`tar` preserves symlinks and `python -m zipfile` follows them,
        so a symlinked alias would ship differently in each archive."""
        for tree in (".claude", ".agents"):
            for root, dirs, files in os.walk(BUNDLE_ROOT / tree / "skills"):
                for entry in dirs + files:
                    path = pathlib.Path(root) / entry
                    self.assertFalse(
                        path.is_symlink(), "%s is a symlink" % path
                    )


if __name__ == "__main__":
    unittest.main()
