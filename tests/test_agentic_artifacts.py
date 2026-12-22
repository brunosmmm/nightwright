"""SPEC-0613: the per-loop artifact dataflow summary (`agentic/artifacts.py`) against the files,
the ledger events it joins, and `nw campaign artifacts`."""
import hashlib
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from fixtures.dashboard_data import DRILL, LEAN, seed_artifacts
from nightwright.agentic import artifacts as ART
from nightwright.agentic import collator as CO
from nightwright.agentic import packet as PK
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import campaign as CP
from nightwright.agentic.followups import finding_key
from nightwright.cli import cli

pytestmark = pytest.mark.fast

CID, SPEC = "SPEC-0942-20261103-aaaa", "SPEC-0942"
CONF, TEST, ADV = "conformance_reviewer", "test_reviewer", "adversarial_reviewer"


class World:
    """A campaign directory written by hand, and its ledger as a list of events."""

    def __init__(self, tmp_path):
        self.cfg = {"data_dir": str(tmp_path), "config_dir": str(tmp_path / "config")}
        self.dir = S.campaign_dir(self.cfg, CID)
        self.dir.mkdir(parents=True)
        self.state = {"id": CID, "spec_id": SPEC, "repo": {}}
        self.events = []

    def ev(self, kind, **payload):
        self.events.append({"seq": len(self.events) + 1, "type": kind, **payload})

    def run(self, run_id, persona, verdict="pass", score=90, *, loop=None, ok=True):
        self.ev("run.start", run_id=run_id, persona=persona,
                **({} if loop is None else {"loop": loop}))
        self.ev("run.end", run_id=run_id, persona=persona, verdict_ok=ok,
                verdict={"verdict": verdict, "score": score})

    def packet(self, loop, ac_map=None, *, acs=("AC1", "AC2", "AC3"), findings=()):
        doc = {"schema": PK.SCHEMA_ID, "loop": loop, "mode": "full",
               "acs": [{"id": a, "text": a} for a in acs],
               "ac_map": None if ac_map is None else
               [{"ac": a, "coverage": c} for a, c in ac_map.items()],
               "findings": list(findings)}
        (self.dir / PK.name(loop)).write_text(json.dumps(doc))

    def findings(self, loop, status="done", records=(), inputs=(), run_id=None, event=True):
        doc = CO.document(self.state, loop, status, list(records), list(inputs), run_id=run_id)
        (self.dir / CO.name(loop)).write_text(json.dumps(doc))
        if event:
            self.ev("collator_failed" if status == "failed" else "findings_collated", loop=loop,
                    status=status)

    def summary(self):
        return ART.summary(self.cfg, CID, self.state, self.events)

    def loop(self, n):
        return {lp["loop"]: lp for lp in self.summary()["loops"]}[n]

    def rows(self, n):
        return {r["persona"]: r for r in self.loop(n)["reviewers"]}


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def finding(persona, i, title="t", files=("a.py",)):
    return {"id": f"{persona}#{i}", "persona": persona, "severity": "major", "title": title,
            "files": list(files)}


def record(f, scope="in", merged=()):
    return {"id": f["id"], "merged": list(merged), "persona": [f["persona"]],
            "severity": f["severity"], "tie": "none", "scope": scope, "reason": "why",
            "title": f["title"], "files": f["files"]}


def test_totals_identity_and_reviewer_counts(world):
    a, b, c, d = (finding(CONF, 0), finding(CONF, 1, "b"), finding(TEST, 0), finding(TEST, 1))
    world.run("1", CONF, "fix", 40, loop=1)
    world.run("2", TEST, loop=1)
    world.findings(1, records=[record(a, "in", [c["id"]]), record(b, "out", [d["id"]])],
                   inputs=[a, b, c, d])
    col = world.loop(1)["collation"]
    assert (col["status"], col["raised"], col["merged"], col["in_scope"],
            col["out_of_scope"]) == ("done", 4, 2, 1, 1)
    assert col["raised"] == col["merged"] + col["in_scope"] + col["out_of_scope"]
    assert [o["id"] for o in col["out"]] == [b["id"], d["id"]]      # one row per member
    rows = world.rows(1)
    assert list(rows) == [CONF, TEST]                               # no row for a reviewer not run
    assert rows[CONF] == {"persona": CONF, "run_id": "1", "verdict": "fix", "score": 40,
                          "findings": 2, "in_scope": 1, "out_of_scope": 1}
    assert (rows[TEST]["in_scope"], rows[TEST]["out_of_scope"]) == (1, 1)


@pytest.mark.parametrize("status,records,want", [
    ("failed", 2, (2, 0, 2, 0)), ("skipped", 0, (0, 0, 0, 0))])
def test_failed_and_skipped_files(world, status, records, want):
    items = [finding(CONF, i) for i in range(records)]
    world.findings(1, status, CO.fallback_records(items), items)
    col = world.loop(1)["collation"]
    assert col["status"] == status
    assert (col["raised"], col["merged"], col["in_scope"], col["out_of_scope"]) == want


def test_follow_up_join_and_an_unfiled_finding(world):
    a, b = finding(CONF, 0, "Filed", ("b.py", "a.py")), finding(CONF, 1, "Capped")
    world.findings(1, records=[record(a, "out"), record(b, "out")], inputs=[a, b])
    world.ev("followup", key=finding_key(SPEC, "Filed", ["a.py", "b.py"]), idea_id="IDEA-5")
    world.ev("followup", key=finding_key(SPEC, "Capped", ["a.py"]), idea_id=None)
    assert [(o["title"], o["idea_id"]) for o in world.loop(1)["collation"]["out"]] == [
        ("Filed", "IDEA-5"), ("Capped", None)]


def test_coverage_of_a_null_and_a_partial_map(world):
    prior = [{"status": s} for s in ("open", "waived", "waived")]
    world.packet(1, {"AC1": "covered", "AC2": "partial"}, findings=prior)
    world.packet(2, None)
    one, two = world.loop(1)["packet"], world.loop(2)["packet"]
    assert [a["coverage"] for a in one["acs"]] == ["covered", "partial", None]
    assert (one["covered"], one["partial"], one["none"]) == (1, 1, 0)
    assert one["prior"] == {"open": 1, "fixed": 0, "waived": 2}
    assert [a["coverage"] for a in two["acs"]] == [None] * 3
    assert (two["covered"], two["partial"], two["none"]) == (None, None, None)


def test_packet_only_findings_only_and_neither(world):
    assert world.summary() == {"schema": ART.SCHEMA, "campaign": CID, "recorded": False,
                               "loops": []}
    world.run("1", CONF, loop=1)
    assert world.summary()["loops"] == []                       # runs alone record nothing
    world.packet(1)
    world.findings(2)
    assert world.loop(1)["collation"] is None and world.loop(1)["packet"]
    assert world.loop(2)["packet"] is None and world.loop(2)["collation"]
    assert world.rows(1)[CONF]["findings"] is None             # not recorded, not zero
    assert world.loop(1)["unreadable"] == world.loop(2)["unreadable"] == []


def test_findings_only_runs_without_a_loop_mark(world):
    world.run("1", CONF, "fix", 30)
    world.findings(1)
    world.run("2", CONF, "pass", 80)
    world.findings(2)
    world.run("3", CONF)                                        # no collation after it: no loop
    assert [lp["loop"] for lp in world.summary()["loops"]] == [1, 2]
    for n, run_id, verdict, score in ((1, "1", "fix", 30), (2, "2", "pass", 80)):
        row = world.rows(n)[CONF]
        assert (row["run_id"], row["verdict"], row["score"]) == (run_id, verdict, score)


def test_the_newest_run_before_the_collation_is_chosen(world):
    world.run("1", CONF, "reject", 1, loop=1, ok=False)
    world.run("2", CONF, "fix", 50, loop=1)                     # the retry
    world.findings(1, run_id="c")
    world.run("3", CONF, "pass", 99, loop=1)                    # not collated
    assert world.rows(1)[CONF]["run_id"] == "2"


def test_a_skipped_file_also_cuts_off_later_runs(world):
    world.run("1", CONF, "pass", 90, loop=1)
    world.findings(1, "skipped")
    world.run("2", CONF, "fix", 10, loop=1)
    assert world.rows(1)[CONF]["run_id"] == "1"


def test_a_failed_verdict_gives_no_verdict(world):
    world.run("1", CONF, loop=1, ok=False)
    world.packet(1)
    row = world.rows(1)[CONF]
    assert (row["run_id"], row["verdict"], row["score"]) == ("1", None, None)


def build(world):
    world.ev("review_packet", loop=1, ok=True)


def marshal(world):
    world.ev("review_packet", loop=1, ok=True, ac_map=True)


@pytest.mark.parametrize("steps,want", [
    (["done", "failed"], True), (["failed", "failed"], True), (["done", "done"], True),
    (["build", "marshal", "build"], True), (["build", "marshal", "done"], False),
    (["build", "marshal"], False)])
def test_overwritten(world, steps, want):
    world.packet(1)
    for step in steps:
        {"build": lambda: build(world), "marshal": lambda: marshal(world)}.get(
            step, lambda step=step: world.findings(1, step))()
    assert world.loop(1)["overwritten"] is want


def test_skipped_loop_numbers(world):
    world.packet(2)
    world.findings(5)
    world.run("1", CONF, loop=7)
    assert [lp["loop"] for lp in world.summary()["loops"]] == [2, 5, 7]


@pytest.mark.parametrize("content", [
    b"{not json", b"\xff", b"[]", b'{"schema": "other"}', b"[" * 100000,
    json.dumps({"schema": CO.SCHEMA_ID, "status": "done", "inputs": 3, "collated": []}).encode(),
    json.dumps({"schema": CO.SCHEMA_ID, "status": "done", "inputs": [], "collated": []}).encode()
    + b" " * ART.MAX_BYTES])
def test_an_unusable_file_blanks_only_its_part(world, content):
    world.packet(1)
    world.findings(2)
    (world.dir / CO.name(1)).write_bytes(content)
    one = world.loop(1)
    assert one["collation"] is None and one["unreadable"] == [CO.name(1)] and one["packet"]
    assert world.loop(2)["collation"] and world.summary()["recorded"]


def test_a_symlink_or_directory_is_unreadable(world, tmp_path):
    world.packet(1)
    (world.dir / PK.name(2)).symlink_to(world.dir / PK.name(1))
    (world.dir / CO.name(3)).mkdir()
    assert world.loop(2)["unreadable"] == [PK.name(2)] and world.loop(2)["packet"] is None
    assert world.loop(3)["unreadable"] == [CO.name(3)]


def tree(root):
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""
            for p in Path(root).rglob("*")}


def test_the_cli_equals_the_drilldown_and_writes_nothing(tmp_path, monkeypatch):
    cfg = seed_artifacts(tmp_path)["cfg"]
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    before = tree(S.campaign_dir(cfg, LEAN))
    result = CliRunner().invoke(cli, ["campaign", "artifacts", LEAN, "--json"])
    assert result.exit_code == 0, result.output
    doc = CP.build(cfg, LEAN)["artifacts"]
    assert doc == json.loads(result.output)
    one, three = doc["loops"]
    assert [one["loop"], three["loop"]] == [1, 3] and not one["overwritten"]
    assert [o["idea_id"] for o in one["collation"]["out"]] == ["IDEA-77", None]
    text = CliRunner().invoke(cli, ["campaign", "artifacts", LEAN])
    assert text.exit_code == 0, text.output
    for want in ("loop 1", "raised 4 · merged 1 · in 1 · out 2", "follow-up not filed",
                 "Unrelated <b>rename</b> · IDEA-77", "AC1: covered", "loop 3",
                 "covered not recorded", "findings (skipped): raised 0"):
        assert want in text.output, want
    assert tree(S.campaign_dir(cfg, LEAN)) == before


def test_the_cli_text_strips_control_characters(world, monkeypatch):
    a = finding(CONF, 0, "red \x1b[31m title")
    world.findings(1, records=[record(a, "out")], inputs=[a])
    monkeypatch.setattr("nightwright.cli.load_config", lambda: world.cfg)
    monkeypatch.setattr(S, "campaign_state", lambda cfg, cid: world.state)
    monkeypatch.setattr(S, "resolve_campaign_ref", lambda cfg, ref: (ref, False))
    result = CliRunner().invoke(cli, ["campaign", "artifacts", CID])
    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output and "red [31m title" in result.output


def test_the_cli_without_artifacts_and_for_an_unknown_campaign(tmp_path, monkeypatch):
    cfg = seed_artifacts(tmp_path)["cfg"]
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    result = CliRunner().invoke(cli, ["campaign", "artifacts", DRILL])
    assert result.exit_code == 0 and result.output.strip() == "artifacts not recorded"
    result = CliRunner().invoke(cli, ["campaign", "artifacts", "nope-123"])
    assert result.exit_code != 0 and "nope-123" in result.output
