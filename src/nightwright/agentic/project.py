"""Per-project configuration `<repo>/.nw/project.yaml` (SPEC-0170).

Gates, merge policy and worktree setup are facts about a project's code, so they are
committed with it. nightwright finds the file through the project registry
(`rules.resolve_research_context`: outbox `repo_path` or the nightwright checkout for Meta-Tools) —
never from the current directory alone (SPEC-0079).

Validation is hand-rolled (jsonschema is dev-only), strict like `spec.schema.json`
(`additionalProperties: false`): unknown keys fail, every problem is reported by key path in
one ValueError. Defaults are filled per section after validation."""
import copy
import functools
import os
import re
import subprocess
from pathlib import Path, PurePosixPath, PureWindowsPath
from ..legacy import schema_ok
from .. import yamlio

import yaml

SCHEMA = "nw.project.v1"
CONFIG_RELPATH = Path(".nw") / "project.yaml"

MERGE_POLICIES = ("merge", "pr", "draft-pr")
CLEANUP_MODES = ("on_merge", "on_close", "never")
PERMISSION_MODES = ("bypassPermissions", "dontAsk", "acceptEdits")
PLACEHOLDERS = ("spec_id", "campaign", "worktree", "base")

PROJECT_DEFAULTS = {
    "schema": SCHEMA,
    "project": None,
    "base": "main",
    "gates": [],
    "cadence": [],               # SPEC-0491: heavy-test jobs run on a cadence, not per campaign
    "remote_gates": True,        # SPEC-0338: false keeps every gate run of the project local
    "agent_tests": None,         # SPEC-0798: heavy tests campaign agents send to a worker
    "post_merge_checks": {},     # SPEC-0827: `enabled` only; the limits are user config
    "merge": {
        "policy": "merge",
        "base": None,            # None ⇒ top-level base
        "remote": "origin",
        "push_after_merge": False,
        "delete_branch": True,
        "post_cmds": [],
        "regenerate": [],        # [{path, cmd}]: generated files resolved by regeneration at rebase
        "docs_only_paths": [],   # SPEC-0234: paths no gate reads; [] ⇒ `nw queue merge --docs-only` off
        "resolver": True,        # SPEC-0221: a conflict_resolver persona run before parking rebase_conflict
        "max_finished": 4,       # SPEC-0772: CLOSING campaigns at which the project starts no new work
        "resolver_allowance_usd": None,  # SPEC-0303: spend over the cap a close may give resolver runs; None ⇒ resolver budget × 2
        "pr": {"labels": [], "reviewers": [], "title_prefix": ""},
    },
    # SPEC-0359: close-tier reuse of a green loop gate (`reuse_from`) and its sentinel
    "close": {
        "force_full": False,     # true: every close gate runs, `reuse_from` is ignored
        "reuse_max_age_s": 86400,    # R7: the green loop run is younger than this
        "reuse_max_delta": 200,      # R7: at most this many paths differ between gated and close
    },
    "sentinel": {
        "enabled": True,         # the full close suite on the base HEAD after reuses
        "after_reuses": 3,       # due after this many reused merges...
        "max_age_s": 86400,      # ...or one reused merge and no green sentinel this recent
    },
    "worktrees": {
        "root": None,            # None ⇒ <repo>/../.nw-worktrees/<project>
        "setup": [],
        "cleanup": "on_merge",
    },
    "agents": {
        "context_files": [],
        "permission_mode": "bypassPermissions",
        "allowed_tools": [],
        "commit_trailer": "Co-Authored-By: Claude <noreply@anthropic.com>",
        "runner": None,              # SPEC-0436: claude | cursor; None = follow host default
    },
}

GATE_DEFAULTS = {"cwd": ".", "timeout_s": 1200, "required": True, "retries": 0}
ON_FAIL_MODES = ("block", "warn")
# SPEC-0328: gate tiers. `loop` gates run in the post-implement / fix-loop GATING state only,
# `close` gates in the close re-gate only, `always` (the default when `when` is absent) in both.
GATE_WHEN = ("loop", "close", "always")
GATE_TIERS = ("loop", "close")

# What `nw projects init` writes: the defaults made explicit, with one example gate.
STARTER = """\
# nightwright per-project configuration (SPEC-0170). Committed with the project.
schema: nw.project.v1
project: {project}
base: main
gates:                         # run in order inside the campaign worktree
  - name: tests
    cmd: echo "replace with your test command"
    cwd: .
    timeout_s: 1200
    required: true
    when: always               # loop (after implement / each fix) | close (the close re-gate) | always
    # paths: ["src/**"]        # optional globs: skip this gate at close when the branch changes none (SPEC-0350)
    # parallel: suites         # optional: neighbors with the same group run at once on a worker (SPEC-0714)
merge:
  policy: pr                   # merge | pr | draft-pr
  base: main
  remote: origin
  push_after_merge: false
  delete_branch: true
  post_cmds: []
  docs_only_paths: []          # paths no gate reads; enables nw queue merge --docs-only, and a
                               # base move only in them keeps a green close gate run;
                               # * matches within one file or folder name, never /
  pr:
    labels: []
    reviewers: []
    title_prefix: ""
worktrees:
  root: null                   # null ⇒ <repo>/../.nw-worktrees/<project>; else absolute or repo-relative
  setup: []
  cleanup: on_merge            # on_merge | on_close | never
agents:
  context_files: []
  permission_mode: bypassPermissions   # bypassPermissions | dontAsk | acceptEdits
  allowed_tools: []
  commit_trailer: "Co-Authored-By: Claude <noreply@anthropic.com>"
"""


# ---- validation ------------------------------------------------------------------------

def _is_str(v):
    return isinstance(v, str) and v.strip() != ""


def _check_mapping(problems, value, path, allowed):
    if not isinstance(value, dict):
        problems.append(f"{path}: must be a mapping")
        return False
    for key in value:
        if key not in allowed:
            problems.append(f"{path}.{key}: unknown key (allowed: {', '.join(allowed)})")
    return True


def _check_results(problems, value, path):
    """SPEC-0284: a gate's `results:` is `{format: pytest}` or `{format: junit, path: <rel>}`."""
    if not _check_mapping(problems, value, path, ("format", "path")):
        return
    fmt = value.get("format")
    if fmt not in ("pytest", "junit"):
        problems.append(f"{path}.format: must be one of pytest, junit (got {fmt!r})")
        return
    rel = value.get("path")
    if fmt == "pytest":
        if rel is not None:
            problems.append(f"{path}.path: only valid with format: junit")
    elif not _is_str(rel):
        problems.append(f"{path}.path: required non-empty relative path for format: junit")
    elif rel.startswith(("/", "\\")) or PureWindowsPath(rel).is_absolute() \
            or ".." in PurePosixPath(rel.replace("\\", "/")).parts:
        problems.append(f"{path}.path: must be relative and must not contain '..' (got {rel!r})")


def _check_str_list(problems, value, path):
    if value is None:
        return
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        problems.append(f"{path}: must be a list of strings")


def _check_regenerate(problems, value):
    if value is None:
        return
    if not isinstance(value, list):
        problems.append("merge.regenerate: must be a list of {path, cmd} mappings")
        return
    for i, item in enumerate(value):
        where = f"merge.regenerate[{i}]"
        if not _check_mapping(problems, item, where, ("path", "cmd")):
            continue
        for key in ("path", "cmd"):
            if not _is_str(item.get(key)):
                problems.append(f"{where}.{key}: must be a non-empty string")


def _check_docs_only_paths(problems, value):
    """SPEC-0234: exact repo-relative paths or `/`-terminated directory prefixes. SPEC-0992:
    either may hold a single `*` within a path segment; no other glob syntax."""
    if value is None:
        return
    if not isinstance(value, list):
        problems.append("merge.docs_only_paths: must be a list of repo-relative paths")
        return
    for i, item in enumerate(value):
        where = f"merge.docs_only_paths[{i}]"
        if not isinstance(item, str):
            problems.append(f"{where}: must be a string")
        elif not item.strip():
            problems.append(f"{where}: must not be empty")
        elif item.startswith("/"):
            problems.append(f"{where}: must be repo-relative, not absolute")
        elif ".." in item:
            problems.append(f"{where}: must not contain '..'")
        elif "**" in item or "?" in item or "[" in item:
            problems.append(f"{where}: only a single `*` within one path segment is supported")


def _check_bool(problems, value, path):
    if value is not None and not isinstance(value, bool):
        problems.append(f"{path}: must be true or false")


def _check_enum(problems, value, path, allowed):
    if value is not None and value not in allowed:
        problems.append(f"{path}: must be one of {', '.join(allowed)} (got {value!r})")


def _check_gate_retry(problems, gate, p):
    """SPEC-0289: `retries` (0-3), `on_fail` (block|warn) and `retry_cmd` (pytest only)."""
    r = gate.get("retries")
    if r is not None and (isinstance(r, bool) or not isinstance(r, int) or not 0 <= r <= 3):
        problems.append(f"{p}.retries: must be an integer from 0 to 3 (got {r!r})")
    on_fail = gate.get("on_fail")
    _check_enum(problems, on_fail, f"{p}.on_fail", ON_FAIL_MODES)
    required = gate.get("required")
    if on_fail == "warn" and required is True:
        problems.append(f"{p}.on_fail: warn contradicts required: true")
    if on_fail == "block" and required is False:
        problems.append(f"{p}.on_fail: block contradicts required: false")
    rc = gate.get("retry_cmd")
    if rc is not None:
        if not _is_str(rc) or "{failing}" not in rc:
            problems.append(f"{p}.retry_cmd: must be a string containing {{failing}}")
        res = gate.get("results")
        if not (isinstance(res, dict) and res.get("format") == "pytest"):
            problems.append(f"{p}.retry_cmd: only valid with results: {{format: pytest}}")


# SPEC-0714: options that end a pytest run at a failure, before every test ran
_STOPS_EARLY_RE = re.compile(r"(?:^|\s)(?:-[a-wyzA-Z]*x\b|--exitfirst\b|--maxfail\b)")


def _check_rerun_failing(problems, gate, p):
    """SPEC-0714: `rerun_failing` is a boolean, pytest results only, instead of `retries`, on a
    command that runs every test."""
    _check_bool(problems, gate.get("rerun_failing"), f"{p}.rerun_failing")
    if gate.get("rerun_failing") is not True:
        return
    res = gate.get("results")
    if not (isinstance(res, dict) and res.get("format") == "pytest"):
        problems.append(f"{p}.rerun_failing: only valid with results: {{format: pytest}}")
    if gate.get("retries"):
        problems.append(f"{p}.rerun_failing: cannot be combined with retries")
    if isinstance(gate.get("cmd"), str) and _STOPS_EARLY_RE.search(gate["cmd"]):
        problems.append(f"{p}.rerun_failing: cmd must not stop at a failure (-x, --maxfail)")


def _check_failed_first(problems, gate, p):
    """SPEC-0358: `failed_first` is a boolean, pytest results only, loop-tier gates only."""
    if "failed_first" not in gate:
        return
    ff = gate["failed_first"]
    if not isinstance(ff, bool):
        problems.append(f"{p}.failed_first: must be true or false")
        return
    if not ff:
        return
    res = gate.get("results")
    if not (isinstance(res, dict) and res.get("format") == "pytest"):
        problems.append(f"{p}.failed_first: only valid with results: {{format: pytest}}")
    if gate_when(gate) != "loop":
        problems.append(f"{p}.failed_first: only valid on a `when: loop` gate "
                        "(the close tier gets no previous result)")


def _check_reuse_from(problems, gate, gates, p):
    """SPEC-0359: `reuse_from` sits on a `when: close` gate and names a `when: loop` gate."""
    if "reuse_from" not in gate:
        return
    src = gate["reuse_from"]
    if not _is_str(src):
        problems.append(f"{p}.reuse_from: must be the name of a `when: loop` gate")
        return
    if gate_when(gate) != "close":
        problems.append(f"{p}.reuse_from: only valid on a `when: close` gate")
    loop = [g for g in gates if isinstance(g, dict) and g.get("name") == src]
    if not loop or gate_when(loop[0]) != "loop":
        problems.append(f"{p}.reuse_from: {src!r} is not a `when: loop` gate of this config")


def _check_number(problems, value, path, *, minimum=0, integer=True):
    if value is None:
        return
    kinds = (int,) if integer else (int, float)
    if isinstance(value, bool) or not isinstance(value, kinds) or value < minimum:
        what = "an integer" if integer else "a number"
        problems.append(f"{path}: must be {what} >= {minimum} (got {value!r})")


def _check_close_sections(problems, doc):
    """SPEC-0359: the `close` and `sentinel` sections (strict keys, typed values)."""
    close = doc.get("close")
    if close is not None and _check_mapping(problems, close, "close",
                                            tuple(PROJECT_DEFAULTS["close"])):
        _check_bool(problems, close.get("force_full"), "close.force_full")
        _check_number(problems, close.get("reuse_max_age_s"), "close.reuse_max_age_s", minimum=1)
        _check_number(problems, close.get("reuse_max_delta"), "close.reuse_max_delta")
    sentinel = doc.get("sentinel")
    if sentinel is not None and _check_mapping(problems, sentinel, "sentinel",
                                               tuple(PROJECT_DEFAULTS["sentinel"])):
        _check_bool(problems, sentinel.get("enabled"), "sentinel.enabled")
        _check_number(problems, sentinel.get("after_reuses"), "sentinel.after_reuses", minimum=1)
        _check_number(problems, sentinel.get("max_age_s"), "sentinel.max_age_s", minimum=1)


CADENCE_KEYS = ("name", "cmd", "every_n_merges", "every_hours", "on_paths", "always",
                "timeout_s", "retries", "retry_cmd", "results", "resources")
CADENCE_NAME_RE = re.compile(r"[a-z0-9-]+")


def cadence_triggers(job) -> list:
    """SPEC-0491: the real triggers of a cadence job, in the fixed order always, every_n_merges,
    on_paths, every_hours (`always: false` and `on_paths: []` are not triggers)."""
    out = []
    if job.get("always") is True:
        out.append("always")
    if job.get("every_n_merges") is not None:
        out.append("every_n_merges")
    if job.get("on_paths"):
        out.append("on_paths")
    if job.get("every_hours") is not None:
        out.append("every_hours")
    return out


def _check_cadence(problems, doc, gate_names):
    """SPEC-0491: the top-level `cadence:` list."""
    jobs = doc.get("cadence")
    if jobs is None:
        return
    if not isinstance(jobs, list):
        problems.append("cadence: must be a list")
        return
    seen = set()
    for i, job in enumerate(jobs):
        p = f"cadence[{i}]"
        if not _check_mapping(problems, job, p, CADENCE_KEYS):
            continue
        name = job.get("name")
        if not isinstance(name, str) or not CADENCE_NAME_RE.fullmatch(name):
            problems.append(f"{p}.name: required, must match [a-z0-9-]+ (got {name!r})")
        elif name in seen:
            problems.append(f"{p}.name: duplicate cadence job name {name!r}")
        elif name in gate_names:
            problems.append(f"{p}.name: {name!r} is also a gate name")
        else:
            seen.add(name)
        if not _is_str(job.get("cmd")):
            problems.append(f"{p}.cmd: required non-empty string")
        n = job.get("every_n_merges")
        if n is not None and (isinstance(n, bool) or not isinstance(n, int) or n < 1):
            problems.append(f"{p}.every_n_merges: must be an integer >= 1 (got {n!r})")
        h = job.get("every_hours")
        if h is not None and (isinstance(h, bool) or not isinstance(h, (int, float)) or h <= 0):
            problems.append(f"{p}.every_hours: must be a number > 0 (got {h!r})")
        if "on_paths" in job:
            ov = job["on_paths"]
            if not isinstance(ov, list) or not all(_is_str(x) for x in ov):
                problems.append(f"{p}.on_paths: must be a list of glob strings")
        _check_bool(problems, job.get("always"), f"{p}.always")
        t = job.get("timeout_s")
        if t is not None and (isinstance(t, bool) or not isinstance(t, int) or t <= 0):
            problems.append(f"{p}.timeout_s: must be a positive integer")
        if job.get("results") is not None:
            _check_results(problems, job["results"], f"{p}.results")
        if "resources" in job:                              # SPEC-0684, as on a gate
            from . import gate_resources as GR
            GR.check(problems, job["resources"], f"{p}.resources")
        _check_gate_retry(problems, job, p)
        if not cadence_triggers(job):
            problems.append(f"{p}: needs a trigger (every_n_merges, every_hours, always: true "
                            "or a non-empty on_paths)")


def cadence_gate(job) -> dict:
    """SPEC-0491: a cadence job as a gate dict for the gate runner (no `paths`, no `cwd`)."""
    g = {"name": job["name"], "cmd": job["cmd"], "timeout_s": job.get("timeout_s") or 1200,
         "retries": job.get("retries") or 0, "required": True, "when": "close"}
    for k in ("retry_cmd", "results", "resources"):
        if job.get(k) is not None:
            g[k] = job[k]
    return g


AGENT_TESTS_KEYS = ("heavy", "setup", "resources", "timeout_s", "cache")
AGENT_CACHE_KEYS = ("install", "key", "toolchain", "paths")


def _check_dep_cache(problems, cache):
    """SPEC-0804: the optional `agent_tests.cache` block."""
    if not _check_mapping(problems, cache, "agent_tests.cache", AGENT_CACHE_KEYS):
        return
    for sub in AGENT_CACHE_KEYS:
        value = cache.get(sub)
        where = f"agent_tests.cache.{sub}"
        if not isinstance(value, list) or not value or not all(_is_str(x) for x in value):
            problems.append(f"{where}: required non-empty list of strings")
            continue
        if sub not in ("key", "paths"):
            continue
        parts = [PurePosixPath(x).parts for x in value]
        for x, got in zip(value, parts):
            if x.startswith("/") or not got or ".." in got:
                problems.append(f"{where}: must be relative paths inside the repository, "
                                f"not '.' and without '..' (got {x!r})")
        if sub == "paths":
            for i, outer in enumerate(parts):
                for j, inner in enumerate(parts):
                    if i != j and inner[:len(outer)] == outer:
                        problems.append(f"{where}: {value[j]!r} is inside {value[i]!r}")


def _check_agent_tests(problems, doc):
    """SPEC-0798: the optional `agent_tests` block."""
    if "agent_tests" not in doc or doc["agent_tests"] is None:
        return
    at = doc["agent_tests"]
    if not _check_mapping(problems, at, "agent_tests", AGENT_TESTS_KEYS):
        return
    heavy = at.get("heavy")
    if not isinstance(heavy, list) or not heavy or not all(_is_str(x) for x in heavy):
        problems.append("agent_tests.heavy: required non-empty list of strings")
    if "setup" in at:
        setup = at["setup"]
        if not isinstance(setup, list) or not all(_is_str(x) for x in setup):
            problems.append("agent_tests.setup: must be a list of non-empty strings")
    if "cache" in at:
        _check_dep_cache(problems, at["cache"])
    if "resources" in at:
        from . import gate_resources as GR
        GR.check(problems, at["resources"], "agent_tests.resources")
    if "timeout_s" in at:
        _check_number(problems, at["timeout_s"], "agent_tests.timeout_s", minimum=1)


def validate(doc):
    """Collect every problem in `doc` and raise one ValueError naming them by key path."""
    problems = []
    if not isinstance(doc, dict):
        raise ValueError("project config: top level must be a mapping")
    if not schema_ok(doc.get("schema"), SCHEMA):
        problems.append(f"schema: must be {SCHEMA!r} (got {doc.get('schema')!r})")
    _check_mapping(problems, doc, "project config", tuple(PROJECT_DEFAULTS))

    if "project" in doc and doc["project"] is not None and not _is_str(doc["project"]):
        problems.append("project: must be a non-empty string")
    if "base" in doc and not _is_str(doc["base"]):
        problems.append("base: must be a non-empty string")

    gates = doc.get("gates", [])
    if not isinstance(gates, list):
        problems.append("gates: must be a list")
        gates = []
    seen = set()
    all_names = {g.get("name") for g in gates if isinstance(g, dict)}
    for i, gate in enumerate(gates):
        p = f"gates[{i}]"
        if not _check_mapping(problems, gate, p, ("name", "cmd", "cwd", "timeout_s", "required",
                                                  "results", "retries", "on_fail", "retry_cmd",
                                                  "failed_first", "when", "paths", "remote",
                                                  "reuse_from", "writes", "resources",
                                                  "parallel", "rerun_failing")):
            continue
        name = gate.get("name")
        if _is_str(name) and name.endswith(".ff") and name[:-3] in all_names:
            problems.append(f"{p}.name: {name!r} would share the failed_first prelude log of "
                            f"gate {name[:-3]!r}")
        if not _is_str(name):
            problems.append(f"{p}.name: required non-empty string")
        elif name in seen:
            problems.append(f"{p}.name: duplicate gate name {name!r}")
        else:
            seen.add(name)
        if not _is_str(gate.get("cmd")):
            problems.append(f"{p}.cmd: required non-empty string")
        if "cwd" in gate and not _is_str(gate["cwd"]):
            problems.append(f"{p}.cwd: must be a non-empty string")
        t = gate.get("timeout_s")
        if t is not None and (isinstance(t, bool) or not isinstance(t, int) or t <= 0):
            problems.append(f"{p}.timeout_s: must be a positive integer")
        _check_bool(problems, gate.get("required"), f"{p}.required")
        if gate.get("results") is not None:
            _check_results(problems, gate["results"], f"{p}.results")
        _check_gate_retry(problems, gate, p)
        _check_failed_first(problems, gate, p)
        _check_rerun_failing(problems, gate, p)                         # SPEC-0714
        if "parallel" in gate and not _is_str(gate["parallel"]):
            problems.append(f"{p}.parallel: must be a non-empty group name")
        if "when" in gate:
            _check_enum(problems, gate["when"], f"{p}.when", GATE_WHEN)
        if "paths" in gate:
            pv = gate["paths"]
            if not isinstance(pv, list) or not pv or not all(_is_str(x) for x in pv):
                problems.append(f"{p}.paths: must be a non-empty list of glob strings")
        if "writes" in gate:                                            # SPEC-0506
            wv = gate["writes"]
            if not isinstance(wv, list) or not wv or not all(_is_str(x) for x in wv):
                problems.append(f"{p}.writes: must be a non-empty list of glob strings")
        _check_bool(problems, gate.get("remote"), f"{p}.remote")      # SPEC-0338
        _check_reuse_from(problems, gate, gates, p)                     # SPEC-0359
        if "resources" in gate:                                         # SPEC-0504
            from . import gate_resources as GR
            GR.check(problems, gate["resources"], f"{p}.resources")
    from . import gate_groups as GG                                     # SPEC-0714
    named = [g for g in gates if isinstance(g, dict)]
    GG.check(problems, named, [gates_for({"gates": named}, t) for t in GATE_TIERS])
    _check_bool(problems, doc.get("remote_gates"), "remote_gates")      # SPEC-0338
    _check_close_sections(problems, doc)                                # SPEC-0359
    _check_cadence(problems, doc, all_names)                            # SPEC-0491
    _check_agent_tests(problems, doc)                                   # SPEC-0798

    merge = doc.get("merge")
    if merge is not None and _check_mapping(problems, merge, "merge",
                                            tuple(PROJECT_DEFAULTS["merge"])):
        _check_enum(problems, merge.get("policy"), "merge.policy", MERGE_POLICIES)
        if "base" in merge and merge["base"] is not None and not _is_str(merge["base"]):
            problems.append("merge.base: must be a non-empty string")
        if "remote" in merge and not _is_str(merge["remote"]):
            problems.append("merge.remote: must be a non-empty string")
        _check_bool(problems, merge.get("push_after_merge"), "merge.push_after_merge")
        _check_bool(problems, merge.get("delete_branch"), "merge.delete_branch")
        _check_bool(problems, merge.get("resolver"), "merge.resolver")
        allowance = merge.get("resolver_allowance_usd")
        if allowance is not None and (isinstance(allowance, bool)
                                      or not isinstance(allowance, (int, float)) or allowance < 0):
            problems.append("merge.resolver_allowance_usd: must be a number >= 0")
        _check_str_list(problems, merge.get("post_cmds"), "merge.post_cmds")
        _check_docs_only_paths(problems, merge.get("docs_only_paths"))
        _check_regenerate(problems, merge.get("regenerate"))
        pr = merge.get("pr")
        if pr is not None and _check_mapping(problems, pr, "merge.pr",
                                             tuple(PROJECT_DEFAULTS["merge"]["pr"])):
            _check_str_list(problems, pr.get("labels"), "merge.pr.labels")
            _check_str_list(problems, pr.get("reviewers"), "merge.pr.reviewers")
            if "title_prefix" in pr and not isinstance(pr["title_prefix"], str):
                problems.append("merge.pr.title_prefix: must be a string")

    checks = doc.get("post_merge_checks")           # SPEC-0827
    if checks is not None and _check_mapping(problems, checks, "post_merge_checks",
                                             ("enabled",)):
        if "enabled" in checks and not isinstance(checks["enabled"], bool):
            problems.append("post_merge_checks.enabled: must be a boolean")

    wts = doc.get("worktrees")
    if wts is not None and _check_mapping(problems, wts, "worktrees",
                                          tuple(PROJECT_DEFAULTS["worktrees"])):
        if "root" in wts and wts["root"] is not None and not _is_str(wts["root"]):
            problems.append("worktrees.root: must be null or a non-empty string")
        _check_str_list(problems, wts.get("setup"), "worktrees.setup")
        _check_enum(problems, wts.get("cleanup"), "worktrees.cleanup", CLEANUP_MODES)

    agents = doc.get("agents")
    if agents is not None and _check_mapping(problems, agents, "agents",
                                             tuple(PROJECT_DEFAULTS["agents"])):
        _check_str_list(problems, agents.get("context_files"), "agents.context_files")
        _check_enum(problems, agents.get("permission_mode"), "agents.permission_mode",
                    PERMISSION_MODES)
        _check_str_list(problems, agents.get("allowed_tools"), "agents.allowed_tools")
        if "commit_trailer" in agents and not isinstance(agents["commit_trailer"], str):
            problems.append("agents.commit_trailer: must be a string")
        _check_enum(problems, agents.get("runner"), "agents.runner", ("claude", "cursor", "pi"))

    if problems:
        raise ValueError("invalid project config:\n  - " + "\n  - ".join(problems))


# ---- loading ---------------------------------------------------------------------------

def _with_defaults(doc):
    out = copy.deepcopy(PROJECT_DEFAULTS)
    out["project"] = doc.get("project")
    out["base"] = doc.get("base", out["base"])
    out["gates"] = [{**GATE_DEFAULTS, **g} for g in doc.get("gates", [])]
    out["cadence"] = copy.deepcopy(doc.get("cadence") or [])
    out["remote_gates"] = doc.get("remote_gates", True) is not False
    out["agent_tests"] = copy.deepcopy(doc.get("agent_tests"))
    out["post_merge_checks"] = dict(doc.get("post_merge_checks") or {})
    for g in out["gates"]:
        if g.get("on_fail") == "warn":          # SPEC-0289: the spelled-out `required: false`
            g["required"] = False
    for section in ("merge", "close", "sentinel", "worktrees", "agents"):
        out[section].update(doc.get(section) or {})
    out["merge"]["pr"] = {**PROJECT_DEFAULTS["merge"]["pr"], **((doc.get("merge") or {}).get("pr") or {})}
    if out["merge"]["base"] is None:
        out["merge"]["base"] = out["base"]
    return out


def raw_project_doc(repo_root) -> dict:
    """Parse a `.nw/project.yaml` without validation (SPEC-0490 cadence predicate)."""
    path = config_path(repo_root)
    try:
        doc = yamlio.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return doc if isinstance(doc, dict) else {}


def project_has_cadence(repo_root) -> bool:
    """True when the raw project mapping has a non-empty `cadence` list (SPEC-0490)."""
    return bool(raw_project_doc(repo_root).get("cadence"))


@functools.lru_cache(maxsize=16)
def _parsed_config(text: str):
    """The YAML of one config text (SPEC-0724): a preview need not parse unchanged text again.
    The result is shared, so copy it."""
    return yamlio.safe_load(text)


def load_project_config(path):
    """Parse, validate and default a `.nw/project.yaml`. Raises ValueError on any problem."""
    path = Path(path)
    try:
        doc = copy.deepcopy(_parsed_config(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        raise ValueError(f"no project config at {path}")
    except yaml.YAMLError as e:
        raise ValueError(f"{path}: not valid YAML ({e})")
    if doc is None:
        doc = {}
    validate(doc)
    return _with_defaults(doc)


def gate_when(gate) -> str:
    """SPEC-0328: a gate's tier; `always` when `when` is absent."""
    return gate.get("when") or "always"


def _glob_re(pattern: str):
    """One gate `paths` glob as a regex over a repo-relative POSIX path (SPEC-0350)."""
    pat = pattern.lstrip("/")
    anywhere = "/" not in pat.rstrip("/")        # no slash: matches at any depth (gitignore)
    if pat.endswith("/"):
        pat += "**"
    out, i = [], 0
    while i < len(pat):
        c = pat[i]
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    body = "".join(out)
    return re.compile(("(?:.*/)?" if anywhere else "") + body + r"\Z")


def path_matches(patterns, path: str) -> bool:
    """True when any glob in `patterns` matches `path`. Syntax: `*` any run inside one path
    segment, `?` one non-`/` char, `**` any run including `/` (`a/**` is everything under `a/`,
    `**/x` is `x` at any depth), a trailing `/` means the whole directory, and a pattern with no
    `/` matches by basename at any depth. Anchored at the repo root otherwise."""
    return any(_glob_re(p).match(path) for p in patterns)


def split_gates_by_paths(gates, changed):
    """SPEC-0350: `(run, skipped)` for `gates` given the branch's `changed` paths. A gate with no
    `paths` always runs; so does every gate when `changed` is None (could not be computed) or
    empty (unknown). A gate is skipped only when none of its `paths` globs match any changed
    path. `skipped` is `[(gate, patterns)]`."""
    if not changed:
        return list(gates), []
    run, skipped = [], []
    for g in gates:
        pats = g.get("paths")
        if pats and not any(path_matches(pats, c) for c in changed):
            skipped.append((g, list(pats)))
        else:
            run.append(g)
    return run, skipped


def gates_for(project_cfg, tier=None) -> list:
    """The gates that run in `tier` (`loop` | `close`): that tier's gates plus `always` ones,
    in config order. `tier=None` is every gate (a debug `nw queue gate` run)."""
    gates = list((project_cfg or {}).get("gates") or [])
    if tier is None:
        return gates
    if tier not in GATE_TIERS:
        raise ValueError(f"unknown gate tier {tier!r} (expected one of {', '.join(GATE_TIERS)})")
    return [g for g in gates if gate_when(g) in (tier, "always")]


def missing_remote(root, doc) -> str | None:
    """SPEC-0854: the git remote a `pr` / `draft-pr` project merges through when `root` does not
    have it (`merge.remote`, else `origin`, as in the queue's open), else None. No network."""
    mcfg = (doc or {}).get("merge") or {}
    if mcfg.get("policy") not in ("pr", "draft-pr"):
        return None
    remote = mcfg.get("remote") or "origin"
    try:
        r = subprocess.run(["git", "-C", str(root), "remote", "get-url", remote],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return remote
    return None if r.returncode == 0 else remote


def remote_fix(remote) -> str:
    """The two ways out of a `missing_remote`."""
    return (f"add it (`git remote add {remote} <url>`) or set `merge.policy: merge` in "
            f"`.nw/project.yaml`")


def config_path(repo_root):
    return Path(repo_root) / CONFIG_RELPATH


def gate_limits_overlay(project_cfg, worktree, *, cap_s):
    """(config, raises) for a campaign's gate runs (SPEC-0316): `project_cfg` (main's) with each
    gate's `timeout_s` raised to the same-named gate's value in the worktree's own
    `.nw/project.yaml`, clamped to `cap_s`. Only a raise counts: a branch never lowers a limit,
    adds a gate or changes anything else in one. An unusable branch file leaves `project_cfg`
    as is. `raises` holds one record per gate raised; the input dict is never mutated."""
    try:
        branch = load_project_config(config_path(worktree))
    except (ValueError, OSError, UnicodeDecodeError):
        return project_cfg, []
    theirs = {g.get("name"): g for g in branch.get("gates") or []}
    gates, raises = [], []
    for gate in project_cfg.get("gates") or []:
        main_t = gate.get("timeout_s", 1200)
        other = theirs.get(gate.get("name"))
        want = other.get("timeout_s", 1200) if other else None
        if want is not None and min(want, cap_s) > main_t:
            eff = int(min(want, cap_s))
            gate = {**gate, "timeout_s": eff}
            raises.append({"gate": gate["name"], "main_timeout_s": main_t,
                           "branch_timeout_s": want, "effective_timeout_s": eff,
                           "capped": want > cap_s})
        gates.append(gate)
    if not raises:
        return project_cfg, []
    return {**project_cfg, "gates": gates}, raises


def gate_limits_finding(raises):
    """The `finding` event payload recording `raises` from `gate_limits_overlay`."""
    lines = [f"{r['gate']}: {r['main_timeout_s']}s -> {r['effective_timeout_s']}s"
             + (f" (capped from {r['branch_timeout_s']}s)" if r["capped"] else "")
             for r in raises]
    return {"persona": "close", "severity": "info", "gate": "gate-limits",
            "title": "gate timeouts raised by the branch's .nw/project.yaml",
            "detail": "\n".join(lines), "files": [".nw/project.yaml"]}


def campaign_gate_config(cfg, project_cfg, worktree):
    """`gate_limits_overlay` capped at the nightwright-level `gate_budget_s` (which the branch cannot
    change): the config a campaign's gates run under, plus the raise records."""
    from .events import settings as events_settings     # lazy: events imports the queue lazily
    return gate_limits_overlay(project_cfg, worktree,
                               cap_s=float(events_settings(cfg)["gate_budget_s"]))


def project_root(cfg, project):
    """Repo root for `project` via the registry, or ValueError carrying the registry note."""
    from ..rules import resolve_research_context

    ctx = resolve_research_context(cfg, project)
    if not ctx.get("root"):
        raise ValueError(f"cannot resolve a repo for project {project!r}: "
                         f"{ctx.get('note') or 'no research root'}")
    return Path(ctx["root"]).resolve()


def project_config(cfg, project):
    """Resolved config for `project` plus `_root` / `_path` (absolute). Errors name the fix."""
    root = project_root(cfg, project)
    path = config_path(root)
    if not path.is_file():
        raise ValueError(f"no {CONFIG_RELPATH} under {root}; run `nw projects init {project}`")
    doc = load_project_config(path)
    if doc.get("project") and doc["project"] != project:
        raise ValueError(f"{path}: project: {doc['project']!r} does not match {project!r}")
    doc["_root"] = str(root)
    doc["_path"] = str(path)
    return doc


def worktree_root(doc, repo_root, project):
    """Where this project's campaign worktrees live (SPEC-0169 decision 7)."""
    repo_root = Path(repo_root)
    raw = (doc.get("worktrees") or {}).get("root")
    if not raw:
        return repo_root.parent / ".nw-worktrees" / project
    p = Path(os.path.expanduser(raw))
    return p if p.is_absolute() else (repo_root / p).resolve()


def config_warnings(doc) -> list[str]:
    """Problems that do not fail validation (SPEC-0509): a gate or cadence command that sizes
    its parallelism from the whole machine (`-n auto`, `nproc`, ...) instead of its allocation
    (`$NW_GATE_CPUS`). Shown by `nw projects config`."""
    from . import gate_resources as GR
    out = []
    for section in ("gates", "cadence"):
        for g in (doc or {}).get(section) or []:
            if isinstance(g, dict):
                w = GR.machine_sized_warning(g.get("name"), g.get("cmd"))
                if w:
                    out.append(w)
    return out


def expand_cmd(cmd, **values):
    """Replace the known `{placeholder}`s only; other braces are left alone (never format)."""
    out = cmd
    for key in PLACEHOLDERS:
        if key in values and values[key] is not None:
            out = out.replace("{" + key + "}", str(values[key]))
    return out


def _git_toplevel(cwd):
    try:
        r = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return Path(r.stdout.strip()).resolve() if r.returncode == 0 and r.stdout.strip() else None


def find_project_for_cwd(cfg, cwd=None):
    """The registry project whose repo root is the git toplevel of `cwd`, else None."""
    from ..rules import projects_payload

    top = _git_toplevel(cwd or os.getcwd())
    if top is None:
        return None
    for p in projects_payload(cfg)["projects"]:
        root = (p.get("research") or {}).get("root")
        if root and Path(root).resolve() == top:
            return p["name"]
    return None
