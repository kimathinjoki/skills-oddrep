#!/usr/bin/env python3
"""Register or remove the session-governor hook in a Claude Code settings file.

Interactive by default: it asks where to install and which events to watch,
with defaults, because the operator running this did not necessarily provision
the machine and should not have to learn the settings schema to opt in.
Every choice is also available as a flag for automation.

It merges. Existing settings, existing hooks on the same event, and hooks
belonging to other tools are preserved; only this tool's own entry is ever
added or removed.

Schema provenance
-----------------
The shape written here was confirmed against the settings.json schema rather
than assumed:

  hooks.<Event> is an array of groups; each group has an optional `matcher` and
  a required `hooks` array; a command entry requires type == "command" and a
  `command` string, and accepts `timeout` and `statusMessage`.

  UserPromptSubmit, PreCompact, and SessionStart are all valid event names.
  UserPromptSubmit takes no matcher.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import tempfile

# Only events this tool has a reason to watch. Anything else is rejected rather
# than written, so a typo cannot land a hook on an event that never fires.
VALID_EVENTS = ("UserPromptSubmit", "PreCompact", "SessionStart")

# UserPromptSubmit arrives before the turn, so a recommendation is still
# actionable. PreCompact firing is itself evidence the context outgrew its
# budget, and it is rare enough to be nearly free. SessionStart is
# retrospective — it reports a session it can no longer influence — so it is
# opt-in rather than default.
DEFAULT_EVENTS = ("UserPromptSubmit", "PreCompact")

SCOPES = {
    "user": ("~/.claude/settings.json", "every project you open"),
    "project": (".claude/settings.json", "this repository, shared with others"),
    "project-local": (
        ".claude/settings.local.json",
        "this repository, only you",
    ),
}

# The governor is measured at 40-80ms on a 4.1MB transcript. Ten seconds is far
# beyond that and still bounds a pathological case.
HOOK_TIMEOUT_SECONDS = 10

# How this tool recognises its own entry when updating or removing it.
MARKER = "session_governor.py"


class ConfigError(Exception):
    """The settings file cannot be read or written safely."""


def settings_path_for(scope, home=None, project_root=None):
    if scope not in SCOPES:
        raise ValueError(
            "unknown scope %r; expected one of %s"
            % (scope, ", ".join(sorted(SCOPES)))
        )
    home = home if home is not None else os.path.expanduser("~")
    project_root = project_root if project_root is not None else os.getcwd()
    if scope == "user":
        return os.path.join(home, ".claude", "settings.json")
    if scope == "project":
        return os.path.join(project_root, ".claude", "settings.json")
    return os.path.join(project_root, ".claude", "settings.local.json")


def governor_hook_entry(script_path, billing):
    # python3 from PATH rather than an absolute interpreter path: a path
    # recorded today breaks when the interpreter is upgraded or moved.
    command = 'python3 "%s" --hook "$CLAUDE_HOOK_EVENT" --billing %s' % (
        script_path,
        billing,
    )
    return {
        "type": "command",
        "command": command,
        "timeout": HOOK_TIMEOUT_SECONDS,
        "statusMessage": "Checking session cost",
    }


def _is_ours(entry):
    return (
        isinstance(entry, dict)
        and isinstance(entry.get("command"), str)
        and MARKER in entry["command"]
    )


def enabled_events(settings):
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return []
    found = []
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            for entry in group.get("hooks") or []:
                if _is_ours(entry):
                    found.append(event)
                    break
    return sorted(set(found))


def enable(settings, script_path, events, billing):
    result = json.loads(json.dumps(settings))  # deep copy, JSON-safe by design
    hooks = result.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ConfigError("existing 'hooks' is not an object; refusing to edit")

    for event in events:
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise ConfigError(
                "existing hooks.%s is not an array; refusing to edit" % event
            )
        # Replace our own entry in place rather than appending a duplicate.
        entry = governor_hook_entry(script_path, billing)
        replaced = False
        for group in groups:
            if not isinstance(group, dict) or not isinstance(
                group.get("hooks"), list
            ):
                continue
            for index, existing in enumerate(group["hooks"]):
                if _is_ours(existing):
                    group["hooks"][index] = entry
                    replaced = True
                    break
            if replaced:
                break
        if not replaced:
            # UserPromptSubmit, PreCompact, and SessionStart take no tool
            # matcher, so the group carries only its hooks list.
            groups.append({"hooks": [entry]})
    return result


def disable(settings):
    if not isinstance(settings.get("hooks"), dict):
        return settings
    result = json.loads(json.dumps(settings))
    hooks = result["hooks"]
    for event in list(hooks):
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        surviving_groups = []
        for group in groups:
            if not isinstance(group, dict) or not isinstance(
                group.get("hooks"), list
            ):
                surviving_groups.append(group)
                continue
            kept = [e for e in group["hooks"] if not _is_ours(e)]
            if kept:
                group["hooks"] = kept
                surviving_groups.append(group)
            # A group whose only entry was ours is dropped entirely.
        if surviving_groups:
            hooks[event] = surviving_groups
        else:
            del hooks[event]
    if not hooks:
        del result["hooks"]
    return result


def load_settings(path):
    if not os.path.exists(path):
        return {}
    if os.path.islink(path):
        raise ConfigError("refusing to read through a symlink: %s" % path)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError("cannot read %s: %s" % (path, error))
    except json.JSONDecodeError as error:
        # A malformed settings file silently disables every setting in it, so
        # refusing here is safer than writing on top of the damage.
        raise ConfigError("invalid JSON in %s: %s" % (path, error))
    if not isinstance(value, dict):
        raise ConfigError("settings root must be an object: %s" % path)
    return value


def write_settings(path, settings):
    if os.path.islink(path):
        raise ConfigError("refusing to write through a symlink: %s" % path)
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    previous_mode = None
    if os.path.exists(path):
        previous_mode = stat.S_IMODE(os.stat(path).st_mode)

    payload = json.dumps(settings, indent=2, ensure_ascii=False) + "\n"
    descriptor, temporary = tempfile.mkstemp(
        dir=directory, prefix=".%s." % os.path.basename(path)
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if previous_mode is not None:
            os.chmod(temporary, previous_mode)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


# ----- interactive menu ----------------------------------------------------


def _ask(prompt, options, default_index):
    """Print a numbered menu and return the chosen key."""
    print("")
    print(prompt)
    for index, (key, description) in enumerate(options, start=1):
        marker = " (default)" if index - 1 == default_index else ""
        print("  %d) %-14s %s%s" % (index, key, description, marker))
    while True:
        raw = input("Choose 1-%d [%d]: " % (len(options), default_index + 1))
        raw = raw.strip()
        if not raw:
            return options[default_index][0]
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1][0]
        print("Enter a number between 1 and %d." % len(options))


def _ask_events():
    print("")
    print("Which events should the governor check?")
    for index, event in enumerate(VALID_EVENTS, start=1):
        default = " (default)" if event in DEFAULT_EVENTS else ""
        note = {
            "UserPromptSubmit": "before each prompt, while spend is avoidable",
            "PreCompact": "when the context outgrows its budget",
            "SessionStart": "retrospective on the previous session",
        }[event]
        print("  %d) %-18s %s%s" % (index, event, note, default))
    raw = input(
        "Comma-separated numbers [%s]: "
        % ",".join(
            str(VALID_EVENTS.index(event) + 1) for event in DEFAULT_EVENTS
        )
    ).strip()
    if not raw:
        return list(DEFAULT_EVENTS)
    chosen = []
    for piece in raw.split(","):
        piece = piece.strip()
        if piece.isdigit() and 1 <= int(piece) <= len(VALID_EVENTS):
            chosen.append(VALID_EVENTS[int(piece) - 1])
    return chosen or list(DEFAULT_EVENTS)


def interactive(args, script_path):
    print("Session cost governor setup")
    print("")
    print("The governor reports what a session has cost and recommends a")
    print("handoff when it has grown expensive and drifted off task. It never")
    print("ends a session and never blocks a turn.")

    action = _ask(
        "What would you like to do?",
        [
            ("enable", "register the hook"),
            ("disable", "remove the hook"),
            ("status", "show what is registered"),
        ],
        0,
    )

    scope = _ask(
        "Where should it apply?",
        [(key, "%s — %s" % value) for key, value in SCOPES.items()],
        0,
    )
    path = settings_path_for(scope, project_root=args.project_root)

    if action == "status":
        return _do_status(path)
    if action == "disable":
        return _do_disable(path, args.dry_run)

    events = _ask_events()
    billing = _ask(
        "How is this account billed?",
        [
            ("plan", "subscription — cost shown as an equivalent only"),
            ("api", "pay per token — dollar thresholds apply"),
            ("unknown", "not sure — dollar thresholds stay off"),
        ],
        0,
    )
    return _do_enable(path, script_path, events, billing, args.dry_run)


# ----- actions -------------------------------------------------------------


def _do_status(path):
    settings = load_settings(path)
    events = enabled_events(settings)
    print("settings file: %s" % path)
    if events:
        print("governor hook registered on: %s" % ", ".join(events))
    else:
        print("governor hook is not registered")
    return 0


def _do_enable(path, script_path, events, billing, dry_run):
    settings = load_settings(path)
    updated = enable(settings, script_path, events, billing)
    print("settings file: %s" % path)
    print("events       : %s" % ", ".join(events))
    print("billing      : %s" % billing)
    if dry_run:
        print("dry run: nothing was written")
        return 0
    write_settings(path, updated)
    print("registered. Existing settings and other tools' hooks were preserved.")
    print(
        "If it does not fire, open /hooks once to reload configuration, or "
        "restart Claude Code."
    )
    return 0


def _do_disable(path, dry_run):
    settings = load_settings(path)
    updated = disable(settings)
    print("settings file: %s" % path)
    if dry_run:
        print("dry run: nothing was written")
        return 0
    write_settings(path, updated)
    print("removed. Only this tool's own hook entry was touched.")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="configure-session-governor",
        description=(
            "Register or remove the session-governor hook. Runs an interactive "
            "menu when no action flag is given and a terminal is attached."
        ),
    )
    parser.add_argument(
        "--scope",
        choices=tuple(SCOPES),
        help="which settings file to edit",
    )
    parser.add_argument(
        "--settings", help="explicit settings file path (overrides --scope)"
    )
    parser.add_argument("--project-root", default=os.getcwd())
    parser.add_argument(
        "--events",
        help="comma-separated events (default: %s)" % ",".join(DEFAULT_EVENTS),
    )
    parser.add_argument(
        "--billing", choices=("api", "plan", "unknown"), default="unknown"
    )
    parser.add_argument("--enable", action="store_true")
    parser.add_argument("--disable", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--governor",
        help="path to session_governor.py (default: alongside this script)",
    )
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    script_path = args.governor or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "session_governor.py"
    )

    chosen = [args.enable, args.disable, args.status]
    if sum(1 for flag in chosen if flag) > 1:
        parser.error("choose at most one of --enable, --disable, --status")

    try:
        if not any(chosen):
            if sys.stdin.isatty() and sys.stdout.isatty():
                return interactive(args, script_path)
            parser.error(
                "no action given and no terminal to ask on; pass --enable, "
                "--disable, or --status"
            )

        if args.settings:
            path = args.settings
        else:
            path = settings_path_for(
                args.scope or "user", project_root=args.project_root
            )

        if args.status:
            return _do_status(path)
        if args.disable:
            return _do_disable(path, args.dry_run)

        events = (
            [piece.strip() for piece in args.events.split(",") if piece.strip()]
            if args.events
            else list(DEFAULT_EVENTS)
        )
        unknown = [event for event in events if event not in VALID_EVENTS]
        if unknown:
            # Validate before touching the file: a hook on a nonexistent event
            # never fires and looks like a working configuration.
            parser.error(
                "unknown event(s): %s; expected from %s"
                % (", ".join(unknown), ", ".join(VALID_EVENTS))
            )
        return _do_enable(
            path, script_path, events, args.billing, args.dry_run
        )
    except (ConfigError, ValueError) as error:
        print("error: %s" % error, file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("")
        print("cancelled; nothing was written")
        return 1


if __name__ == "__main__":
    sys.exit(main())
