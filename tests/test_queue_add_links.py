"""SPEC-0726: `nw queue add` of an item without its idea or epic link is refused or recorded.
Temporary repo, idea store and data dir; dates are set on both sides of the rule's day."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import test_agentic_remainders as REM

from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright import spec_links
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import idea_actions as IA
from nightwright.agentic.dashboard import roadmap_actions as RA
from test_agentic_e2e import SPEC_ACCEPTED, make_cfg, make_repo, run_cli, script, write_review
from test_agentic_remainders import LANES, World

pytestmark = pytest.mark.fast

CUTOVER = spec_links.LINKS_REQUIRED_FROM     # read before the conftest fixture moves it
NEW, OLD = "2026-12-28", "2026-12-27"
EPIC, PLAIN = "SPEC-0900", "SPEC-0901"
TEMPLATE = Path(__file__).resolve().parent.parent / "docs" / "specs" / "TEMPLATE.md"
LINKS = "source_idea: none\nparent: none\n"


@pytest.fixture(autouse=True)
def _real_day(monkeypatch):
    monkeypatch.setattr(spec_links, "LINKS_REQUIRED_FROM", CUTOVER)


class Ctx:
    def __init__(self, tmp_path, monkeypatch):
        self.repo = make_repo(tmp_path, review=False)
        self.cfg = make_cfg(tmp_path, self.repo, script(tmp_path, []))
        self.monkeypatch = monkeypatch
        self.spec(900, "kind: epic\nsource_idea: none\n")
        self.spec(901, LINKS)

    def spec(self, number, extra="", created=NEW):
        sid = f"SPEC-{number:04d}"
        path = self.repo / "docs" / "specs" / f"{number:04d}-x.md"
        text = SPEC_ACCEPTED.format(id=sid, extra=extra)
        text = text.replace("created: 2026-10-25\n",
                            f"created: {created}\n" if created else "")
        path.write_text(text)
        write_review(self.cfg, path, sid)
        return sid

    def idea(self, created=NEW, epic=None, title="Add a thing"):
        iid = OW.add_idea(self.cfg, title)[2]
        if created:
            OW.set_property(self.cfg, self.task(iid), "CREATED", f"[{created}]")
        else:
            OW.clear_property(self.cfg, self.task(iid), "CREATED")
        if epic:
            OW.set_property(self.cfg, self.task(iid), "EPIC", epic)
        return iid

    def task(self, iid):
        ORG.invalidate_tasks_cache()
        return Q._idea_task(self.cfg, iid)

    def epic_of(self, iid):
        return self.task(iid).properties.get("EPIC")

    def add(self, *args):
        return run_cli(self.cfg, self.monkeypatch, ["queue", "add", *args])

    def campaigns(self):
        return S.list_campaigns(self.cfg, include_terminal=True)

    def ideas_text(self):
        with open(self.cfg["org_ideas_file"], encoding="utf-8") as fh:
            return fh.read()


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    return Ctx(tmp_path, monkeypatch)


def flat(result):
    return " ".join(result.output.split())


def test_the_rule_starts_on_the_day_in_the_spec():
    assert CUTOVER == NEW


# ---- specs ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("extra,keys", [
    ("", ("source_idea", "parent")),
    ("source_idea: none\n", ("parent",)),
    ("parent: none\n", ("source_idea",)),
])
@pytest.mark.parametrize("force", [(), ("--force",)])
def test_a_new_spec_without_a_link_is_refused(ctx, extra, keys, force):
    sid = ctx.spec(2, extra)
    r = ctx.add(sid, "--yes", *force)
    assert r.exit_code != 0, r.output
    named = ", ".join(f"'{k}'" for k in keys)
    assert f"{sid} is missing {named}: add the line(s)" in flat(r)
    assert ctx.campaigns() == []


@pytest.mark.parametrize("extra", [LINKS, "source_request: REQ-0001\nparent: SPEC-0900\n"])
def test_a_linked_spec_queues_without_a_warning(ctx, extra):
    sid = ctx.spec(2, extra)
    r = ctx.add(sid, "--yes", "--json")
    assert r.exit_code == 0, r.output
    assert "link_warnings" not in json.loads(r.output)
    assert [c["spec_id"] for c in ctx.campaigns()] == [sid]


@pytest.mark.parametrize("created", [OLD, None])
def test_an_older_or_undated_spec_queues_with_a_warning(ctx, created):
    sid = ctx.spec(2, created=created)
    r = ctx.add(sid)
    assert r.exit_code == 0, r.output
    assert f"! {sid} is missing 'source_idea', 'parent'" in flat(r)
    r = ctx.add(sid, "--yes", "--json")
    assert r.exit_code == 0, r.output
    [warning] = json.loads(r.output)["link_warnings"]
    assert "'source_idea', 'parent'" in warning
    assert len(ctx.campaigns()) == 1


# ---- ideas ---------------------------------------------------------------------------------------

def test_a_new_idea_without_an_epic_is_refused_and_unchanged(ctx):
    iid = ctx.idea()
    before = ctx.ideas_text()
    r = ctx.add(iid, "--yes")
    assert r.exit_code != 0, r.output
    assert f"{iid} has no epic link: pass --set-epic SPEC-NNNN or --no-epic" in flat(r)
    assert ctx.campaigns() == [] and ctx.ideas_text() == before


@pytest.mark.parametrize("epic", [EPIC, "none"])
def test_a_recorded_epic_queues_unchanged(ctx, epic):
    iid = ctx.idea(epic=epic)
    r = ctx.add(iid, "--yes", "--json")
    assert r.exit_code == 0, r.output
    plan = json.loads(r.output)
    assert "link_warnings" not in plan and "set_epic" not in plan
    assert ctx.epic_of(iid) == epic


@pytest.mark.parametrize("flags,written,recorded", [
    (("--no-epic",), "none", None),
    (("--set-epic", "none"), "none", None),
    (("--set-epic", EPIC), EPIC, EPIC),
    (("--set-epic", EPIC.lower()), EPIC, EPIC),
])
def test_the_epic_is_written_and_reaches_the_campaign(ctx, flags, written, recorded):
    iid = ctx.idea()
    before = ctx.ideas_text()
    r = ctx.add(iid, "--json", *flags)
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["set_epic"] == written
    assert ctx.campaigns() == [] and ctx.ideas_text() == before
    r = ctx.add(iid, "--yes", *flags)
    assert r.exit_code == 0, r.output
    assert ctx.epic_of(iid) == written
    [campaign] = ctx.campaigns()
    assert campaign["idea"]["epic"] == recorded
    assert ctx.task(iid).properties["CAMPAIGN"] == campaign["id"]


def test_the_same_epic_is_accepted(ctx):
    iid = ctx.idea(epic=EPIC)
    r = ctx.add(iid, "--set-epic", EPIC, "--yes", "--json")
    assert r.exit_code == 0, r.output
    assert "set_epic" not in json.loads(r.output) and ctx.epic_of(iid) == EPIC


@pytest.mark.parametrize("epic", ["SPEC-9999", PLAIN, "IDEA-001", ""])
def test_set_epic_needs_an_epic_spec(ctx, epic):
    iid = ctx.idea()
    r = ctx.add(iid, "--set-epic", epic, "--yes")
    assert r.exit_code != 0, r.output
    assert "not a spec of `kind: epic` in project Meta-Tools" in flat(r)
    assert ctx.campaigns() == [] and ctx.epic_of(iid) is None


def test_set_epic_does_not_change_another_value(ctx):
    iid = ctx.idea(epic="none")
    r = ctx.add(iid, "--set-epic", EPIC, "--yes")
    assert r.exit_code != 0, r.output
    assert f"nw idea epic {iid} --set {EPIC}" in flat(r)
    assert ctx.campaigns() == [] and ctx.epic_of(iid) == "none"


@pytest.mark.parametrize("flags", [("--set-epic", EPIC), ("--no-epic",)])
def test_the_epic_flags_are_refused_for_a_spec(ctx, flags):
    sid = ctx.spec(2, LINKS)
    r = ctx.add(sid, *flags, "--yes")
    assert r.exit_code != 0, r.output
    assert "a spec's epic is its `parent:` line" in flat(r)
    assert ctx.campaigns() == []


@pytest.mark.parametrize("args,words", [
    (("--set-epic", EPIC, "--no-epic"), "not both"),
    (("--set-epic", EPIC, "--epic", EPIC), "cannot be combined with --epic"),
    (("--no-epic", "--epic", EPIC), "cannot be combined with --epic"),
])
def test_conflicting_flags_are_a_usage_error(ctx, args, words):
    r = ctx.add(ctx.idea(), *args, "--yes")
    assert r.exit_code == 2 and words in flat(r), r.output
    assert ctx.campaigns() == []


@pytest.mark.parametrize("created", [OLD, None])
def test_an_older_or_undated_idea_queues_with_a_warning(ctx, created):
    iid = ctx.idea(created=created)
    r = ctx.add(iid)
    assert r.exit_code == 0, r.output
    assert f"! {iid} has no epic link; queued because" in flat(r)
    r = ctx.add(iid, "--yes", "--json")
    assert r.exit_code == 0, r.output
    assert len(json.loads(r.output)["link_warnings"]) == 1
    assert len(ctx.campaigns()) == 1 and ctx.epic_of(iid) is None


def test_apply_checks_the_live_idea_again(ctx):
    iid = ctx.idea(epic=EPIC)
    plan = Q.plan_add_idea(ctx.cfg, iid)
    OW.clear_property(ctx.cfg, ctx.task(iid), "EPIC")
    with pytest.raises(ValueError, match="has no epic link"):
        Q.apply_add_idea(ctx.cfg, plan)
    assert ctx.campaigns() == []


# ---- batches -------------------------------------------------------------------------------------

def test_a_refused_item_blocks_the_batch_unless_skipped(ctx):
    good, bad = ctx.spec(2, LINKS), ctx.spec(3)
    iid = ctx.idea()
    r = ctx.add(good, bad, iid, "--yes", "--json")
    assert r.exit_code != 0, r.output
    errors = {i["id"]: i.get("error", "") for i in json.loads(r.output)["items"]}
    assert "is missing" in errors[bad] and "no epic link" in errors[iid] and not errors[good]
    assert ctx.campaigns() == []
    r = ctx.add(good, bad, iid, "--yes", "--skip-invalid")
    assert r.exit_code != 0, r.output
    assert [c["spec_id"] for c in ctx.campaigns()] == [good]


@pytest.mark.parametrize("flags,written", [(("--no-epic",), "none"),
                                           (("--set-epic", EPIC), EPIC)])
def test_set_epic_reaches_every_idea_of_a_batch(ctx, flags, written):
    first, second = ctx.idea(), ctx.idea(title="Add another thing")
    sid = ctx.spec(2, LINKS)
    r = ctx.add(first, second, sid, *flags, "--yes", "--skip-invalid", "--json")
    items = {i["id"]: i for i in json.loads(r.output)["items"]}
    assert "`parent:` line" in items[sid]["error"]
    assert items[first]["written"] and items[second]["written"]
    assert [ctx.epic_of(first), ctx.epic_of(second)] == [written, written]
    assert [c["idea"]["epic"] for c in ctx.campaigns()] == [
        None if written == "none" else written] * 2


def test_a_batch_reports_the_warnings(ctx):
    sid, iid = ctx.spec(2, created=OLD), ctx.idea(created=OLD)
    r = ctx.add(sid, iid)
    assert r.exit_code == 0, r.output
    assert f"! {sid} is missing" in flat(r) and f"! {iid} has no epic link" in flat(r)
    r = ctx.add(sid, iid, "--yes", "--json")
    assert r.exit_code == 0, r.output
    assert all(i["plan"]["link_warnings"] for i in json.loads(r.output)["items"])


def test_the_epic_expansion_is_checked_like_any_other(ctx):
    sid = ctx.spec(2, f"parent: {EPIC}\n")                # no `source_idea`
    r = ctx.add("--epic", EPIC, "--yes", "--json")
    assert r.exit_code != 0, r.output
    errors = {i["id"]: i.get("error", "") for i in json.loads(r.output)["items"]}
    assert "'source_idea'" in errors[sid]
    assert ctx.campaigns() == []


# ---- other callers -------------------------------------------------------------------------------

def test_the_dashboard_adds_answer_409_with_the_refusal(ctx):
    iid, sid = ctx.idea(), ctx.spec(2)
    for call, words in ((lambda: IA._check(ctx.cfg, iid), "has no epic link"),
                        (lambda: RA._check(ctx.cfg, sid, "add"), "is missing 'source_idea'")):
        with pytest.raises(Exception) as caught:
            call()
        assert getattr(caught.value, "status", None) == 409, repr(caught.value)
        assert words in str(caught.value)


def test_the_remainder_filer_records_that_a_part_has_no_epic(tmp_path, monkeypatch):
    monkeypatch.setattr(spec_links, "LINKS_REQUIRED_FROM", "2000-01-01")   # its ideas are new
    with_parent = REM._spec
    monkeypatch.setattr(REM, "_spec", lambda *a, **kw: with_parent(*a, **kw).replace(
        "parent: SPEC-0600\n", ""))                       # an original with no epic
    w = World(tmp_path, monkeypatch)
    w.start()
    assert w.ideas()[LANES].properties["EPIC"] == "none"
    assert w.parts()[LANES]["idea"]["epic"] is None


# ---- outside projects (SPEC-0850) ----------------------------------------------------------------

@pytest.fixture
def acme(ctx, tmp_path):
    """A second project, `acme`, with its own repository."""
    home = tmp_path / "acme-home"
    home.mkdir()
    repo = make_repo(home, review=False)
    ctx.cfg["outbox_targets"] = {"acme": {"repo_path": str(repo)}}
    shutil.copy(TEMPLATE, ctx.repo / "docs" / "specs")       # what an outbound spec starts from
    return repo


def acme_idea(ctx, created=NEW, epic=None):
    iid = ctx.idea(created=created, epic=epic)
    OW.set_property(ctx.cfg, ctx.task(iid), "PROJECT", "acme")
    return iid


def promote(ctx, verb, iid, specs_dir):
    args = {"queue": ["queue", "add", iid, "--yes"],
            "new": ["spec", "new", "--from-idea", iid],
            "reserve": ["spec", "reserve", "--specs-dir", str(specs_dir), "--from-idea", iid]}[verb]
    return run_cli(ctx.cfg, ctx.monkeypatch, args)


VERBS = ["queue", "new", "reserve"]


@pytest.mark.parametrize("created", [NEW, OLD])
@pytest.mark.parametrize("verb", VERBS)
def test_an_outside_idea_needs_no_epic(ctx, acme, verb, created):
    iid = acme_idea(ctx, created)
    r = promote(ctx, verb, iid, acme / "docs" / "specs")
    assert r.exit_code == 0, r.output
    assert "epic link" not in flat(r)
    assert ctx.epic_of(iid) is None
    if verb == "queue":
        [campaign] = ctx.campaigns()
        assert campaign["project"] == "acme" and campaign["idea"]["epic"] is None
    elif verb == "new":
        [spec] = (Path(ctx.cfg["outbox_dir"]) / "acme").glob("ACME-0001-*.md")
        assert "\nparent: none\n" in spec.read_text()
    else:
        assert "parent: none" in r.stderr


@pytest.mark.parametrize("fault,words", [("unknown", "an unknown epic"),
                                         ("conflict", "conflicting epics")])
@pytest.mark.parametrize("verb", VERBS)
def test_an_outside_idea_with_a_bad_epic_is_still_refused(ctx, acme, verb, fault, words):
    iid = acme_idea(ctx, epic="SPEC-9999" if fault == "unknown" else EPIC)
    if fault == "conflict":
        ctx.spec(902, "kind: epic\nsource_idea: none\n")
        path = ctx.repo / "docs" / "specs" / "0902-x.md"
        path.write_text(path.read_text() + f"\n## Breakdown / sub-specs\n\n- [ ] existing {iid}\n")
    before = ctx.ideas_text()
    r = promote(ctx, verb, iid, acme / "docs" / "specs")
    assert r.exit_code != 0 and words in flat(r), r.output
    assert ctx.campaigns() == [] and ctx.ideas_text() == before


@pytest.mark.parametrize("verb", ["new", "reserve"])
def test_an_own_idea_without_an_epic_is_still_refused(ctx, acme, verb):
    iid = ctx.idea()
    before = ctx.ideas_text()
    r = promote(ctx, verb, iid, ctx.repo / "docs" / "specs")
    assert r.exit_code != 0 and f"{iid} has no epic link" in flat(r), r.output
    assert ctx.ideas_text() == before


def test_a_reserve_without_a_specs_dir_is_nightwrights_own(ctx, acme):
    iid = acme_idea(ctx)
    r = run_cli(ctx.cfg, ctx.monkeypatch, ["spec", "reserve", "--from-idea", iid])
    assert r.exit_code != 0 and f"{iid} has no epic link" in flat(r), r.output
    assert ctx.epic_of(iid) is None


# ---- SPEC-0854: a pull-request project without its git remote -----------------------------------

def _merge(ctx, policy, remote=None):
    path = ctx.repo / ".nw" / "project.yaml"
    text = path.read_text()
    assert "policy: merge" in text and "remote: origin" in text
    path.write_text(text.replace("policy: merge", f"policy: {policy}")
                    .replace("remote: origin", f"remote: {remote or 'origin'}"))


@pytest.mark.parametrize("policy,remote", [("pr", None), ("draft-pr", "upstream")])
@pytest.mark.parametrize("kind", ["spec", "idea"])
@pytest.mark.parametrize("yes", [(), ("--yes",)])
def test_add_without_the_remote_is_refused(ctx, policy, remote, kind, yes):
    item = ctx.spec(2, LINKS) if kind == "spec" else ctx.idea(created=OLD)
    _merge(ctx, policy, remote)
    before = ctx.ideas_text() if kind == "idea" else None
    r = ctx.add(item, *yes)
    name = remote or "origin"
    assert r.exit_code != 0, r.output
    assert (f"`Meta-Tools` merges by `{policy}` but its repository has no git remote `{name}`; "
            f"add it (`git remote add {name} <url>`) or set `merge.policy: merge` in "
            "`.nw/project.yaml`") in flat(r)
    assert ctx.campaigns() == []
    if kind == "idea":
        assert ctx.ideas_text() == before


def test_add_refuses_each_item_of_a_batch_without_the_remote(ctx):
    sid, iid = ctx.spec(2, LINKS), ctx.idea(created=OLD)
    _merge(ctx, "pr")
    r = ctx.add(sid, iid, "--yes", "--skip-invalid")
    assert flat(r).count("no git remote `origin`") == 2, r.output
    assert ctx.campaigns() == []


@pytest.mark.parametrize("policy,remote", [("pr", "origin"), ("draft-pr", "upstream"),
                                           ("merge", None)])
@pytest.mark.parametrize("kind", ["spec", "idea"])
def test_add_with_the_remote_or_merge_policy_is_accepted(ctx, policy, remote, kind):
    item = ctx.spec(2, LINKS) if kind == "spec" else ctx.idea(created=OLD)
    if remote:
        _merge(ctx, policy, remote)
        subprocess.run(["git", "-C", str(ctx.repo), "remote", "add", remote,
                        "https://example.invalid/x.git"], check=True)
    r = ctx.add(item)
    assert r.exit_code == 0, r.output
    r = ctx.add(item, "--yes")
    assert r.exit_code == 0, r.output
    assert len(ctx.campaigns()) == 1


@pytest.mark.parametrize("error", [OSError("no git"), subprocess.TimeoutExpired("git", 10)])
def test_a_remote_that_cannot_be_asked_counts_as_missing(tmp_path, monkeypatch, error):
    def fail(*a, **k):
        raise error
    monkeypatch.setattr(P.subprocess, "run", fail)
    assert P.missing_remote(tmp_path, {"merge": {"policy": "pr"}}) == "origin"
