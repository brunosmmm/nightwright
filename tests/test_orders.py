"""SPEC-0701: the order register and live status. Uses the SPEC-0176 harness (temp repo + temp
org); campaigns not queued through the CLI are written directly."""
import itertools
import json

import pytest
from click.testing import CliRunner

from nightwright import org_write as OW
from nightwright.agentic import orders as O
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.cli import cli

from test_agentic_e2e import (SPEC_ACCEPTED, _git, _write, make_cfg, make_repo, script)

pytestmark = pytest.mark.fast

P = "Meta-Tools"
_seq = itertools.count()


@pytest.fixture
def env(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    for extra in (repo / "docs/specs").glob("[0-9]*.md"):
        extra.unlink()
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    monkeypatch.setattr(O, "_git_cache", {})     # tmp paths and commit shas can repeat across tests
    ideas = [OW.add_idea(cfg, f"idea {n}")[2] for n in "abcd"]
    return cfg, repo, ideas


def spec(repo, sid, status="accepted", body="", **fm):
    front = "".join(f"{k}: {v}\n" for k, v in fm.items())
    _write(repo, f"docs/specs/{sid[-4:]}-s.md",
           f"---\nid: {sid}\ntitle: {sid} title\nstatus: {status}\n{front}---\n\n{body}\n")


def commit(repo, rel="src/x.py", text=None):
    _write(repo, rel, text or f"{next(_seq)}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")
    return _git(repo, "rev-parse", "HEAD").strip()


def camp(cfg, state="QUEUED", *, spec_id=None, idea=None, sha=None, ordered=False, cid=None,
         project=P, **extra):
    n = next(_seq)
    cid = cid or f"C-{n:04d}"
    st = {"id": cid, "state": state, "project": project, "spec_id": spec_id,
          "created_at": f"2026-01-01T00:{n // 60:02d}:{n % 60:02d}+00:00", **extra}
    if idea:
        st["idea"] = {"id": idea}
    if sha:
        st["close"] = {"merged_sha": sha}
    if ordered:
        st["ordered"] = {"by": "conductor", "at": f"t{n}", "why": "asked"}
    S.create_campaign(cfg, st, by="human")
    return cid


def orders(cfg):
    return {o["ref"]: o for o in O.refresh(cfg)["orders"]}


def states(order):
    return {p["id"]: p["state"] for p in order["parts"]}


def nw(*args, ok=True):
    r = CliRunner().invoke(cli, list(args))
    assert (r.exit_code == 0) is ok, r.output
    return r.output


# ---- opening ---------------------------------------------------------------------------------

def test_each_for_human_command_opens_an_order(env):
    cfg, _, (a, b, c, d) = env
    nw("queue", "add", a, "--for-human", "--yes")            # no wait, no priority
    nw("queue", "add", b, "--yes")
    nw("queue", "add", c, "--yes")
    by_idea = {Q._idea_id_of(s): s for s in S.list_campaigns(cfg)}
    assert by_idea[a]["ordered"]["by"] == "human" and "ordered" not in by_idea[b]
    assert set(orders(cfg)) == {a}
    nw("queue", "prioritize", by_idea[b]["id"], "2", "--for-human", "--yes")
    nw("queue", "after", by_idea[c]["id"], "--add", a, "--for-human", "--yes")
    nw("queue", "add", d, "--after", a, "--for-human", "--yes")
    got = orders(cfg)
    assert set(got) == {a, b, c, d}
    assert got[a]["source"] == "for_human" and states(got[a]) == {a: "queued"}


def test_batch_add_and_merge_request_open_orders(env):
    cfg, repo, (a, b, _, _) = env
    nw("queue", "add", a, b, "--for-human", "--yes")
    _git(repo, "checkout", "-q", "-b", "feature")
    commit(repo)
    _git(repo, "checkout", "-q", "main")
    nw("queue", "merge", "feature", "--for-human", "--yes")
    got = orders(cfg)
    assert {a, b} < set(got) and len(got) == 3


def test_epics_add_and_drop(env):
    cfg, repo, _ = env
    spec(repo, "SPEC-0100", kind="epic")
    spec(repo, "SPEC-0101", parent="SPEC-0100")
    spec(repo, "SPEC-0200", status="in-progress", kind="epic")
    spec(repo, "SPEC-0300", status="proposed", kind="epic")
    got = orders(cfg)
    assert set(got) == {"SPEC-0100", "SPEC-0200"} and got["SPEC-0100"]["source"] == "epic"
    nw("order", "drop", "SPEC-0100", "--why", "not wanted")
    assert set(orders(cfg)) == {"SPEC-0100", "SPEC-0200"}      # kept, closed, not reopened
    assert orders(cfg)["SPEC-0100"]["dropped"]["why"] == "not wanted"
    assert "reopened order SPEC-0100" in nw("order", "add", "SPEC-0100", "--why", "again")
    assert orders(cfg)["SPEC-0100"]["dropped"] is None
    spec(repo, "SPEC-0200", status="rejected", kind="epic")
    assert orders(cfg)["SPEC-0200"]["dropped"]["why"] == "epic rejected"
    assert "opened order SPEC-0300" in nw("order", "add", "SPEC-0300", "--why", "asked")
    nw("order", "add", "SPEC-9999", "--why", "x", ok=False)


def test_live_epic_order_is_not_reopened(env):
    cfg, repo, _ = env
    spec(repo, "SPEC-0100", kind="epic")
    spec(repo, "SPEC-0101", parent="SPEC-0100")
    assert orders(cfg)["SPEC-0100"]["live_at"] is None
    spec(repo, "SPEC-0101", status="done", parent="SPEC-0100")
    assert orders(cfg)["SPEC-0100"]["live_at"]
    spec(repo, "SPEC-0102", parent="SPEC-0100")
    assert orders(cfg)["SPEC-0100"]["live_at"]


def test_no_order_for_work_already_live_at_the_first_refresh(env):
    cfg, repo, (a, _, _, _) = env
    spec(repo, "SPEC-0100", kind="epic")
    spec(repo, "SPEC-0101", status="done", parent="SPEC-0100")
    camp(cfg, "MERGED", idea=a, sha=commit(repo), ordered=True)
    assert orders(cfg) == {} and orders(cfg) == {}


def test_a_new_command_reopens_a_dropped_order(env):
    cfg, _, (a, _, _, _) = env
    nw("queue", "add", a, "--for-human", "--yes")
    cid = S.list_campaigns(cfg)[0]["id"]
    O.drop(cfg, a, "no")
    assert orders(cfg)[a]["dropped"]                           # the old command does not reopen
    nw("queue", "prioritize", cid, "1", "--for-human", "--yes")
    assert orders(cfg)[a]["dropped"] is None and len(orders(cfg)) == 1


# ---- joining and parts -----------------------------------------------------------------------

@pytest.mark.parametrize("epic_first", [True, False])
def test_an_epic_child_is_in_one_order(env, epic_first):
    cfg, repo, (a, b, _, _) = env
    spec(repo, "SPEC-0101", parent="SPEC-0100", source_idea=a)
    spec(repo, "SPEC-0100", status="accepted" if epic_first else "proposed", kind="epic",
         source_idea=b)
    camp(cfg, spec_id="SPEC-0101", idea=a, ordered=True)
    if not epic_first:
        assert set(orders(cfg)) == {a}
        spec(repo, "SPEC-0100", kind="epic", source_idea=b)
    got = orders(cfg)
    assert set(got) == {"SPEC-0100"} and states(got["SPEC-0100"]) == {"SPEC-0101": "queued"}
    camp(cfg, idea=b, ordered=True)                            # the epic's own idea
    assert set(orders(cfg)) == {"SPEC-0100"}


def test_parts_from_remainders_and_breakdown(env):
    cfg, repo, (a, b, c, _) = env
    spec(repo, "SPEC-0100", kind="epic", body=(
        "## Breakdown / sub-specs\n\n"
        f"- [ ] existing {a} — an idea\n"
        "- [ ] SPEC-0102 — a spec\n"
        "- [ ] Unnamed child — scope\n"
        "- [x] Ticked child — done\n"
        "- [ ] dropped: no — gone child\n"
        "- [ ] deferred: IDEA-9 — later\n\n"
        "## Split remainders\n\n"
        "- Left out — the rest\n"
        f"- {b} — Tracked — by an idea\n"
        "- dropped: no — Not built\n"
        f"- deferred: {c} — later\n"))
    spec(repo, "SPEC-0102")
    got = orders(cfg)["SPEC-0100"]
    by_state = sorted((p["title"] if p["state"] == "unfiled" else p["id"], p["state"])
                      for p in got["parts"])
    assert by_state == sorted([
        (a, "not_queued"), (b, "not_queued"), ("SPEC-0102", "not_queued"),
        ("Left out", "unfiled"), ("Unnamed child — scope", "unfiled")])


def test_split_children_are_parts_and_inherit_ordered(env):
    cfg, repo, _ = env
    spec(repo, "SPEC-0001", status="superseded", superseded_by="SPEC-0002")
    spec(repo, "SPEC-0002")
    spec(repo, "SPEC-0003")
    parent = camp(cfg, "MERGED", spec_id="SPEC-0001", ordered=True, kind="split",
                  sha=commit(repo, "docs/specs/note.md"),
                  split={"parts": [{"spec_id": "SPEC-0002"}, {"spec_id": "SPEC-0003"}]})
    camp(cfg, spec_id="SPEC-0002", split_origin=parent)
    got = orders(cfg)
    assert set(got) == {"SPEC-0001"}
    assert states(got["SPEC-0001"]) == {"SPEC-0002": "queued", "SPEC-0003": "not_queued"}


def test_queued_split_child_inherits_ordered(env):
    cfg, repo, _ = env
    text = SPEC_ACCEPTED.format(id="SPEC-0007", extra="")
    _write(repo, "docs/specs/0007-child.md", text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "child spec")
    origin = camp(cfg, "MERGED", spec_id="SPEC-0009", ordered=True, kind="split",
                  split={"parts": [{"spec_id": "SPEC-0007"}]})
    plan = Q.plan_add(cfg, "SPEC-0007", split_origin=S.read_state(cfg, origin))
    child = Q.apply_add(cfg, plan, by="queue")
    assert child["ordered"] == S.read_state(cfg, origin)["ordered"]


# ---- which campaign counts -------------------------------------------------------------------

@pytest.mark.parametrize("history, expected, abandoned_by", [
    (["ABANDONED", "QUEUED"], "queued", False),
    (["QUEUED", "ABANDONED"], "queued", False),
    (["ABANDONED"], "not_queued", True),
    (["PARKED"], "parked", False),
    (["IMPLEMENTING"], "active", False),
    (["HANDED_OFF"], "active", False),
])
def test_which_campaign_counts(env, history, expected, abandoned_by):
    cfg, repo, _ = env
    spec(repo, "SPEC-0001")
    ids = [camp(cfg, s, spec_id="SPEC-0001", ordered=True) for s in history]
    if abandoned_by:
        S.append_event(cfg, ids[0], "close", {"mode": "abandoned"}, by="pat")
    (part,) = orders(cfg)["SPEC-0001"]["parts"]
    assert part["state"] == expected
    assert part["abandoned_by"] == ("pat" if abandoned_by else None)


def test_spec_done_and_no_product_campaigns(env):
    cfg, repo, (a, _, _, _) = env
    spec(repo, "SPEC-0001", source_idea=a)
    camp(cfg, "MERGED", spec_id="SPEC-0001", idea=a, ordered=True,
         sha=commit(repo, "docs/specs/note.md"))              # a spec written only
    assert states(orders(cfg)[a]) == {"SPEC-0001": "not_queued"}
    camp(cfg, "PARKED", spec_id="SPEC-0001")
    spec(repo, "SPEC-0001", status="done", source_idea=a)      # done, whatever campaigns say
    assert states(orders(cfg)[a]) == {"SPEC-0001": "live"}


def test_a_fast_forwarded_branch_is_judged_by_its_whole_range(env, monkeypatch):
    cfg, repo, (a, _, _, _) = env
    commit(repo, "src/nightwright/agentic/dashboard/page.py")
    target = _git(repo, "rev-parse", "HEAD").strip()
    commit(repo)                                              # the product ...
    sha = commit(repo, "docs/specs/note.md")                  # ... then the close bookkeeping
    server(monkeypatch, None)
    camp(cfg, idea=a, ordered=True)
    orders(cfg)
    camp(cfg, "MERGED", idea=a, close={"merged_sha": sha, "target_sha": target})
    assert states(orders(cfg)[a]) == {a: "merged"}            # product, and not served


def test_a_breakdown_idea_keeps_its_other_specs(env):
    cfg, repo, (a, _, _, _) = env
    spec(repo, "SPEC-0100", kind="epic", body=f"## Breakdown / sub-specs\n\n- [ ] existing {a} — x")
    spec(repo, "SPEC-0101", parent="SPEC-0100", source_idea=a)
    spec(repo, "SPEC-0102", source_idea=a)
    assert set(states(orders(cfg)["SPEC-0100"])) == {"SPEC-0101", "SPEC-0102"}


# ---- live ------------------------------------------------------------------------------------

def server(monkeypatch, rec):
    monkeypatch.setattr(O.LC, "read_server_record", lambda cfg: rec)
    monkeypatch.setattr(O.LC, "record_live", lambda r: bool(r) and not r.get("stopped"))


def test_dashboard_project_is_live_only_when_served(env, monkeypatch):
    cfg, repo, (a, _, _, _) = env
    old = commit(repo, "src/nightwright/agentic/dashboard/page.py")
    sha = commit(repo)
    camp(cfg, "MERGED", idea=a, sha=sha, ordered=True)
    O.add(cfg, a, "w")
    for rec in (None, {"code_sha": sha, "stopped": True}, {"code_sha": old},
                {"started_at": "2000-01-01T00:00:00+00:00"}):
        server(monkeypatch, rec)
        assert states(orders(cfg)[a]) == {a: "merged"}, rec
        assert orders(cfg)[a]["live_at"] is None
    server(monkeypatch, {"started_at": "2999-01-01T00:00:00+00:00"})     # no code_sha
    assert states(orders(cfg)[a]) == {a: "live"} and orders(cfg)[a]["live_at"]


def test_current_server_and_no_src_change(env, monkeypatch):
    cfg, repo, (a, b, _, _) = env
    commit(repo, "src/nightwright/agentic/dashboard/page.py")
    code = commit(repo)
    camp(cfg, idea=a, ordered=True)
    camp(cfg, idea=b, ordered=True)
    orders(cfg)
    server(monkeypatch, None)
    camp(cfg, "MERGED", idea=a, sha=commit(repo, "skills/x.md"))
    camp(cfg, "MERGED", idea=b, sha=code)
    assert states(orders(cfg)[a]) == {a: "live"} and states(orders(cfg)[b]) == {b: "merged"}
    server(monkeypatch, {"code_sha": _git(repo, "rev-parse", "HEAD").strip()})
    assert states(orders(cfg)[b]) == {b: "live"}


def test_spec_done_without_a_merged_commit(env, monkeypatch):
    cfg, repo, _ = env
    spec(repo, "SPEC-0001", status="done")
    commit(repo, "src/nightwright/agentic/dashboard/page.py")
    camp(cfg, spec_id="SPEC-0001", ordered=True, state="ABANDONED")
    server(monkeypatch, {"started_at": "2000-01-01T00:00:00+00:00"})
    O.add(cfg, "SPEC-0001", "w")
    assert states(orders(cfg)["SPEC-0001"]) == {"SPEC-0001": "merged"}
    server(monkeypatch, {"started_at": "2999-01-01T00:00:00+00:00"})
    assert states(orders(cfg)["SPEC-0001"]) == {"SPEC-0001": "live"}


def test_another_project_is_live_when_merged_and_order_needs_all_parts(env, monkeypatch):
    cfg, repo, (a, b, _, _) = env
    commit(repo, "src/nightwright/agentic/dashboard/page.py")
    server(monkeypatch, None)
    camp(cfg, idea=a, project="Other", ordered=True)
    camp(cfg, idea=b, ordered=True)
    orders(cfg)
    camp(cfg, "MERGED", idea=a, project="Other", sha="0" * 40)
    got = orders(cfg)
    assert states(got[a]) == {a: "live"} and got[a]["live_at"]
    assert got[b]["live_at"] is None


# ---- closing, reopening, joining -------------------------------------------------------------

def test_an_order_is_live_only_when_all_its_parts_are(env):
    cfg, repo, _ = env
    spec(repo, "SPEC-0100", kind="epic")
    spec(repo, "SPEC-0101", parent="SPEC-0100")
    spec(repo, "SPEC-0102", parent="SPEC-0100")
    orders(cfg)
    spec(repo, "SPEC-0101", status="done", parent="SPEC-0100")
    got = orders(cfg)["SPEC-0100"]
    assert states(got) == {"SPEC-0101": "live", "SPEC-0102": "not_queued"}
    assert got["live_at"] is None
    spec(repo, "SPEC-0102", status="done", parent="SPEC-0100")
    assert orders(cfg)["SPEC-0100"]["live_at"]


def test_add_reopens_a_live_epic_that_gained_a_child(env):
    cfg, repo, _ = env
    spec(repo, "SPEC-0100", kind="epic")
    spec(repo, "SPEC-0101", parent="SPEC-0100")
    orders(cfg)
    spec(repo, "SPEC-0101", status="done", parent="SPEC-0100")
    assert orders(cfg)["SPEC-0100"]["live_at"]
    spec(repo, "SPEC-0102", parent="SPEC-0100")
    assert "reopened order SPEC-0100" in nw("order", "add", "SPEC-0100", "--why", "more")
    got = orders(cfg)["SPEC-0100"]
    assert got["live_at"] is None and states(got)["SPEC-0102"] == "not_queued"
    assert "joined order SPEC-0100" in nw("order", "add", "SPEC-0102", "--why", "again")
    assert len(orders(cfg)) == 1
    spec(repo, "SPEC-0100", status="superseded", kind="epic")
    assert orders(cfg)["SPEC-0100"]["dropped"]["why"] == "epic superseded"


def test_a_second_merge_request_reopens_a_live_order(env):
    cfg, repo, _ = env
    _git(repo, "checkout", "-q", "-b", "feature")
    sha = commit(repo)
    _git(repo, "checkout", "-q", "main")
    nw("queue", "merge", "feature", "--for-human", "--yes")
    (first,) = S.list_campaigns(cfg)
    (ref,) = orders(cfg)
    S.write_state(cfg, first["id"], dict(first, state="MERGED", close={"merged_sha": sha}))
    assert orders(cfg)[ref]["live_at"]
    nw("queue", "merge", "feature", "--for-human", "--yes")
    got = orders(cfg)
    assert set(got) == {ref} and got[ref]["live_at"] is None
    assert [p["state"] for p in got[ref]["parts"]] == ["queued"]
    assert orders(cfg)[ref]["live_at"] is None


@pytest.mark.parametrize("epic", [False, True])
def test_add_joins_by_the_specs_source_idea(env, epic):
    cfg, repo, (a, _, _, _) = env
    if epic:
        spec(repo, "SPEC-0100", kind="epic", source_idea=a)
    else:
        spec(repo, "SPEC-0101", source_idea=a)
    spec(repo, "SPEC-0102", source_idea=a)                     # no `parent:`
    ref = "SPEC-0100" if epic else "SPEC-0101"
    if not epic:
        nw("order", "add", "SPEC-0101", "--why", "w")
    else:
        orders(cfg)
    assert f"joined order {ref}" in nw("order", "add", "SPEC-0102", "--why", "w")
    got = orders(cfg)
    assert set(got) == {ref} and "SPEC-0102" in states(got[ref])


def test_status_finds_the_order_of_a_part_and_drop_names_it(env):
    cfg, repo, _ = env
    spec(repo, "SPEC-0100", kind="epic")
    spec(repo, "SPEC-0101", parent="SPEC-0100")
    cid = camp(cfg, spec_id="SPEC-0101")
    for part in ("SPEC-0101", cid):
        (row,) = json.loads(nw("order", "status", part, "--json"))["orders"]
        assert row["ref"] == "SPEC-0100"
        assert "part of order SPEC-0100" in nw("order", "drop", part, "--why", "w", ok=False)
    assert orders(cfg)["SPEC-0100"]["dropped"] is None
    nw("order", "status", "SPEC-9999", ok=False)
    nw("order", "drop", "SPEC-9999", "--why", "w", ok=False)


@pytest.mark.parametrize("text", ["{not json", '{"schema": "other.v1", "orders": []}'])
def test_an_unreadable_register_is_left_alone(env, text):
    cfg, _, _ = env
    orders(cfg)
    O.path(cfg).write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        O.refresh(cfg)
    nw("order", "status", ok=False)
    nw("order", "add", "IDEA-001", "--why", "w", ok=False)
    Q.tick(cfg)
    assert O.path(cfg).read_text(encoding="utf-8") == text


# ---- which commit, and what it changed -------------------------------------------------------

def test_a_done_spec_is_not_live_by_a_docs_only_merge(env, monkeypatch):
    cfg, repo, _ = env
    commit(repo, "src/nightwright/agentic/dashboard/page.py")
    spec(repo, "SPEC-0001")
    camp(cfg, "MERGED", spec_id="SPEC-0001", ordered=True,
         sha=commit(repo, "docs/specs/note.md"))              # a spec written only
    server(monkeypatch, None)
    orders(cfg)
    spec(repo, "SPEC-0001", status="done")
    commit(repo)                                              # implemented outside the queue
    assert states(orders(cfg)["SPEC-0001"]) == {"SPEC-0001": "merged"}
    server(monkeypatch, {"started_at": "2999-01-01T00:00:00+00:00"})
    assert states(orders(cfg)["SPEC-0001"]) == {"SPEC-0001": "live"}


def test_a_spec_closed_without_code_is_served_by_the_server_already_running(env, monkeypatch):
    """SPEC-0763: a spec-only close restarts no server."""
    cfg, repo, _ = env
    spec(repo, "SPEC-0001")
    code = commit(repo, "src/nightwright/agentic/dashboard/page.py")
    started = "2000-01-01T00:00:00+00:00"
    camp(cfg, spec_id="SPEC-0001", ordered=True, state="ABANDONED")
    O.add(cfg, "SPEC-0001", "w")
    spec(repo, "SPEC-0001", status="done")
    commit(repo, "docs/LEDGER.md")
    server(monkeypatch, {"code_sha": f"{code}^", "started_at": started})      # misses the code
    assert states(orders(cfg)["SPEC-0001"]) == {"SPEC-0001": "merged"}
    server(monkeypatch, {"code_sha": code, "started_at": started})
    assert states(orders(cfg)["SPEC-0001"]) == {"SPEC-0001": "live"}


def test_a_server_without_code_sha_must_start_after_the_merge(env, monkeypatch):
    cfg, repo, (a, _, _, _) = env
    commit(repo, "src/nightwright/agentic/dashboard/page.py")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2000-01-01T00:00:00+00:00")
    sha = commit(repo)
    cid = camp(cfg, "MERGED", idea=a, sha=sha, ordered=True)
    S.append_event(cfg, cid, "close", {"mode": "merge"}, by="queue")     # merged just now
    server(monkeypatch, {"started_at": "2001-01-01T00:00:00+00:00"})     # after the commit only
    O.add(cfg, a, "w")
    assert states(orders(cfg)[a]) == {a: "merged"}


@pytest.mark.parametrize("how", ["merge", "squash", "rebase", "not fetched"])
@pytest.mark.parametrize("changed", ["docs/specs/note.md", "src/y.py"])
def test_a_pr_merge_is_judged_by_the_prs_own_change(env, how, changed):
    cfg, repo, (a, _, _, _) = env
    target = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-q", "-b", "nw/x")
    for rel in (changed, "docs/specs/more.md"):              # a rebase merge has several commits
        _write(repo, rel, "x\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", f"nw: {rel}")
    _git(repo, "checkout", "-q", "main")
    commit(repo, "src/unrelated.py")                          # landed while the PR was open
    if how == "merge":
        _git(repo, "merge", "-q", "--no-ff", "-m", "Merge pull request", "nw/x")
    elif how == "squash":
        _git(repo, "merge", "-q", "--squash", "nw/x")
        _git(repo, "commit", "-q", "-m", "title (#1)")
    elif how == "rebase":
        _git(repo, "cherry-pick", f"{target}..nw/x")
    sha = "0" * 40 if how == "not fetched" else _git(repo, "rev-parse", "HEAD").strip()
    camp(cfg, "MERGED", idea=a, ordered=True, repo={"branch": "nw/x"},
         close={"mode": "pr", "merged_sha": sha, "target_sha": target})
    O.add(cfg, a, "w")
    expected = "not_queued" if changed.startswith("docs/") else "live"
    assert states(orders(cfg)[a]) == {a: expected}


# ---- owner, CLI, settings, runner ------------------------------------------------------------

def test_status_text_json_and_owner(env):
    cfg, _, (a, _, _, _) = env
    nw("queue", "add", a, "--for-human", "--yes")
    out = nw("order", "status")
    assert a in out and "owner conductor" in out and "queued" in out and "age 0h" in out
    with O.E.reader_lock(cfg, f"mailbox:steward:{P}"):
        doc = json.loads(nw("order", "status", "--json"))
    assert doc["schema"] == "nw.order.status.v1" and doc["tracking"]
    (row,) = doc["orders"]
    assert row["owner"] == f"steward:{P}" and row["age_s"] >= 0
    assert [(p["id"], p["state"]) for p in row["parts"]] == [(a, "queued")]
    O.drop(cfg, a, "no")
    assert "no open orders" in nw("order", "status")
    assert "dropped: no" in nw("order", "status", a)


def test_disabled_records_ordered_and_opens_nothing(env):
    cfg, _, (a, _, _, _) = env
    cfg["agentic"]["orders"] = {"enabled": False}
    nw("queue", "add", a, "--for-human", "--yes")
    assert S.list_campaigns(cfg)[0]["ordered"]
    assert O.refresh(cfg) is None and not O.path(cfg).exists()
    assert "order tracking is off" in nw("order", "status")
    nw("order", "add", a, "--why", "w", ok=False)


def test_order_commands_change_no_campaign(env):
    cfg, _, (a, _, _, _) = env
    nw("queue", "add", a, "--priority", "2", "--for-human", "--yes")
    before = S.list_campaigns(cfg)
    nw("order", "add", a, "--why", "w")
    nw("order", "status")
    nw("order", "drop", a, "--why", "w")
    assert S.list_campaigns(cfg) == before


def test_a_failing_refresh_does_not_stop_the_tick(env, monkeypatch):
    cfg, _, _ = env
    called = []

    def boom(cfg, now=None):
        called.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(O, "_refresh", boom)
    Q.tick(cfg)
    assert called


# ---- folded and closed ideas (SPEC-0762) -----------------------------------------------------

def idea(cfg, iid, state=None, **props):
    if state:
        OW.ensure_idea_keyword(cfg, OW.resolve_selector(cfg, iid).file, state)
        OW.set_state(cfg, OW.resolve_selector(cfg, iid), state)
    for name, value in props.items():
        OW.set_property(cfg, OW.resolve_selector(cfg, iid), name, value)


def epic(repo, *ideas):
    lines = "".join(f"- [ ] existing {i} — x\n" for i in ideas)
    spec(repo, "SPEC-0100", kind="epic", body=f"## Breakdown / sub-specs\n\n{lines}")


def remainder(repo, iid):
    spec(repo, "SPEC-0710", status="done", body=f"## Split remainders\n\n- {iid} — the rest — x\n")


def test_a_folded_ideas_reserved_spec_gives_way_to_the_target(env):
    cfg, repo, (a, b, _, _) = env
    remainder(repo, a)
    camp(cfg, "ABANDONED", idea=a, spec_id="SPEC-0720")
    idea(cfg, a, "DROPPED", FOLDED_INTO=b)
    O.add(cfg, "SPEC-0710", "w")
    got = orders(cfg)["SPEC-0710"]
    assert states(got) == {"SPEC-0710": "live", b: "not_queued"}
    (row,) = json.loads(nw("order", "status", "SPEC-0720", "--json"))["orders"]
    assert row["ref"] == "SPEC-0710"
    camp(cfg, "MERGED", idea=b, sha=commit(repo))
    assert orders(cfg)["SPEC-0710"]["live_at"]


def test_a_two_step_fold_and_a_spec_target(env):
    cfg, repo, (a, b, c, d) = env
    spec(repo, "SPEC-0200")
    epic(repo, a, d)
    idea(cfg, a, "DROPPED", FOLDED_INTO=b)
    idea(cfg, b, "DROPPED", FOLDED_INTO=c)
    idea(cfg, d, "DROPPED", FOLDED_INTO="SPEC-0200")
    assert set(states(orders(cfg)["SPEC-0100"])) == {c, "SPEC-0200"}


def test_a_fold_cycle_ends(env):
    cfg, repo, (a, b, c, d) = env
    epic(repo, a, c, d)
    idea(cfg, a, FOLDED_INTO=b)
    idea(cfg, b, FOLDED_INTO=a)
    idea(cfg, c, FOLDED_INTO=c)
    idea(cfg, d, "DROPPED", FOLDED_INTO=d)
    assert set(states(orders(cfg)["SPEC-0100"])) == {a, c}     # open ones stay, closed go


@pytest.mark.parametrize("state", ["DROPPED", "PROMOTED"])
@pytest.mark.parametrize("named_by", ["remainder", "breakdown"])
def test_a_closed_idea_without_a_target_is_no_part(env, state, named_by):
    cfg, repo, (a, _, _, _) = env
    idea(cfg, a, state)
    if named_by == "remainder":
        remainder(repo, a)
        O.add(cfg, "SPEC-0710", "w")
        assert states(orders(cfg)["SPEC-0710"]) == {"SPEC-0710": "live"}
    else:
        epic(repo, a)
        got = orders(cfg)["SPEC-0100"]
        assert got["parts"] == [] and got["dropped"] is None     # an epic's stays open


def test_for_human_on_a_folded_ideas_campaign_has_the_targets_parts(env):
    cfg, _, (a, b, _, _) = env
    camp(cfg, "ABANDONED", idea=a, spec_id="SPEC-0720", ordered=True)
    idea(cfg, a, "DROPPED", FOLDED_INTO=b)
    assert states(orders(cfg)[a]) == {b: "not_queued"}


@pytest.mark.parametrize("folded", [True, False])
@pytest.mark.parametrize("work", ["unfinished", "merged", "spec file",
                                  "reserved, then queued", "reserved, then active"])
def test_real_work_of_a_set_aside_idea_keeps_its_part(env, work, folded):
    cfg, repo, (a, b, _, _) = env
    epic(repo, a)
    if work == "spec file":
        spec(repo, "SPEC-0300", source_idea=a)
        expected = {"SPEC-0300": "not_queued"}
    elif work == "merged":
        orders(cfg)                                 # opened while not yet live
        camp(cfg, "MERGED", idea=a, sha=commit(repo))
        expected = {a: "live"}
    else:
        if work.startswith("reserved"):
            camp(cfg, "ABANDONED", idea=a, spec_id="SPEC-0720")
        active = work.endswith("active")
        camp(cfg, "IMPLEMENTING" if active else "QUEUED", idea=a)
        expected = {a: "active" if active else "queued"}
    idea(cfg, a, "DROPPED", **({"FOLDED_INTO": b} if folded else {}))
    if folded:
        expected[b] = "not_queued"
    assert states(orders(cfg)["SPEC-0100"]) == expected


@pytest.mark.parametrize("real_work", [False, True])
def test_split_children_of_set_aside_work_stay_parts(env, real_work):
    cfg, repo, (a, b, _, _) = env
    epic(repo, a)
    spec(repo, "SPEC-0002")
    spec(repo, "SPEC-0003")
    reserved = camp(cfg, "ABANDONED", idea=a, spec_id="SPEC-0720")
    camp(cfg, spec_id="SPEC-0002", split_origin=reserved)
    plain = camp(cfg, "ABANDONED", idea=a)
    camp(cfg, spec_id="SPEC-0003", split_origin=plain)
    if real_work:
        camp(cfg, idea=a)
    idea(cfg, a, "DROPPED", FOLDED_INTO=b)
    expected = {"SPEC-0002": "queued", "SPEC-0003": "queued", b: "not_queued"}
    if real_work:
        expected[a] = "queued"
    assert states(orders(cfg)["SPEC-0100"]) == expected
    # named by its own id, the reserved spec keeps the children too
    spec(repo, "SPEC-0710", status="done",
         body="## Split remainders\n\n- SPEC-0720 — the rest\n")
    O.add(cfg, "SPEC-0710", "w")
    assert states(orders(cfg)["SPEC-0710"]) == {**expected, "SPEC-0710": "live"}


@pytest.mark.parametrize("folded", [True, False])
@pytest.mark.parametrize("state, expected", [("QUEUED", "queued"), ("IMPLEMENTING", "active")])
def test_a_set_aside_ideas_reserved_spec_in_flight_stays_a_part(env, state, expected, folded):
    cfg, repo, (a, b, _, _) = env
    epic(repo, a)
    camp(cfg, state, idea=a, spec_id="SPEC-0720")
    idea(cfg, a, "DROPPED", **({"FOLDED_INTO": b} if folded else {}))
    assert states(orders(cfg)["SPEC-0100"]) == {
        "SPEC-0720": expected, **({b: "not_queued"} if folded else {})}


@pytest.mark.parametrize("folded", [True, False])
def test_a_set_aside_ideas_spec_file_outlives_its_abandoned_campaign(env, folded):
    cfg, repo, (a, b, _, _) = env
    epic(repo, a)
    spec(repo, "SPEC-0300", source_idea=a)
    camp(cfg, "ABANDONED", idea=a, spec_id="SPEC-0300")
    idea(cfg, a, "DROPPED", **({"FOLDED_INTO": b} if folded else {}))
    assert states(orders(cfg)["SPEC-0100"]) == {
        "SPEC-0300": "not_queued", **({b: "not_queued"} if folded else {})}


@pytest.mark.parametrize("folded", [True, False])
def test_a_specs_only_merge_is_no_work_of_a_set_aside_idea(env, folded):
    cfg, repo, (a, b, _, _) = env
    epic(repo, a)
    camp(cfg, "MERGED", idea=a, sha=commit(repo, "docs/specs/note.md"))
    idea(cfg, a, "DROPPED", **({"FOLDED_INTO": b} if folded else {}))
    assert states(orders(cfg)["SPEC-0100"]) == ({b: "not_queued"} if folded else {})


def test_an_open_ideas_reserved_spec_is_still_a_part(env):
    cfg, repo, (a, _, _, _) = env
    epic(repo, a)
    camp(cfg, "ABANDONED", idea=a, spec_id="SPEC-0720")
    assert states(orders(cfg)["SPEC-0100"]) == {"SPEC-0720": "not_queued"}


def test_an_order_with_nothing_left_is_closed(env):
    cfg, _, (a, b, _, _) = env
    O.add(cfg, a, "w")
    idea(cfg, a, "DROPPED")
    why = f"no part left: {a} folded or closed"
    got = orders(cfg)[a]
    assert got["parts"] == [] and got["dropped"]["by"] == "queue"
    assert got["dropped"]["why"] == why
    out = nw("order", "add", a, "--why", "again")
    assert f"reopened order {a}" in out and f"dropped: {why}" in out
    idea(cfg, b, "DROPPED")
    out = nw("order", "add", b, "--why", "w")
    assert f"opened order {b}" in out and f"dropped: no part left: {b}" in out
    assert orders(cfg)[b]["dropped"]["by"] == "queue"


# ---- SPEC-0764: one look at the history ---------------------------------------------------------

def test_the_done_commits_are_read_once_until_the_base_moves(env, monkeypatch):
    cfg, repo, _ = env
    done = {}
    for n in range(1, 5):
        spec(repo, f"SPEC-000{n}", status="done")
        done[f"SPEC-000{n}"] = commit(repo)
    logs, real = [], O.G.git
    monkeypatch.setattr(O.G, "git", lambda root, *a, **k: (
        logs.append(a) if "log" in a else None) or real(root, *a, **k))

    def read():
        world = O._World(cfg)
        return {sid: O._done_commit(world, P, sid)[0] for sid in done}
    assert read() == done and read() == done and len(logs) == 1
    spec(repo, "SPEC-0002", status="accepted")
    commit(repo)
    spec(repo, "SPEC-0002", status="done")
    done["SPEC-0002"] = commit(repo)
    assert read() == done and len(logs) == 2
    assert O._done_commit(O._World(cfg), P, "SPEC-0999") is None


def test_a_commit_the_server_has_is_found_without_a_git_call_each(env, monkeypatch):
    _, repo, _ = env
    old, new = commit(repo), commit(repo)
    calls, real = [], O.G.git
    monkeypatch.setattr(O.G, "git", lambda *a, **k: calls.append(a) or real(*a, **k))
    assert all(O._contains(repo, sha, new) for sha in (old, new, old)) and len(calls) == 1
    assert not O._contains(repo, new, old) and not O._contains(repo, "f" * 40, new)


def test_a_tick_refreshes_once(env, monkeypatch):
    cfg, _, _ = env
    seen, real = [], O._refresh
    monkeypatch.setattr(O, "_refresh", lambda *a: seen.append(1) or real(*a))
    O.tick(cfg)
    assert len(seen) == 1 and O.load(cfg)["evaluated_at"]       # judged, which refreshes
    O.tick(cfg)
    assert len(seen) == 2                                       # not due: refreshed only


def test_a_child_of_another_projects_epic_is_in_its_order(env, tmp_path):
    cfg, repo, (a, b, _, _) = env
    other = tmp_path / "other"
    cfg["outbox_targets"] = {"other": {"repo_path": str(other)}}
    _write(other, ".nw/project.yaml", (repo / ".nw/project.yaml").read_text())
    spec(other, "SPEC-0100", kind="epic", source_idea=b)
    spec(repo, "SPEC-0101", parent="other/SPEC-0100", source_idea=a)
    got = orders(cfg)["SPEC-0100"]
    assert got["project"] == "other" and "spec:Meta-Tools:SPEC-0101" in got["nodes"]
