"""SPEC-0829's manual check: the real model on the labeled sample. Builds the invented repository
in a temporary directory, checks all 12 ideas through `suggest_check` and prints each verdict,
cost and the run's tools. Exit 1 when the bar is missed.

    uv run python tests/fixtures/queue_suggest/run_sample.py [--model sonnet]
"""
import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from nightwright.agentic import runner as R
from nightwright.agentic import suggest as S
from nightwright.agentic import suggest_check as C

HERE = Path(__file__).resolve().parent


def build_repo(dest: Path) -> Path:
    sample = json.loads((HERE / "sample.json").read_text(encoding="utf-8"))
    repo = dest / "repo"
    repo.mkdir(parents=True)

    def git(*args):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=sample",
                        "-c", "user.email=sample@example.invalid", "-c", "commit.gpgsign=false",
                        *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    for commit in sample["commits"]:
        for rel in commit["paths"]:
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(HERE / "repo" / rel, repo / rel)
            git("add", rel)
        git("commit", "-q", "-m", commit["subject"])
    return repo


def init_event(raw: Path) -> dict:
    for line in Path(raw).read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            return event
    return {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=S.DEFAULTS["model"])
    args = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="nw-suggest-sample-"))
    repo = build_repo(tmp)
    cfg = {"data_dir": str(tmp / "data"), "config_dir": str(tmp / "config")}
    settings = {**S.DEFAULTS, "model": args.model}
    base = C.Base("sample", repo, C.git.rev_parse(repo, "main"))
    cwd = C.checkout(cfg, base)
    matched, wrong, over, extra, total = 0, [], [], [], 0.0
    for idea in json.loads((HERE / "sample.json").read_text(encoding="utf-8"))["ideas"]:
        cand = {"key": idea["id"], "title": idea["title"], "summary": idea["summary"], "body": ""}
        req = C.request(cfg, settings, tmp / "data" / C.RUNS / idea["id"], cwd,
                        C.prompt_for(cand, C.commit_subjects(base)))
        result = R.select_runner(cfg, runner="claude").run(req)
        cost = result.cost_usd
        total += cost or 0.0
        init = init_event(req.run_dir / "stream.jsonl")
        tools, servers = init.get("tools"), init.get("mcp_servers")
        try:
            if result.timed_out or result.is_error or not result.verdict_ok:
                raise ValueError("the run failed")
            verdict = C.judge(result.verdict, base, None)["verdict"]
        except ValueError as e:
            verdict = f"invalid ({e})"
        matched += verdict == idea["expect"]
        if idea["expect"] == "already_built" and verdict in ("still_wanted", "partly_built"):
            wrong.append(idea["id"])
        if cost is None or cost > settings["call_usd"]:
            over.append(idea["id"])
        if tools is None or set(tools) - {*C.TOOLS, "StructuredOutput"} or servers:
            extra.append(f"{idea['id']}: tools {tools} mcp {servers}")
        print(f"{idea['id']:8} expected {idea['expect']:14} got {verdict:14} cost {cost} "
              f"tools {tools} mcp {servers}", flush=True)
    print(f"model {args.model}: matched {matched}/12, total ${total:.4f}; already built marked "
          f"wanted: {wrong}; over call_usd: {over}; extra tools: {extra}; runs in {tmp}")
    return 0 if matched >= 10 and not wrong and not over and not extra else 1


if __name__ == "__main__":
    sys.exit(main())
