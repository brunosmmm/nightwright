"""SPEC-0820: `nw queue amend` accepts a human-ordered edit of a campaign's accepted spec."""
import hashlib
import json
from pathlib import Path

import pytest

from test_agentic_e2e import (PROJECT_YAML, SPEC_ACCEPTED, _git, _git_env,  # noqa: F401
                              _write, added, impl_done, make_cfg, make_repo, run_cli, script,
                              write_review)
from nightwright.agentic import close as CL
from nightwright.agentic import decisions as DEC
from nightwright.agentic import escalations as ESC
from nightwright.agentic import gitops as G
from nightwright.agentic import journey as J
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.agentic import timeline as TL

pytestmark = pytest.mark.fast

REL = "docs/specs/0001-trivial.md"
CRITERIA = """- [ ] feature.txt exists
- [ ] the second criterion
      with a continuation line"""
SPEC = SPEC_ACCEPTED.format(id="SPEC-0001", extra="").replace("- [ ] feature.txt exists", CRITERIA)
REGEN = "cat docs/specs/0001-trivial.md > gen.txt"
REASON = "the human wants a third thing"


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.mp = monkeypatch
        for name in ("NW_PERSONA_RUN", "NW_PERSONA", "NW_MAILBOX_ADDR"):
            monkeypatch.delenv(name, raising=False)
        self.repo = make_repo(tmp_path, review=False)
        spec = _write(self.repo, REL, SPEC)
        write_review({"data_dir": str(tmp_path / "data")}, spec, "SPEC-0001")
        _write(self.repo, ".nw/project.yaml",
               PROJECT_YAML.format(policy="merge", lint_required="true").replace(
                   "  remote: origin\n",
                   f"  remote: origin\n  regenerate:\n    - {{path: gen.txt, cmd: '{REGEN}'}}\n"))
        _write(self.repo, "gen.txt", SPEC)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "spec and regenerate")
        self.cfg = make_cfg(tmp_path, self.repo, script(tmp_path, [impl_done()] * 6))
        self.cid = added(self.cfg, monkeypatch)
        self.cli("queue", "tick")
        self.cli("queue", "park", self.cid, "--reason", "change the spec", "--yes")
        st = self.state()
        assert st["state"] == "PARKED", st
        self.wt = Path(st["repo"]["worktree"])
        self.spec = self.wt / REL
        self.copy = S.campaign_dir(self.cfg, self.cid) / CL.SPEC_AT_OPEN

    def cli(self, *args):
        r = run_cli(self.cfg, self.mp, list(args))
        assert r.exit_code == 0, r.output
        return r

    def amend(self, *extra, reason=REASON):
        return run_cli(self.cfg, self.mp,
                       ["queue", "amend", self.cid, "--reason", reason, *extra])

    def amended(self, *extra):
        r = self.amend("--yes", *extra)
        assert r.exit_code == 0, r.output
        return self.state()

    def state(self):
        return S.read_state(self.cfg, self.cid)

    def patch(self, fn):
        st = self.state()
        fn(st)
        S.write_state(self.cfg, self.cid, st)

    def edit(self, old, new):
        text = self.spec.read_text()
        assert old in text, old
        self.spec.write_text(text.replace(old, new, 1))

    def release_the_hold(self):
        """The fixture's park is the human's, which only the human releases (SPEC-0631)."""
        self.patch(lambda st: st["park"].pop("park_request", None))

    def change(self):
        self.edit("the second criterion", "a reworded criterion")

    def head(self):
        return _git(self.wt, "rev-parse", "HEAD")

    def committed(self):
        return G.git(self.wt, "show", f"HEAD:{REL}", binary=True).stdout

    def events(self, kind):
        return S.read_ledger(self.cfg, self.cid, types=[kind])

    def snapshot(self):
        return (self.state(), S.read_ledger(self.cfg, self.cid),
                DEC.read(self.cfg, campaign=self.cid), self.head(),
                _git(self.wt, "status", "--porcelain"),
                self.spec.read_bytes() if self.spec.is_file() else None,
                self.copy.read_bytes() if self.copy.is_file() else None)


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def _assert_accepted(w, st):
    assert st["state"] == "IMPLEMENTING" and st["park"] is None
    assert w.copy.read_bytes() == w.committed()
    assert st["spec"]["sha256_at_open"] == hashlib.sha256(w.committed()).hexdigest()
    assert st["repo"]["head"] == w.head()
    ok, gate, _events = CL.spec_guard(w.cfg, st)
    assert ok, gate


def test_an_uncommitted_edit_is_committed_alone_and_trusted(world):
    w = world
    w.change()
    (w.wt / "work.py").write_text("unfinished\n")       # untracked work
    (w.wt / "pyproject.toml").write_text("edited\n")            # tracked, staged work
    _git(w.wt, "add", "pyproject.toml")
    before = w.head()
    assert not CL.spec_guard(w.cfg, w.state())[0]
    st = w.amended()
    _assert_accepted(w, st)
    assert _git(w.wt, "rev-parse", "HEAD~1") == before
    assert sorted(_git(w.wt, "show", "--name-only", "--format=", "HEAD").split()) == [REL,
                                                                                    "gen.txt"]
    subject = _git(w.wt, "log", "-1", "--format=%s")
    assert subject == f"nw({w.cid}): amend SPEC-0001 — {REASON}"
    assert "Co-Authored-By: nightwright test" in _git(w.wt, "log", "-1", "--format=%B")
    assert (w.wt / "work.py").read_text() == "unfinished\n"
    assert (w.wt / "pyproject.toml").read_text() == "edited\n"
    assert "a reworded criterion" in (w.wt / "gen.txt").read_text()


@pytest.mark.parametrize("regenerated", [True, False])
def test_an_already_committed_edit(world, regenerated):
    w = world
    w.change()
    if regenerated:                         # the generated file is up to date too
        (w.wt / "gen.txt").write_text(w.spec.read_text())
    _git(w.wt, "add", "-A")
    _git(w.wt, "commit", "-q", "-m", "the human's edit")
    before = w.head()
    st = w.amended()
    _assert_accepted(w, st)
    if regenerated:
        assert w.head() == before
    else:
        assert _git(w.wt, "show", "--name-only", "--format=", "HEAD").split() == ["gen.txt"]


def test_the_dry_run_shows_the_change_and_writes_nothing(world):
    w = world
    w.edit("- [ ] the second criterion", "- [x] a reworded criterion")
    before = w.snapshot()
    r = w.amend()
    assert r.exit_code == 0, r.output
    said = " ".join(r.output.split())
    assert "+- [ ] a reworded criterion" in said and "re-run with --yes" in said
    assert "a reworded criterion with a continuation line" in said
    doc = json.loads(w.amend("--json").output)
    assert doc["schema"] == "nw.queue.amend.v1"
    assert set(doc) == {"schema", "campaign", "from_sha", "diff", "unticked", "to", "by",
                        "written"}
    assert doc["written"] is False and doc["to"] == "IMPLEMENTING" and doc["by"] == "human"
    assert doc["campaign"] == w.cid and doc["from_sha"] == before[0]["spec"]["sha256_at_open"]
    assert doc["unticked"] == ["a reworded criterion with a continuation line"]
    assert "+- [ ] a reworded criterion" in doc["diff"]
    w.release_the_hold()
    before = w.snapshot()
    conductor = w.amend("--by", "conductor", "--rule", "parked.amend")
    assert conductor.exit_code == 0, conductor.output
    assert w.snapshot() == before


def test_every_refusal_writes_nothing(world):
    w = world
    w.change()
    pristine = (w.state(), w.spec.read_bytes(), w.copy.read_bytes())

    def spec_without(old, new):
        return lambda: w.edit(old, new)

    def bisect():
        _git(w.wt, "bisect", "start")

    def copy_status():
        data = w.copy.read_bytes().replace(b"status: accepted", b"status: proposed")
        w.copy.write_bytes(data)
        w.patch(lambda st: st["spec"].update(sha256_at_open=hashlib.sha256(data).hexdigest()))

    def copy_list():
        data = b"---\n- a\n---\nbody\n"
        w.copy.write_bytes(data)
        w.patch(lambda st: st["spec"].update(sha256_at_open=hashlib.sha256(data).hexdigest()))

    def symlink():
        real = w.wt / "real.md"
        w.spec.rename(real)
        w.spec.symlink_to(real)

    def held():
        w.patch(lambda st: st["park"].update(park_request={"by": "human", "detail": "wait",
                                                          "at": "2026-12-27T00:00:00"}))

    conductor = ("--by", "conductor", "--rule", "parked.amend")
    cases = [
        ("persona run", lambda: w.mp.setenv("NW_PERSONA_RUN", "1"), ("--by", "human"),
         "NW_PERSONA_RUN is set"),
        ("persona", lambda: w.mp.setenv("NW_PERSONA", "implementer"), ("--by", "human"),
         "NW_PERSONA is set"),
        ("actor", None, ("--by", "steward:Meta-Tools"), "only the human, or the conductor"),
        ("conductor without rule", w.release_the_hold, ("--by", "conductor"), "pass --rule"),
        ("human with rule", None, ("--rule", "parked.amend"), "drop --rule"),
        ("not parked", lambda: w.patch(lambda st: st.update(state="IMPLEMENTING")), (),
         "nw queue park"),
        ("held", held, conductor, "asked to hold it"),
        ("rework", lambda: w.patch(lambda st: st.update(judge_rework={"acs": ["AC1"]})), (),
         "reworked spec is not accepted"),
        ("broken worktree", bisect, (), "unfinished bisect"),
        ("no hash", lambda: w.patch(lambda st: st["spec"].pop("sha256_at_open")), (),
         "no trusted copy"),
        ("untrusted copy", lambda: w.copy.write_text("other\n"), (), "no trusted copy"),
        ("no copy", lambda: w.copy.unlink(), (), "no trusted copy"),
        ("copy status", copy_status, (), "the trusted copy's status is 'proposed'"),
        ("copy front matter", copy_list, (), "the trusted copy: front matter is not a mapping"),
        ("bad yaml", lambda: w.spec.write_text("---\nid: [\n---\nbody\n"), (),
         "the worktree spec is unreadable"),
        ("spec missing", lambda: w.spec.unlink(), (), "worktree spec is missing"),
        ("spec unreadable", symlink, (), "worktree spec is unreadable"),
        ("front matter", lambda: w.spec.write_text("---\n- a\n---\nbody\n"), (),
         "front matter is not a mapping"),
        ("id", spec_without("id: SPEC-0001", "id: SPEC-0002"), (), "`id` is 'SPEC-0002'"),
        ("size", spec_without("owner: t", "owner: t\nsize: l"), (), "`size` is 'l'"),
        ("tone", spec_without("owner: t", "owner: t\ntone: critical"), (),
         "`tone` is 'critical'"),
        ("proposed", spec_without("status: accepted", "status: proposed"), (),
         "status is 'proposed'"),
        ("nothing", lambda: w.spec.write_bytes(pristine[2].replace(b"- [ ]", b"- [x]")), (),
         "nothing to amend"),
    ]
    for name, break_it, args, message in cases:
        if break_it:
            break_it()
        before = w.snapshot()
        for extra in ((), ("--yes",)):
            r = w.amend(*args, *extra)
            assert r.exit_code != 0, (name, r.output)
            assert "".join(message.split()) in "".join(r.output.split()), (name, r.output)
        assert w.snapshot() == before, name
        for var in ("NW_PERSONA_RUN", "NW_PERSONA"):
            w.mp.delenv(var, raising=False)
        _git(w.wt, "bisect", "reset")
        S.write_state(w.cfg, w.cid, pristine[0])
        w.spec.unlink(missing_ok=True)
        (w.wt / "real.md").unlink(missing_ok=True)
        w.spec.write_bytes(pristine[1])
        w.copy.write_bytes(pristine[2])
    before = w.snapshot()
    for extra in ((), ("--yes",)):
        r = w.amend(*extra, reason="   ")
        assert r.exit_code != 0 and "needs a --reason" in r.output, r.output
    assert w.snapshot() == before
    _assert_accepted(w, w.amended())        # the world was sound all along


def test_new_and_reworded_criteria_are_unticked_and_done_becomes_in_progress(world):
    w = world
    w.edit("- [ ] feature.txt exists", "- [x]   feature.txt   exists")    # unchanged text
    w.edit("- [ ] the second criterion", "- [x] a reworded criterion")
    w.edit("      with a continuation line",
           "      with a continuation line\n- [x] a new criterion")
    w.edit("- [ ] done", "- [x] done")
    w.edit("status: accepted", "status: done")
    st = w.amended()
    text = w.spec.read_text()
    assert "- [x]   feature.txt   exists" in text
    assert "- [ ] a reworded criterion" in text and "- [ ] a new criterion" in text
    assert "- [x] done" in text                             # not an acceptance criterion
    assert "status: in-progress" in text
    _assert_accepted(w, st)
    assert w.events("spec_amend")[0]["unticked"] == [
        "a reworded criterion with a continuation line", "a new criterion"]


@pytest.mark.parametrize("extra,status", [("\n- [ ] a new criterion", "in-progress"),
                                          ("", "done")])
def test_done_stays_only_with_every_box_ticked(world, extra, status):
    w = world
    w.edit("- [ ] feature.txt exists", "- [x] feature.txt exists")
    w.edit("- [ ] the second criterion", "- [x] the second criterion")
    w.edit("      with a continuation line", "      with a continuation line" + extra)
    w.edit("Ship `feature.txt`.", "Ship `feature.txt` twice.")
    w.edit("status: accepted", "status: done")
    w.amended()
    assert f"status: {status}" in w.spec.read_text()
    assert f"status: {status}".encode() in w.committed()


@pytest.mark.parametrize("reason,resume_to", [("spec_status", "CLOSING"),
                                              ("spec_review_exhausted", "SPEC_REVIEW")])
def test_the_park_allowlist_does_not_apply(world, reason, resume_to):
    w = world
    w.change()
    w.patch(lambda st: st["park"].update(reason=reason, resume_to=resume_to))
    if reason == "spec_status":
        r = run_cli(w.cfg, w.mp, ["queue", "resume", w.cid, "--to", "IMPLEMENTING", "--yes"])
        assert r.exit_code != 0 and w.state()["state"] == "PARKED", r.output
        assert "resumetoCLOSINGorabandon,notIMPLEMENTING" in "".join(r.output.split())
    _assert_accepted(w, w.amended())


def test_the_brief_counters_event_and_decision(world):
    w = world
    w.change()

    def old(st):
        st["pending_brief"] = {"source": "close", "fix_brief": "revert the spec",
                               "must_fix": [{"title": "spec changed"}],
                               "human_notes": ["keep me"]}
        st["counters"].update(loops=2, blocked_streak=1, triage_retries=1, gate_retries=1,
                              review_rounds=3)
        st["admission"] = "revise_pending"
        st["park"]["auto"] = {"rule": "x"}          # the queue's park needs no record to resume

    w.patch(old)
    w.release_the_hold()
    from_sha = w.state()["spec"]["sha256_at_open"]
    st = w.amended("--by", "conductor", "--rule", "parked.amend")
    brief = st["pending_brief"]
    assert brief["fix_brief"] is None and brief["must_fix"] == [] and brief["source"] == "human"
    kept, note = brief["human_notes"]
    assert kept == "keep me"
    assert REASON in note and "amended" in note and "Check the changed acceptance criteria" in note
    assert "+- [ ] a reworded criterion" in note
    assert st["human_notes"][-1] == {"by": "conductor", "text": REASON}
    counters = st["counters"]
    assert [counters[k] for k in ("loops", "blocked_streak", "triage_retries", "gate_retries",
                                  "review_rounds")] == [0] * 5
    assert st["admission"] == "after_revision"
    (ev,) = w.events("spec_amend")
    assert ev["from_sha"] == from_sha and ev["to_sha"] == st["spec"]["sha256_at_open"] != from_sha
    assert ev["reason"] == REASON and ev["unticked"] == [] and ev["by"] == "conductor"
    assert ev["seq"] < w.events("resume")[-1]["seq"]
    (rec,) = DEC.read(w.cfg, campaign=w.cid)
    assert (rec["kind"], rec["rule"], rec["rationale"], rec["by"]) == (
        "resume", "parked.amend", REASON, "conductor")
    ledger = S.read_ledger(w.cfg, w.cid)
    shown = [text for _, text, _ in TL.text_lines(TL.story(ledger), expand=True)]
    assert any(f"Spec amended by conductor: {REASON}" in text for text in shown), shown
    assert J._event_text(ev) == f"spec amended: {REASON}"


def test_a_long_diff_is_cut_in_the_note(world):
    w = world
    w.edit("\n## Decision", "\n".join(f"line {i}" for i in range(300)) + "\n\n## Decision")
    st = w.amended()
    note = st["pending_brief"]["human_notes"][-1]
    assert "more lines)" in note and "line 299" not in note


@pytest.mark.parametrize("where", ["copy", "after"])
def test_a_failure_leaves_the_previous_trusted_copy(world, where):
    w = world
    w.change()
    before = (w.copy.read_bytes(), w.state()["spec"]["sha256_at_open"])
    with w.mp.context() as m:
        if where == "copy":
            m.setattr(Q, "_replace_spec_at_open_snapshot", lambda *a: "could not write it")
        else:
            def later(*a, **k):
                raise OSError("later failure")
            m.setattr(Q, "_enter_slot_or_wait", later)
        r = w.amend("--yes")
        assert r.exit_code != 0, r.output
    st = w.state()
    assert st["state"] == "PARKED"
    assert (w.copy.read_bytes(), st["spec"]["sha256_at_open"]) == before
    _assert_accepted(w, w.amended())                # the command can be run again


def test_a_failure_after_the_state_write_keeps_the_new_copy(world):
    w = world
    w.change()

    def later(*a, **k):
        raise OSError("later failure")

    with w.mp.context() as m:
        m.setattr(ESC, "withdraw_for_campaign", later)
        r = w.amend("--yes")
        assert r.exit_code != 0 and "later failure" in r.output, r.output
    _assert_accepted(w, w.state())


def test_the_actor_defaults_from_the_mailbox_address(world):
    w = world
    w.change()
    w.release_the_hold()
    w.mp.setenv("NW_MAILBOX_ADDR", "conductor")
    r = w.amend("--yes")
    assert r.exit_code != 0 and "as conductor, pass --rule" in r.output, r.output
    w.amended("--rule", "parked.amend")
    assert w.events("spec_amend")[0]["by"] == "conductor"


def test_an_applied_amend_as_json_with_a_multi_line_reason(world):
    w = world
    w.change()
    reason = "the first line\nand the rest of it"
    r = w.amend("--yes", "--json", reason=reason)
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["written"] is True
    assert _git(w.wt, "log", "-1", "--format=%s") == f"nw({w.cid}): amend SPEC-0001 — the first line"
    assert "and the rest of it" not in _git(w.wt, "log", "-1", "--format=%B")
    assert w.events("spec_amend")[0]["reason"] == reason
    _assert_accepted(w, w.state())


@pytest.mark.parametrize("fault", ["command", "stray"])
def test_a_failed_commit_puts_the_files_back(world, fault):
    w = world
    w.edit("- [ ] the second criterion", "- [x] a reworded criterion")
    before = w.snapshot()

    def broken(wt, cmd):
        (Path(wt) / "gen.txt").write_text("half written\n")
        (Path(wt) / "stray.txt").write_text("x\n")
        (Path(wt) / "pyproject.toml").write_text("changed by the command\n")
        if fault == "command":
            raise G.GitError("regenerate", 1, "it broke")

    with w.mp.context() as m:
        m.setattr(G, "run_regenerate", broken)
        r = w.amend("--yes")
        assert r.exit_code != 0 and "amend commit failed" in r.output, r.output
    assert w.snapshot() == before
    assert (w.wt / "gen.txt").read_text() == SPEC
    _assert_accepted(w, w.amended())


def test_a_spec_edited_after_planning_is_refused(world):
    w = world
    w.change()
    plan = Q.plan_amend(w.cfg, w.cid, reason=REASON)
    w.edit("a reworded criterion", "another wording")
    before = w.snapshot()
    with pytest.raises(ValueError, match="changed after the amend was planned"):
        Q.apply_amend(w.cfg, plan)
    assert w.snapshot() == before


def test_a_later_unamended_edit_still_fails_the_guard(world):
    w = world
    w.change()
    st = w.amended()
    w.edit("a reworded criterion", "an agent's wording")
    ok, gate, _events = CL.spec_guard(w.cfg, st)
    assert not ok and gate["name"] == "spec-changed" and "agent's wording" in gate["tail"]


def test_the_conductor_skill_says_when_and_how():
    skill = Path(__file__).resolve().parent.parent / "skills" / "nw-conduct" / "SKILL.md"
    (row,) = [line for line in skill.read_text(encoding="utf-8").splitlines()
              if line.startswith("| `parked.amend` |")]
    assert "nw queue amend <id> --by conductor --rule parked.amend --reason" in row
    assert "--yes" in row and "nw queue park" in row
    assert "Never amend without the human's order" in row
