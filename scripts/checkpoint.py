"""Record and resume a Codex workflow. Each transition and its trace commit together."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3
import subprocess
import sys
from uuid import UUID, uuid4


RUNS = Path(__file__).resolve().parents[1] / ".workflow" / "runs"
ROLES = {"research", "execution", "analysis"}
STAGES = ("route", "plan", "worker", "aggregate", "verify", "review", "release", "deliver")
REPAIR_LIMIT = 2


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def strings(data, key, *, allow_empty=False):
    items = data.get(key)
    require(isinstance(items, list) and all(text(item) for item in items)
            and (items or allow_empty), f"{key} must be a list of nonblank strings")
    return items


def workers(data, key, *, allow_empty=False):
    items = strings(data, key, allow_empty=allow_empty)
    require(set(items) <= ROLES and len(items) == len(set(items)),
            f"{key} must contain distinct roles from {sorted(ROLES)}")
    return items


def result(data):
    value = data.get("result")
    require(text(value) or (isinstance(value, (dict, list)) and bool(value)),
            "result must be a nonempty string, object, or list")
    return value


def release_fields(data):
    if data.get("status") == "skipped":
        require(text(data.get("reason")), "skipping release requires a reason")
        return
    require(data.get("status") == "committed", "release status must be committed or skipped")
    commit = data.get("commit")
    require(text(commit) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit),
            "commit must be a full Git object ID")
    doc = data.get("document")
    require(text(doc) and str(PurePosixPath(doc)) == doc and doc != "."
            and not PurePosixPath(doc).is_absolute() and ".." not in PurePosixPath(doc).parts
            and "\\" not in doc, "document must be a repository-relative file path with / separators")
    require(text(data.get("repository")), "repository must identify the local Git worktree")


def check_release_commit(run_id, data):
    repo = Path(data["repository"])
    require(repo.is_absolute(), "repository must be an absolute path")
    repo = repo.resolve()
    commit = data["commit"]
    doc = data["document"]

    def git(*args):
        cmd = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
        require(cmd.returncode == 0, cmd.stderr.decode("utf-8", "replace").strip()
                or f"git {args[0]} failed for release {commit}")
        return cmd.stdout

    root = git("rev-parse", "--show-toplevel").decode("utf-8").strip()
    require(repo == Path(root).resolve(), "repository must be the Git worktree root")
    git("merge-base", "--is-ancestor", commit, "HEAD")
    trailers = git("show", "-s", "--format=%(trailers:key=Workflow-Run,valueonly)", commit)
    require(run_id.encode() in trailers.splitlines(), "commit is missing the matching Workflow-Run trailer")
    changed = git("diff-tree", "--root", "--no-renames", "--no-commit-id", "--name-only", "-r", "-z", commit)
    require(doc.encode() in changed.split(b"\0"), "release commit must change the version document")
    require(run_id.encode() in git("cat-file", "blob", f"{commit}:{doc}"),
            "committed version document is missing the run ID")


def request_repair(state, data):
    roles = workers(data, "retry_workers", allow_empty=True)
    require(set(roles) <= set(state["assigned_workers"]),
            "retry_workers must come from the original plan")
    if state["repair_round"] >= REPAIR_LIMIT:
        state.update(next_stage="blocked", blocked_reason="repair limit reached")
        return
    state["repair_round"] += 1
    state.update(next_stage="plan", pending_workers=roles, aggregate=None, delivery=None)
    for role in roles:
        state["results"].pop(role, None)


def transition(state, stage, data):
    require(isinstance(data, dict), "stage data must be a JSON object")
    require(stage == state["next_stage"], f"expected stage {state['next_stage']}, got {stage}")
    if stage == "route":
        require(text(data.get("classification")) and text(data.get("complexity")),
                "classification and complexity must be nonblank strings")
        state.update(route=data, next_stage="plan")
    elif stage == "plan":
        roles = workers(data, "workers", allow_empty=bool(state["repair_round"]))
        criteria = strings(data, "acceptance")
        if state["repair_round"]:
            require(set(roles) == set(state["pending_workers"]),
                    "repair plan must cover exactly the requested retry_workers")
        else:
            state["assigned_workers"] = roles
        # Repairs may add a regression check, but cannot erase an original criterion.
        state["acceptance"] = list(dict.fromkeys(state["acceptance"] + criteria))
        state.update(plan=data, pending_workers=list(roles), next_stage="worker" if roles else "aggregate")
    elif stage == "worker":
        role = data.get("role")
        require(role in state["pending_workers"], f"expected a pending worker: {state['pending_workers']}")
        state["results"][role] = result(data)
        state["pending_workers"].remove(role)
        if not state["pending_workers"]:
            state["next_stage"] = "aggregate"
    elif stage == "aggregate":
        state.update(aggregate=result(data), next_stage="verify")
    elif stage == "verify":
        verdict = data.get("verdict")
        require(verdict in ("pass", "retry"), "verdict must be pass or retry")
        issues = strings(data, "issues", allow_empty=(verdict == "pass"))
        required = data.get("human_review", False)
        require(isinstance(required, bool), "human_review must be a boolean")
        state["human_review"] |= required
        state["verification"] = data
        if verdict == "retry":
            request_repair(state, data)
        else:
            require(not issues, "resolve outstanding issues or use verdict retry")
            state["next_stage"] = "review" if state["human_review"] else state["after_acceptance"]
    elif stage == "review":
        decision = data.get("decision")
        require(decision in ("approve", "revise") and text(data.get("note")),
                "review requires decision approve/revise and a nonblank note")
        state["review"] = data
        if decision == "revise":
            request_repair(state, data)
        else:
            state["next_stage"] = state["after_acceptance"]
    elif stage == "release":
        release_fields(data)
        state.update(release=data, next_stage="deliver")
    elif stage == "deliver":
        state.update(delivery=result(data), next_stage="done")


def db_path(run_id):
    # Only canonical UUIDs can identify runs.
    require(str(UUID(run_id)) == run_id, "invalid run id")
    return RUNS / f"{run_id}.sqlite3"


def add_event(db, stage, data):
    db.execute("INSERT INTO events (time, stage, data) VALUES (?, ?, ?)",
               (datetime.now(timezone.utc).isoformat(), stage, json.dumps(data, ensure_ascii=False)))


def load(db, run_id):
    events = [{"time": t, "stage": s, "data": json.loads(d)}
              for t, s, d in db.execute("SELECT time, stage, data FROM events ORDER BY rowid")]
    first = events[0]["data"]
    # Completed runs from before the release stage retain their original event history.
    legacy_delivery = ("workflow_version" not in first and events[-1]["stage"] == "deliver"
                       and events[-2]["stage"] != "release")
    state = dict(id=run_id, task=first["task"], human_review=first["human_review"],
                 next_stage="route", repair_round=0, pending_workers=[], assigned_workers=[],
                 results={}, acceptance=[], events=events,
                 after_acceptance="deliver" if legacy_delivery else "release")
    for event in events[1:]:
        transition(state, event["stage"], event["data"])
    return state


def run(args):
    if args.command == "begin":
        require(text(args.task), "task must be nonblank")
        RUNS.mkdir(parents=True, exist_ok=True)
        run_id = str(uuid4())
        with closing(sqlite3.connect(db_path(run_id))) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE events (time TEXT NOT NULL, stage TEXT NOT NULL, data TEXT NOT NULL)")
            add_event(db, "begin", {"task": args.task, "human_review": args.human_review, "workflow_version": 2})
            return load(db, run_id)

    path = db_path(args.id)
    mode = "ro" if args.command == "show" else "rw"
    require(path.is_file(), f"run {args.id} does not exist")
    with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=15)) as db, db:
        if args.command == "show":
            return load(db, args.id)
        source = args.data if args.data is not None else sys.stdin.buffer.read().decode("utf-8-sig")
        payload = json.loads(source)
        db.execute("BEGIN IMMEDIATE")
        state = load(db, args.id)
        transition(state, args.stage, payload)
        if args.stage == "release" and payload["status"] == "committed":
            check_release_commit(args.id, payload)
        add_event(db, args.stage, payload)
        return {key: state[key] for key in ("id", "next_stage", "pending_workers", "repair_round")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    begin = commands.add_parser("begin", help="start a workflow")
    begin.add_argument("--task", required=True)
    begin.add_argument("--human-review", action="store_true")
    commands.add_parser("show", help="show current state and trace").add_argument("id")
    record = commands.add_parser("record", help="commit one validated transition")
    record.add_argument("id")
    record.add_argument("stage", choices=STAGES)
    record.add_argument("--data", help="JSON object (default: UTF-8 stdin)")
    args = parser.parse_args()
    try:
        output = run(args)
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(2, f"checkpoint: {exc}\n")
    sys.stdout.buffer.write((json.dumps(output, ensure_ascii=False) + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
