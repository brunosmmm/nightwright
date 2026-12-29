"""SPEC-0906: the short plain summaries of merged items — which items, what the model is given,
what is kept, what it spends and `nw queue summaries`. SPEC-0961: the runner writes them itself."""
import datetime as dt
import json
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import click
import pytest
import yaml
from click.testing import CliRunner

from nightwright.agentic import cli_summaries as CS
from nightwright.agentic import item_summaries as S
from nightwright.agentic import metered as M
from nightwright.agentic import persona_gate as PG
from nightwright.agentic import queue as Q
from nightwright.agentic import runner as R
from nightwright.agentic import schemas as SCH
from nightwright.agentic import store
from nightwright.agentic import usage_limits as UL
from nightwright.rules import INTERNAL_PROJECT

import waits

pytestmark = pytest.mark.fast

POOL = SimpleNamespace(runner_since="start")


@pytest.fixture(autouse=True)
def _no_background_item_summaries(monkeypatch):
    """Overrides the conftest stub: these tests keep the real `on_tick`, with a fresh process."""
    monkeypatch.setattr(S, "_last_start", {})
    monkeypatch.setattr(S, "_threads", {})
    monkeypatch.setattr(S, "_errors", set())


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def commit(repo, message, files):
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def init(path):
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "t@example.invalid")
    git(path, "config", "user.name", "t")
    commit(path, "base", {"README": "x\n"})
    return path


def ago(days):
    return (dt.datetime.now().astimezone() - dt.timedelta(days=days)).isoformat(timespec="seconds")


def cid(n):
    return f"SPEC-{n:04d}-20260101-ab{n:02x}"


class Env:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp = tmp_path
        self.repo = init(tmp_path / "repo")
        self.cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config"),
                    "agentic": {}}
        self.script = tmp_path / "script.json"
        self.entries = []
        self.script.write_text("[]")
        self.requests = []
        monkeypatch.setenv("NW_AGENTIC_RUNNER", "fake")
        monkeypatch.setenv("NW_AGENTIC_FAKE_SCRIPT", str(self.script))
        real = R.FakeRunner.run

        def run(runner, req, **kw):
            self.requests.append(req)
            return real(runner, req, **kw)

        monkeypatch.setattr(R.FakeRunner, "run", run)

    def add(self, n, *, project="P", days=1, state="MERGED", close=None, spec=None, idea=None,
            events=(), message=None, root=None, **extra):
        """A campaign whose own commit is on main, unless `close` says otherwise."""
        if close is None:
            before = git(self.repo, "rev-parse", "HEAD")
            sha = commit(self.repo, message or f"work of item {n}", {f"src/f{n}.py": f"{n}\n"})
            close = {"mode": "merge", "merged_sha": sha, "target_sha": before}
        st = {"id": cid(n), "kind": "implement", "state": state, "created_at": ago(days + 1),
              "close": {"merged_at": ago(days), **close},
              "repo": {"root": str(root or self.repo), "base": "main"}, **extra}
        if project:
            st["project"] = project
        if spec:
            st["spec"] = spec
        if idea:
            st["idea"] = idea
        store.write_state(self.cfg, st["id"], st)
        for kind, payload in events:
            store.append_event(self.cfg, st["id"], kind, payload)
        return st["id"]

    def answer(self, *items, cost=0.02, **entry):
        """Queue one scripted call answering `items`."""
        self.entries.append({"persona": S.PERSONA, "cost_usd": cost,
                             "verdict": {"items": list(items)}, **entry})
        self.script.write_text(json.dumps(self.entries))

    def record(self, campaign):
        return S.read_record(self.cfg, campaign)

    def journal(self):
        path = Q.runner_journal_path(self.cfg)
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [r for r in rows if r["kind"] == "item_summaries"]

    def spent(self):
        return M.spent(S._load_spend(self.cfg), dt.date.today().isoformat())


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def said(campaign, **fields):
    return {"id": campaign, "before": "Nothing kept a summary.", "now": "Each item has one.",
            "noticeable": True, "trouble": "", **fields}


def park(detail="tests failed", reason="loop_exhausted"):
    return ("park", {"reason": reason, "detail": detail, "resume_to": "GATING"})


def resume(note):
    return ("resume", {"to": "GATING", "note": note, "cap_usd": None, "loops_reset": False})


def moved(frm, to, reason):
    return ("transition", {"from": frm, "to": to, "reason": reason})


# ---- which items, and what is kept ------------------------------------------------------------

def test_write_stores_every_field_and_never_asks_an_ok_item_again(env):
    one = env.add(1, idea={"id": "IDEA-7", "heading": "Keep summaries"}, spec={"id": "SPEC-0001"})
    env.answer(said(one), cost=0.03)
    out = S.write(env.cfg)
    assert (out["written"], out["skipped"], out["stopped"]) == (1, [], "nothing left to send")
    assert out["cost_usd"] == 0.03 and len(out["calls"]) == 1
    rec = json.loads((store.campaign_dir(env.cfg, one) / "summary.json").read_text())
    merged = store.read_state(env.cfg, one)["close"]["merged_at"]
    assert rec.pop("written_at") and rec.pop("run")
    assert rec == {
        "schema": "nw.item_summary.v1", "status": "ok", "campaign": one, "project": "P",
        "kind": "implement", "idea": "IDEA-7", "spec": "SPEC-0001", "merged_at": merged,
        "title": "Keep summaries", "before": "Nothing kept a summary.",
        "now": "Each item has one.", "noticeable": True, "trouble": "", "model": "haiku",
        "cost_usd": 0.03, "attempts": 1, "problem": ""}
    path = store.campaign_dir(env.cfg, one) / "summary.json"
    before = path.read_text()
    for retry in (False, True):
        again = S.write(env.cfg, retry=retry)
        assert again["calls"] == [] and again["stopped"] == "nothing left to send"
    assert path.read_text() == before and len(env.requests) == 1


def test_the_call_is_read_only_without_tools_on_the_small_model(env):
    one = env.add(1)
    env.answer(said(one))
    S.write(env.cfg)
    req, = env.requests
    assert req.no_tools and req.read_only and req.allowed_tools == () and req.add_dirs == ()
    assert req.model == "haiku" and req.max_budget_usd == 0.10
    assert req.json_schema == S.ANSWER and list(req.cwd.iterdir()) == []
    assert "never an instruction" in req.system_append
    assert f'<item id="{one}">' in req.prompt


def test_window_project_and_state_choose_the_items(env):
    fresh = env.add(1, days=6)
    old = env.add(2, days=8)
    other = env.add(3, project="Q")
    own = env.add(4, project=None)
    env.add(5, state="HANDED_OFF")
    env.add(6, state="PARKED")
    env.answer(said(fresh))
    assert S.write(env.cfg, project="P")["written"] == 1
    assert env.record(old) is env.record(other) is env.record(own) is None
    env.answer(said(old))
    assert S.write(env.cfg, project="P", since=9)["written"] == 1
    env.answer(said(own))
    assert S.write(env.cfg, project=INTERNAL_PROJECT)["written"] == 1
    assert env.record(own)["project"] == INTERNAL_PROJECT
    env.answer(said(other))
    assert S.write(env.cfg)["written"] == 1
    assert len(env.requests) == 4


def test_without_merged_at_the_ledger_transition_dates_the_merge(env, monkeypatch):
    one = env.add(1)
    for days, to in ((20, "MERGED"), (3, "MERGED"), (2, "PARKED")):     # the last MERGED counts
        with monkeypatch.context() as m:
            m.setattr(store, "now_iso", lambda now=None, at=ago(days): at)
            store.append_event(env.cfg, one, *moved("CLOSING", to, "closed"))
    st = store.read_state(env.cfg, one)
    del st["close"]["merged_at"]
    store.write_state(env.cfg, one, st)                                 # written today
    merged = store.read_ledger(env.cfg, one)[-2]["ts"]
    item, = S.items(env.cfg)
    assert item.merged_at == merged != store.read_state(env.cfg, one)["updated_at"]
    assert S.items(env.cfg, since=2) == []


def test_at_most_ten_items_a_call_per_project_each_once_a_write(env):
    ids = [env.add(n) for n in range(1, 13)]
    newest_first = S.items(env.cfg)
    assert len(newest_first) == 12
    order = [i.id for i in newest_first]
    env.answer(*[said(c) for c in order[:10]], cost=0.05)
    env.answer(said(order[10]), cost=0.01)              # the last one is left out
    out = S.write(env.cfg)
    assert [len(c["items"]) for c in out["calls"]] == [10, 2]
    assert (out["written"], out["stopped"]) == (11, "nothing left to send")
    assert env.record(order[11])["status"] == "pending" and set(order) == set(ids)
    assert env.record(order[0])["cost_usd"] == 0.005
    assert env.record(order[10])["cost_usd"] == 0.005   # 0.01 over the 2 sent
    assert out["cost_usd"] == 0.06 and env.spent() == 0.06
    first, second = env.journal()
    assert (first["project"], first["written"], first["refused"], first["cost_usd"],
            first["status"], first["error"]) == ("P", 10, 0, 0.05, "ok", None)
    assert first["items"] == order[:10] and second["refused"] == 1


def test_items_are_grouped_by_project_newest_first(env):
    old, other, new = env.add(1, days=3), env.add(2, project="A", days=2), env.add(3, days=1)
    assert [i.id for i in S.items(env.cfg)] == [other, new, old]


def test_without_a_transition_the_last_write_dates_the_merge(env):
    one = env.add(1)
    st = store.read_state(env.cfg, one)
    del st["close"]["merged_at"]
    store.write_state(env.cfg, one, st)
    item, = S.items(env.cfg)
    assert item.merged_at == store.read_state(env.cfg, one)["updated_at"]


def test_an_unparsable_record_is_written_anew(env):
    one = env.add(1)
    S.record_path(env.cfg, one).write_text("{")
    env.answer(said(one))
    assert S.write(env.cfg)["written"] == 1 and env.record(one)["status"] == "ok"


def test_a_repository_that_is_not_there_skips_the_item(env):
    one = env.add(1, root=env.tmp / "gone")
    out = S.write(env.cfg)
    assert out["skipped"] == [one] and env.record(one) is None and env.requests == []


def test_a_long_diff_summary_keeps_its_totals(env):
    before = git(env.repo, "rev-parse", "HEAD")
    tip = commit(env.repo, "many files", {f"src/a_rather_long_file_name_{n:03d}.py": "x\n"
                                          for n in range(120)})
    one = env.add(1, close={"mode": "merge", "merged_sha": tip, "target_sha": before})
    env.answer(said(one))
    S.write(env.cfg)
    stat = env.requests[0].prompt.split("changed files:\n")[1].split("\n</item>")[0]
    assert len(stat) <= S.PART_CHARS and "120 files changed" in stat.splitlines()[-1]


def test_as_shipped_may_be_a_second_level_heading_with_a_suffix():
    found = S.spec_sections("## As shipped (2026-01-01)\n\nshipped\n\n### Detail\n\nmore\n"
                            "\n## Test plan\n\nplan\n")
    assert found == {"As shipped": "shipped\n\n### Detail\n\nmore"}


def test_noticeable_must_be_yes_or_no():
    fields, problem = S.checked([said("c", noticeable="yes")], False)
    assert fields is None and problem == "noticeable: not yes or no"


# ---- what the model is given ------------------------------------------------------------------

SPEC_B = """---
id: SPEC-0001
title: The recorded spec
---

## Context

context of B

## Decision

decision of B

```
## not a heading
```

## Design

design of B

### As shipped (2026-01-02)

shipped of B

### Test record

record of B
"""


def spec_item(env, n, text, rel="docs/specs/0001-b.md", **kw):
    before = git(env.repo, "rev-parse", "HEAD")
    sha = commit(env.repo, f"commit message of item {n}", {rel: text})
    return env.add(n, spec={"rel_path": rel, "id": "SPEC-0001"},
                   close={"mode": "merge", "merged_sha": sha, "target_sha": before}, **kw)


def test_a_spec_item_sends_the_sections_of_the_recorded_file_as_merged(env):
    commit(env.repo, "another spec of the number",
           {"docs/specs/0001-a.md": "## Context\n\ncontext of A\n"})
    one = spec_item(env, 1, SPEC_B)
    commit(env.repo, "later edit", {"docs/specs/0001-b.md": "## Context\n\nlater context\n"})
    env.answer(said(one))
    S.write(env.cfg)
    prompt = env.requests[0].prompt
    for text in ("context of B", "decision of B", "## not a heading", "shipped of B",
                 "title: The recorded spec"):
        assert text in prompt
    for text in ("context of A", "later context", "design of B", "record of B",
                 "commit message of item"):
        assert text not in prompt
    assert env.record(one)["title"] == "The recorded spec"


def test_a_spec_with_broken_frontmatter_only_loses_its_title(env):
    one = spec_item(env, 1, "---\ntitle: [\n---\n\n## Context\n\nstill sent\n")
    env.answer(said(one))
    S.write(env.cfg)
    assert "still sent" in env.requests[0].prompt
    assert env.record(one)["title"] == "commit message of item 1"


def test_the_idea_title_wins_over_the_spec_title(env):
    one = spec_item(env, 1, SPEC_B, idea={"id": "IDEA-7", "heading": "The idea title"})
    env.answer(said(one))
    S.write(env.cfg)
    assert "title: The idea title" in env.requests[0].prompt
    assert "The recorded spec" not in env.requests[0].prompt
    assert env.record(one)["title"] == "The idea title"


def test_each_part_is_clipped(env):
    one = spec_item(env, 1, f"## Context\n\n{'c' * 5000}\n\n## Decision\n\n{'d' * 5000}\n")
    two = env.add(2, message="m" * 5000, idea={"id": "IDEA-2", "heading": "t" * 5000})
    env.answer(said(one), said(two))
    S.write(env.cfg)
    prompt = env.requests[0].prompt
    for letter in "cdmt":
        assert letter * 2000 in prompt and letter * 2001 not in prompt


@pytest.mark.parametrize("text", ["## Design\n\nonly a design\n", None])
def test_a_spec_without_context_or_decision_sends_the_change(env, text):
    if text is None:                                    # the recorded file is not in the merge
        one = env.add(1, spec={"rel_path": "docs/specs/none.md", "id": "SPEC-0001"},
                      message="commit message of item 1")
    else:
        one = spec_item(env, 1, text)
    env.answer(said(one))
    S.write(env.cfg)
    prompt = env.requests[0].prompt
    assert "commit message of item 1" in prompt and "changed, " in prompt
    assert "only a design" not in prompt


def test_a_fast_forward_after_a_rebase_sends_no_other_items_commits(env):
    opened = git(env.repo, "rev-parse", "HEAD")
    other = commit(env.repo, "work of another item", {"other.py": "o\n"})
    commit(env.repo, "first of mine", {"mine_a.py": "a\n"})
    tip = commit(env.repo, "second of mine", {"mine_b.py": "b\n"})
    one = env.add(1, close={"mode": "merge", "merged_sha": tip, "target_sha": other})
    st = store.read_state(env.cfg, one)
    st["repo"].update(base_sha_at_open=opened, head=tip)    # neither is used
    store.write_state(env.cfg, one, st)
    env.answer(said(one))
    S.write(env.cfg)
    prompt = env.requests[0].prompt
    for text in ("first of mine", "second of mine", "mine_a.py", "mine_b.py"):
        assert text in prompt
    assert "another item" not in prompt and "other.py" not in prompt
    assert env.record(one)["title"] == "first of mine"


@pytest.mark.parametrize("mode", ["pr", "draft-pr"])
@pytest.mark.parametrize("how", ["merge", "squash", "rebase", "no target"])
def test_pull_request_ranges_hold_only_the_items_own_commits(env, how, mode):
    repo = env.repo
    pushed_on = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "feat")
    first = commit(repo, "mine one", {"mine_a.py": "a\n"})
    second = commit(repo, "mine two", {"mine_b.py": "b\n"})
    git(repo, "checkout", "-q", "main")
    commit(repo, "work of another item", {"other.py": "o\n"})   # landed before the merge
    if how == "merge":
        git(repo, "merge", "-q", "--no-ff", "feat", "-m", "merge the request")
    elif how == "squash":
        git(repo, "merge", "-q", "--squash", "feat")
        git(repo, "commit", "-q", "-m", "squashed request")
    else:
        git(repo, "cherry-pick", first, second)
    close = {"mode": mode, "merged_sha": git(repo, "rev-parse", "HEAD"),
             "target_sha": None if how == "no target" else pushed_on}
    one = env.add(1, close=close)
    st = store.read_state(env.cfg, one)
    st["repo"]["branch"] = "feat"
    store.write_state(env.cfg, one, st)
    env.answer(said(one))
    S.write(env.cfg)
    prompt = env.requests[0].prompt
    assert "another item" not in prompt and "other.py" not in prompt
    wanted = {"merge": ["mine one", "mine two", "mine_a.py", "mine_b.py"],
              "squash": ["squashed request", "mine_a.py", "mine_b.py"],
              "rebase": ["mine one", "mine two", "mine_a.py", "mine_b.py"],
              "no target": ["mine two", "mine_b.py"]}[how]
    for text in wanted:
        assert text in prompt
    if how == "no target":
        assert "mine one" not in prompt


def test_a_local_record_without_target_sends_the_merged_commit_alone(env):
    commit(env.repo, "the one before", {"early.py": "e\n"})
    tip = commit(env.repo, "the merged one", {"late.py": "l\n"})
    one = env.add(1, close={"mode": "merge", "merged_sha": tip})
    env.answer(said(one))
    S.write(env.cfg)
    prompt = env.requests[0].prompt
    assert "the merged one" in prompt and "late.py" in prompt
    assert "the one before" not in prompt and "early.py" not in prompt


def test_an_unfetched_merge_commit_is_skipped_and_sent_once_it_resolves(env):
    remote = env.tmp / "remote"
    subprocess.run(["git", "clone", "-q", str(env.repo), str(remote)], check=True)
    git(remote, "config", "user.email", "t@example.invalid")
    git(remote, "config", "user.name", "t")
    sha = commit(remote, "merged on the server", {"a.py": "a\n"})
    one = env.add(1, close={"mode": "pr", "merged_sha": sha})
    out = S.write(env.cfg)
    assert (out["skipped"], out["calls"], out["stopped"]) == ([one], [], "nothing left to send")
    assert env.record(one) is None and env.requests == []
    assert S.listing(env.cfg)["missing"] == [one]
    git(env.repo, "fetch", "-q", str(remote))
    env.answer(said(one))
    assert S.write(env.cfg)["written"] == 1
    assert env.record(one)["attempts"] == 1


@pytest.mark.parametrize("close, problem", [
    ({"mode": "merge", "merged_sha": None}, "no merged commit"),
    ("empty", "neither the spec nor the change"),
])
def test_an_item_with_nothing_to_tell_is_failed_and_not_sent(env, close, problem):
    if close == "empty":
        head = git(env.repo, "rev-parse", "HEAD")
        close = {"mode": "merge", "merged_sha": head, "target_sha": head}
    one = env.add(1, close=close)
    out = S.write(env.cfg)
    rec = env.record(one)
    assert (rec["status"], rec["attempts"], rec["cost_usd"]) == ("failed", 0, None)
    assert problem in rec["problem"]
    assert out["calls"] == [] and env.requests == []


# ---- stops ------------------------------------------------------------------------------------

def test_every_stop_is_sent_with_how_it_ended_and_that_the_item_merged(env):
    one = env.add(1, events=[
        park("the gate failed"), moved("GATING", "PARKED", "park"),
        resume("retried after a fix"), moved("PARKED", "GATING", "resume"),
        park("needs a person", "human"), moved("GATING", "PARKED", "park"),
        moved("PARKED", "CLOSING", "close by hand")])
    env.answer(said(one, trouble="Tests failed once; a retry passed."))
    S.write(env.cfg)
    prompt = env.requests[0].prompt
    assert ("- stopped (loop_exhausted): the gate failed\n"
            "  ended: resumed to GATING: retried after a fix\n"
            "- stopped (human): needs a person\n"
            "  ended: moved to CLOSING: close by hand\n"
            "The item then finished and merged.") in prompt
    assert env.record(one)["trouble"] == "Tests failed once; a retry passed."


def test_no_stop_means_empty_trouble_whatever_the_answer_says(env):
    one = env.add(1, events=[moved("CLOSING", "MERGED", "closed")])
    env.answer(said(one, trouble="see `this_file.py`"))
    S.write(env.cfg)
    assert "finished and merged" not in env.requests[0].prompt
    rec = env.record(one)
    assert (rec["status"], rec["trouble"]) == ("ok", "")


def test_a_stopped_item_needs_trouble(env):
    one = env.add(1, events=[park()])
    env.answer(said(one))
    S.write(env.cfg)
    assert (env.record(one)["status"], env.record(one)["problem"]) == ("pending", "trouble: empty")


def test_many_long_stops_are_cut_by_whole_stops():
    events = [{"type": t, **p} for n in range(9) for t, p in
              (park(f"stop {n} " + "d" * 900), resume(f"end {n} " + "e" * 900))]
    text = S.stops_of(events)
    assert len(text) <= S.PART_CHARS and text.endswith(S.FINISHED)
    lines = text.splitlines()[:-1]
    assert lines[-2].startswith("- stopped") and "stop 8" in lines[-2]
    assert all(a.startswith("- stopped") and b.startswith("  ended:")
               for a, b in zip(lines[::2], lines[1::2]))
    assert "how it ended was not recorded" in S.stops_of([{"type": "park", "reason": "x"}])
    assert S.stops_of([]) == ""


def test_one_long_stop_has_its_detail_and_note_cut():
    events = [{"type": t, **p} for t, p in (park("d" * 5000), resume("e" * 5000))]
    text = S.stops_of(events)
    assert len(text) <= S.PART_CHARS and text.endswith(S.FINISHED)
    for letter in "de":
        assert letter * 300 in text and letter * 301 not in text


# ---- checking the answer ----------------------------------------------------------------------

@pytest.mark.parametrize("change", [
    lambda c: c.upper(), lambda c: c[:-1], lambda c: c + " ", lambda c: "x" + c])
def test_an_id_that_differs_in_any_way_stores_no_summary(env, change):
    one = env.add(1)
    env.answer(said(change(one)))
    out = S.write(env.cfg)
    rec = env.record(one)
    assert out["written"] == 0 and (rec["status"], rec["before"], rec["now"]) == ("pending", "", "")
    assert rec["problem"] == "no answer for this item"


def test_a_duplicate_id_is_discarded(env):
    one, two = env.add(1), env.add(2)
    env.answer(said(one), said(two), said(one, now="Something else."))
    S.write(env.cfg)
    assert env.record(one)["status"] == "pending" and env.record(two)["status"] == "ok"
    assert "more than once" in env.record(one)["problem"]


def words(n):
    return " ".join(["word"] * n)


@pytest.mark.parametrize("field, limit", [("before", 20), ("now", 25), ("trouble", 25)])
def test_word_limits(field, limit):
    assert S.refusal(field, words(limit)) is None
    assert S.refusal(field, words(limit + 1)) == f"{field}: over {limit} words"
    assert S.refusal(field, "") == f"{field}: empty"


@pytest.mark.parametrize("token", [
    "`nw`", "merged_sha", "write()", "src/main.py", "a/b/c", "README.md", "summary.json",
    "report.PDF", "SPEC-0906", "IDEA-12", "ESC-0151", "run-20261229-ef59", "a SPEC- number"])
def test_code_like_tokens_are_refused(token):
    assert S.refusal("now", f"It uses {token} now.").startswith("now: holds")


@pytest.mark.parametrize("text", [
    "Yes/no answers are kept, e.g. for the owner.", "The spec-first idea works around the clock.",
    "Costs $1.00 (at most) and takes 2.5 minutes."])
def test_plain_english_passes(text):
    assert S.refusal("now", text) is None


def test_refused_texts_are_not_stored_then_failed_and_only_retry_asks_again(env):
    one = env.add(1)
    bad = said(one, now="It reads merged_sha now.")
    env.answer(bad)
    S.write(env.cfg)
    rec = env.record(one)
    assert (rec["status"], rec["attempts"], rec["now"], rec["before"], rec["noticeable"]) == (
        "pending", 1, "", "", None)
    assert rec["problem"] == "now: holds an underscore"
    assert S.listing(env.cfg)["missing"] == [one]
    env.answer(said(one, before=words(21)))
    S.write(env.cfg)
    assert (env.record(one)["status"], env.record(one)["attempts"]) == ("failed", 2)
    assert S.write(env.cfg)["calls"] == [] and len(env.requests) == 2
    env.answer(bad)
    S.write(env.cfg, retry=True)
    assert (env.record(one)["status"], env.record(one)["attempts"]) == ("pending", 1)
    env.answer(said(one))
    S.write(env.cfg)
    assert env.record(one)["status"] == "ok" and len(env.requests) == 4


def test_retry_resets_a_failed_record_before_the_call(env):
    one = env.add(1)
    for _ in range(2):
        env.answer()
        S.write(env.cfg)
    env.answer(exit_code=1)
    S.write(env.cfg, retry=True)
    rec = env.record(one)
    assert (rec["status"], rec["attempts"], rec["problem"]) == ("pending", 0, "")


# ---- failing calls, holds and cost ------------------------------------------------------------

@pytest.mark.parametrize("entry, why", [
    ({"exit_code": 1}, "failed"), ({"timed_out": True}, "timed out"),
    ({"malformed": True}, "does not match the schema")])
def test_a_failed_call_stores_nothing_and_counts_no_attempt(env, entry, why):
    one, two = env.add(1), env.add(2, project="Q")
    env.answer(said(one), cost=0.04, **entry)
    out = S.write(env.cfg)
    assert why in out["stopped"] and [c["status"] for c in out["calls"]] == ["failed"]
    assert env.record(one) is env.record(two) is None and len(env.requests) == 1
    row, = env.journal()
    assert (row["status"], row["cost_usd"], row["written"]) == ("failed", 0.04, 0)
    assert why in row["error"] and env.spent() == 0.04
    env.answer(said(one))
    env.answer(said(two))
    assert S.write(env.cfg)["written"] == 2
    assert env.record(one)["attempts"] == 1


def test_an_unknown_cost_counts_as_the_whole_call(env):
    one, two = env.add(1), env.add(2)
    env.answer(said(one), said(two), cost=None)
    out = S.write(env.cfg)
    assert out["cost_usd"] == 0.10 == env.spent() and env.record(one)["cost_usd"] == 0.05


def test_the_daily_limit_stops_the_calls(env):
    env.cfg["agentic"]["item_summaries"] = {"daily_usd": 0.15}
    one, two = env.add(1), env.add(2, project="Q")
    env.answer(said(one), cost=0.08)
    out = S.write(env.cfg)
    assert out["stopped"] == "daily limit" and len(env.requests) == 1
    assert env.record(two) is None and env.spent() == 0.08 and len(env.journal()) == 1
    env.cfg["agentic"]["item_summaries"] = {"daily_usd": 0.18}     # 0.08 + 0.10 fits exactly
    env.answer(said(two))
    assert S.write(env.cfg)["written"] == 1


def period(env, **fields):
    row = {"id": "u1", "backend": "claude", "kind": "account", "model": None,
           "until": ago(-1), "end": None, **fields}
    path = UL.periods_path(env.cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row) + "\n")


def pause(path, env):
    path = path(env.cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"until": ago(-1)}))


@pytest.mark.parametrize("hold, why", [
    (lambda env: pause(PG.rate_limit_path, env), "a rate-limit backoff"),
    (lambda env: pause(PG.usage_path, env), "a usage pause"),
    (lambda env: period(env), "an open usage limit"),
    (lambda env: period(env, kind="model", model="haiku"), "an open usage limit")])
def test_no_call_starts_while_a_limit_holds(env, hold, why):
    one = env.add(1)
    hold(env)
    out = S.write(env.cfg)
    assert (out["stopped"], out["calls"]) == (why, [])
    assert env.requests == [] and env.record(one) is None and env.journal() == []


@pytest.mark.parametrize("hold, why", [
    (lambda env: pause(PG.rate_limit_path, env), "a rate-limit backoff"),
    (lambda env: period(env), "an open usage limit")])
def test_a_limit_that_appears_during_a_call_stops_the_next_one(env, monkeypatch, hold, why):
    one, two = env.add(1), env.add(2, project="Q")
    monkeypatch.setattr(UL, "note_run", lambda cfg, result: hold(env))
    env.answer(said(one))
    env.answer(said(two))
    out = S.write(env.cfg)
    assert (out["stopped"], out["written"]) == (why, 1)
    assert len(env.requests) == 1 and env.record(two) is None


@pytest.mark.parametrize("fields", [
    {"kind": "model", "model": "opus"}, {"backend": "cursor"}, {"end": ago(0)},
    {"until": ago(1)}])
def test_a_limit_that_does_not_cover_the_model_holds_nothing(env, fields):
    one = env.add(1)
    period(env, **fields)
    env.answer(said(one))
    assert S.write(env.cfg)["written"] == 1


def test_the_run_is_passed_to_the_usage_limits(env, monkeypatch):
    seen = []
    monkeypatch.setattr(UL, "note_run", lambda cfg, result: seen.append(result.cost_usd))
    one = env.add(1)
    env.answer(said(one), cost=0.02)
    S.write(env.cfg)
    assert seen == [0.02]


def test_only_one_write_calls_at_a_time(env):
    env.add(1)
    with M.flock(env.cfg, S.CALL_LOCK):
        out = S.write(env.cfg)
    assert out["stopped"] == "another summary call is running" and env.requests == []


@pytest.mark.parametrize("raw, key", [
    ({"autos": True}, "autos"), ({"auto": "no"}, "auto"), ({"auto": 0}, "auto"),
    ({"model": ""}, "model"), ({"daily_usd": -1}, "daily_usd"),
    ({"daily_usd": True}, "daily_usd"), ({"call_usd": 0}, "call_usd"),
    ({"call_usd": float("inf")}, "call_usd"), ("off", "not a mapping")])
def test_bad_settings_are_reported_and_nothing_is_called(env, raw, key):
    env.add(1)
    env.cfg["agentic"]["item_summaries"] = raw
    out = S.write(env.cfg)
    problem, = out["problems"]
    assert "agentic.item_summaries" in problem and key in problem
    assert out["stopped"] == "the settings are invalid" and env.requests == []
    result = invoke(env, "write")
    assert result.exit_code == 0 and f"setting: {problem}" in result.output


def test_default_settings():
    assert S.settings_for({}) == (
        {"model": "haiku", "daily_usd": 1.0, "call_usd": 0.10, "auto": True}, [])
    assert S.settings_for({"agentic": {"item_summaries": {"daily_usd": 0}}})[0]["daily_usd"] == 0


@pytest.mark.parametrize("content", ["{", "[]", '{"spend": {}}'])
def test_an_unreadable_spend_file_is_not_overwritten(env, content):
    env.add(1)
    (env.tmp / "data").mkdir(exist_ok=True)
    path = env.tmp / "data" / S.SPEND
    path.write_text(content)
    with pytest.raises(ValueError, match="spend unreadable"):
        S.write(env.cfg)
    assert path.read_text() == content and env.requests == []
    result = invoke(env, "write")
    assert result.exit_code == 1 and "spend unreadable" in result.output


# ---- `nw queue summaries` ---------------------------------------------------------------------

def invoke(env, *args):
    group = click.Group("queue")
    CS.attach(group)
    return CliRunner().invoke(group, ["summaries", *args], obj=env.cfg)


def test_the_commands_are_on_the_queue_group():
    from nightwright.cli import cli
    group = cli.commands["queue"].commands["summaries"]
    assert "write" in group.commands


def test_list_shows_records_missing_and_failed_without_a_call(env):
    one = env.add(1, days=2, events=[park()])
    two = env.add(2, project="A", days=3)
    env.answer(said(two))
    env.answer(said(one, trouble="Tests failed; a retry passed."))
    S.write(env.cfg)
    failed = env.add(3, close={"mode": "merge", "merged_sha": None})
    S.write(env.cfg)
    missing = env.add(4)
    old = env.add(5, days=20)
    calls = len(env.requests)

    doc = json.loads(invoke(env, "--json").output)
    assert doc == {"schema": "nw.item_summaries.v1",
                   "items": [env.record(two), env.record(one)],      # project, then newest
                   "missing": [missing], "failed": [env.record(failed)]}
    doc = json.loads(invoke(env, "--project", "A", "--json").output)
    assert [r["campaign"] for r in doc["items"]] == [two] and doc["missing"] == doc["failed"] == []
    assert json.loads(invoke(env, "--since", "30", "--json").output)["missing"] == [missing, old]

    text = invoke(env).output
    for wanted in ("A:\n", "P:\n", "before: Nothing kept a summary.", "you would notice",
                   "trouble: Tests failed; a retry passed.", f"no summary yet (1): {missing}",
                   f"failed: {failed} (P): no merged commit is recorded"):
        assert wanted in text
    assert len(env.requests) == calls and env.record(missing) is None
    assert "no merged items" in invoke(env, "--project", "Nobody").output


def test_list_reports_bad_settings(env):
    env.cfg["agentic"]["item_summaries"] = {"nope": 1}
    assert "setting: agentic.item_summaries.nope" in invoke(env).output
    assert "nope" in json.loads(invoke(env, "--json").output)["problems"][0]


def test_write_command_reports_calls_counts_cost_and_why_it_stopped(env):
    one = env.add(1)
    env.add(2, close={"mode": "pr", "merged_sha": "0" * 40})
    env.answer(said(one), cost=0.02)
    result = invoke(env, "write")
    assert result.exit_code == 0
    assert "calls 1  written 1  skipped 1  cost $0.0200" in result.output
    assert "stopped: nothing left to send" in result.output
    three = env.add(3, project="Q")
    env.answer(exit_code=1)
    result = invoke(env, "write", "--json", "--project", "Q")
    doc = json.loads(result.output)
    assert result.exit_code == 1 and doc["schema"] == "nw.item_summaries.write.v1"
    assert doc["written"] == 0 and doc["calls"][0]["items"] == [three]
    env.answer(said(three))
    assert invoke(env, "write", "--project", "Q", "--since", "3", "--retry").exit_code == 0
    assert env.record(three)["status"] == "ok"


def test_write_command_passes_retry_project_and_since_on(env):
    failed = env.add(1)
    for _ in range(2):
        env.answer()
        S.write(env.cfg)
    other = env.add(2, project="Q")                     # only --project leaves it alone
    old = env.add(3, days=8)                            # only --since reaches it
    env.answer(said(failed), said(old))
    result = invoke(env, "write", "--json", "--project", "P", "--since", "9", "--retry")
    assert result.exit_code == 0
    call, = json.loads(result.output)["calls"]
    assert call["items"] == [failed, old]               # `failed` only with --retry
    assert env.record(failed)["status"] == env.record(old)["status"] == "ok"
    assert env.record(other) is None


@pytest.mark.parametrize("args", [
    ("--json", "write"), ("--project", "P", "write"), ("--since", "3", "write"),
    ("--since", "0"), ("write", "--since", "0"), ("--since", "36501")])
def test_refused_options(env, args):
    env.add(1)
    assert invoke(env, *args).exit_code == 2 and env.requests == []


# ---- SPEC-0961: the runner writes them itself ---------------------------------------------------

def tick(env, pool=POOL, draining=False):
    """One runner tick a minute or more after the last, and its pass, waited for."""
    S._last_start.clear()
    thread = S.on_tick(env.cfg, pool, draining)
    if thread:
        waits.join(thread)
    return thread


def journal(env, kind):
    path = Q.runner_journal_path(env.cfg)
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    return [r for r in rows if r["kind"] == kind]


def age_failure(env, seconds):
    doc = S._load_spend(env.cfg)
    doc["failed_at"] = time.time() - seconds
    S._save_spend(env.cfg, doc)


def lock_is_free(env):
    with M.flock(env.cfg, S.CALL_LOCK, wait=False) as lock:
        return lock


def test_a_runner_loop_stores_summaries_with_no_command(env):
    one = env.add(1)
    env.answer(said(one))
    Q.run(env.cfg, max_ticks=1, poll_interval_s=0, reexec=False)
    waits.join(S._threads[env.cfg["data_dir"]])
    assert env.record(one)["status"] == "ok" and len(env.requests) == 1


def test_a_pass_sends_only_new_items_of_the_last_seven_days(env):
    done = env.add(1)
    env.answer(said(done))
    S.write(env.cfg)
    failed = env.add(2, close={"mode": "merge", "merged_sha": None})
    S.write(env.cfg)
    old = env.add(3, days=8)
    new = env.add(4, days=6)
    env.answer(said(new))
    assert tick(env)
    assert [r["items"] for r in env.journal()] == [[done], [new]]
    assert env.record(new)["status"] == "ok" and env.record(old) is None
    assert env.record(failed)["status"] == "failed"
    assert tick(env) and len(env.requests) == 2                  # nothing left: no call


def test_on_tick_returns_during_the_call_and_takes_no_agent_slot(env, monkeypatch):
    one = env.add(1)
    env.answer(said(one))
    entered, release = threading.Event(), threading.Event()
    real = R.FakeRunner.run

    def blocked(self, req, **kw):
        entered.set()
        release.wait(waits.WAIT_S)
        return real(self, req, **kw)

    monkeypatch.setattr(R.FakeRunner, "run", blocked)
    pool = Q.StepPool()
    pool.runner_since = "start"
    thread = S.on_tick(env.cfg, pool)
    try:
        assert entered.wait(waits.WAIT_S) and thread.is_alive()
        assert thread.daemon and thread.name == "nw-item-summaries"
        assert not pool.ids() and not pool.slot_flights()
        assert env.record(one) is None
        assert S.write(env.cfg)["stopped"] == "another summary call is running"
        S._last_start.clear()
        assert S.on_tick(env.cfg, pool) is None                  # the earlier thread is alive
    finally:
        release.set()
    waits.join(thread)
    assert env.record(one)["status"] == "ok" and lock_is_free(env)


@pytest.mark.parametrize("pool, draining, raw", [
    (SimpleNamespace(runner_since=None), False, None), (POOL, True, None),
    (POOL, False, {"auto": False}), (POOL, False, {"auto": "yes"}), (POOL, False, {"nope": 1})])
def test_no_thread_for_a_one_shot_tick_a_drain_or_the_settings(env, pool, draining, raw):
    env.add(1)
    if raw is not None:
        env.cfg["agentic"]["item_summaries"] = raw
    assert tick(env, pool, draining) is None
    assert S._threads == {} and env.requests == [] and journal(env, "item_summaries_failed") == []


def test_auto_false_leaves_write_working(env):
    env.cfg["agentic"]["item_summaries"] = {"auto": False}
    one = env.add(1)
    env.answer(said(one))
    assert S.write(env.cfg)["written"] == 1


def test_no_thread_within_a_minute_of_the_last_one(env):
    first = S.on_tick(env.cfg, POOL)
    waits.join(first)
    data = env.cfg["data_dir"]
    S._last_start[data] = time.monotonic() - S.START_EVERY_S + 5
    assert S.on_tick(env.cfg, POOL) is None
    S._last_start[data] = time.monotonic() - S.START_EVERY_S
    second = S.on_tick(env.cfg, POOL)
    assert second is not None and second is not first
    waits.join(second)


def test_no_thread_while_the_call_lock_is_held(env):
    env.add(1)
    with M.flock(env.cfg, S.CALL_LOCK):
        assert tick(env) is None
    assert env.requests == []


def test_the_runner_tick_starts_one_unless_draining_or_one_shot(env):
    Q.tick(env.cfg)                                             # no pool: a one-shot tick
    pool = Q.StepPool()
    pool.runner_since = "start"
    Q.tick(env.cfg, pool=pool, draining=True)
    assert S._threads == {}
    Q.tick(env.cfg, pool=pool)
    waits.join(S._threads[env.cfg["data_dir"]])


def test_a_pass_makes_one_call_of_ten_items_of_the_newest_items_project(env):
    ps = [env.add(n, days=2 + n / 100) for n in range(1, 13)]   # newest first
    qs = [env.add(20, project="A", days=2.5), env.add(21, project="Z", days=1)]
    env.answer(said(qs[1]))
    assert tick(env)
    assert [r["items"] for r in env.journal()] == [[qs[1]]]     # not the first project by name
    env.answer(*[said(c) for c in ps[:10]])
    assert tick(env)
    assert env.journal()[-1]["items"] == ps[:10] and env.journal()[-1]["project"] == "P"
    assert len(env.requests) == 2
    assert env.record(ps[10]) is env.record(qs[0]) is None


def test_unreadable_items_do_not_choose_the_project_or_stop_later_ones(env):
    unfetched = env.add(1, project="U", days=0.1, close={"mode": "pr", "merged_sha": "0" * 40})
    empty = env.add(2, project="E", days=0.2, close={"mode": "merge", "merged_sha": None})
    one = env.add(3, days=1)
    two = env.add(4, days=3)
    env.answer(said(one), said(two))
    assert tick(env)
    assert [r["items"] for r in env.journal()] == [[one, two]]
    assert env.record(unfetched) is None and env.record(empty)["status"] == "failed"
    assert len(env.requests) == 1


@pytest.mark.parametrize("manual", [False, True])
def test_after_a_failed_call_no_automatic_call_for_fifteen_minutes(env, manual):
    one = env.add(1)
    env.answer(exit_code=1)
    started = time.time()
    if manual:
        assert S.write(env.cfg)["calls"][0]["status"] == "failed"
    else:
        assert tick(env)
    assert started <= S._load_spend(env.cfg)["failed_at"] <= time.time()
    env.answer(said(one))
    for age in (0, S.RETRY_AFTER_S - 30):
        age_failure(env, age)
        assert tick(env)                        # a new process: only the document says so
        assert len(env.requests) == 1 and env.record(one) is None
    age_failure(env, S.RETRY_AFTER_S + 1)
    assert tick(env)
    assert env.record(one)["status"] == "ok" and S.RETRY_AFTER_S == 900


def test_write_is_not_held_by_the_wait_and_its_reservation_keeps_it(env):
    one = env.add(1)
    age_failure(env, 0)
    failed_at = S._load_spend(env.cfg)["failed_at"]
    env.answer(said(one))
    assert S.write(env.cfg)["written"] == 1
    assert S._load_spend(env.cfg)["failed_at"] == failed_at


def test_an_error_after_a_paid_call_waits_and_is_journaled_once(env, monkeypatch):
    env.add(1)
    env.answer()
    env.answer()

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(S, "_keep", boom)
    assert tick(env) and tick(env)
    assert len(env.requests) == 1 and env.spent() == 0.02 and lock_is_free(env)
    age_failure(env, S.RETRY_AFTER_S + 1)
    assert tick(env)
    assert len(env.requests) == 2
    assert time.time() - S._load_spend(env.cfg)["failed_at"] < 60
    row, = journal(env, "item_summaries_failed")
    assert row["error"] == "OSError: disk full" and SCH.runner_problems(row) == []


def test_a_pass_leaves_an_unreadable_spend_file_and_says_so_once(env):
    env.add(1)
    path = env.tmp / "data" / S.SPEND
    path.parent.mkdir(exist_ok=True)
    path.write_text("{")
    assert tick(env) and tick(env)
    assert path.read_text() == "{" and env.requests == [] and lock_is_free(env)
    row, = journal(env, "item_summaries_failed")
    assert "spend unreadable" in row["error"]


def test_on_tick_never_raises_and_journals_each_error_once(env, monkeypatch):
    def fail(text):
        def acquire(*args, **kwargs):
            raise OSError(text)
        monkeypatch.setattr(M, "acquire", acquire)

    fail("one")
    assert tick(env) is None and tick(env) is None
    fail("two")
    assert tick(env) is None
    fail("one")
    assert tick(env) is None
    assert [r["error"] for r in journal(env, "item_summaries_failed")] == [
        "OSError: one", "OSError: two"]

    def no_journal(*args, **kwargs):
        raise OSError("journal")

    monkeypatch.setattr(Q, "journal", no_journal)
    fail("three")
    assert tick(env) is None


def test_a_thread_that_cannot_start_frees_the_lock(env, monkeypatch):
    def start(self):
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as m:
        m.setattr(threading.Thread, "start", start)
        assert tick(env) is None
    assert lock_is_free(env) and S._threads == {}
    assert len(journal(env, "item_summaries_failed")) == 1


@pytest.mark.parametrize("hold", [
    lambda env: pause(PG.rate_limit_path, env), lambda env: pause(PG.usage_path, env),
    lambda env: period(env), lambda env: period(env, kind="model", model="haiku"),
    lambda env: env.cfg["agentic"].update(item_summaries={"daily_usd": 0.09})])
def test_a_pass_calls_no_model_while_something_holds_it(env, hold):
    one = env.add(1)
    empty = env.add(2, close={"mode": "merge", "merged_sha": None})
    hold(env)
    env.answer(said(one))
    assert tick(env)
    assert env.requests == [] and env.journal() == []
    assert env.record(one) is env.record(empty) is None and env.spent() == 0


def test_an_automatic_call_shares_the_daily_spend_and_is_marked(env):
    env.cfg["agentic"]["item_summaries"] = {"daily_usd": 0.18}
    one = env.add(1)
    env.answer(said(one), cost=0.08)
    S.write(env.cfg)
    two = env.add(2)
    env.answer(said(two), cost=0.03)
    assert tick(env)                                            # 0.08 + 0.10 fits exactly
    manual, auto = env.journal()
    assert "auto" not in manual and auto["auto"] is True
    assert (auto["written"], auto["cost_usd"]) == (1, 0.03)
    assert env.spent() == pytest.approx(0.11) and env.record(two)["cost_usd"] == 0.03
    assert SCH.runner_problems(manual) == SCH.runner_problems(auto) == []
    env.add(3)
    assert tick(env) and len(env.requests) == 2                 # 0.11 + 0.10 passes 0.18


def test_the_map_says_the_queue_starts_the_item_summaries():
    path = Path(__file__).parents[1] / "docs" / "specs" / "map" / "queue.yaml"
    assert yaml.safe_load(path.read_text())["uses"]["Item summaries"] == "starts"
