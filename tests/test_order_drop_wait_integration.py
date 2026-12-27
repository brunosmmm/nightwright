"""SPEC-0759: `nw queue order list` and `apply` on queued campaigns with a written scout cache."""
import json
import shlex
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from nightwright import org_write as OW
from nightwright.agentic import ordering as O
from nightwright.agentic import ordering_facts as F
from nightwright.agentic import ordering_scout as SC
from nightwright.agentic import ordering_store as ST
from nightwright.agentic import remainders as RM
from nightwright.agentic import runner as R
from nightwright.agentic import store as S
from nightwright.cli import cli

from test_agentic_e2e import SPEC_ACCEPTED, _git, _write, make_cfg, make_repo, script, write_review

pytestmark = pytest.mark.integration

SPECS = ("SPEC-0001", "SPEC-0002", "SPEC-0003", "SPEC-0004")    # 1627, 1628, 1629, 1606


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Four specs, each the `:SPEC:` of one idea, queued in order; no model may be called."""
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    for name in ("NW_MAILBOX_ADDR", "NW_AGENTIC_RUNNER", "NW_AGENTIC_FAKE_SCRIPT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(R, "select_runner", lambda *a, **k: pytest.fail("a model was called"))
    for n, spec in enumerate(SPECS[1:], 2):
        path = _write(repo, f"docs/specs/000{n}-part.md",
                      SPEC_ACCEPTED.format(id=spec, extra="") + f"\n## Design\n\nNumber {n}.\n")
        write_review(cfg, path, spec)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "specs")
    ideas = [OW.add_idea(cfg, f"work {spec}", extra_props=(("SPEC", spec),))[2] for spec in SPECS]
    for spec in SPECS:
        nw("add", spec, "--yes")
    cids = [next(s["id"] for s in S.list_campaigns(cfg, spec_id=spec)) for spec in SPECS]
    return SimpleNamespace(cfg=cfg, repo=repo, ideas=ideas, cids=cids)


def nw(*args):
    r = CliRunner().invoke(cli, ["queue", *args])
    assert r.exit_code == 0, r.output
    return r.output


def wait(env, n, on, by="conductor"):
    nw("after", env.cids[n], "--add", env.ideas[on], "--by", by, "--yes")


def scouted(env, needs):
    """Disjoint files per campaign; `(waiting, waited on)` of `needs` is `yes`, the rest `no`."""
    entries = F.collect(env.cfg)["campaigns"]
    keys = [SC.text_key(entries[c]) for c in env.cids]
    doc = SC._empty()
    doc["files"] = {k: [f"gates/{n}.sh"] for n, k in enumerate(keys)}
    doc["needs"] = {SC.pair_key(a, b): "yes" if (i, j) in needs else "no"
                    for i, a in enumerate(keys) for j, b in enumerate(keys) if i != j}
    SC._save(env.cfg, doc)


def listing():
    return json.loads(nw("order", "list", "--json"))


def apply(*args):
    r = CliRunner().invoke(cli, ["queue", "order", "apply", "--json", "--by", "conductor", *args])
    assert r.exit_code == 0, r.output
    return json.loads(r.output)["items"]


def after(env, n):
    return [e["ref"] for e in S.read_state(env.cfg, env.cids[n]).get("after") or []]


def edit_notes(env, n):
    return [e for e in S.read_ledger(env.cfg, env.cids[n], types=("note",))
            if "after: " in json.dumps(e)]


def snapshot(cfg):
    return {str(p): (p.stat().st_mtime_ns, p.read_bytes())
            for p in S.Path(cfg["data_dir"]).rglob("*") if p.is_file()}


def chain(env, locked=()):
    for n in (1, 2, 3):
        wait(env, n, n - 1, "human" if n in locked else "conductor")
    scouted(env, {(2, 1), (3, 1)})


def test_list_shows_the_removals_and_their_commands(env):
    chain(env)
    before = snapshot(env.cfg)
    out = listing()
    text = nw("order", "list")
    assert snapshot(env.cfg) == before
    one, two = [r for r in out["suggestions"] if r["rule"] == "drop_wait"]
    assert (one["target"], one["other"]) == (env.cids[1], env.ideas[0])
    assert two["edit"]["drop_wait"] == {
        "campaign": env.cids[3], "ref": env.ideas[2], "add": [env.cids[1]]}
    command = f"nw queue after {env.cids[3]} --remove {env.ideas[2]} --add {env.cids[1]}"
    assert command in text and "run `list` again after each removal" in text

    nw(*shlex.split(command)[2:], "--yes")
    assert after(env, 3) == [env.cids[1]]
    assert [r["target"] for r in listing()["suggestions"]] == [env.cids[1]]


@pytest.mark.parametrize("write", [False, True])
def test_apply_dry_and_written_with_locked_waits(env, write):
    chain(env, locked=(3,))
    flag = ["--yes"] if write else []
    before = snapshot(env.cfg)
    first, second = apply(*flag)
    done = "applied" if write else "would apply"
    assert first["status"] == done
    assert second["status"] == "skipped" and "locked" in second["reason"]
    if not write:
        assert snapshot(env.cfg) == before
    (named,) = apply(second["id"], *flag)
    assert named["status"] == done
    if not write:
        assert snapshot(env.cfg) == before
        return
    assert [after(env, n) for n in range(4)] == [
        [], [], [env.ideas[1]], [env.cids[1]]]
    st = S.read_state(env.cfg, env.cids[3])
    assert [(r["ref"], r["by"]) for r in st["after_removed"]] == [(env.ideas[2], "conductor")]
    assert [(e["ref"], e["kind"], e["by"]) for e in st["after"]] == [
        (env.cids[1], "campaign", "conductor")]
    assert len(edit_notes(env, 3)) == 2             # the wait set up, then one edit for both
    assert listing()["suggestions"] == []


@pytest.mark.parametrize("write", [False, True])
def test_a_removal_an_earlier_one_made_unsafe_is_skipped(env, write):
    wait(env, 1, 0)
    wait(env, 2, 0)
    wait(env, 3, 1)
    wait(env, 3, 2)
    scouted(env, {(1, 0), (2, 0), (3, 0)})
    assert len(listing()["suggestions"]) == 2
    first, second = apply(*(["--yes"] if write else []))
    assert first["status"] == ("applied" if write else "would apply")
    assert (second["status"], second["reason"]) == (
        "skipped", "no longer safe after an earlier edit")
    if write:
        assert after(env, 3) == [env.ideas[2]]


def test_an_unreadable_cache_gives_no_removal_and_is_named(env):
    chain(env)
    SC.cache_path(env.cfg).write_text("{broken")
    out = listing()
    assert out["suggestions"] == []
    assert [p for p in out["problems"] if p.startswith(SC.UNREADABLE)]
    assert SC.UNREADABLE in nw("order", "list")
    assert ST.compute(env.cfg, None)[0]["needs"] == {}


def test_facts_carry_scout_answers_of_the_current_texts_only(env):
    chain(env)
    facts = F.collect(env.cfg)
    a, b, _c, d = env.cids
    assert facts["campaigns"][a]["scout_files"] == ["gates/0.sh"]
    assert facts["needs"][d][b] == "yes" and facts["needs"][b][a] == "no"
    assert facts["campaigns"][d]["waits"] == {env.ideas[2]: [env.ideas[2]]}
    path = S.Path(S.read_state(env.cfg, a)["repo"]["root"]) / "docs" / "specs"
    (spec,) = path.glob("0001-*.md")
    spec.write_text(spec.read_text() + "\nChanged.\n")
    facts = F.collect(env.cfg)
    assert facts["campaigns"][a]["scout_files"] is None and a not in facts["needs"]


def set_front(env, spec_file, line):
    path = env.repo / "docs" / "specs" / spec_file
    text = path.read_text()
    assert text.startswith("---\n")
    path.write_text(f"---\n{line}\n" + text[4:])


@pytest.mark.parametrize("status,suggested", [("done", True), ("accepted", False)])
def test_a_prerequisites_met_dependency_does_not_block_the_removal(env, status, suggested):
    _write(env.repo, "docs/specs/0009-old.md",
           f"---\nid: SPEC-0009\ntitle: old\nstatus: {status}\n---\n\nBuilt by hand.\n")
    (first,) = (env.repo / "docs" / "specs").glob("0001-*.md")
    set_front(env, first.name, "depends_on: [SPEC-0009]")
    wait(env, 1, 0)
    scouted(env, set())
    facts = F.collect(env.cfg)
    graph = O.wait_graph(facts["campaigns"])
    assert facts["campaigns"][env.cids[0]]["depends_on"] == ["SPEC-0009"]
    assert graph[env.cids[0]] == (set() if suggested else {"ref:SPEC-0009"})
    found = [(r["rule"], r["target"]) for r in listing()["suggestions"]]
    assert found == ([("drop_wait", env.cids[1])] if suggested else [])


def start(env, n):
    """Open the campaign's planned branch and worktree; returns its spec file there."""
    st = S.read_state(env.cfg, env.cids[n])
    where = st["repo"]
    _git(env.repo, "worktree", "add", "-q", "-b", where["branch"], where["worktree"], "main")
    S.write_state(env.cfg, st["id"], {**st, "state": "IMPLEMENTING"})
    return S.Path(where["worktree"]) / st["spec"]["rel_path"]


def split(spec, *lines):
    text = spec.read_text().split("\n## Split remainders\n")[0]
    spec.write_text(text + "\n## Split remainders\n\n" + "".join(f"- {x}\n" for x in lines))


def test_the_parts_of_an_unmerged_prerequisite_are_read_from_its_worktree(env):
    one, two, three = env.ideas[:3]
    deeper = OW.add_idea(env.cfg, "a part of a part")[2]
    wait(env, 3, 0)
    # `two` is a filed line, `three` is filed only in the split record, `deeper` is a part of `two`
    split(start(env, 0), f"{two} — Two — scope", "Third part — scope")
    record = S.campaign_dir(env.cfg, env.cids[0]) / RM.RECORD
    record.write_text(json.dumps(
        {"parts": {"third part": {"title": "Third part", "idea_id": three}}}))
    second = start(env, 1)
    split(second, f"{deeper} — Deeper — scope")

    def waited():
        return F.collect(env.cfg)["campaigns"][env.cids[3]]["waits"][one]

    def removed():
        return [r["target"] for r in listing()["suggestions"] if r["rule"] == "drop_wait"]

    scouted(env, set())
    assert waited() == [one, two, three, deeper]
    assert removed() == []                                  # `deeper` has no campaign
    split(second)
    scouted(env, set())
    assert waited() == [one, two, three]
    assert removed() == [env.cids[3]]
    scouted(env, {(3, 2)})                                  # the part only the record files
    assert removed() == []


@pytest.mark.parametrize("state,key", [("WAITING", "waiting"), ("PARKED", "park")])
def test_facts_read_where_a_stopped_campaign_resumes(env, state, key):
    st = S.read_state(env.cfg, env.cids[0])
    S.write_state(env.cfg, st["id"], {**st, "state": state, key: {"resume_to": "GATING"}})
    facts = F.collect(env.cfg)["campaigns"]
    assert facts[env.cids[0]]["resume_to"] == "GATING"
    assert facts[env.cids[1]]["resume_to"] is None


@pytest.mark.parametrize("write", [False, True])
def test_a_wait_a_person_sets_after_the_computation_is_skipped(env, monkeypatch, write):
    chain(env)
    real = ST.compute

    def then_a_person(*args, **kw):
        out = real(*args, **kw)
        monkeypatch.setattr(ST, "compute", real)
        st = S.read_state(env.cfg, env.cids[1])
        S.write_state(env.cfg, st["id"],
                      {**st, "after": [{**e, "by": "human"} for e in st["after"]]})
        return out

    monkeypatch.setattr(ST, "compute", then_a_person)
    first, second = apply(*(["--yes"] if write else []))
    assert (first["target"], first["status"]) == (env.cids[1], "skipped")
    assert first["reason"] == "locked; name its id to apply it"
    assert second["status"] == ("applied" if write else "would apply")
    assert after(env, 1) == [env.ideas[0]]
