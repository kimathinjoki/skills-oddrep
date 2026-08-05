"""Evidence-store administration: stats, explain, prune.

`ai-reviews/` grows on every invocation, including refusals, and nothing
reclaimed it before this module. Reclamation is reachability-based, and the
reachability question is the whole design: a deleted report that a live
pointer still depends on does not merely lose history, it makes the gate
buy the same review again.

Exactly three stores hold pointers into `runs/`:

  cache/<key>.json   a decision; `_load_intact_cache_entry` re-digests
                     `report_path` and discards the entry if it is gone
  state/<branch>.json branch state; `BranchState.load` does the same
  acks/<digest>.json  a human decision; `acknowledge` also reads the
                      `run.json` beside the report

`latest.md` is a rendered copy that no code reads back, so it retains
nothing. Legacy version 1 `cache/*.md` entries are their own report and
live outside `runs/`, so pruning `runs/` cannot affect them.

When any pointer file is unreadable, reachability is unknown for the whole
store and nothing is deleted. Refusing to prune costs disk; guessing costs
money.
"""

import json
import os
import time

from . import store

POINTER_STORES = ("cache", "state", "acks")

# Retaining exactly the policy window would make a later widening of
# AI_REVIEW_ROLLING_SPEND_WINDOW_HOURS silently understate spend, so keep a
# proportional margin beyond it.
LEDGER_KEEP_FACTOR = 2


def _read_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _dir_entries(directory, suffix=".json"):
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    return [name for name in names if name.endswith(suffix)]


def _dir_bytes(directory):
    total = 0
    for root, _dirs, files in os.walk(directory):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return total


def human_bytes(count):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if count < 1024 or unit == "GiB":
            if unit == "B":
                return "%d %s" % (count, unit)
            return "%.1f %s" % (count, unit)
        count /= 1024.0


class Scan:
    """One consistent view of what the store holds and what retains it."""

    def __init__(self, repo_root):
        self.repo_root = repo_root
        self.root = store.out_dir(repo_root)
        self.runs_root = os.path.join(self.root, "runs")
        self.unreadable = []
        self.retained = {}
        self.reclaimable = []
        self._index = {}
        self._build_pointer_index()
        self._classify_runs()

    def _build_pointer_index(self):
        """Map each referenced report path to the pointers that name it."""
        for name in POINTER_STORES:
            directory = os.path.join(self.root, name)
            for entry_name in _dir_entries(directory):
                relative = os.path.join(name, entry_name)
                try:
                    data = _read_json(os.path.join(directory, entry_name))
                except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                    self.unreadable.append(relative)
                    continue
                if not isinstance(data, dict):
                    # A well-formed non-object is still a pointer file the
                    # gate would reject, not one whose target is known.
                    self.unreadable.append(relative)
                    continue
                report_path = data.get("report_path")
                if not isinstance(report_path, str) or not report_path:
                    continue
                key = os.path.realpath(report_path)
                self._index.setdefault(key, []).append(relative)

    def _classify_runs(self):
        for run_id in sorted(_dir_entries(self.runs_root, suffix="")):
            run_dir = os.path.join(self.runs_root, run_id)
            if not os.path.isdir(run_dir):
                continue
            prefix = os.path.realpath(run_dir) + os.sep
            pointers = []
            for referenced, sources in self._index.items():
                if referenced.startswith(prefix):
                    pointers.extend(sources)
            if pointers:
                self.retained[run_id] = sorted(set(pointers))
            else:
                self.reclaimable.append(run_id)

    def run_count(self):
        return len(self.retained) + len(self.reclaimable)


def _ledger_partition(path, keep_hours, now):
    """Split ledger lines into those that can still matter and those that cannot.

    A line is kept when it is a parseable object with a numeric timestamp
    inside the retention horizon. Everything dropped contributes zero to
    `SpendLedger._window_total` for any window within the horizon, so the
    rewrite cannot change a limit comparison.

    Duplicate entries for one run id are deliberately *not* collapsed. The
    window total keeps the newest per run id by file order, and collapsing
    would only be equivalent while the file stays chronological. Two lines
    per run is not the growth problem; age is.
    """
    cutoff = now - keep_hours * 3600
    keep, drop = [], 0
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    drop += 1
                    continue
                if not isinstance(entry, dict):
                    drop += 1
                    continue
                timestamp = entry.get("timestamp")
                if not isinstance(timestamp, (int, float)):
                    drop += 1
                    continue
                if timestamp < cutoff:
                    drop += 1
                    continue
                keep.append(line if line.endswith("\n") else line + "\n")
    except OSError:
        return [], 0
    return keep, drop


def _compact_ledger(path, keep_hours, apply_changes):
    """Rewrite the ledger in place, holding the same lock `reserve` takes.

    The rewrite truncates rather than replacing the file: `reserve` and
    `settle` coordinate with `flock` on this inode, and swapping in a new
    inode would leave a concurrent holder locking a file nobody reads.
    """
    import fcntl

    if not os.path.exists(path):
        return 0
    now = time.time()
    if not apply_changes:
        _keep, dropped = _ledger_partition(path, keep_hours, now)
        return dropped
    with open(path, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            handle.seek(0)
            keep, dropped = _ledger_partition(path, keep_hours, now)
            if not dropped:
                return 0
            handle.seek(0)
            handle.truncate()
            handle.writelines(keep)
            handle.flush()
            os.fsync(handle.fileno())
            return dropped
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _remove_tree(path):
    """Delete a run directory without following symlinks out of the store."""
    for root, dirs, files in os.walk(path, topdown=False):
        for name in files:
            try:
                os.unlink(os.path.join(root, name))
            except OSError:
                pass
        for name in dirs:
            target = os.path.join(root, name)
            try:
                if os.path.islink(target):
                    os.unlink(target)
                else:
                    os.rmdir(target)
            except OSError:
                pass
    try:
        os.rmdir(path)
        return True
    except OSError:
        return False


def stats(repo_root, policy, out, err):
    scan = Scan(repo_root)
    keep_hours = policy.rolling_spend_window_hours * LEDGER_KEEP_FACTOR
    ledger_path = os.path.join(scan.root, "spend", "ledger.jsonl")
    keep, dropped = _ledger_partition(ledger_path, keep_hours, time.time())

    out("evidence store: %s" % scan.root)
    out(
        "  runs      %d dirs, %s (retained %d, reclaimable %d)"
        % (
            scan.run_count(),
            human_bytes(_dir_bytes(scan.runs_root)),
            len(scan.retained),
            len(scan.reclaimable),
        )
    )
    for name in POINTER_STORES:
        directory = os.path.join(scan.root, name)
        out(
            "  %-9s %d entries, %s"
            % (name, len(_dir_entries(directory)), human_bytes(_dir_bytes(directory)))
        )
    legacy = _dir_entries(os.path.join(scan.root, "cache"), suffix=".md")
    if legacy:
        out("  legacy    %d version 1 markdown entries (not pruned)" % len(legacy))
    out(
        "  spend     %d ledger lines, %d beyond the %dh retention horizon"
        % (len(keep) + dropped, dropped, keep_hours)
    )
    if scan.unreadable:
        err(
            "%d unreadable pointer file(s); prune will refuse: %s"
            % (len(scan.unreadable), ", ".join(scan.unreadable))
        )
    return 0


def explain(repo_root, policy, out, err):
    scan = Scan(repo_root)
    if not scan.run_count():
        out("no evidence runs recorded")
    for run_id in sorted(scan.retained):
        out("%s  retained by %s" % (run_id, ", ".join(scan.retained[run_id])))
    for run_id in scan.reclaimable:
        out("%s  reclaimable (no cache, state, or ack entry references it)" % run_id)
    if scan.unreadable:
        err(
            "%d unreadable pointer file(s); reachability is unknown: %s"
            % (len(scan.unreadable), ", ".join(scan.unreadable))
        )
    return 0


def prune(repo_root, policy, apply_changes, out, err):
    scan = Scan(repo_root)
    if scan.unreadable:
        err(
            "refusing to prune: %d unreadable pointer file(s) leave "
            "reachability unknown, and deleting a referenced report would "
            "make the gate re-buy that review: %s"
            % (len(scan.unreadable), ", ".join(scan.unreadable))
        )
        err("repair or remove those files, then prune again")
        return 2

    keep_hours = policy.rolling_spend_window_hours * LEDGER_KEEP_FACTOR
    ledger_path = os.path.join(scan.root, "spend", "ledger.jsonl")

    if not apply_changes:
        out("dry run; nothing deleted. Re-run with --yes to apply.")
        for run_id in scan.reclaimable:
            out("  would remove runs/%s" % run_id)
        dropped = _compact_ledger(ledger_path, keep_hours, False)
        out(
            "  would drop %d ledger line(s) beyond the %dh horizon"
            % (dropped, keep_hours)
        )
        out(
            "retaining %d run(s) that cache, state, or acks still reference"
            % len(scan.retained)
        )
        return 0

    removed = 0
    for run_id in scan.reclaimable:
        if _remove_tree(os.path.join(scan.runs_root, run_id)):
            removed += 1
        else:
            err("could not fully remove runs/%s" % run_id)
    dropped = _compact_ledger(ledger_path, keep_hours, True)
    out(
        "removed %d run(s), dropped %d ledger line(s), retained %d referenced run(s)"
        % (removed, dropped, len(scan.retained))
    )
    return 0
