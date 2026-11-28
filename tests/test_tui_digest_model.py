"""SPEC-0607: the Digest tab's view model (no Textual import)."""
import datetime as dt
import json

import pytest

from nightwright import digest as D
from nightwright.tui import digest_model as DM
from test_digest_pending import _camp, _cfg, _esc, _fake_model, _runs

pytestmark = pytest.mark.tui

NOW = dt.datetime(2026, 11, 28, 12, 0, 0).astimezone()


def item(key, cls="needs_you", age=100, campaign=None, title=None, **kw):
    return {"kind": "parked_campaign", "key": key, "title": title or f"title {key}",
            "detail": f"detail {key}", "class": cls, "ref": {"campaign": campaign},
            "age_s": age, "command": f"nw show {key}", **kw}


def payload(items=(), generated=NOW, **over):
    needs = [i for i in items if i["class"] == "needs_you"]
    fyi = [i for i in items if i["class"] == "fyi"]
    first = (needs or fyi or [None])[0]
    p = {"schema": D.SCHEMA, "generated_at": generated.isoformat(timespec="seconds"),
         "scope": {"project": None}, "needs_you": needs, "fyi": fyi,
         "counts": {"needs_you": len(needs), "fyi": len(fyi)},
         "next_action": {"key": first["key"], "command": first["command"]} if first else None,
         "clocked": [], "fingerprint": D.fingerprint(items), "prose": None}
    p.update(over)
    return p


def put(cfg, p, kind="last"):
    D._write_json(D.cache_path(cfg, kind, None), p)


@pytest.fixture
def cfg(tmp_path):
    return _cfg(tmp_path)


def test_load_snapshot_missing_and_invalid(cfg):
    assert DM.load_snapshot(cfg) is None
    path = D.cache_path(cfg, "last", None)
    path.parent.mkdir(parents=True, exist_ok=True)
    for body in ("{not json", "[1, 2]", json.dumps({"schema": "other.v9"}),
                 json.dumps({"schema": D.SCHEMA})):
        path.write_text(body)
        assert DM.load_snapshot(cfg) is None


def test_load_snapshot_valid_attaches_prose_fresh_and_stale(cfg):
    p = payload([item("a")])
    put(cfg, p)
    snap = DM.load_snapshot(cfg, NOW + dt.timedelta(seconds=90))
    assert snap.payload["prose"] is None and snap.age_s == 90
    assert snap.signature == DM.digest_signature(cfg)
    put(cfg, {"text": "hello", "generated_at": NOW.isoformat(), "fingerprint": p["fingerprint"],
              "model": "m"}, "prose")
    assert DM.load_snapshot(cfg, NOW).payload["prose"]["stale"] is False
    put(cfg, {"text": "hello", "generated_at": NOW.isoformat(), "fingerprint": "old",
              "model": "m"}, "prose")
    assert DM.load_snapshot(cfg, NOW).payload["prose"]["stale"] is True


def test_age_and_stale_mark_around_stale_s(cfg):
    p = payload([item("a")])
    put(cfg, p)
    fresh = DM.load_snapshot(cfg, NOW + dt.timedelta(seconds=DM.STALE_S))
    old = DM.load_snapshot(cfg, NOW + dt.timedelta(seconds=DM.STALE_S + 1))
    assert "stale" not in DM.header_text(fresh, NOW + dt.timedelta(seconds=DM.STALE_S)).plain
    t = DM.header_text(old, NOW + dt.timedelta(seconds=DM.STALE_S + 1))
    assert "stale" in t.plain and "1h ago" in t.plain
    # never negative; unparseable generated_at is None
    assert DM.load_snapshot(cfg, NOW - dt.timedelta(hours=1)).age_s == 0
    assert DM.payload_age({"generated_at": "nope"}) is None
    assert "unknown time" in DM.header_text(DM.Snapshot(payload(generated_at="x"), (), None)).plain


def test_signature_changes_on_either_file_and_none_when_missing(cfg):
    assert DM.digest_signature(cfg) == (None, None)
    put(cfg, payload())
    a = DM.digest_signature(cfg)
    assert a[0] is not None and a[1] is None
    put(cfg, {"text": "x", "generated_at": NOW.isoformat(), "fingerprint": "f"}, "prose")
    b = DM.digest_signature(cfg)
    assert b[0] == a[0] and b[1] is not None
    put(cfg, payload([item("a")]))
    assert DM.digest_signature(cfg)[0] != a[0]


def test_rows_order_and_campaign_ref():
    p = payload([item("n1", campaign="SPEC-0001-x"), item("f1", "fyi"), item("n2", age=5)])
    p["needs_you"][1]["ref"] = {}
    p["fyi"].append({"key": "f2", "class": "fyi", "ref": None})
    rs = DM.rows(p)
    assert [r.key for r in rs] == ["n1", "n2", "f1", "f2"]
    assert [r.cls for r in rs] == ["needs_you", "needs_you", "fyi", "fyi"]
    assert [r.campaign for r in rs] == ["SPEC-0001-x", None, None, None]
    assert rs[0].command == "nw show n1" and rs[3].title == ""
    assert DM.row_age(rs[1], 60) == 65 and DM.row_age(rs[1], None) == 5


def test_texts_render_markup_literally_and_state_empty_cases():
    p = payload([item("a", title="[red]boom[/red]")], clocked=[
        {"spec_id": "SPEC-0123", "hours": 2.5}], errors=[{"source": "hub", "error": "bad [x]"}])
    snap = DM.Snapshot(p, (), 0)
    head = DM.header_text(snap, NOW)
    assert "needs you 1 · fyi 0" in head.plain and "next: nw show a" in head.plain
    assert "generated 0s ago" in head.plain
    assert DM.clocked_text(p) == ["SPEC-0123  2.5h"]
    assert DM.errors_text(p) == ["hub: bad [x]"]
    assert DM.rows(p)[0].title == "[red]boom[/red]"
    assert DM.clocked_text(payload()) == [] and DM.errors_text(payload()) == []
    assert "R writes one" in DM.prose_text(snap).plain
    p["prose"] = {"text": "Two [b]things[/b]", "generated_at": NOW.isoformat(), "stale": True}
    t = DM.prose_text(DM.Snapshot(p, (), 0), NOW + dt.timedelta(minutes=5))
    assert "Two [b]things[/b]" in t.plain and "written 5m ago" in t.plain
    assert "stale: facts changed since" in t.plain
    p["prose"]["stale"] = False
    assert "stale" not in DM.prose_text(DM.Snapshot(p, (), 0)).plain
    assert "next:" not in DM.header_text(DM.Snapshot(payload(), (), 0), NOW).plain


def test_refresh_facts_builds_once_and_writes_only_last(cfg, monkeypatch):
    _camp(cfg, "SPEC-0010-20261101-bbbb", reason="main_not_on_base")
    calls = []
    real = D.build
    monkeypatch.setattr(D, "build", lambda c, **kw: calls.append(1) or real(c, **kw))
    snap = DM.refresh_facts(cfg)
    assert calls == [1]
    digest_dir = D.cache_path(cfg, "last", None).parent
    assert sorted(f.name for f in digest_dir.iterdir()) == ["last.all.json"]
    on_disk = json.loads(D.cache_path(cfg, "last", None).read_text())
    assert on_disk["prose"] is None and on_disk["fingerprint"] == snap.payload["fingerprint"]
    assert [r.key for r in DM.rows(snap.payload)] == ["campaign:SPEC-0010-20261101-bbbb"]
    assert snap.signature == DM.digest_signature(cfg)


def test_generate_prose_runs_model_and_failures_keep_previous(cfg, tmp_path):
    _camp(cfg, "SPEC-0010-20261101-bbbb", reason="main_not_on_base")
    _esc(cfg, _camp(cfg, "SPEC-0012-20261101-dddd", reason="human_decision"))
    snap = DM.refresh_facts(cfg)
    argv, log = _fake_model(tmp_path)
    cfg["digest"] = {"prose": {"command": argv}}
    out = DM.generate_prose(cfg, snap)
    assert _runs(log) == 1 and out.payload["prose"]["text"] == "Two things need you."
    assert out.payload["prose"]["stale"] is False and not out.payload.get("errors")
    assert snap.payload["prose"] is None                    # the input snapshot is not mutated
    assert (D.cache_path(cfg, "prose", None)).exists()
    for bad in (_fake_model(tmp_path, fail=True)[0], ["/nonexistent/model-cmd"], "notalist"):
        cfg["digest"] = {"prose": {"command": bad}}
        failed = DM.generate_prose(cfg, out)
        assert failed.payload["prose"]["text"] == "Two things need you."
        assert DM.prose_error(failed.payload)
        assert len([e for e in failed.payload["errors"] if e["source"] == "prose"]) == 1
