"""SPEC-0415 / SPEC-0460: helpers over the committed campaign-history fixture.

`copy_fixture(dst)` gives a writable data dir (`dst/agentic/...`) usable as `cfg["data_dir"]`.
It uses plain copies, never links, so a test may write to them without touching the committed
fixture. No network or git calls; nothing imported from `nightwright`."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import shutil
from pathlib import Path

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "agentic_history"


def copy_fixture(dst: Path) -> Path:
    """Copy `FIXTURE_DIR/agentic/` into `dst/agentic/` (MANIFEST.json is not copied) and return
    `dst`. `dst` must not exist or must be empty, else `FileExistsError`."""
    dst = Path(dst)
    if dst.exists() and any(dst.iterdir()):
        raise FileExistsError(f"{dst} is not empty")
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copytree(FIXTURE_DIR / "agentic", dst / "agentic", copy_function=shutil.copyfile)
    return dst


def place_bytes(src: Path, dst: Path) -> None:
    dst = Path(dst)
    src = Path(src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        raise FileExistsError(dst)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copyfile(src, dst)


def retarget_record(obj: dict, cid: str) -> dict:
    out = json.loads(json.dumps(obj))
    if "campaign" in out:
        out["campaign"] = cid
        return out
    source = out.get("source")
    if isinstance(source, dict) and "campaign" in source:
        source["campaign"] = cid
        return out
    raise ValueError("no campaign locator")


def _map_strings(obj, fn):
    if isinstance(obj, dict):
        return {key: _map_strings(value, fn) for key, value in obj.items()}
    if isinstance(obj, list):
        return [_map_strings(value, fn) for value in obj]
    if isinstance(obj, str):
        return fn(obj)
    return obj


def _shift_stamp(raw: str, delta: dt.timedelta) -> str | None:
    """The shifted, normalised form of `raw`, or None when it is not a timestamp."""
    try:
        stamp = dt.datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    shifted = stamp + delta
    if "." in raw:
        return shifted.isoformat()
    return shifted.isoformat(timespec="seconds")


def shift_timestamps(obj, delta: dt.timedelta):
    def shift(raw: str) -> str:
        shifted = _shift_stamp(raw, delta)
        return raw if shifted is None else shifted

    return _map_strings(obj, shift)


_DATE_HEX = re.compile(r"-(\d{8})-([0-9a-f]{4})$")
_ISO_IN_TEXT = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}(?::\d{2})?)?)?"
)


# Hole markers of the compiled templates (private use area: no committed source holds them).
_CID = "\ue000"      # the clone campaign id
_SEQ = "\ue001"      # seq, event id or escalation number of an appended row
_INDEX = "\ue002"    # the clone index in a decision's event_id
_DATE = "\ue003"     # wraps the date part of a shifted timestamp
_INT = "\ue004"      # wraps a hole that stands for a JSON number, not a string
_MARKERS = re.compile("[\ue000-\ue004]")
_HOLE = re.compile("(\ue000|\ue001|\ue002|\ue003[0-9-]{10}\ue003)")


def _id_char(ch: str) -> bool:
    return ch.isalnum() or ch in "._-"


def _replace_cid(text: str, old: str, new: str) -> str:
    if old not in text:
        return text
    out: list[str] = []
    start = 0
    while True:
        pos = text.find(old, start)
        if pos < 0:
            out.append(text[start:])
            break
        before = text[pos - 1] if pos else ""
        after = text[pos + len(old)] if pos + len(old) < len(text) else ""
        if (not before or not _id_char(before)) and (not after or not _id_char(after)):
            out.append(text[start:pos])
            out.append(new)
            start = pos + len(old)
        else:
            out.append(text[start : pos + 1])
            start = pos + 1
    return "".join(out)


def _mark_date(stamp: str) -> str:
    return f"{_DATE}{stamp[:10]}{_DATE}{stamp[10:]}"


def _mark_stamp(raw: str) -> str:
    stamp = _shift_stamp(raw, dt.timedelta(0))
    return raw if stamp is None else _mark_date(stamp)


def _shift_text_timestamps(text: str) -> str:
    """Normalise every timestamp in `text` and mark its date part."""
    def repl(match: re.Match[str]) -> str:
        raw = match.group(0)
        try:
            stamp = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return raw
        if "." in raw:
            return _mark_date(stamp.isoformat())
        if "T" in raw:
            return _mark_date(stamp.isoformat(timespec="seconds"))
        return _mark_date(stamp.date().isoformat())

    return _ISO_IN_TEXT.sub(repl, text)


def _transform_json(obj, source_id: str, clone_id: str):
    obj = _map_strings(obj, _mark_stamp)

    def walk(value, *, root_dict: bool = False):
        if isinstance(value, dict):
            out = {}
            for key, item in value.items():
                if root_dict and key == "campaign" and isinstance(item, str):
                    out[key] = clone_id
                elif root_dict and key == "source" and isinstance(item, dict):
                    src = dict(item)
                    if isinstance(src.get("campaign"), str):
                        src["campaign"] = clone_id
                    out[key] = walk(src, root_dict=False)
                elif key == "id" and item == source_id:
                    out[key] = clone_id
                else:
                    out[key] = walk(item, root_dict=False)
            return out
        if isinstance(value, list):
            return [walk(item, root_dict=False) for item in value]
        if isinstance(value, str):
            return _replace_cid(value, source_id, clone_id)
        return value

    return walk(obj, root_dict=True)


def _dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False) + "\n"


def _check_unmarked(text: str) -> None:
    if _MARKERS.search(text):
        raise ValueError("fixture source holds a template marker character")


class _Template:
    """A transformed source split into literal segments and holes."""

    def __init__(self, marked: str):
        self.parts = _HOLE.split(marked)
        self.fields: list[tuple[int, str]] = []
        self.dates: list[tuple[int, dt.date]] = []
        for i in range(1, len(self.parts), 2):
            hole = self.parts[i]
            if hole[0] == _DATE:
                self.dates.append((i, dt.date.fromisoformat(hole[1:-1])))
            else:
                self.fields.append((i, hole))

    def render(self, values: dict[str, str], days: int, dates: dict) -> str:
        out = self.parts.copy()
        for i, hole in self.fields:
            out[i] = values[hole]
        for i, base in self.dates:
            text = dates.get((base, days))
            if text is None:
                text = dates[base, days] = (base + dt.timedelta(days=days)).isoformat()
            out[i] = text
        return "".join(out)


_UNPARSABLE = object()


class _Sources:
    """The committed sources, each read and parsed once for one `clone_fixture` call."""

    def __init__(self, agentic: Path):
        self.agentic = agentic
        self._lines: dict[Path, list] = {}
        self._docs: dict[Path, object] = {}

    def lines(self, path: Path) -> list[tuple[str, object]]:
        """(raw, parsed) per non-blank line; parsed is `_UNPARSABLE` for a bad line."""
        if path not in self._lines:
            out = []
            if path.is_file():
                for raw in path.read_text(encoding="utf-8").splitlines():
                    if not raw.strip():
                        continue
                    try:
                        out.append((raw, json.loads(raw)))
                    except ValueError:
                        out.append((raw, _UNPARSABLE))
            self._lines[path] = out
        return self._lines[path]

    def rows(self, path: Path) -> list[dict]:
        lines = self.lines(path)
        if any(obj is _UNPARSABLE for _, obj in lines):
            raise ValueError(f"unparsable line in {path}")
        return [obj for _, obj in lines]

    def doc(self, path: Path):
        if path not in self._docs:
            self._docs[path] = json.loads(path.read_text(encoding="utf-8"))
        return self._docs[path]

    def template(self, path: Path, source_id: str) -> _Template:
        """The template of one campaign file."""
        name = path.name
        if name.endswith(".jsonl"):
            chunks = []
            for raw, obj in self.lines(path):
                if obj is _UNPARSABLE:
                    _check_unmarked(raw)
                    chunks.append(_shift_text_timestamps(_replace_cid(raw, source_id, _CID)))
                    continue
                _check_unmarked(_dumps(obj))
                chunks.append(_dumps(_transform_json(obj, source_id, _CID)))
            return _Template("".join(chunks))
        if name.endswith(".json"):
            obj = self.doc(path)
            _check_unmarked(_dumps(obj))
            return _Template(_dumps(_transform_json(obj, source_id, _CID)))
        text = path.read_text(encoding="utf-8")
        _check_unmarked(text)
        return _Template(_shift_text_timestamps(_replace_cid(text, source_id, _CID)))


def _max_seq(rows: list[dict], key: str = "seq") -> int:
    best = 0
    for row in rows:
        val = row.get(key)
        if isinstance(val, int) and val > best:
            best = val
    return best


def _max_event_id(rows: list[dict]) -> int:
    best = 0
    for row in rows:
        val = row.get("id")
        if isinstance(val, int) and val > best:
            best = val
    return best


def _mint_id(source_id: str, index: int, seed: int, used: set[str]) -> str:
    match = _DATE_HEX.search(source_id)
    if match:
        prefix = source_id[: match.start()]
        date = match.group(1)
    else:
        date_match = re.search(r"(\d{8})", source_id)
        if not date_match:
            raise ValueError(f"cannot mint id from {source_id}")
        prefix = source_id
        date = date_match.group(1)
    hex_val = (seed + index) & 0xFFFF
    for _ in range(65536):
        cid = f"{prefix}-{date}-{hex_val:04x}"
        if cid not in used:
            used.add(cid)
            return cid
        hex_val = (hex_val + 1) & 0xFFFF
    raise ValueError("exhausted minted campaign ids")


def _campaign_sources(fixture_agentic: Path) -> list[str]:
    root = fixture_agentic / "campaigns"
    return sorted(p.name for p in root.iterdir() if p.is_dir())


def _pick_unit(kind: str, source_id: str, sources: list[str], parsed: _Sources):
    """The row an appended record of `kind` is copied from, with its mailbox file name (else
    None)."""
    agentic = parsed.agentic

    def with_campaign(row: dict) -> bool:
        return isinstance(row.get("campaign"), str) and row["campaign"] != ""

    def first(rows) -> tuple[dict, str | None] | None:
        """`rows` is a callable giving (row, mailbox) pairs: the source's own row, else any."""
        for row, box in rows():
            if row.get("campaign") == source_id:
                return row, box
        for row, box in rows():
            if with_campaign(row):
                return row, box
        return None

    if kind == "finding":
        def findings():
            for cid in sources:
                for row in parsed.rows(agentic / "campaigns" / cid / "ledger.jsonl"):
                    if row.get("type") == "finding":
                        yield row, None
        unit = first(findings)
        if unit is None:
            raise ValueError(f"no finding unit for {source_id}")
        return unit

    if kind == "decision":
        path = agentic / "conductor" / "decisions.jsonl"
        unit = first(lambda: ((row, None) for row in parsed.rows(path)))
    elif kind == "event":
        path = agentic / "events.jsonl"
        unit = first(lambda: ((row, None) for row in parsed.rows(path)))
    elif kind == "mail":
        unit = first(lambda: (
            (row, path.name)
            for path in sorted((agentic / "mailbox").glob("*.jsonl"))
            for row in parsed.rows(path)
        ))
    elif kind == "escalation":
        unit = first(lambda: (
            (parsed.doc(path), None)
            for path in sorted((agentic / "escalations").glob("ESC-*.json"))
        ))
    else:
        raise ValueError(kind)
    if unit is None:
        raise ValueError(f"no {kind} unit")
    return unit


def _inbox_name(mailbox_file: str) -> str:
    stem = Path(mailbox_file).stem
    return stem.replace("_", ":", 1) if "_" in stem else stem


def _unit_template(kind: str, source_id: str, unit: dict, mailbox: str | None) -> _Template:
    """The template of the record of `kind` appended to a clone of `source_id`."""
    _check_unmarked(json.dumps(unit, ensure_ascii=False))
    number = f"{_INT}{_SEQ}{_INT}"
    line = dict(unit)
    if kind == "finding":
        line["type"] = "finding"
    line = _transform_json(line, source_id, _CID)
    if kind == "finding":
        line["seq"] = number
        line["campaign"] = _CID
    elif kind == "decision":
        line["campaign"] = _CID
        line["seq"] = number
        event_id = unit.get("event_id")
        line["event_id"] = None if event_id is None else f"{event_id}:{_INDEX}"
    elif kind == "event":
        line["campaign"] = _CID
        line["id"] = number
    elif kind == "mail":
        line["campaign"] = _CID
        line["re"] = None
        line["seq"] = number
        line["id"] = f"{_inbox_name(mailbox)}:{_SEQ}"
    else:
        line["id"] = f"ESC-{_SEQ}"
        line["campaign"] = _CID
        # escalation files are indented and ASCII-only, so the markers come out escaped
        if "\\\\ue00" in json.dumps(unit, ensure_ascii=False):
            raise ValueError("fixture source holds a template marker character")
        text = re.sub(r"\\ue00([0-4])", lambda m: chr(0xE000 + int(m.group(1))),
                      json.dumps(line, indent=2) + "\n")
        return _Template(text)
    text = _dumps(line).replace(f'"{_INT}', "").replace(f'{_INT}"', "")
    return _Template(text)


class _Appender:
    """Appends unit records to clones, keeping templates and sequence counters in memory."""

    def __init__(self, parsed: _Sources, sources: list[str], agentic: Path):
        self.parsed = parsed
        self.sources = sources
        self.agentic = agentic
        self.dates: dict = {}
        self.pending: dict[Path, list[str]] = {}
        self._units: dict[tuple[str, str], tuple[_Template, str | None]] = {}
        self._ledger_seq: dict[str, int] = {}
        self._mail_seq: dict[str, int] = {}
        src = parsed.agentic
        self._decision_seq = _max_seq(parsed.rows(src / "conductor" / "decisions.jsonl"))
        self._event_id = _max_event_id(parsed.rows(src / "events.jsonl"))
        nums = []
        for path in (src / "escalations").glob("ESC-*.json"):
            try:
                nums.append(int(path.stem.split("-", 1)[1]))
            except (IndexError, ValueError):
                continue
        self._escalation = max(nums) if nums else 0

    def append(self, kind: str, clone_id: str, source_id: str, index: int) -> None:
        key = (kind, source_id)
        if key not in self._units:
            unit, mailbox = _pick_unit(kind, source_id, self.sources, self.parsed)
            self._units[key] = _unit_template(kind, source_id, unit, mailbox), mailbox
        template, mailbox = self._units[key]

        if kind == "finding":
            if clone_id not in self._ledger_seq:
                ledger = self.parsed.agentic / "campaigns" / source_id / "ledger.jsonl"
                self._ledger_seq[clone_id] = _max_seq(self.parsed.rows(ledger))
            self._ledger_seq[clone_id] += 1
            seq = str(self._ledger_seq[clone_id])
            path = self.agentic / "campaigns" / clone_id / "ledger.jsonl"
        elif kind == "decision":
            self._decision_seq += 1
            seq = str(self._decision_seq)
            path = self.agentic / "conductor" / "decisions.jsonl"
        elif kind == "event":
            self._event_id += 1
            seq = str(self._event_id)
            path = self.agentic / "events.jsonl"
        elif kind == "mail":
            if mailbox not in self._mail_seq:
                self._mail_seq[mailbox] = _max_seq(
                    self.parsed.rows(self.parsed.agentic / "mailbox" / mailbox))
            self._mail_seq[mailbox] += 1
            seq = str(self._mail_seq[mailbox])
            path = self.agentic / "mailbox" / mailbox
        else:
            self._escalation += 1
            seq = f"{self._escalation:04d}"
            path = self.agentic / "escalations" / f"ESC-{seq}.json"

        values = {_CID: clone_id, _SEQ: seq, _INDEX: str(index)}
        text = template.render(values, index, self.dates)
        if kind == "escalation":
            path.write_text(text, encoding="utf-8")
        else:
            self.pending.setdefault(path, []).append(text)

    def flush(self) -> None:
        for path, lines in self.pending.items():
            with path.open("ab") as stream:
                stream.write("".join(lines).encode("utf-8"))
        self.pending.clear()


def clone_fixture(
    dst: Path,
    *,
    campaigns: int = 500,
    records: int = 50_000,
    seed: int = 0,
) -> Path:
    """Build a scaled data dir at ``dst`` (``dst/agentic/…``) from the committed fixture."""
    dst = Path(dst).resolve()
    fixture_root = FIXTURE_DIR.resolve()
    if dst == fixture_root or fixture_root in dst.parents:
        raise ValueError("dst must not be inside FIXTURE_DIR")
    if campaigns < 1 or records < 0:
        raise ValueError("invalid campaigns or records")
    if dst.exists() and any(dst.iterdir()):
        raise FileExistsError(f"{dst} is not empty")

    fixture_agentic = FIXTURE_DIR / "agentic"
    sources = _campaign_sources(fixture_agentic)
    n = len(sources)

    dst.mkdir(parents=True, exist_ok=True)
    agentic = dst / "agentic"
    agentic.mkdir(parents=True)
    shutil.copyfile(fixture_agentic / "runner.jsonl", agentic / "runner.jsonl")
    shutil.copyfile(fixture_agentic / "spec-reviews.jsonl", agentic / "spec-reviews.jsonl")
    shutil.copyfile(fixture_agentic / "flaky-tests.json", agentic / "flaky-tests.json")
    shutil.copytree(fixture_agentic / "reviews", agentic / "reviews", copy_function=shutil.copyfile)
    shutil.copytree(fixture_agentic / "sentinel", agentic / "sentinel", copy_function=shutil.copyfile)
    (agentic / "conductor").mkdir(parents=True)
    shutil.copyfile(fixture_agentic / "conductor" / "decisions.jsonl",
                    agentic / "conductor" / "decisions.jsonl")
    shutil.copyfile(fixture_agentic / "events.jsonl", agentic / "events.jsonl")
    (agentic / "mailbox").mkdir(parents=True)
    for path in fixture_agentic.glob("mailbox/*.jsonl"):
        shutil.copyfile(path, agentic / "mailbox" / path.name)
    shutil.copytree(fixture_agentic / "escalations", agentic / "escalations", copy_function=shutil.copyfile)
    (agentic / "campaigns").mkdir(parents=True)

    used_ids: set[str] = set()
    extra: list[tuple[int, str, str]] = []
    parsed = _Sources(fixture_agentic)
    dates: dict = {}
    # per source: its files as (relative path, template, identity bytes)
    files: dict[str, list[tuple[Path, _Template, bytes]]] = {}

    for i in range(campaigns):
        source_id = sources[i % n]
        if i < n:
            src = fixture_agentic / "campaigns" / source_id
            out = agentic / "campaigns" / source_id
            shutil.copytree(src, out, copy_function=shutil.copyfile)
            used_ids.add(source_id)
            continue
        clone_id = _mint_id(source_id, i, seed, used_ids)
        identity_root = agentic / "campaigns" / source_id
        if source_id not in files:
            src_root = fixture_agentic / "campaigns" / source_id
            files[source_id] = [
                (rel, parsed.template(src_root / rel, source_id), (identity_root / rel).read_bytes())
                for rel in (p.relative_to(src_root) for p in sorted(src_root.rglob("*"))
                            if p.is_file())
            ]
        dst_root = agentic / "campaigns" / clone_id
        for rel, template, identity in files[source_id]:
            out = dst_root / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            payload = template.render({_CID: clone_id}, i, dates).encode("utf-8")
            if payload == identity:
                place_bytes(identity_root / rel, out)
            else:
                out.write_bytes(payload)
        extra.append((i, clone_id, source_id))

    appender = _Appender(parsed, sources, agentic)
    for index, clone_id, source_id in extra:
        for kind in ("finding", "decision", "event", "mail", "escalation"):
            appender.append(kind, clone_id, source_id, index)

    findings = {
        cid: sum(row.get("type") == "finding"
                 for row in parsed.rows(fixture_agentic / "campaigns" / cid / "ledger.jsonl"))
        for cid in sources
    }
    # the copied sources, then each minted clone with its one appended finding
    count = sum(findings[cid] for cid in sources[:campaigns])
    count += sum(findings[source_id] + 1 for _, _, source_id in extra)
    if count < records:
        if not extra:
            raise ValueError("cannot reach records count")
        for pos in range(records - count):
            index, clone_id, source_id = extra[pos % len(extra)]
            appender.append("finding", clone_id, source_id, index)
    appender.flush()

    return dst


def shared_root(tmp_path_factory, config) -> Path:
    """The `shared_clone` root of this pytest run: its base temp, which an xdist worker finds one
    level up. Without xdist the parent outlives the run, so it is never used. A worker is told by
    `config.workerinput`: a child pytest inherits `PYTEST_XDIST_WORKER` without being one."""
    base = tmp_path_factory.getbasetemp()
    return base.parent if hasattr(config, "workerinput") else base


def tree_state(root: Path) -> dict[str, tuple[int, int]]:
    """(size, mtime) of every path under `root`, to tell whether anything wrote there."""
    state = {}
    for path in Path(root).rglob("*"):
        stat = path.lstat()
        state[path.relative_to(root).as_posix()] = (stat.st_size, stat.st_mtime_ns)
    return state


def shared_clone(root: Path, *, campaigns: int, records: int, seed: int = 0) -> Path:
    """Return the clone data dir under `root`, building it if no caller has finished one."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    name = f"clone-{campaigns}-{records}-{seed}"
    data = root / name
    done = root / f"{name}.done"
    with (root / f"{name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not done.exists():
            if data.exists():
                shutil.rmtree(data)
            clone_fixture(data, campaigns=campaigns, records=records, seed=seed)
            done.touch()
    return data
