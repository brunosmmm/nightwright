"""Private idea ids stay out of the names and history nightwright composes for published work
(SPEC-0733). Uses the SPEC-0214 spec review loop helpers: a linted fixture repo and FakeRunner."""
import re
from pathlib import Path

import pytest

from test_agentic_e2e import _git, make_cfg, run_cli, script
from test_agentic_e2e import review as conformance_pass
from test_agentic_idea_campaign import add_idea_campaign, capture, idea
from test_agentic_spec_review_loop import finish_impl, reviewed, tick_until
from test_agentic_spec_writer import _publish_for_campaign, make_project, spec_with_req
from nightwright import org_write as OW
from nightwright.agentic import gitops
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S

pytestmark = pytest.mark.integration


def project(tmp_path, monkeypatch, **kw):
    repo = make_project(tmp_path, **kw)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    return cfg, repo


def use_pr_policy(tmp_path, monkeypatch, repo) -> dict:
    """Policy `pr` against a local origin; the returned dict takes the PR's title and body."""
    yaml = repo / ".nw" / "project.yaml"
    assert "policy: merge" in yaml.read_text()
    yaml.write_text(yaml.read_text().replace("policy: merge", "policy: pr"))
    _git(repo, "commit", "-q", "-a", "-m", "open PRs")
    _git(tmp_path, "init", "-q", "--bare", "origin.git")
    _git(repo, "remote", "add", "origin", str(tmp_path / "origin.git"))
    _git(repo, "push", "-q", "-u", "origin", "main")
    pr = {}

    def create(worktree, *, title, body_file, **_kw):
        pr.update(title=title, body=Path(body_file).read_text(encoding="utf-8"))
        return "https://example.test/pr/7"

    monkeypatch.setattr(gitops, "gh_pr_create", create)
    return pr


# ---- SPEC-0733: the campaign of a request-linked idea ------------------------------------------

@pytest.mark.parametrize("policy", ["merge", "pr"])
def test_linked_idea_campaign_is_named_after_the_request(tmp_path, monkeypatch, policy):
    cfg, repo = project(tmp_path, monkeypatch)
    pr = use_pr_policy(tmp_path, monkeypatch, repo) if policy == "pr" else None
    iid = capture(cfg)
    req = _publish_for_campaign(cfg, monkeypatch, repo, iid)
    base = _git(repo, "rev-parse", "main").strip()

    cid = add_idea_campaign(cfg, monkeypatch, iid)
    assert re.fullmatch(rf"{req}-\d{{8}}-[0-9a-f]{{4}}", cid)
    st = S.read_state(cfg, cid)
    branch, worktree = st["repo"]["branch"], st["repo"]["worktree"]
    assert branch == f"nw/{cid}" and Path(worktree).name == cid
    assert not [x for x in (cid, branch, worktree) if iid in x]
    assert st["idea"]["id"] == iid and idea(cfg, iid).properties["CAMPAIGN"] == cid
    again = run_cli(cfg, monkeypatch, ["queue", "add", iid, "--yes"])
    assert again.exit_code != 0 and f"already has an active campaign {cid}" in again.output

    Q.tick(cfg)
    script(tmp_path, [spec_with_req(2, iid, req), reviewed(), finish_impl(iid), conformance_pass()])
    tick_until(cfg, cid, {"MERGED", "HANDED_OFF", "PARKED"})
    st = S.read_state(cfg, cid)
    assert st["state"] == ("HANDED_OFF" if pr is not None else "MERGED"), st.get("park")
    ref = f"origin/{branch}" if pr is not None else "main"
    messages = _git(repo, "log", f"{base}..{ref}", "--format=%B")
    assert f"nw({cid}): " in messages and iid not in messages
    if pr is not None:
        assert pr["title"] and iid not in pr["title"]
        campaign = pr["body"].split("## Campaign", 1)[1]
        assert f"- id: `{cid}`" in campaign and iid not in campaign


def test_unlinked_idea_campaign_keeps_the_idea_id(tmp_path, monkeypatch):
    cfg, _ = project(tmp_path, monkeypatch)
    iid = capture(cfg)
    assert Q.plan_add_idea(cfg, iid)["campaign"].startswith(f"{iid}-")


@pytest.mark.parametrize("change", ["set", "removed", "replaced"])
def test_apply_refuses_a_plan_made_before_req_changed(tmp_path, monkeypatch, change):
    cfg, repo = project(tmp_path, monkeypatch, with_epic=True)
    iid = capture(cfg)
    if change != "set":
        _publish_for_campaign(cfg, monkeypatch, repo, iid)
    plan = Q.plan_add_idea(cfg, iid, set_epic="SPEC-0100")
    assert plan["set_epic"] == "SPEC-0100"

    if change == "set":
        _publish_for_campaign(cfg, monkeypatch, repo, iid)
    elif change == "removed":
        OW.clear_property(cfg, idea(cfg, iid), "REQ")
    else:                               # a second request with the same public text, so no drift
        other = capture(cfg)
        req = _publish_for_campaign(cfg, monkeypatch, repo, other)
        assert req != idea(cfg, iid).properties["REQ"]
        OW.set_property(cfg, idea(cfg, iid), "REQ", req)

    with pytest.raises(ValueError, match=f"{iid}'s :REQ: changed since the plan"):
        Q.apply_add_idea(cfg, plan)
    assert S.list_campaigns(cfg) == []
    props = idea(cfg, iid).properties
    assert "EPIC" not in props and "CAMPAIGN" not in props
