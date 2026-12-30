"""SPEC-0430: the campaign drilldown (`GET /api/campaigns/<cid>`) and the live run tail (`GET
/api/campaigns/<cid>/tail`) over real sockets, against `nw campaign log` / `nw campaign tail`."""
import datetime as dt
import hashlib
import http.client
import json
import socket
import subprocess
import threading
from pathlib import Path

import pytest
from click.testing import CliRunner

import waits
from fixtures.dashboard_data import ACTIVE, LEAN, seed, seed_artifacts
from nightwright.agentic import attachments as ATT
from nightwright.agentic import followups
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import campaign as CP
from nightwright.agentic.dashboard import server as DS
from nightwright.cli import cli

pytestmark = pytest.mark.fast

FIX = Path(__file__).parent / "fixtures" / "stream_json" / "ok_text.jsonl"


@pytest.fixture
def world(tmp_path):
    fx = seed(tmp_path)
    cfg = fx["cfg"]
    cfg["agentic"]["dashboard"] = {"tail_poll_s": 0.05}
    runs = S.runs_dir(cfg, ACTIVE)
    for name in ("001-implementer", "002-reviewer"):
        (runs / name).mkdir(parents=True)
        (runs / name / "request.json").write_text(json.dumps({"persona": name[4:],
                                                              "model": "opus",
                                                              "max_budget_usd": 5}))
    (runs / "001-implementer" / "exit.json").write_text("{}")
    sleeper = subprocess.Popen(["sleep", "300"])
    (runs / "002-reviewer" / "proc.json").write_text(json.dumps({"wrapper_pid": sleeper.pid}))
    (runs / "002-reviewer" / "stream.jsonl").write_text("")
    S.append_event(cfg, ACTIVE, "note", {"text": "hello <b>x</b>\x1b[31m", "author": "t"}, by="t")
    srv = DS.make_server(cfg, "127.0.0.1:0")
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    yield {"cfg": cfg, "srv": srv, "port": srv.server_address[1], "run": runs / "002-reviewer",
           "fx": fx}
    sleeper.kill()
    sleeper.wait()
    srv.shutdown()
    waits.join(t, 10)
    srv.server_close()


def get(port, path):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        c.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def test_drilldown_matches_the_cli_views(world, monkeypatch):
    st, body = get(world["port"], f"/api/campaigns/{ACTIVE}")
    assert st == 200
    d = json.loads(body)
    assert d["schema"] == "nw.dashboard.campaign.v1" and d["campaign"] == ACTIVE
    assert d["state"]["state"] == "IMPLEMENTING" and d["state"]["cap_usd"] == 10.0
    assert d["current_run"] == "002-reviewer" and d["running"] is True
    # SPEC-0611: the flow graph's keys
    assert d["flow_definition"]["schema"] == "nw.flow.v1" and d["older_runs"] == []
    assert d["flow"]["schema"] == "nw.flow.overlay.v1" and d["flow"]["campaign"] == ACTIVE
    assert [r["run"] for r in d["runs"]] == ["002-reviewer", "001-implementer"]
    monkeypatch.setattr("nightwright.cli.load_config", lambda: world["cfg"])
    r = CliRunner().invoke(cli, ["campaign", "log", ACTIVE, "--json"])
    events = json.loads(r.output)["events"]
    from nightwright import render as R
    assert [x["text"] for x in d["timeline"]] == [CP.clean(R.campaign_event(e).plain)
                                                  for e in events[-CP.TIMELINE_N:]]
    assert "\x1b" not in d["timeline"][-1]["text"] and "<b>x</b>" in d["timeline"][-1]["text"]
    # SPEC-0433: the whole ledger as the story plus its raw text per seq
    from nightwright.agentic import timeline as TLN
    assert d["story"]["schema"] == TLN.SCHEMA and d["story"]["events"] == len(events)
    assert d["raw"] == {str(e["seq"]): CP.clean(R.campaign_event(e).plain) for e in events}
    lines = [ln for _, _, ln in TLN.iter_lines(d["story"])]
    note = [ln for ln in lines if ln["kind"] == "note"][-1]
    assert note["text"] == "Note (t): hello <b>x</b>[31m" and "\x1b" not in body.decode()
    assert {s for ln in lines for s in ln["seqs"]} | {
        t["seq"] for lp in d["story"]["loops"] for g in lp["groups"] for t in g["transitions"]
    } == {e["seq"] for e in events}


def test_the_latest_park_judgement_is_shown_only_when_there_is_one(world):        # SPEC-0710
    cfg = world["cfg"]
    assert "judgement" not in CP.build(cfg, ACTIVE)
    st = S.read_state(cfg, ACTIVE)
    st["judgements"] = [{"status": "refused", "choice": "rework"},
                        {"status": "suggested", "choice": "defer", "reason": "later",
                         "escalation_id": "ESC-0001"}]
    S.write_state(cfg, ACTIVE, st)
    got = CP.build(cfg, ACTIVE)["judgement"]
    assert (got["status"], got["reason"], got["escalation_id"]) == ("suggested", "later",
                                                                    "ESC-0001")
    assert got["note"] == "judge's assertion: not observable before merge"


@pytest.mark.parametrize("state", ["IMPLEMENTING", "MERGED"])
def test_applied_judgements_are_listed_on_live_and_finished_campaigns(world, state):  # SPEC-0728
    cfg = world["cfg"]
    assert "applied_judgements" not in CP.build(cfg, ACTIVE)
    st = S.read_state(cfg, ACTIVE)
    entry = {"choice": "defer", "by": "queue", "at": "2026-12-27T10:00:00+00:00",
             "status": "applied", "run_id": "003-park_judge", "reason": "later\x1b[31m",
             "acs": [{"ac": "AC2"}]}
    st.update(state=state, applied_judgements=[entry])
    S.write_state(cfg, ACTIVE, st)
    [row] = CP.build(cfg, ACTIVE)["applied_judgements"]
    assert (row["choice"], row["by"], row["at"], row["status"], row["run_id"], row["acs"]) == (
        "defer", "queue", entry["at"], "applied", "003-park_judge", ["AC2"])
    assert row["reason"] == "later[31m"
    assert row["assertion"] == "judge's assertion: not observable before merge"
    assert ("revert the merge" if state == "MERGED" else "undo-judgement") in row["undo"]


def test_the_page_draws_applied_judgements():                                    # SPEC-0728
    js = (Path(CP.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    assert js.count("n.push(appliedBlock(d.applied_judgements))") == 2     # both page shapes
    assert "d.judgement, d.applied_judgements]" in js                     # the redraw signature
    block = js[js.index("function appliedBlock("):]
    block = block[:block.index("\n  }\n")]
    for field in ("choice", "by", "at", "status", "acs", "reason", "assertion", "undo"):
        assert f"r.{field}" in block


def test_a_story_failure_fails_alone(world, monkeypatch):
    def boom(*a, **k):
        raise ValueError("no story")
    monkeypatch.setattr(CP.STORY, "story", boom)
    d = CP.build(world["cfg"], ACTIVE)
    assert d["story"] == {"error": "ValueError: no story"} == d["raw"]
    assert d["timeline"] and d["runs"] and d["state"]["state"] == "IMPLEMENTING"


def test_the_artifacts_key_is_the_cli_summary_and_fails_alone(tmp_path, monkeypatch):
    """SPEC-0613: `artifacts` on the real server against `nw campaign artifacts --json`."""
    cfg = seed_artifacts(tmp_path)["cfg"]
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    srv = DS.make_server(cfg, "127.0.0.1:0")
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        st, body = get(port, f"/api/campaigns/{LEAN}")
        assert st == 200
        result = CliRunner().invoke(cli, ["campaign", "artifacts", LEAN, "--json"])
        assert result.exit_code == 0, result.output
        doc = json.loads(body)["artifacts"]
        assert doc == json.loads(result.output) and doc["recorded"] and len(doc["loops"]) == 2

        def boom(*a, **k):
            raise ValueError("no artifacts")
        monkeypatch.setattr(CP.ART, "summary", boom)
        d = json.loads(get(port, f"/api/campaigns/{LEAN}")[1])
        assert d["artifacts"] == {"error": "ValueError: no artifacts"}
        assert d["flow"]["nodes"] and d["runs"] and d["story"]["loops"] is not None
    finally:
        srv.shutdown()
        waits.join(t, 10)
        srv.server_close()


@pytest.mark.parametrize("cid", ["nope-123", "..", "a/b", "%2e%2e", "x" * 200])
def test_unknown_or_invalid_campaigns_are_404(world, cid):
    assert get(world["port"], f"/api/campaigns/{cid}")[0] == 404
    assert get(world["port"], f"/api/campaigns/{cid}/tail")[0] == 404


def test_tail_streams_appended_lines_then_ends_and_frees_its_slot(world):
    port, rd = world["port"], world["run"]
    s = socket.create_connection(("127.0.0.1", port), timeout=waits.WAIT_S)
    s.sendall(f"GET /api/campaigns/{ACTIVE}/tail HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n"
              .encode())
    buf = [b""]
    done = []

    def read():
        while True:
            try:
                d = s.recv(65536)
            except OSError:
                d = b""
            if not d:
                done.append(True)
                return
            buf[0] += d

    threading.Thread(target=read, daemon=True).start()
    assert waits.until(lambda: b"event: start" in buf[0])
    assert buf[0].startswith(b"HTTP/1.1 200") and b"text/event-stream" in buf[0]
    assert waits.until(lambda: world["srv"].client_count() == 1)
    src = FIX.read_text().splitlines()
    with open(rd / "stream.jsonl", "a") as f:
        f.write("\n".join(src[:-1]) + "\n")
    assert waits.until(lambda: b"event: lines" in buf[0])
    with open(rd / "stream.jsonl", "a") as f:
        f.write(src[-1] + "\n")
    (rd / "exit.json").write_text("{}")
    assert waits.until(lambda: done), "the tail did not end after the run ended"
    assert b"event: end" in buf[0]
    lines = []
    for block in buf[0].split(b"\n\n"):
        if b"event: lines" in block:
            lines += json.loads(block.split(b"data: ", 1)[1])["lines"]
    from nightwright.agentic import tail as TL
    r = TL.Renderer(budget_usd=5, price_lookup=TL._price_lookup(world["cfg"]))
    want = [t.plain for ln in src for t in r.feed_line(ln)]
    assert lines == want and any(x.startswith("■ result") for x in lines)
    assert waits.until(lambda: world["srv"].client_count() == 0)


def test_serving_drilldowns_and_tails_writes_nothing(world):
    root = Path(world["cfg"]["data_dir"])

    def tree():
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob("*")
                if p.is_file()
                # SPEC-0692: the link cache and the colors file, with its lock; SPEC-0753: the
                # unmerged-spec cache
                and p.name not in ("identity-links.json", "identity-unmerged.json",
                                   "project-colors.json", "project-colors.json.lock")
                and "agentic/dashboard" not in str(p)}
    (world["run"] / "exit.json").write_text("{}")
    before = tree()
    for _ in range(3):
        assert get(world["port"], f"/api/campaigns/{ACTIVE}")[0] == 200
        assert get(world["port"], f"/api/campaigns/{ACTIVE}/tail?run=001")[0] == 200
    assert tree() == before


def test_the_endpoint_carries_facts_and_long_findings(world, monkeypatch):
    """SPEC-0647: the drilldown sends a finding whole where `nw campaign flow` cuts it."""
    cfg = world["cfg"]
    S.append_event(cfg, ACTIVE, "finding", {
        "persona": "test_reviewer", "severity": "major", "gate": None, "title": "long one", "files": [],
        "detail": "x" * 5000 + "\nFix: shorten"})
    S.append_event(cfg, ACTIVE, "park", {"reason": "human", "detail": "why\x1b[31m",
                                         "resume_to": "GATING"})
    st, body = get(world["port"], f"/api/campaigns/{ACTIVE}")
    assert st == 200
    d = json.loads(body)
    (row,) = [f for f in d["flow"]["findings"] if f["title"] == "long one"]
    assert (len(row["problem"]), row["fix"], row["done_when"]) == (5000, "shorten", None)
    assert len(row["detail"]) > 5000 and row["detail_cut"] is False
    assert d["facts"]["schema"] == "nw.campaign.facts.v1" and d["facts"]["rounds"] == []
    assert d["facts"]["parks"][-1]["detail"] == "why[31m"
    assert d["facts"]["visits"]
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    result = CliRunner().invoke(cli, ["campaign", "flow", ACTIVE, "--json"])
    assert result.exit_code == 0, result.output
    (short,) = [f for f in json.loads(result.output)["findings"] if f["title"] == "long one"]
    assert len(short["detail"]) == 1000 and short["detail_cut"] is True


def test_a_facts_failure_fails_alone(world, monkeypatch):
    def boom(*a, **k):
        raise ValueError("no facts")
    monkeypatch.setattr(CP.RF, "facts", boom)
    d = CP.build(world["cfg"], ACTIVE)
    assert d["facts"] == {"error": "ValueError: no facts"}
    assert d["flow"]["nodes"] and d["runs"] and d["story"]["loops"] is not None


def test_the_endpoint_cuts_a_finding_at_20000(world):
    S.append_event(world["cfg"], ACTIVE, "finding", {
        "persona": "test_reviewer", "severity": "major", "gate": None, "title": "huge one",
        "files": [], "detail": "y" * 25_000})
    d = json.loads(get(world["port"], f"/api/campaigns/{ACTIVE}")[1])
    (row,) = [f for f in d["flow"]["findings"] if f["title"] == "huge one"]
    assert len(row["detail"]) == len(row["problem"]) == 20_000 and row["detail_cut"] is True


def test_the_endpoint_lists_a_project_declared_reviewer_in_rounds(world, tmp_path):
    cfg = world["cfg"]
    personas = tmp_path / "repo" / ".nw" / "personas"
    personas.mkdir(parents=True)
    (personas / "docs_reviewer.yaml").write_text(
        "schema: nw.persona.v1\nname: docs_reviewer\nrole: reviewer\n"
        "template: docs_reviewer.md\n")
    (personas / "docs_reviewer.md").write_text("Review the docs.\n")
    state = S.read_state(cfg, ACTIVE)
    state["repo"] = {**(state.get("repo") or {}), "root": str(tmp_path / "repo")}
    S.write_state(cfg, ACTIVE, state)
    S.append_event(cfg, ACTIVE, "transition",
                   {"from": "GATING", "to": "REVIEWING", "reason": "gates_green"})
    S.append_event(cfg, ACTIVE, "run.start", {
        "persona": "docs_reviewer", "run_id": "003-docs_reviewer", "model": "opus",
        "effort": "high", "max_budget_usd": 1, "timeout_s": 60, "permission_mode": "default",
        "prompt_sha256": "0" * 64})
    (r,) = CP.build(cfg, ACTIVE)["facts"]["rounds"]
    assert [x["persona"] for x in r["reviewers"]] == ["docs_reviewer"]


def test_the_endpoint_says_who_waived_a_finding_and_why(world):
    """SPEC-0650: `waived_by` / `waive_reason` from the human override, the ledger's review and
    gate triage, then the packets of an older campaign; `status` is as before."""
    cfg = world["cfg"]
    state_path = S.campaign_dir(cfg, ACTIVE) / "state.json"
    state = json.loads(state_path.read_text())
    keys = {}
    for title in ("by human", "by triage", "old human", "old triager", "scoped out", "odd", "none"):
        keys[title] = followups.finding_key(state.get("spec_id"), title, [])
        S.append_event(cfg, ACTIVE, "finding", {"persona": "test_reviewer", "severity": "major",
                                                "gate": None, "title": title, "files": [], "detail": "d"})
    read = lambda: {f["title"]: f for f in json.loads(  # noqa: E731
        get(world["port"], f"/api/campaigns/{ACTIVE}")[1])["flow"]["findings"]}
    status = {t: f["status"] for t, f in read().items() if t in keys}

    # as `escalations` writes it: a positional `id`, the finding's title and files beside it
    state["human_overrides"] = {"waive": [{"id": "correctness#0", "title": "by human", "files": [],
                                           "reason": "I\x1b say so", "escalation": "ESC-0001"}]}
    state_path.write_text(json.dumps(state))
    for persona, title, why in (("gate_triager", "by triage", "first"),
                                ("review_triager", "by triage", "last"),
                                ("review_triager", "by human", "outranked")):
        S.append_event(cfg, ACTIVE, "triage", {"persona": persona, "run_id": "r",
                                               "kind": "review", "disposition": "waive",
                                               "waive": [{"key": keys[title], "reason": why}]})

    def packet(loop, *items):
        (S.campaign_dir(cfg, ACTIVE) / f"packet-loop-{loop}.json").write_text(json.dumps(
            {"findings": [{"id": keys[t], "status": "waived", "evidence": e} for t, e in items]}))
    packet(2, ("old human", "human waiver: stale"), ("by triage", "human waiver: outranked"))
    packet(10, ("old human", "human waiver: newer"), ("old triager", "triager waiver: fine"),
           ("scoped out", "out of scope: filed as a follow-up idea"), ("odd", "something else"))

    rows = read()
    got = {t: (rows[t]["waived_by"], rows[t]["waive_reason"]) for t in keys}
    assert got == {"by human": ("human", "I say so"), "by triage": ("triager", "last"),
                   "old human": ("human", "newer"), "old triager": ("triager", "fine"),
                   "scoped out": ("collator", "out of scope: filed as a follow-up idea"),
                   "odd": (None, None), "none": (None, None)}
    for title in ("by human", "none"):       # the others' packets say `status` waived
        assert rows[title]["status"] == status[title], title


def test_the_waits_section_is_the_campaigns_totals_and_fails_alone(world, monkeypatch):
    """SPEC-0794: `waits` is `waits.campaign_report`'s totals, the open segment included."""
    cfg = world["cfg"]
    status, body = get(world["port"], f"/api/campaigns/{ACTIVE}")
    assert status == 200
    doc = json.loads(body)["waits"]
    assert set(doc) == {"work_s", "wait_s", "parked_s", "causes", "limits", "limit_labels"}
    assert doc["limits"] == {} and doc["limit_labels"] == {}
    CP.WT.record(cfg, ACTIVE, "usage_limit", "claude")               # SPEC-0872
    limited = CP.build(cfg, ACTIVE)["waits"]
    assert limited["limit_labels"] == {"claude": "usage limit (claude)"}
    assert set(limited["limits"]) <= {"claude"}
    now = dt.datetime.now().astimezone()
    whole = CP.WT.campaign_report(cfg, ACTIVE, now=now)
    created = dt.datetime.fromisoformat(S.read_state(cfg, ACTIVE)["created_at"])
    lived = (now - created).total_seconds()
    assert whole["current"] and 0 <= lived - (doc["work_s"] + doc["wait_s"]) < 30

    def boom(*a, **k):
        raise ValueError("no waits")
    monkeypatch.setattr(CP.WT, "campaign_report", boom)
    d = CP.build(cfg, ACTIVE)
    assert d["waits"] == {"error": "ValueError: no waits"}
    assert d["state"]["state"] == "IMPLEMENTING" and d["runs"]


def test_the_document_has_attachments_only_with_records(world):          # SPEC-0994
    cfg = world["cfg"]
    assert "attachments" not in CP.build(cfg, ACTIVE)
    st = S.read_state(cfg, ACTIVE)
    ATT.record(cfg, st, "implementer", "001-implementer", {"decisions": [
        {"title": "D\x1b[31m<b>x</b>", "reason": "why\x00", "metadata": {"net": ["V\x1bBUS"]}}]})
    with (ATT.project_dir(cfg, st.get("project")) / "index.jsonl").open("a") as f:
        f.write(json.dumps({"campaign": ACTIVE, "owner": "decision", "title": "raw\x1b",
                            "reason": "r", "about": ["a\x1b"], "files": []}) + "\n")
    got = json.loads(get(world["port"], f"/api/campaigns/{ACTIVE}")[1])["attachments"]
    assert got["findings"] == []
    assert got["decisions"] == [
        {"title": "D[31m<b>x</b>", "reason": "why", "metadata": {"net": ["VBUS"]}, "files": []},
        {"title": "raw", "reason": "r", "metadata": {"about": ["a"]}, "files": []}]


def test_an_attachments_failure_fails_alone(world, monkeypatch):         # SPEC-0994
    def boom(*a, **k):
        raise ValueError("no store")
    monkeypatch.setattr(ATT, "for_campaign", boom)
    d = CP.build(world["cfg"], ACTIVE)
    assert d["attachments"] == {"error": "ValueError: no store"}
    assert d["timeline"] and d["runs"] and d["story"]["events"]
