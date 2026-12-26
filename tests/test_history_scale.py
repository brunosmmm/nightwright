"""SPEC-0460 AC7: history_scale clone and byte helpers."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

import history_scale as HS
import waits

pytestmark = pytest.mark.fast

FIXTURE_AGENTIC = HS.FIXTURE_DIR / "agentic"
SOURCES = sorted(p.name for p in (FIXTURE_AGENTIC / "campaigns").iterdir() if p.is_dir())
MINTED_RE = re.compile(r"-\d{8}-[0-9a-f]{4}$")
# SPEC-0703: `_tree_digest` of clone_fixture(campaigns=20, records=600) per seed, recorded from the
# code before the templates. Regenerate only when the committed fixture changes.
REFERENCE_DIGESTS = {
    0: "6cc4d1df8b60be9f966d146f4cf57d24d1f2a31870faced80f8552370a526f9b",
    7: "aae3d239b2e97b90ebe02f4d47bcb22a31d6e34710f757888bb8f4c1c3dce8af",
}


def _sha_tree(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


def test_place_bytes_hardlink_or_copy(tmp_path):
    src = tmp_path / "a.bin"
    src.write_bytes(b"payload")
    linked = tmp_path / "link.bin"
    HS.place_bytes(src, linked)
    assert linked.read_bytes() == b"payload"
    if hasattr(os, "link"):
        try:
            assert linked.stat().st_ino == src.stat().st_ino
        except OSError:
            pass
    copy_dst = tmp_path / "copy.bin"
    with mock.patch("os.link", side_effect=OSError("nope")):
        HS.place_bytes(src, copy_dst)
    assert copy_dst.read_bytes() == b"payload"
    assert not copy_dst.is_symlink()


def test_retarget_record():
    top = HS.retarget_record({"campaign": "a", "source": {"campaign": "b"}}, "c")
    assert top["campaign"] == "c"
    assert top["source"]["campaign"] == "b"
    nested = HS.retarget_record({"source": {"campaign": "a"}}, "z")
    assert nested["source"]["campaign"] == "z"
    with pytest.raises(ValueError):
        HS.retarget_record({"x": 1}, "c")


def test_shift_timestamps():
    delta = dt.timedelta(days=2)
    stamp = "2026-11-01T12:00:00-05:00"
    micro = "2026-11-01T12:00:00.123456-05:00"
    assert HS.shift_timestamps(stamp, delta) == "2026-11-03T12:00:00-05:00"
    assert "." in HS.shift_timestamps(micro, delta)
    obj = {"ts": stamp, "items": [stamp]}
    out = HS.shift_timestamps(obj, delta)
    assert out["ts"] == "2026-11-03T12:00:00-05:00"
    assert out["items"][0] == out["ts"]


def test_clone_fixture_determinism(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    HS.clone_fixture(a, campaigns=12, records=0, seed=0)
    HS.clone_fixture(b, campaigns=12, records=0, seed=0)
    assert _sha_tree(a) == _sha_tree(b)


def test_clone_fixture_seed_changes_minted_ids(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    HS.clone_fixture(a, campaigns=10, records=0, seed=0)
    HS.clone_fixture(b, campaigns=10, records=0, seed=7)
    ids_a = {p.name for p in (a / "agentic" / "campaigns").iterdir()}
    ids_b = {p.name for p in (b / "agentic" / "campaigns").iterdir()}
    assert set(SOURCES).issubset(ids_a)
    assert ids_a != ids_b


def test_identity_ids_and_inode_isolation(tmp_path):
    root = tmp_path / "clone"
    HS.clone_fixture(root, campaigns=9, records=0, seed=0)
    assert "SPEC-0195-20261025-hdof" in SOURCES
    assert (root / "agentic" / "campaigns" / "SPEC-0195-20261025-hdof").is_dir()
    fixture_inodes = {p.stat().st_ino for p in HS.FIXTURE_DIR.rglob("*") if p.is_file()}
    for path in root.rglob("*"):
        if path.is_file():
            assert path.stat().st_ino not in fixture_inodes
    for cid in SOURCES:
        for rel, meta in _manifest_files_for(cid):
            got = root / rel
            assert hashlib.sha256(got.read_bytes()).hexdigest() == meta["sha256"]


def _manifest_files_for(cid: str) -> list[tuple[str, dict]]:
    manifest = json.loads((HS.FIXTURE_DIR / "MANIFEST.json").read_text())
    prefix = f"agentic/campaigns/{cid}/"
    return [(k, v) for k, v in manifest["files"].items() if k.startswith(prefix)]


def test_minted_ids_and_hdof_pattern(tmp_path):
    root = tmp_path / "clone"
    HS.clone_fixture(root, campaigns=15, records=0, seed=0)
    minted = [p.name for p in (root / "agentic" / "campaigns").iterdir() if p.name not in SOURCES]
    assert len(set(minted)) == len(minted)
    assert all(MINTED_RE.search(name) for name in minted)
    hdof_minted = [n for n in minted if n.startswith("SPEC-0195-20261025-hdof-")]
    assert hdof_minted and all(re.search(r"hdof-20261025-[0-9a-f]{4}$", n) for n in hdof_minted)


def test_fixture_prefix_bytes_and_event_id(tmp_path):
    root = tmp_path / "clone"
    HS.clone_fixture(root, campaigns=10, records=0, seed=0)
    fix_dec = (FIXTURE_AGENTIC / "conductor" / "decisions.jsonl").read_bytes()
    assert (root / "agentic/conductor/decisions.jsonl").read_bytes().startswith(fix_dec)
    fix_run = (FIXTURE_AGENTIC / "runner.jsonl").read_bytes()
    assert (root / "agentic/runner.jsonl").read_bytes() == fix_run
    lines = (root / "agentic/conductor/decisions.jsonl").read_text().splitlines()
    fixture_n = len(fix_dec.decode().splitlines())
    appended = [json.loads(line) for line in lines[fixture_n:] if line.strip()]
    event_ids = {row.get("event_id") for row in appended}
    assert None in event_ids or any(":" in str(e) for e in event_ids if e is not None)
    int_rows = [r for r in appended if isinstance(r.get("event_id"), str) and r["event_id"].split(":")[0].isdigit()]
    assert len({r["event_id"] for r in int_rows}) == len(int_rows)


def _finding_count(ledger: Path) -> int:
    return sum(
        1 for line in ledger.read_text().splitlines()
        if line.strip() and json.loads(line).get("type") == "finding"
    )


def test_one_extra_finding_per_extra_clone(tmp_path):
    root = tmp_path / "clone"
    HS.clone_fixture(root, campaigns=9, records=0, seed=0)
    n = len(SOURCES)
    used: set[str] = set(SOURCES)
    for i in range(n, 9):
        source = SOURCES[i % n]
        clone_id = HS._mint_id(source, i, 0, used)
        camp = root / "agentic" / "campaigns" / clone_id
        src_n = _finding_count(FIXTURE_AGENTIC / "campaigns" / source / "ledger.jsonl")
        got = _finding_count(camp / "ledger.jsonl")
        assert got == src_n + 1, (source, clone_id, src_n, got)


def test_extra_finding_when_source_has_none(tmp_path):
    root = tmp_path / "clone"
    HS.clone_fixture(root, campaigns=9, records=0, seed=0)
    idea_clone = next(
        p for p in (root / "agentic" / "campaigns").iterdir()
        if p.name.startswith("IDEA-606-20261101-0")
    )
    assert _finding_count(idea_clone / "ledger.jsonl") == 1


def test_copy_fixture_unchanged(tmp_path):
    dst = tmp_path / "dst"
    HS.copy_fixture(dst)
    (dst / "marker").write_text("x")
    with pytest.raises(FileExistsError):
        HS.copy_fixture(dst)


def test_clone_fixture_identity_records_one(tmp_path):
    root = tmp_path / "clone"
    HS.clone_fixture(root, campaigns=8, records=1, seed=0)
    for cid in SOURCES:
        src_n = _finding_count(FIXTURE_AGENTIC / "campaigns" / cid / "ledger.jsonl")
        got = _finding_count(root / "agentic" / "campaigns" / cid / "ledger.jsonl")
        assert got == src_n
        src_lines = len((FIXTURE_AGENTIC / "campaigns" / cid / "ledger.jsonl").read_text().splitlines())
        got_lines = len((root / "agentic" / "campaigns" / cid / "ledger.jsonl").read_text().splitlines())
        assert got_lines <= src_lines
    with pytest.raises(ValueError):
        HS.clone_fixture(tmp_path / "too-big", campaigns=8, records=10**9, seed=0)


def test_clone_preserves_nested_held_campaign_in_ledger(tmp_path):
    dst = tmp_path / "clone"
    HS.clone_fixture(dst, campaigns=15, records=0, seed=0)
    other = "IDEA-533-20261031-f316"
    src_cid = "SPEC-0336-20261031-6558"
    minted = None
    for d in (dst / "agentic" / "campaigns").iterdir():
        if d.name.startswith("SPEC-0336-") and d.name != src_cid:
            minted = d
            break
    assert minted is not None
    for line in (minted / "ledger.jsonl").read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("type") == "gate_waiting":
            held = row.get("held") or []
            for slot in held:
                if isinstance(slot, dict) and slot.get("campaign") == other:
                    return
    pytest.fail("gate_waiting held[].campaign for unrelated campaign not preserved")


def test_clone_integer_event_id_rewrite(tmp_path):
    root = tmp_path / "clone"
    HS.clone_fixture(root, campaigns=10, records=0, seed=0)
    lines = (root / "agentic/conductor/decisions.jsonl").read_text().splitlines()
    fixture_n = len((FIXTURE_AGENTIC / "conductor/decisions.jsonl").read_bytes().decode().splitlines())
    for row in [json.loads(line) for line in lines[fixture_n:] if line.strip()]:
        eid = row.get("event_id")
        if eid is None:
            continue
        if isinstance(eid, str) and eid.split(":")[-1].isdigit():
            prefix, idx = eid.rsplit(":", 1)
            assert prefix in ("3885", "3924") or not prefix.isdigit()
            assert int(idx) >= 8


def test_history_scale_does_not_import_nightwright():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "history_scale_isolated",
        Path(__file__).resolve().parent / "history_scale.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert "nightwright" not in getattr(mod, "__dict__", {})


def _tree_digest(root: Path) -> str:
    """One digest over every relative path under `root` and each file's bytes."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        rel = path.relative_to(root).as_posix()
        if path.is_file():
            data = path.read_bytes()
            digest.update(f"f {rel} {len(data)}\n".encode())
            digest.update(data)
        else:
            digest.update(f"d {rel}\n".encode())
    return digest.hexdigest()


@pytest.mark.parametrize("seed", sorted(REFERENCE_DIGESTS))
def test_clone_fixture_matches_reference_digest(tmp_path, seed):
    HS.clone_fixture(tmp_path / "clone", campaigns=20, records=600, seed=seed)
    assert _tree_digest(tmp_path / "clone") == REFERENCE_DIGESTS[seed]


def test_clone_fixture_reads_each_source_once(tmp_path, monkeypatch):
    real_loads, real_text, real_bytes = json.loads, Path.read_text, Path.read_bytes
    loads: list[int] = []
    reads: list[Path] = []

    def counted_loads(*args, **kwargs):
        loads.append(1)
        return real_loads(*args, **kwargs)

    def counted(real):
        def read(self, *args, **kwargs):
            if self.is_relative_to(HS.FIXTURE_DIR):
                reads.append(self)
            return real(self, *args, **kwargs)
        return read

    monkeypatch.setattr(json, "loads", counted_loads)
    monkeypatch.setattr(Path, "read_text", counted(real_text))
    monkeypatch.setattr(Path, "read_bytes", counted(real_bytes))

    def measure(name: str, campaigns: int, records: int) -> tuple[int, int]:
        loads.clear()
        reads.clear()
        HS.clone_fixture(tmp_path / name, campaigns=campaigns, records=records)
        assert reads and len(set(reads)) == len(reads)
        return len(loads), len(reads)

    assert measure("small", 16, 0) == measure("large", 32, 3000)


_SHARED_CHILD = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import history_scale as HS
import waits
root, work, me, total = Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], int(sys.argv[5])
real = HS.clone_fixture

def counted(dst, **kwargs):
    with (work / "builds").open("a") as stream:
        stream.write(me + "\\n")
    # hold the build until every process is on its way into shared_clone
    assert waits.until(lambda: len(list(work.glob("calling-*"))) == total)
    return real(dst, **kwargs)

HS.clone_fixture = counted
(work / ("calling-" + me)).touch()
print(HS.shared_clone(root, campaigns=9, records=0))
"""


def test_shared_clone_builds_once_across_processes(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    total = 3
    args = [sys.executable, "-c", _SHARED_CHILD, str(Path(__file__).resolve().parent),
            str(tmp_path / "root"), str(work)]
    procs = [subprocess.Popen([*args, str(i), str(total)], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) for i in range(total)]
    try:
        results = [(proc.communicate(timeout=waits.WAIT_S), proc.returncode) for proc in procs]
    finally:
        for proc in procs:
            proc.kill()
    assert [code for _, code in results] == [0] * total, [err for (_, err), _ in results]
    assert len((work / "builds").read_text().splitlines()) == 1
    (data,) = {out.strip() for (out, _), _ in results}
    assert (Path(data) / "agentic" / "campaigns").is_dir()


def test_shared_clone_rebuilds_after_failed_build(tmp_path):
    root = tmp_path / "root"

    def partial(dst, **kwargs):
        (Path(dst) / "agentic").mkdir(parents=True)
        (Path(dst) / "agentic" / "partial").write_text("x")
        raise RuntimeError("build died")

    with mock.patch.object(HS, "clone_fixture", partial), pytest.raises(RuntimeError):
        HS.shared_clone(root, campaigns=9, records=0)
    assert not list(root.glob("*.done"))

    data = HS.shared_clone(root, campaigns=9, records=0)
    HS.clone_fixture(tmp_path / "expected", campaigns=9, records=0)
    assert _tree_digest(data) == _tree_digest(tmp_path / "expected")
    assert len(list(root.glob("*.done"))) == 1


def test_shared_root_is_the_runs_base_temp(tmp_path, monkeypatch):
    base = tmp_path / "run" / "popen-gw0"
    factory = SimpleNamespace(getbasetemp=lambda: base)
    # inherited by a child pytest that is not an xdist worker: must not matter
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    assert HS.shared_root(factory, SimpleNamespace()) == base
    assert HS.shared_root(factory, SimpleNamespace(workerinput={})) == base.parent


def test_shared_clone_keys_by_campaigns_records_and_seed(tmp_path):
    built = []

    def fake(dst, **kwargs):
        built.append(kwargs)
        Path(dst).mkdir()

    variants = [dict(campaigns=c, records=r, seed=s)
                for c, r, s in ((9, 0, 0), (10, 0, 0), (9, 1, 0), (9, 0, 7))]
    with mock.patch.object(HS, "clone_fixture", fake):
        dirs = [HS.shared_clone(tmp_path, **kwargs) for kwargs in variants * 2]
    assert len(set(dirs)) == len(variants) and dirs[:4] == dirs[4:]
    assert built == variants


def test_tree_state_sees_writes(tmp_path):
    (tmp_path / "a").write_text("x")
    before = HS.tree_state(tmp_path)
    assert HS.tree_state(tmp_path) == before
    (tmp_path / "a").write_text("xy")
    assert HS.tree_state(tmp_path) != before


@pytest.mark.parametrize("name, content", [
    ("ledger.jsonl", '{"text": "\\ue000"}\n'),   # JSON escape: a marker only once decoded
    ("ledger.jsonl", "not json \ue001\n"),
    ("state.json", '{"text": "\\ue003"}'),
    ("stderr.log", "log \ue004\n"),
])
def test_template_refuses_a_marker_in_a_source(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="marker"):
        HS._Sources(tmp_path).template(path, SOURCES[0])


@pytest.mark.parametrize("kind, text", [
    ("finding", "\ue000"),
    ("escalation", "\ue002"),
    ("escalation", "\\ue000"),   # the six literal characters, as the escaped marker reads
])
def test_unit_template_refuses_a_marker(kind, text):
    with pytest.raises(ValueError, match="marker"):
        HS._unit_template(kind, SOURCES[0], {"campaign": SOURCES[0], "text": text}, None)
