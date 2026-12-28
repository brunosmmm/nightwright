"""Shared set-up of the SPEC-0829 work suggestion tests: a repository, a config and ideas."""
import datetime as dt

from nightwright import explore as EX
from nightwright import org_write as OW
from nightwright.agentic import suggest as S

from test_agentic_e2e import _git, _write, make_cfg, make_repo, script

PROJECT = "Meta-Tools"


def now():
    return dt.datetime.now().astimezone()


def make_env(tmp_path, entries=()):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, list(entries)))
    cfg["org_idea_keywords"] = ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "DROPPED",
                                "DONE", "RESEARCHED"]
    cfg["agentic"]["suggest"] = {"projects": {PROJECT: "on"}}
    return repo, cfg


def spec(repo, num, *, status="accepted", extra="", body="", commit=True):
    path = _write(repo, f"docs/specs/{num}-s{num}.md",
                  f"---\nid: SPEC-{num}\ntitle: \"Spec {num}\"\nstatus: {status}\n"
                  f"created: 2026-10-01\n{extra}---\n\n## Decision\n\nDo it.\n{body}")
    if commit:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", f"spec {num}")
    return path


def idea(cfg, title, *, summary="", **kw):
    kw.setdefault("project", "Meta-Tools")      # SPEC-0849: a project-less idea is not suggested
    ref = OW.add_idea(cfg, title, **kw)[2]
    if summary:
        EX.set_summary(cfg, ref, summary)
    return ref


def candidates(cfg):
    return {c["key"]: c for c in S.candidates(cfg, S.settings_for(cfg)[0], now())}


def answer(verdict="still_wanted", *, built_by=(), files=(), size="s", evidence="seen", **entry):
    return {"persona": "backlog-checker", "cost_usd": 0.1, **entry,
            "verdict": {"verdict": verdict, "evidence": evidence, "built_by": list(built_by),
                        "files": list(files), "size": size}}
