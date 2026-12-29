"""SPEC-0827: the queue runs the pending post-merge checks an agent can do.

One check at a time, in its own seat of the `StepPool`, never a campaign slot. A command check
(SPEC-0858) is run here as a plain process and decided by fixed rules; for every other check the
checker agent returns a verdict and changes nothing; the queue records `passed` / `failed` on the base branch
with `postmerge.record_result`. Each deferral record holds
`check: {state, reason, next_at, attempts, cost_usd, reserved_usd, run_dir, result}`.

SPEC-0852: a `pr` / `draft-pr` project's checks read the remote base branch. The queue takes the
verdict into its records (`check.propose`) and proposes the spec lines in one results pull
request per repository and base; `postcheck/results.json` keeps what it last did there."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from .. import postmerge as PM
from ..specmeta import split_frontmatter
from . import codewatch as CW
from .gates import tmp_env
from . import git_net
from . import gitops as git
from . import lease as L
from . import persona_gate as PG
from . import project as P
from . import runner as R
from . import runproc as RP
from . import store
from . import usage_limits as UL

PERSONA = "postmerge_checker"
DEFAULTS = {"enabled": False, "attempts": 5, "run_usd": 1.0, "check_usd": 3.0,
            "daily_usd": 10.0, "timeout_s": 900, "retry_hours": 6, "allowed_tools": [],
            "model": None}
MAX_RETRY_HOURS = 720
MAX_EVIDENCE = 1000                 # characters of evidence that are committed
MONEY = ("run_usd", "check_usd", "daily_usd")          # 0 means: spend nothing
STOP_WAIT_S = 10.0                  # after TERM, before the run is killed
MAX_STDOUT = 1 << 20                # bytes of a command's output that are read
EVIDENCE_STDOUT = 300               # characters of it that a result's evidence quotes
NO_ENTRIES = "-- No entries --"     # what `journalctl` prints when nothing matches
PR_POLICIES = ("pr", "draft-pr")
NET_TIMEOUT_S = 60                  # every network call of the runner's tick
SWEEP_BUDGET_S = 30
RESULTS_BRANCH = "nw/postcheck-results/"
TOOLS = ("Read", "Grep", "Glob", "Bash")
OUTCOMES = ("passed", "failed", "not_yet", "person_only")
VERDICT = {"type": "object", "additionalProperties": False,
           "required": ["outcome", "evidence", "reason"],
           "properties": {"outcome": {"type": "string", "enum": list(OUTCOMES)},
                          "evidence": {"type": "string"}, "reason": {"type": "string"},
                          "retry_after_hours": {"type": "number"}}}
SYSTEM = """You check one post-merge acceptance criterion of a spec that has already merged.
Carry out the check as worded. Change no file, record, service or repository. Do not run
`nw spec postmerge`: the queue records your verdict.

Answer with `outcome`:
- `passed` or `failed`: you observed it. `evidence` says what you saw and must not be empty.
- `not_yet`: it needs time, an event, newer live code, or a command that was denied.
- `person_only`: only a person can do it, or it needs a person's permission.
Never answer `failed` for something that has not happened yet, a denied command or your own
error. `reason` is one line."""


# ---- settings ---------------------------------------------------------------------------------

def _checked(key, value) -> tuple:
    """`(ok, what is expected)` of one setting."""
    if key == "enabled":
        return isinstance(value, bool), "a boolean"
    if key == "allowed_tools":
        return isinstance(value, list) and all(isinstance(v, str) and v.strip()
                                               for v in value), "a list of tool rules"
    if key == "model":
        return value is None or (isinstance(value, str) and bool(value.strip())), \
            "null or a model id"
    number = isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value) and value >= 0
    if key in MONEY:
        return number, "a finite number, 0 or above"
    number = number and value > 0
    if key == "attempts":
        return number and isinstance(value, int), "a whole number above 0"
    return number, "a finite number above 0"


def effective(cfg, project, pcfg=None) -> tuple[dict, list[str]]:
    """The settings for `project` and a list of problems. The repo's file may only set
    `enabled` (`project.validate` refuses other keys); user config wins over it, and only
    `agentic.post_merge_checks` sets `daily_usd`."""
    agentic = (cfg or {}).get("agentic") or {}
    out, problems = {**DEFAULTS, "allowed_tools": []}, []
    base: set[str] = set()          # the keys the base layer set to a valid value
    mine = ((pcfg or {}).get("post_merge_checks") or {}).get("enabled")
    if isinstance(mine, bool):
        out["enabled"] = mine
    layers = [("agentic.post_merge_checks", agentic.get("post_merge_checks"), False)]
    per = agentic.get("project_post_merge_checks")
    if isinstance(per, dict):
        layers.append((f"agentic.project_post_merge_checks.{project}", per.get(project), True))
    elif per is not None:
        problems.append("agentic.project_post_merge_checks is not a mapping")
    for where, layer, overlay in layers:
        if layer is None:
            continue
        if not isinstance(layer, dict):
            problems.append(f"{where} is not a mapping")
            continue
        for key, value in layer.items():
            if key not in DEFAULTS:
                problems.append(f"{where}.{key}: unknown setting")
                continue
            if overlay and key == "daily_usd":
                problems.append(f"{where}.{key}: one cap for all projects; "
                                "set agentic.post_merge_checks.daily_usd")
                continue
            ok, what = _checked(key, value)
            if ok:
                out[key] = value
                if not overlay:
                    base.add(key)
                continue
            if not (overlay and key in base):   # else a bad value counts as the default
                out[key] = DEFAULTS[key]
            problems.append(f"{where}.{key}: {value!r} is not {what}; using {out[key]!r}")
    return out, problems


def config_problems(cfg) -> list[str]:
    """Every problem of the user config's post-merge check settings, each once."""
    per = ((cfg or {}).get("agentic") or {}).get("project_post_merge_checks")
    out: list[str] = []
    for name in (None, *(per if isinstance(per, dict) else ())):
        out += [p for p in effective(cfg, name)[1] if p not in out]
    return out


def _project(cfg, state) -> dict:
    try:
        return P.project_config(cfg, state.get("project"))
    except (ValueError, OSError):
        return {}


# ---- daily spend ------------------------------------------------------------------------------

def _spend_path(cfg) -> Path:
    return Path(cfg["data_dir"]) / "postcheck" / "spend.json"


def spent(cfg, date: str) -> float:
    try:
        value = json.loads(_spend_path(cfg).read_text(encoding="utf-8"))[date]
        return float(value)
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0


def _add_spend(cfg, date: str, amount: float) -> None:
    path = _spend_path(cfg)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(doc, dict)
    except (OSError, ValueError, AssertionError):
        doc = {}
    doc[date] = round(max(0.0, spent(cfg, date) + amount), 6)
    path.parent.mkdir(parents=True, exist_ok=True)
    RP.write_json_atomic(path, {d: doc[d] for d in sorted(doc)[-31:]})


def _now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _time(value) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.astimezone()


# ---- which check is due -----------------------------------------------------------------------

def _update(cfg, cid, key, **fields) -> dict | None:
    """Set `fields` on the `check` of record `key`, on a fresh read under the item lock."""
    with store.item_lock(cfg, cid):
        state = store.read_state(cfg, cid)
        record = next((r for r in state.get("deferrals") or [] if r["key"] == key), None)
        if record is None:
            return None
        check = {"state": "waiting", "reason": "", "next_at": None, "attempts": 0,
                 "cost_usd": 0.0, "reserved_usd": 0.0, "run_dir": None, "result": None,
                 **(record.get("check") or {}), **fields}
        check["reason"] = PM.one_line(check["reason"])
        record["check"] = check
        store.write_state(cfg, cid, state)
        return check


def _remote_ref(mcfg, base) -> str:
    return f"refs/remotes/{mcfg.get('remote') or 'origin'}/{base}"


def base_ref(cfg, state) -> str:
    """The base branch a check reads: the remote's for a pull request project."""
    mcfg = _project(cfg, state).get("merge") or {}
    base = (state.get("repo") or {}).get("base")
    if mcfg.get("policy") in PR_POLICIES:
        return _remote_ref(mcfg, base)
    return f"refs/heads/{base}"


def _live(cfg, state, code_sha, code_root) -> bool:
    repo = state.get("repo") or {}
    root, base = repo.get("root"), repo.get("base")
    merged = (state.get("close") or {}).get("merged_sha")
    if not (root and base and merged):
        return False
    if not git.is_ancestor(root, merged, base_ref(cfg, state)):
        return False
    if code_root and Path(root).resolve() == Path(code_root).resolve():
        return bool(code_sha) and git.is_ancestor(root, merged, code_sha)
    return True


def why_not(cfg, state, record, *, code_sha, code_root) -> str | None:
    """Why the queue does not run this check now, apart from its own state and limits."""
    pcfg = _project(cfg, state)
    if not effective(cfg, state.get("project"), pcfg)[0]["enabled"]:
        return "feature off"
    if not _live(cfg, state, code_sha, code_root):
        return "not live"
    if record.get("idea_id") and store.list_campaigns(cfg, idea_id=record["idea_id"]):
        return "idea has a live campaign"
    return None


def _pending(cfg, state, key) -> bool:
    """The spec on the base branch still has a `pending` line for this campaign and key."""
    repo, rel = state.get("repo") or {}, (state.get("spec") or {}).get("rel_path")
    got = git.git(repo["root"], "show", f"{base_ref(cfg, state)}:{rel}", check=False)
    if got.returncode != 0:
        return False
    front, body = split_frontmatter(got.stdout)
    if (front or {}).get("status") in ("superseded", "rejected"):
        return False
    return any(e["key"] == key and e["campaign"] == state["id"] and e["state"] == "pending"
               for e in PM.entries(body))


def _merged(cfg):
    return [s for s in store.list_campaigns(cfg, include_terminal=True, state="MERGED")
            if s.get("deferrals")]


def due(cfg, *, code_sha, code_root) -> list[tuple[dict, dict, dict]]:
    """`(state, record, settings)` of every due check, the oldest first."""
    out, now = [], _now()
    for state in _merged(cfg):
        for record in state.get("deferrals") or []:
            try:
                check = record.get("check") or {}
                if record.get("passed") or record.get("failed") or check.get("state") in (
                        "person_only", "stopped", "running", "recording", "recorded"):
                    continue
                settings = effective(cfg, state.get("project"), _project(cfg, state))[0]
                at = _time(check.get("next_at"))
                if not settings["enabled"] or (at and at > now) \
                        or int(check.get("attempts") or 0) >= settings["attempts"] \
                        or (not _is_command(record)      # a command costs nothing
                            and float(check.get("cost_usd") or 0) >= settings["check_usd"]) \
                        or why_not(cfg, state, record, code_sha=code_sha, code_root=code_root) \
                        or not _pending(cfg, state, record["key"]):
                    continue
                tried = at or _time((state.get("close") or {}).get("at")) \
                    or _time(record.get("at")) or now
                out.append(((tried, int(record["key"][2:])), (state, record, settings)))
            except Exception as e:          # noqa: BLE001 — one bad record never stops the rest
                _journal(cfg, "postmerge_check_skipped", campaign=state.get("id"),
                         error=f"{type(e).__name__}: {e}")
    return [row for _order, row in sorted(out, key=lambda pair: pair[0])]


def _journal(cfg, kind, **fields) -> None:
    from . import queue as Q                    # it imports this module
    Q.journal(cfg, kind, **fields)


# ---- the checker run --------------------------------------------------------------------------

def _dashboard_sha(cfg) -> str:
    from .dashboard import lifecycle as LC
    rec = LC.read_server_record(cfg) or {}
    try:
        os.kill(int(rec["pid"]), 0)
    except (KeyError, TypeError, ValueError, OSError):
        return "no dashboard runs"
    return str(rec.get("code_sha") or "unknown")


def request(cfg, state, record, settings, run_dir: Path, *, budget: float,
            code_sha) -> R.RunRequest:
    """The checker's run: `dontAsk` without `--restricted` (which removes Bash), the built-in
    tools limited, no settings file and no MCP server."""
    from . import tiers as T
    cwd, tmp = run_dir / "repo", run_dir / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    root = Path(state["repo"]["root"])
    row = T.tier_model(cfg, "claude", "judge", root)
    prompt = "\n".join([
        f"Spec: {state['spec']['rel_path']} (campaign {state['id']})",
        f"Criterion {record['key']}: {record.get('text')}",
        f"Check: {record.get('how_to_check')}",
        f"Merged commit: {state['close']['merged_sha']}",
        f"Code the runner runs (code_sha): {code_sha or 'unknown'}",
        f"Code the dashboard runs (code_sha): {_dashboard_sha(cfg)}"])
    return R.RunRequest(
        persona=PERSONA, prompt=prompt, system_append=SYSTEM, cwd=cwd,
        model=settings["model"] or row["model"], effort=row.get("effort"),
        max_budget_usd=budget, timeout_s=int(settings["timeout_s"]),
        permission_mode="dontAsk", read_only=False,
        allowed_tools=(*PM.ALLOWED, *settings["allowed_tools"]), add_dirs=(), json_schema=VERDICT,
        env={"NW_DATA_DIR": str(cfg.get("data_dir") or ""),
             "NW_CONFIG_DIR": str(cfg.get("config_dir") or ""), "NW_PERSONA_RUN": "1",
             **tmp_env(tmp)},
        run_dir=run_dir, tools=TOOLS, setting_sources="", strict_mcp=True,
        backend=os.environ.get("NW_AGENTIC_RUNNER") or "claude",    # SPEC-0867
        disallowed_tools=PM.DENIED)


def _run(backend, req, root, base):
    """The pool thread: the run in a throwaway detached worktree of the base branch."""
    try:
        git.git(root, "worktree", "add", "--detach", str(req.cwd), base)
        return backend.run(req)
    finally:
        shutil.rmtree(req.run_dir / "tmp", ignore_errors=True)
        try:
            git.worktree_remove(root, req.cwd, force=True)
        except Exception:                       # noqa: BLE001 — nothing was added
            pass


# ---- command checks (SPEC-0858) ------------------------------------------------------------------

def _is_command(record) -> bool:
    return PM.parse_command(record.get("how_to_check")) is not None


def _command_argv(command: str, env) -> list[str]:
    words = shlex.split(command)
    if words[0] == "nw":            # the runner's own nightwright, never one of the checkout
        return [sys.executable, "-P", "-m", "nightwright", *words[1:]]
    return [RP._resolve_binary(words[0], env) or words[0], *words[1:]]


def _command_env(cfg, tmp: Path) -> dict:
    """The checker run's environment, pagers off, and `nw` not wrapping its lines."""
    return RP.child_env({
        "NW_DATA_DIR": str(cfg.get("data_dir") or ""),
        "NW_CONFIG_DIR": str(cfg.get("config_dir") or ""), "NW_PERSONA_RUN": "1",
        "NW_EVENT_SCOPE": "all",            # SPEC-0863: a command check is not a session
        "PAGER": "cat", "GIT_PAGER": "cat", "SYSTEMD_PAGER": "cat", "COLUMNS": "10000",
        **tmp_env(tmp)})


def _spawn(run_dir: Path, argv, env, timeout_s: float) -> dict:
    """Run `argv` in the run's worktree, without a shell, in its own process group."""
    got = {"exit_code": None, "timed_out": False, "interrupted": False, "error": "",
           "stdout": "", "truncated": False}
    stop = run_dir / "term.json"                    # left by `_signal`
    if stop.is_file():
        return {**got, "interrupted": True}
    with open(run_dir / "stdout.log", "wb") as out, open(run_dir / "stderr.log", "wb") as err:
        try:
            child = subprocess.Popen(argv, cwd=run_dir / "repo", env=env, stdout=out,
                                     stderr=err, stdin=subprocess.DEVNULL,
                                     start_new_session=True)
        except OSError as e:
            return {**got, "error": f"the program did not start: {e}"}
        group = {"pid": child.pid, "pgid": child.pid, "start_ticks": RP.start_ticks(child.pid)}
        RP.write_json_atomic(run_dir / "child.json", group)
        try:
            got["exit_code"] = child.wait(timeout_s)
        except subprocess.TimeoutExpired:
            got["timed_out"] = True
        RP.kill_group(group, grace=2.0)             # also whatever it left behind
        child.wait()
    with open(run_dir / "stdout.log", "rb") as f:
        data = f.read(MAX_STDOUT + 1)
    got.update(stdout=data[:MAX_STDOUT].decode("utf-8", "replace"),
               truncated=len(data) > MAX_STDOUT, interrupted=stop.is_file())
    return got


def _run_command(run_dir: Path, argv, env, timeout_s, root, base) -> dict:
    """The pool thread of a command check: as `_run`, with the command as the run."""
    try:
        git.git(root, "worktree", "add", "--detach", str(run_dir / "repo"), base)
        return _spawn(run_dir, argv, env, timeout_s)
    finally:
        shutil.rmtree(run_dir / "tmp", ignore_errors=True)
        try:
            git.worktree_remove(root, run_dir / "repo", force=True)
        except Exception:                       # noqa: BLE001 — nothing was added
            pass


def _value_at(doc, path: str):
    """`(found, value)` at the dot-separated keys and list indexes of `path`."""
    for part in path.split("."):
        if isinstance(doc, dict) and part in doc:
            doc = doc[part]
        elif isinstance(doc, list) and part.isascii() and part.isdigit() and int(part) < len(doc):
            doc = doc[int(part)]
        else:
            return False, None
    return True, doc


def _same(a, b) -> bool:
    """Equal with the same JSON type: `1` is neither `true` nor `"1"`."""
    number = (int, float)
    if isinstance(a, number) and isinstance(b, number):
        return isinstance(a, bool) == isinstance(b, bool) and a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(v, b[k]) for k, v in a.items())
    if isinstance(a, list):
        return len(a) == len(b) and all(map(_same, a, b))
    return a == b


def decide(check: dict, got: dict) -> tuple[str, str, str]:
    """`(outcome, evidence, reason)` of the parsed command `check` and what its run `got`."""
    words, code = shlex.split(check["command"]), got["exit_code"]
    kind, arg, out = check["kind"], check["arg"], got["stdout"]
    expected = kind == "exit" and arg == code
    # 1 could not run
    if got["error"]:
        return "error", "", got["error"]
    if got["timed_out"]:
        return "error", "", "the command timed out"
    if code is None or code < 0:
        return "error", "", "the command was killed"
    if code >= 126 or (code == 2 and not expected) \
            or (words[:3] == ["uv", "run", "pytest"] and code not in (0, 1) and not expected):
        return "error", "", f"the command could not run: exit {code}"
    # 2 no entries
    if out.strip() == NO_ENTRIES or (words[0] == "journalctl" and not out.strip()):
        return "not_yet", "", "no entries yet"
    # 3 match
    matched, seen = False, None
    if kind == "exit":
        matched = expected
    elif kind == "contains":
        seen = next((line for line in out.splitlines() if arg in line), None)
        matched = code == 0 and seen is not None
    elif code == 0 and out.strip() and not got["truncated"]:
        try:
            found, value = _value_at(json.loads(out), arg)
        except (ValueError, RecursionError):
            return "not_yet", "", "the output is not JSON"
        try:
            want = json.loads(check["value"])
        except ValueError:
            want = check["value"]
        matched = found and _same(value, want)
        if not matched and (not found or value in (None, "", [], {})):
            return "not_yet", "", f"no value at `{arg}` yet"
    # 4 no data yet
    if not matched and kind != "exit" and (code != 0 or not out.strip() or got["truncated"]):
        return "not_yet", "", f"no data yet: exit {code}" if code else "no data yet"
    # 5 anything else
    what = {"exit": f"exit {arg}", "contains": f"output contains `{arg}`",
            "value": f"value `{arg}` equals `{check['value']}`"}[kind]
    quote = seen if matched and seen is not None else out[:EVIDENCE_STDOUT]
    evidence = PM.one_line(f"`{check['command']}` exit {code}, expected {what}; "
                           f"output: {quote.strip() or '(empty)'}")[:MAX_EVIDENCE]
    return "passed" if matched else "failed", evidence, "as expected" if matched \
        else "not as expected"


def _start_command(cfg, pool, state, record, settings, check) -> bool:
    """Start a due command check: no model, no money. False when it may not run at all."""
    cid, key = state["id"], record["key"]
    why = PM.command_check_problem(record.get("how_to_check"))
    if why:
        _update(cfg, cid, key, state="stopped", reason=why, next_at=None)
        _report(cfg, cid, key, "stopped", why, form="command", cost=0.0,
                attempts=int((record.get("check") or {}).get("attempts") or 0), run_dir=None)
        return False
    date = _now().date().isoformat()
    run_id = f"{date}-{os.getpid()}-{secrets.token_hex(4)}"
    run_dir = Path(cfg["data_dir"]) / "postcheck" / "runs" / run_id
    (run_dir / "tmp").mkdir(parents=True)
    env = _command_env(cfg, run_dir / "tmp")
    argv = _command_argv(check["command"], env)
    RP.write_json_atomic(run_dir / "command.json", {"argv": argv})
    _update(cfg, cid, key, state="running", reason="", next_at=None, reserved_usd=0.0,
            run_dir=str(run_dir))
    pool.check = {"cid": cid, "key": key, "run_dir": run_dir, "settings": settings,
                  "command": check,
                  "future": pool.submit(_run_command, run_dir, argv, env,
                                        float(settings["timeout_s"]), state["repo"]["root"],
                                        base_ref(cfg, state))}
    return True


def _harvest_command(cfg, job) -> None:
    """Apply a command check's run; it was cut when `_signal` ended it or it never returned."""
    fut = job["future"]
    got, failure = None, ""
    if fut.done():
        try:
            got = fut.result()
        except Exception as e:                  # noqa: BLE001 — recorded on the check
            failure = f"{type(e).__name__}: {e}"
    cid, key, settings = job["cid"], job["key"], job["settings"]
    check = next((r.get("check") or {} for r in store.read_state(cfg, cid).get("deferrals") or []
                  if r["key"] == key), {})
    attempts, total = int(check.get("attempts") or 0), float(check.get("cost_usd") or 0)
    fields = {"reserved_usd": 0.0, "result": None, "next_at": None}
    if (got and got["interrupted"]) or (got is None and not failure):     # no attempt
        outcome = "cut"
        fields.update(state="waiting", reason="the runner ended the run")
    else:
        if got is None:
            outcome, evidence, reason = "error", "", PM.one_line(failure)
        else:
            outcome, evidence, reason = decide(job["command"], got)
        attempts += 1
        fields.update(attempts=attempts, state=outcome, reason=reason)
        if outcome in ("passed", "failed"):
            fields.update(state="recording", result={
                "outcome": outcome, "evidence": evidence,
                "date": _now().date().isoformat()})
        else:
            fields.update(_after(settings, attempts, total, reason, money=False))
    _update(cfg, cid, key, **fields)
    _report(cfg, cid, key, outcome, fields.get("reason"), form="command",
            cost=0.0, attempts=attempts, run_dir=job["run_dir"])


def _report(cfg, cid, key, outcome, reason, *, form, cost, attempts, run_dir) -> None:
    _journal(cfg, "postmerge_check", campaign=cid, key=key, outcome=outcome, cost_usd=cost,
             attempts=attempts, run_dir=run_dir and str(run_dir), form=form)
    store.append_event(cfg, cid, "note", {
        "text": f"post-merge check {key}: {outcome}" + (f" — {reason}" if reason else "")})


def start(cfg, pool, state, record, settings, *, code_sha, runner=None) -> bool:
    """Start the run of one due check; False when a money cap leaves no room for it, or a
    command check is malformed or refused."""
    command = PM.parse_command(record.get("how_to_check"))
    if command is not None:
        return _start_command(cfg, pool, state, record, settings, command)
    check = record.get("check") or {}
    budget = round(min(settings["run_usd"],
                       settings["check_usd"] - float(check.get("cost_usd") or 0)), 6)
    date = _now().date().isoformat()
    if budget <= 0 or spent(cfg, date) + budget > settings["daily_usd"]:
        return False
    cid, key = state["id"], record["key"]
    run_id = f"{date}-{os.getpid()}-{secrets.token_hex(4)}"
    run_dir = Path(cfg["data_dir"]) / "postcheck" / "runs" / run_id
    req = request(cfg, state, record, settings, run_dir, budget=budget, code_sha=code_sha)
    backend = runner or R.select_runner(cfg, runner="claude")
    _add_spend(cfg, date, budget)
    _update(cfg, cid, key, state="running", reason="", next_at=None, reserved_usd=budget,
            run_dir=str(run_dir))
    pool.check = {"cid": cid, "key": key, "run_dir": run_dir, "date": date, "budget": budget,
                  "settings": settings,
                  "future": pool.submit(_run, backend, req, state["repo"]["root"],
                                        base_ref(cfg, state))}
    return True


def _verdict(result) -> tuple[str, str, str, float]:
    """`(outcome, evidence, reason, retry_after_hours)`; `error` for anything else."""
    if result.timed_out or result.is_error or not result.verdict_ok:
        why = ("timed out" if result.timed_out else "the run failed" if result.is_error
               else "the answer does not match the schema")
        return "error", "", why, 0.0
    got = result.verdict or {}
    outcome, evidence = got.get("outcome"), PM.one_line(got.get("evidence"))[:MAX_EVIDENCE]
    hours = got.get("retry_after_hours")
    hours = float(hours) if isinstance(hours, (int, float)) and math.isfinite(hours) else 0.0
    if outcome not in OUTCOMES:
        return "error", "", "the answer does not match the schema", 0.0
    if outcome in ("passed", "failed") and not evidence:
        return "error", "", f"`{outcome}` without evidence", 0.0
    return outcome, evidence, PM.one_line(got.get("reason")), hours


def _after(settings, attempts, cost, reason, hours=0.0, *, money=True) -> dict:
    """The fields of a `check` that may run again: `stopped` when its limits are used up."""
    if attempts >= settings["attempts"] or (money and cost >= settings["check_usd"]):
        return {"state": "stopped", "next_at": None}
    wait = min(MAX_RETRY_HOURS,
               max(settings["retry_hours"] * 2 ** max(0, attempts - 1), hours))
    return {"next_at": (_now() + dt.timedelta(hours=wait)).isoformat(timespec="seconds")}


def harvest(cfg, pool, *, cut: bool = False) -> None:
    """Apply the finished run of the pool's check. `cut`: the runner ended it."""
    job, pool.check = pool.check, None
    if "command" in job:
        _harvest_command(cfg, job)
        return
    fut = job["future"]
    result, failure = None, None
    if fut.done():
        try:
            result = fut.result()
        except Exception as e:                  # noqa: BLE001 — recorded on the check
            failure = f"{type(e).__name__}: {e}"
    cid, key, settings = job["cid"], job["key"], job["settings"]
    state = store.read_state(cfg, cid)
    check = next((r.get("check") or {} for r in state.get("deferrals") or []
                  if r["key"] == key), {})
    attempts, total = int(check.get("attempts") or 0), float(check.get("cost_usd") or 0)
    cost = result.cost_usd if result else None
    launched = (job["run_dir"] / "child.json").is_file()        # `claude` itself ran
    interrupted = result is not None and result.interrupted
    unstarted = not launched and (failure is not None or (
        result is not None and cost is None and result.exit_code in (-1, 126, 127)
        and not result.timed_out and not interrupted))
    UL.note_run(cfg, result, campaign=cid)                      # SPEC-0867
    usage = result is not None and PG.is_usage_exhausted(result)
    if usage:
        PG.note_usage(cfg, result=result, campaign=cid, run=job["run_dir"].name)
    cut = cut and (result is None or result.interrupted or not result.verdict_ok)
    never = interrupted and not launched            # cut before there was anything to pay for
    charged = cost if cost is not None else \
        0.0 if never or (unstarted and not cut) else job["budget"]
    _add_spend(cfg, job["date"], charged - job["budget"])
    total = round(total + charged, 6)
    fields = {"cost_usd": total, "reserved_usd": 0.0, "result": None}
    if cut or usage or unstarted or interrupted:
        outcome = "cut" if cut or interrupted else \
            "usage_limit" if usage else "not_started"
        fields.update(state="waiting", reason={
            "cut": "the runner ended the run", "usage_limit": "usage limit",
            "not_started": failure or "the backend did not start"}[outcome])
        if outcome != "cut":                    # no attempt, but not again in the next tick
            fields["next_at"] = (_now() + dt.timedelta(
                hours=settings["retry_hours"])).isoformat(timespec="seconds")
        if total >= settings["check_usd"]:      # no attempt, but nothing left to run it with
            fields.update(state="stopped", next_at=None)
    else:
        if result is None:                      # the backend raised after `claude` started
            outcome, evidence, reason, hours = "error", "", PM.one_line(failure), 0.0
        else:
            outcome, evidence, reason, hours = _verdict(result)
        attempts += 1
        fields.update(attempts=attempts, state=outcome, reason=reason, next_at=None)
        if outcome in ("passed", "failed"):
            fields.update(state="recording", result={
                "outcome": outcome, "evidence": evidence,
                "date": _now().date().isoformat()})
        elif outcome in ("not_yet", "error"):
            fields.update(_after(settings, attempts, total, reason, hours))
    _update(cfg, cid, key, **fields)
    _report(cfg, cid, key, outcome, fields.get("reason"), form="agent", cost=cost,
            attempts=attempts, run_dir=job["run_dir"])


def _signal(run_dir, *, kill: bool) -> None:
    run_dir = Path(run_dir)
    if (run_dir / "command.json").is_file():       # no wrapper: signal the group ourselves
        RP.write_json_atomic(run_dir / "term.json", {"kill": kill})
        child = RP.read_json(run_dir / "child.json")
        if RP.group_alive(child):
            try:
                os.killpg(int(child["pgid"]), signal.SIGKILL if kill else signal.SIGTERM)
            except OSError:
                pass
    elif kill:
        R.ClaudeRunner._kill(Path(run_dir))
    else:
        RP.terminate_run(run_dir)


def terminate(cfg, pool) -> None:
    """A stopping, draining or re-exec'ing runner ends the run instead of waiting for it.
    Never raises."""
    job = getattr(pool, "check", None)
    if not job:
        return
    try:
        fut = job["future"]
        running = not fut.done()
        for kill, wait_s in ((False, STOP_WAIT_S), (True, 5.0)):
            deadline = time.monotonic() + wait_s
            while not fut.done() and time.monotonic() < deadline:
                _signal(job["run_dir"], kill=kill)     # again: it may not have started yet
                threading.Event().wait(0.1)
        harvest(cfg, pool, cut=running)
    except Exception as e:                      # noqa: BLE001 — never let it cost the runner
        _journal(cfg, "postmerge_check_failed", error=f"{type(e).__name__}: {e}")


def _reset_lost(cfg, pool) -> None:
    """A record left `running` by a runner that died: one attempt, the reservation charged."""
    mine = (pool.check or {}).get("cid"), (pool.check or {}).get("key")
    for state in _merged(cfg):
        for record in state.get("deferrals") or []:
            check = record.get("check") or {}
            if check.get("state") != "running" or (state["id"], record["key"]) == mine:
                continue
            if check.get("run_dir") and Path(check["run_dir"]).is_dir():
                _signal(check["run_dir"], kill=True)
                try:
                    git.worktree_remove(state["repo"]["root"],
                                        Path(check["run_dir"]) / "repo", force=True)
                except Exception:               # noqa: BLE001 — already gone
                    pass
            settings = effective(cfg, state.get("project"), _project(cfg, state))[0]
            attempts = int(check.get("attempts") or 0) + 1
            total = round(float(check.get("cost_usd") or 0)
                          + float(check.get("reserved_usd") or 0), 6)
            _update(cfg, state["id"], record["key"], **{
                "state": "waiting", "reason": "the runner died during the run",
                "attempts": attempts, "cost_usd": total, "reserved_usd": 0.0,
                **_after(settings, attempts, total, "", money=not _is_command(record))})


# ---- recording a result -----------------------------------------------------------------------

def _commit_result(cfg, state, key, result) -> str | None:
    """Commit the result on the base branch. None when done, or when there is nothing left to
    record; else why it must wait for a later tick."""
    from . import close as CL
    repo = state["repo"]
    root, base = Path(repo["root"]), repo["base"]
    rel = state["spec"]["rel_path"]
    if any(s.get("state") == "CLOSING" and (s.get("repo") or {}).get("root") == repo["root"]
           for s in store.list_campaigns(cfg)):
        return "waiting for a close of this repository"
    current = git.current_branch(root)
    if current != base:
        return f"main checkout is on {current!r}, not {base!r}"
    if not git.is_clean(root, untracked=False):
        return "main checkout has uncommitted tracked changes"
    if not _pending(cfg, state, key):
        return None
    mcfg = P.project_config(cfg, state.get("project")).get("merge") or {}
    name = f"{state['id']}-{key}"
    wt, branch = Path(cfg["data_dir"]) / "postcheck" / "wt" / name, f"nw/postcheck/{name}"

    def clear():
        if wt.exists():
            git.worktree_remove(root, wt, force=True)
        if git.branch_exists(root, branch):
            git.branch_delete(root, branch, force=True)

    clear()
    try:
        git.worktree_add(root, wt, branch, base)
        path = wt / rel
        path.write_text(PM.record_result(
            path.read_text(encoding="utf-8"), key, passed=result["outcome"] == "passed",
            date=result["date"], evidence=result["evidence"]), encoding="utf-8")
        cmd = CL.effective_regenerate(mcfg, wt).get(CL.IMPLICIT_LEDGER_PATH)
        if cmd:
            git.run_regenerate(wt, cmd)
        git.commit_tracked(wt, f"nw({state['id']}): post-merge check {key} {result['outcome']}")
        git.ff_merge(root, branch)
        if mcfg.get("push_after_merge"):
            try:
                git_net.push_branch(cfg, root, mcfg.get("remote") or "origin", base,
                                    set_upstream=False)
            except git_net.SignInBlocked:       # SPEC-0859: journalled when it was refused
                pass
            except git.GitError as e:           # it is on the base: a later push carries it
                _journal(cfg, "postmerge_check_push_failed", campaign=state["id"],
                         error=e.tail)
    finally:
        clear()
    return None


def _take_verdict(cfg, state, key, result) -> bool:
    """SPEC-0852: a pull request project's verdict goes into the queue's record, with the marks
    `auto_decisions._find_passed` sets. True when it is to be proposed; False when the line on
    the remote base is no longer pending."""
    repo, cid = state["repo"], state["id"]
    git.rev_parse(repo["root"], base_ref(cfg, state))       # a ref that is gone drops nothing
    pending = _pending(cfg, state, key)
    with store.item_lock(cfg, cid):
        fresh = store.read_state(cfg, cid)
        record = next((r for r in fresh.get("deferrals") or [] if r["key"] == key), None)
        if record is None:
            return False
        if pending:
            mark = {"date": result["date"],
                    "ref": f"the queue's record (not yet merged into {repo['base']})"}
            if result["outcome"] == "passed":
                record["passed"] = mark
            else:
                record["failed"] = {**mark, "evidence": result["evidence"]}
            record["check"].update(state="recorded", propose=True, reason=PM.one_line(
                f"{result['outcome']}: {result['evidence']}"))
        else:
            record["check"].update(state="recorded", result=None,
                                   reason="the line was already recorded or is gone")
        store.write_state(cfg, cid, fresh)
    return pending


def record(cfg) -> set:
    """Apply every saved result: a commit on the base branch, or for a pull request project the
    queue's own marks. One that cannot be applied keeps `recording` and why. Returns the
    `(root, base)` that got a verdict to propose."""
    verdicts: set = set()
    for state in _merged(cfg):
        for r in state.get("deferrals") or []:
            check = r.get("check") or {}
            result = check.get("result")
            if check.get("state") != "recording" or not result:
                continue
            try:
                mcfg = P.project_config(cfg, state.get("project")).get("merge") or {}
                if mcfg.get("policy") in PR_POLICIES:
                    if _take_verdict(cfg, state, r["key"], result):
                        verdicts.add((state["repo"]["root"], state["repo"]["base"]))
                    continue
                dropped = not _pending(cfg, state, r["key"])
                why = _commit_result(cfg, state, r["key"], result)
            except Exception as e:              # noqa: BLE001 — retried by a later tick
                why, dropped = f"{type(e).__name__}: {e}", False
            if why:
                if why != check.get("reason"):
                    _update(cfg, state["id"], r["key"], reason=why)
                continue
            _update(cfg, state["id"], r["key"], state="recorded", result=None,
                    reason="the line was already recorded or is gone" if dropped else
                    f"{result['outcome']}: {result['evidence']}")
    return verdicts


# ---- pull request projects (SPEC-0852) ---------------------------------------------------------

def _pr_settings(cfg, state) -> dict | None:
    """The `merge` block of a pull request project with the feature on, else None."""
    pcfg = _project(cfg, state)
    mcfg = pcfg.get("merge") or {}
    if mcfg.get("policy") not in PR_POLICIES \
            or not effective(cfg, state.get("project"), pcfg)[0]["enabled"]:
        return None
    return mcfg


def _interval(cfg) -> float:
    """`agentic.pr_sweep.interval_s`, which also paces the fetch; 0 turns both off."""
    try:
        return float(((cfg.get("agentic") or {}).get("pr_sweep") or {}).get("interval_s", 900))
    except (TypeError, ValueError, AttributeError):
        return 0.0


def _slot(root, base) -> str:
    return f"{root}#{base}"


def _results_path(cfg) -> Path:
    return Path(cfg["data_dir"]) / "postcheck" / "results.json"


def _results(cfg) -> dict:
    try:
        doc = json.loads(_results_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _entry(cfg, slot) -> dict:
    got = _results(cfg).get(slot)
    return dict(got) if isinstance(got, dict) else {}


def _save_entry(cfg, slot, **fields) -> dict:
    path, entry = _results_path(cfg), {**_entry(cfg, slot), **fields}
    path.parent.mkdir(parents=True, exist_ok=True)
    RP.write_json_atomic(path, {**_results(cfg), slot: entry})
    return entry


def _failure(e: Exception) -> str:
    return PM.one_line(e.tail if isinstance(e, git.GitError) else f"{type(e).__name__}: {e}")


def _sweep(cfg) -> None:
    """Move a handed-off campaign with deferrals on once its pull request merged, with the
    followers' sweep and its stamp."""
    from . import events as EV
    handed = store.list_campaigns(cfg, include_terminal=True, state="HANDED_OFF")
    if not any(s.get("deferrals") and _pr_settings(cfg, s) is not None for s in handed):
        return
    for row in EV._maybe_sweep_prs(cfg, budget_s=SWEEP_BUDGET_S):
        if row["action"] == "error":
            _journal(cfg, "postmerge_check_sweep_failed", campaign=row["campaign"],
                     error=row["detail"])


def _pr_repos(cfg) -> dict:
    """`(root, base)` of the pull request projects with something to fetch for."""
    out: dict = {}
    for state in _merged(cfg):
        waiting = propose = False
        for r in state["deferrals"]:
            check = r.get("check") or {}
            if check.get("propose"):
                propose = True
            elif not (r.get("passed") or r.get("failed")) \
                    and check.get("state") not in ("person_only", "stopped", "recorded"):
                waiting = True
        repo = state.get("repo") or {}
        if not ((waiting or propose) and repo.get("root") and repo.get("base")):
            continue
        mcfg = _pr_settings(cfg, state)
        if mcfg is None:
            continue
        got = out.setdefault((repo["root"], repo["base"]),
                             {"mcfg": mcfg, "waiting": False, "propose": False})
        got["waiting"] |= waiting
        got["propose"] |= propose
    return out


def follow_remotes(cfg, verdicts=frozenset()) -> None:
    """The pull request projects' part of a tick: sweep merged pull requests, fetch the remote
    base and publish results, each at most once per interval; a repository in `verdicts` is
    published at once. Never raises."""
    interval = _interval(cfg)
    try:
        if interval > 0:
            _sweep(cfg)
    except Exception as e:                      # noqa: BLE001 — the fetch still runs
        _journal(cfg, "postmerge_check_sweep_failed", error=_failure(e))
    try:
        repos = _pr_repos(cfg)
    except Exception as e:                      # noqa: BLE001 — never let it cost the tick
        _journal(cfg, "postmerge_check_fetch_failed", error=_failure(e))
        return
    for (root, base), want in repos.items():
        slot = _slot(root, base)
        try:
            now, at = _now(), _time(_entry(cfg, slot).get("fetched_at"))
            timed = interval > 0 and (at is None or (now - at).total_seconds() >= interval)
            if not (timed or (root, base) in verdicts):
                continue
            _save_entry(cfg, slot, fetched_at=now.isoformat(timespec="seconds"))
            fetched = want["propose"] and publish(cfg, root, base, want["mcfg"])
            if timed and want["waiting"] and not fetched:
                git_net.fetch(cfg, root, want["mcfg"].get("remote") or "origin", base,
                              timeout_s=NET_TIMEOUT_S)
        except git_net.SignInBlocked:
            continue
        except Exception as e:                  # noqa: BLE001 — the other repositories still run
            _journal(cfg, "postmerge_check_fetch_failed", repo=root, base=base,
                     error=_failure(e))


def _rid(state, record) -> str:
    return f"{state['id']}/{record['key']}"


def _decline(cfg, ids) -> None:
    """A person closed the results pull request: its results are not proposed again."""
    for rid in ids:
        cid, key = rid.rsplit("/", 1)
        if _update(cfg, cid, key, propose=False, declined=True) is not None:
            store.append_event(cfg, cid, "note", {
                "text": f"post-merge check {key}: result pull request closed unmerged"})


def _to_propose(cfg, root, base) -> list[tuple[dict, dict]]:
    """The records to propose; one whose line is no longer pending loses the flag."""
    out = []
    for state in _merged(cfg):
        repo = state.get("repo") or {}
        if (repo.get("root"), repo.get("base")) != (root, base) \
                or _pr_settings(cfg, state) is None:
            continue
        for r in state["deferrals"]:
            if not (r.get("check") or {}).get("propose"):
                continue
            if _pending(cfg, state, r["key"]):
                out.append((state, r))
            else:
                _update(cfg, state["id"], r["key"], propose=False)
    return out


def publish(cfg, root, base, mcfg) -> bool:
    """Bring the results pull request of one repository and base up to date. True once it came
    to fetching the remote base. A failure is kept as the reason and journaled; never raises."""
    slot, remote, fetched = _slot(root, base), mcfg.get("remote") or "origin", False
    try:
        url = _entry(cfg, slot).get("pr_url")
        if url:
            seen = git.gh_pr_view(url, timeout_s=NET_TIMEOUT_S)["state"]
            if seen == "CLOSED":
                _decline(cfg, _entry(cfg, slot).get("keys") or [])
                _save_entry(cfg, slot, pr_url=None, keys=[], refused=[])
            elif seen == "MERGED":              # what is on the branch now is merged: ours
                tip = git_net.remote_tip(cfg, root, remote, RESULTS_BRANCH + base,
                                         timeout_s=NET_TIMEOUT_S)
                _save_entry(cfg, slot, pr_url=None, keys=[], refused=[], base_sha=None,
                            pushed=tip)
        fetched = True
        git_net.fetch(cfg, root, remote, base, timeout_s=NET_TIMEOUT_S)
        records = _to_propose(cfg, root, base)
        why = _push_results(cfg, root, base, mcfg, records) if records else None
        _save_entry(cfg, slot, error=why)
    except git_net.SignInBlocked as e:
        _save_entry(cfg, slot, error=_failure(e))
    except Exception as e:                      # noqa: BLE001 — retried at the next interval
        _save_entry(cfg, slot, error=_failure(e))
        _journal(cfg, "postmerge_check_publish_failed", repo=root, base=base, error=_failure(e))
    return fetched


def _push_results(cfg, root, base, mcfg, records) -> str | None:
    """Build the results branch anew on the fetched base, push it and see that its pull request
    is open. Returns why nothing was proposed, else None. The worktree is detached: a local
    branch of the same name is a person's and is left alone."""
    from . import close as CL
    slot, remote = _slot(root, base), mcfg.get("remote") or "origin"
    entry = _entry(cfg, slot)
    base_sha = git.rev_parse(root, _remote_ref(mcfg, base))
    built = [*(entry.get("keys") or []), *(entry.get("refused") or [])]
    if entry.get("pr_url") and entry.get("base_sha") == base_sha \
            and sorted(_rid(s, r) for s, r in records) == sorted(built):
        return None
    name = "results-" + hashlib.sha1(slot.encode()).hexdigest()[:12]
    wt, branch = Path(cfg["data_dir"]) / "postcheck" / "wt" / name, RESULTS_BRANCH + base
    body = wt.with_name(f"{name}.md")

    def clear():
        if wt.exists():
            git.worktree_remove(root, wt, force=True)

    clear()
    try:
        git.git(root, "worktree", "add", "--detach", str(wt), base_sha)
        keys, refused, lines = [], [], []
        for state, r in records:
            result, rel = r["check"]["result"], state["spec"]["rel_path"]
            try:
                path = wt / rel
                path.write_text(PM.record_result(
                    path.read_text(encoding="utf-8"), r["key"],
                    passed=result["outcome"] == "passed", date=result["date"],
                    evidence=result["evidence"]), encoding="utf-8")
            except (OSError, ValueError) as e:
                refused.append(_rid(state, r))
                _update(cfg, state["id"], r["key"], why=str(e))
                _journal(cfg, "postmerge_check_publish_skipped", campaign=state["id"],
                         key=r["key"], error=str(e))
                continue
            _update(cfg, state["id"], r["key"], why=None)
            keys.append(_rid(state, r))
            lines.append(f"- {state.get('spec_id')} {r['key']}: {result['outcome']} "
                         f"({result['date']}) — {PM.one_line(r.get('text'))}\n"
                         f"  Evidence: {result['evidence']}")
        if not keys:
            return "no result could be recorded in its spec"
        cmd = CL.effective_regenerate(mcfg, wt).get(CL.IMPLICIT_LEDGER_PATH)
        if cmd:
            git.run_regenerate(wt, cmd)
        git.commit_tracked(wt, "nw: post-merge check results")
        pushed = git_net.push_leased(cfg, wt, remote, branch, entry.get("pushed"),
                                     timeout_s=NET_TIMEOUT_S)
        _save_entry(cfg, slot, pushed=pushed)
        if not entry.get("pr_url"):
            body.write_text("Results of post-merge checks:\n\n" + "\n".join(lines)
                            + "\n\nLater results are added as changes to the branch.\n",
                            encoding="utf-8")
            prcfg = mcfg.get("pr") or {}
            url = git.gh_pr_create(
                wt, base=base, head=branch,
                title=f"{prcfg.get('title_prefix') or ''}post-merge check results",
                body_file=body, draft=mcfg.get("policy") == "draft-pr",
                labels=tuple(prcfg.get("labels") or ()), timeout_s=NET_TIMEOUT_S)
            _save_entry(cfg, slot, pr_url=url)
        # only now: until here a failure builds, pushes and opens again
        _save_entry(cfg, slot, keys=keys, refused=refused, base_sha=base_sha)
    finally:
        body.unlink(missing_ok=True)
        clear()
    return None


# ---- the tick ---------------------------------------------------------------------------------

def _paused(cfg) -> bool:
    if PG.backoff_until(cfg) is not None:
        return True
    if PG.usage_until(cfg) is None:
        return False
    try:                                        # `every`: the claude account's pause
        return json.loads(PG.usage_path(cfg).read_text()).get("every") is True
    except (OSError, ValueError, AttributeError):
        return False


def step(cfg, pool, *, may_start: bool, wait: bool = False, runner=None,
         may_sync: bool = True) -> None:
    """The end of a tick: apply a finished run, record saved results, follow the pull request
    projects' remotes (`may_sync`: not while draining or stopping) and, when `may_start`, start
    the oldest due check. `wait` (a single-shot tick) waits for it. Never raises."""
    try:
        for problem in config_problems(cfg):
            if problem not in pool.check_problems:          # once per runner, not per tick
                pool.check_problems.add(problem)
                _journal(cfg, "postmerge_check_config", problem=problem)
        if pool.check and pool.check["future"].done():
            harvest(cfg, pool)
        _reset_lost(cfg, pool)
        verdicts = record(cfg)
        if may_sync:
            follow_remotes(cfg, verdicts)
        if not may_start or pool.check or _paused(cfg):
            return
        if pool.watch_root:     # the loop is about to drain and would end the run at once
            _head, changed = CW.code_changes(pool.watch_root, pool.code_sha)
            if changed is None or changed:
                return
        code_root = CW.code_checkout()
        code_sha = pool.code_sha or (
            git.rev_parse(code_root) if code_root else None)
        for state, rec, settings in due(cfg, code_sha=code_sha, code_root=code_root):
            try:
                if start(cfg, pool, state, rec, settings, code_sha=code_sha, runner=runner):
                    break
            except Exception as e:              # noqa: BLE001 — the next due check still starts
                _journal(cfg, "postmerge_check_skipped", campaign=state["id"],
                         error=f"{type(e).__name__}: {e}")
        if wait and pool.check:
            pool.check["future"].exception()            # waits; harvest reads the outcome
            harvest(cfg, pool)
            verdicts = record(cfg)
            if may_sync and verdicts:
                follow_remotes(cfg, verdicts)
    except Exception as e:                      # noqa: BLE001 — never let it cost the tick
        _journal(cfg, "postmerge_check_failed", error=f"{type(e).__name__}: {e}")


# ---- what people see --------------------------------------------------------------------------

def _proposal(results: dict, state: dict, record: dict) -> str | None:
    """SPEC-0852: where the result of a pull request project's record stands."""
    check = record.get("check") or {}
    if check.get("declined"):
        return "result pull request closed unmerged"
    if not check.get("propose"):
        return None
    repo = state.get("repo") or {}
    entry = results.get(_slot(repo.get("root"), repo.get("base")))
    entry = entry if isinstance(entry, dict) else {}
    if entry.get("pr_url") and _rid(state, record) in (entry.get("keys") or []):
        return f"result pull request {entry['pr_url']}"
    why = check.get("why") or entry.get("error") or "waiting to be published"
    return f"result not proposed yet: {why}"


def view(cfg, state: dict, key: str | None = None) -> list[dict]:
    """The check facts of a MERGED campaign's records (of `key` only, when given)."""
    if state.get("state") != "MERGED":
        return []
    lease = L.lease_status(cfg) or {}
    results = _results(cfg)
    out = []
    for r in state.get("deferrals") or []:
        if key and r["key"] != key:
            continue
        check = r.get("check") or {}
        what, reason = check.get("state") or "waiting", check.get("reason") or ""
        done = "passed" if r.get("passed") else "failed" if r.get("failed") else None
        if done:                                # also over an older state: recorded by hand
            if what != "recorded":
                what, reason = "recorded", done
        elif what == "waiting":
            code_root = CW.code_checkout()
            try:
                why = why_not(cfg, state, r, code_root=code_root,
                              code_sha=lease.get("watched_sha") or lease.get("code_sha"))
            except Exception as e:              # noqa: BLE001 — a view never fails
                why = f"{type(e).__name__}: {e}"
            reason = why or reason
        proposal = _proposal(results, state, r) if what == "recorded" else None
        if proposal:
            reason = f"{reason}; {proposal}" if reason else proposal
        out.append({"key": r["key"], "campaign": state["id"],
                    "spec_id": state.get("spec_id"), "state": what,
                    "reason": PM.one_line(reason), "attempts": int(check.get("attempts") or 0),
                    "cost_usd": float(check.get("cost_usd") or 0),
                    "next_at": None if done else check.get("next_at")})
    return out


def show_lines(cfg, state: dict) -> list[str]:
    """Config problems and one line per record for `nw campaign show`."""
    problems = effective(cfg, state.get("project"))[1]
    return [f"config problem: {p}" for p in problems] + [
            f"check {c['key']}: {c['state']}"
            + (f" — {c['reason']}" if c["reason"] else "")
            + f"; attempts {c['attempts']}, cost ${c['cost_usd']:.2f}"
            + (f", next {c['next_at']}" if c["next_at"] else "")
            for c in view(cfg, state)]
