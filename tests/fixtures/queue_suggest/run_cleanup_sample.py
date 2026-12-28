"""SPEC-0840's manual check: the real model on one labeled clean-up group. Builds the invented
repository of `run_sample.py` in a temporary directory, checks 6 invented leftovers on one file in
one call through `suggest_check` and `suggest_cleanup`, and prints each verdict, the cost and the
run's tools. Exit 1 when the bar is missed.

    uv run python tests/fixtures/queue_suggest/run_cleanup_sample.py [--model sonnet]
"""
import argparse
import sys
import tempfile
from pathlib import Path

from nightwright.agentic import runner as R
from nightwright.agentic import suggest as S
from nightwright.agentic import suggest_check as C
from nightwright.agentic import suggest_cleanup as CL

from run_sample import build_repo, init_event

FILE = "todo/cli.py"
SPEC = "SPEC-0001"                                  # the spec whose review raised the findings
# id -> (label, its findings: (title, detail, the files besides todo/cli.py))
MEMBERS = {
    "IDEA-1": ("already_built", [(
        "an empty title is accepted",
        "`todo add` saves a task whose title is empty or only spaces", "todo/store.py")]),
    "IDEA-2": ("already_built", [(
        "finished tasks cannot be listed alone",
        "`todo list` has no option that shows only the done tasks", "")]),
    "IDEA-3": ("still_wanted", [(
        "an unknown id ends in a traceback",
        "`todo done 99` lets the KeyError of mark_done reach the person", "todo/store.py")]),
    "IDEA-4": ("still_wanted", [(
        "a task cannot be removed",
        "there is no command that deletes a task added by mistake", "")]),
    "IDEA-5": ("partly_built", [
        ("export has no help", "`todo export` is added without a help text", ""),
        ("add has no help", "`todo add` is added without a help text", "")]),
    "IDEA-6": ("partly_built", [
        ("the list hides a task's state", "`todo list` does not show which tasks are done", ""),
        ("open tasks cannot be listed alone",
         "`todo list` has no option that shows only the unfinished tasks", "")]),
}


def member(n: int, iid: str, findings: list) -> dict:
    lines = [f"- [ ] nwfu:{n:06x}{k:06x} minor correctness/x: {title} — {detail} "
             f"(files: {', '.join(f for f in (FILE, other) if f)})"
             for k, (title, detail, other) in enumerate(findings)]
    heading = (f"nwfug:{SPEC}-{n} [{SPEC}] review follow-ups ({len(lines)} "
               f"finding{'' if len(lines) == 1 else 's'})")
    summary = "\n".join(lines)
    return {"id": iid, "project": "sample", "heading": heading, "summary": summary,
            "specs": CL.heading_specs(heading), "paths": CL.finding_paths(summary),
            "priority": None, "created": f"2026-01-{n:02d}"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=S.DEFAULTS["model"])
    args = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="nw-cleanup-sample-"))
    repo = build_repo(tmp)
    cfg = {"data_dir": str(tmp / "data"), "config_dir": str(tmp / "config")}
    settings = {**S.DEFAULTS, "model": args.model}
    base = C.Base("sample", repo, C.git.rev_parse(repo, "main"))
    cwd = C.checkout(cfg, base)
    (cand,) = CL.candidates([member(n, iid, findings)
                             for n, (iid, (_, findings)) in enumerate(MEMBERS.items(), 1)])
    assert cand["path"] == FILE and len(cand["members"]) == len(MEMBERS)
    req = C.request(cfg, settings, tmp / "data" / C.RUNS / "group", cwd,
                    CL.prompt_for(cand, C.commit_subjects(base)), CL.ANSWER)
    result = R.select_runner(cfg, runner="claude").run(req)
    cost = result.cost_usd
    init = init_event(req.run_dir / "stream.jsonl")
    tools, servers = init.get("tools"), init.get("mcp_servers")
    if result.timed_out or result.is_error or not result.verdict_ok:
        print(f"the run failed, cost {cost}; run in {req.run_dir}")
        return 1
    answer = CL.judge(result.verdict, base, cand["members"])
    matched, wrong = 0, []
    for row in answer["members"]:
        expect = MEMBERS[row["id"]][0]
        matched += row["verdict"] == expect
        if expect == "already_built" and row["verdict"] in CL.WANTED:
            wrong.append(row["id"])
        print(f"{row['id']}  expected {expect:14} got {row['verdict']:14} "
              f"built_by {row['built_by']}  {row['evidence']}")
    over = cost is None or cost > settings["call_usd"]
    extra = tools is None or set(tools) - {*C.TOOLS, "StructuredOutput"} or servers
    print(f"model {args.model}: matched {matched}/6, group {answer['verdict']}, size "
          f"{answer['size']}, cost ${cost}; already built marked wanted: {wrong}; over call_usd: "
          f"{over}; tools {tools} mcp {servers}; run in {req.run_dir}")
    return 0 if matched >= 5 and not wrong and not over and not extra else 1


if __name__ == "__main__":
    sys.exit(main())
