"""SPEC-0875: no default comes from the owner's machine, name or projects, and an existing install
keeps its stored settings, folders and project colors."""
import ast
import json
import os
import re
import subprocess
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from click.testing import CliRunner

from nightwright import config as C
from nightwright import doctor as D
from nightwright import meetings as M
from nightwright import project_colors
from nightwright import worknames as WN
from nightwright.cli import cli
from nightwright.dates import _parse_iso

pytestmark = pytest.mark.fast

SRC = Path(__file__).resolve().parent.parent / "src" / "nightwright"
ORG_KEYS = ("org_files", "org_capture_file", "org_ideas_file")


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / "config").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("NW_CONFIG_DIR", str(h / "config"))
    monkeypatch.setenv("NW_DATA_DIR", str(h / "data"))
    monkeypatch.setenv("NW_CACHE_DIR", str(h / "cache"))
    write_config(h, "")
    return h


def write_config(home, text):
    """`text` plus a temporary `specs_dir`, so no spec lookup reaches the live docs/specs."""
    (home / "config" / "config.yaml").write_text(f"{text}specs_dir: {home / 'specs'}\n")


# ---- time zone -------------------------------------------------------------------------------

def zone_files(tmp_path, linked=None, line=None):
    """A `localtime` link into a `zoneinfo/` tree and a `timezone` file, either may be absent."""
    localtime, timezone_file = tmp_path / "localtime", tmp_path / "timezone"
    if linked:
        target = tmp_path / "zoneinfo" / linked
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"")
        localtime.symlink_to(target)
    if line is not None:
        timezone_file.write_bytes(line if isinstance(line, bytes) else line.encode())
    return {"localtime": str(localtime), "timezone_file": str(timezone_file)}


@pytest.mark.parametrize("tz,expected", [
    ("Europe/Lisbon", "Europe/Lisbon"),
    (":Europe/Lisbon", "Europe/Lisbon"),
    ("/usr/share/zoneinfo/Asia/Tokyo", "Asia/Tokyo"),
    (":/usr/share/zoneinfo/Asia/Tokyo", "Asia/Tokyo"),
])
def test_tz_comes_first(tmp_path, tz, expected):
    files = zone_files(tmp_path, linked="Europe/Paris", line="Europe/Rome\n")
    assert C.system_timezone(env={"TZ": tz}, **files) == expected


@pytest.mark.parametrize("tz", ["", "Mars/Olympus", "/nowhere/file", "../etc/passwd", "Europe", "UTC0<"])
def test_an_unusable_tz_falls_to_the_localtime_link(tmp_path, tz):
    files = zone_files(tmp_path, linked="Europe/Paris", line="Europe/Rome\n")
    assert C.system_timezone(env={"TZ": tz}, **files) == "Europe/Paris"


def test_then_the_first_line_of_the_timezone_file(tmp_path):
    files = zone_files(tmp_path, line="Europe/Rome\nsecond line\n")
    assert C.system_timezone(env={}, **files) == "Europe/Rome"
    Path(files["localtime"]).write_bytes(b"a copy, not a link into zoneinfo")
    assert C.system_timezone(env={}, **files) == "Europe/Rome"


def test_an_unknown_linked_zone_falls_to_the_timezone_file(tmp_path):
    files = zone_files(tmp_path, linked="Mars/Olympus", line="Europe/Rome\n")
    assert C.system_timezone(env={}, **files) == "Europe/Rome"


@pytest.mark.parametrize("line", [None, "", "\n", "Mars/Olympus\n", b"\xff\xfe\n"])
def test_no_source_names_a_zone(tmp_path, line):
    assert C.system_timezone(env={}, **zone_files(tmp_path, line=line)) is None


def test_loading_without_a_zone_takes_the_systems(home, monkeypatch):
    monkeypatch.setattr(C, "system_timezone", lambda: "Asia/Tokyo")
    for text in ("", "timezone:\n", "timezone: ''\n"):
        write_config(home, text)
        cfg = C.load_config()
        assert (cfg["timezone"], str(cfg["_tz"])) == ("Asia/Tokyo", "Asia/Tokyo"), repr(text)
    monkeypatch.setattr(C, "system_timezone", lambda: None)
    cfg = C.load_config()
    assert (cfg["timezone"], str(cfg["_tz"])) == ("UTC", "UTC")


def test_loading_keeps_a_set_zone(home, monkeypatch):
    monkeypatch.setattr(C, "system_timezone", lambda: "Asia/Tokyo")
    write_config(home, "timezone: Europe/Lisbon\n")
    cfg = C.load_config()
    assert (cfg["timezone"], str(cfg["_tz"])) == ("Europe/Lisbon", "Europe/Lisbon")


def test_doctor_names_the_systems_zone_and_warns_without_one(home, monkeypatch):
    path = home / "config" / "config.yaml"
    write_config(home, "work_root: ~/w\n")
    monkeypatch.setattr(C, "system_timezone", lambda: "Asia/Tokyo")
    c = D.check_timezone(C.load_config(), path=path)
    assert (c["status"], c["summary"]) == ("ok", "Asia/Tokyo (from the system)")
    monkeypatch.setattr(C, "system_timezone", lambda: None)
    c = D.check_timezone(C.load_config(), path=path)
    assert (c["status"], c["summary"]) == ("warn", "timezone unset; defaulting to UTC")
    assert c["fix"] == f"set `timezone: <Area/City>` in {path}"


# ---- meeting import --------------------------------------------------------------------------

@pytest.mark.parametrize("zone,asked", [
    ("America/New_York", "Eastern Standard Time"),
    ("US/Eastern", "Eastern Standard Time"),
    ("EST5EDT", "Eastern Standard Time"),
    ("Europe/Lisbon", "Europe/Lisbon"),
    ("America/Chicago", "America/Chicago"),
])
def test_the_meeting_prompt_names_the_zone(tmp_path, monkeypatch, zone, asked):
    prompts = []
    monkeypatch.setattr(M.subprocess, "run",
                        lambda cmd, **kw: prompts.append(cmd[2]) or SimpleNamespace(stdout=""))
    M.refresh_meetings({"cache_dir": str(tmp_path), "timezone": zone}, "2026-12-01", "2026-12-02")
    assert f"timezone='{asked}'. " in prompts[0], prompts


def ingested(tmp_path, zone, when, end=None):
    """The record `ingest_meetings` stores for one attended event, `when` being its `start`."""
    cfg = {"data_dir": str(tmp_path), "meetings_file": "meetings.jsonl", "timezone": zone,
           "meeting_filter": {"status": ["busy"], "response": ["accepted"]}}
    raw = tmp_path / "raw.json"
    raw.write_text(json.dumps({"value": [{"id": "e1", "showAs": "busy", "start": when,
                                          "end": end or when,
                                          "responseStatus": {"response": "accepted"}}]}))
    M.ingest_meetings(cfg, str(raw))
    return next(m for m in M.read_meetings(cfg) if m["id"] == "e1")


WALL = "2026-12-01T16:00:00.0000000"


@pytest.mark.parametrize("zone,named,stored", [
    ("Asia/Tokyo", "Asia/Tokyo", "2026-12-01T16:00:00+09:00"),
    ("America/Los_Angeles", "America/Los_Angeles", "2026-12-01T16:00:00-08:00"),
    ("Asia/Tokyo", "UTC", "2026-12-01T16:00:00+00:00"),            # the event's own zone wins
    ("Asia/Tokyo", "Eastern Standard Time", "2026-12-01T16:00:00-05:00"),
    ("Asia/Tokyo", "Tokyo Standard Time", "2026-12-01T16:00:00+09:00"),    # unknown: the asked one
    ("Asia/Tokyo", "../x", "2026-12-01T16:00:00+09:00"),
    ("Asia/Tokyo", "", "2026-12-01T16:00:00+09:00"),
    ("Asia/Tokyo", None, "2026-12-01T16:00:00+09:00"),
])
def test_a_meeting_time_outside_eastern_keeps_its_offset(tmp_path, zone, named, stored):
    when = {"dateTime": WALL} if named is None else {"dateTime": WALL, "timeZone": named}
    end = {**when, "dateTime": "2026-12-01T17:00:00.0000000"}
    rec = ingested(tmp_path, zone, when, end)
    assert (rec["start"], rec["end"]) == (stored, stored.replace("T16:", "T17:"))


def test_the_offset_follows_the_meetings_own_date(tmp_path):
    summer = ingested(tmp_path, "Europe/Lisbon", {"dateTime": "2026-07-01T16:00:00"})
    assert summer["start"] == "2026-07-01T16:00:00+01:00"
    assert ingested(tmp_path, "Europe/Lisbon", {"dateTime": WALL})["start"].endswith("+00:00")


def test_an_imported_meeting_is_reported_on_its_own_day_and_hour(tmp_path):
    rec = ingested(tmp_path, "Asia/Tokyo", {"dateTime": WALL, "timeZone": "Asia/Tokyo"})
    local = _parse_iso(rec["start"]).astimezone(ZoneInfo("Asia/Tokyo"))
    assert (local.date().isoformat(), local.hour) == ("2026-12-01", 16)


@pytest.mark.parametrize("zone", ["America/New_York", "US/Eastern", "EST5EDT"])
def test_an_eastern_install_stores_the_time_as_received(tmp_path, zone):
    when = {"dateTime": WALL, "timeZone": "Eastern Standard Time"}
    assert ingested(tmp_path, zone, when)["start"] == WALL


@pytest.mark.parametrize("text", ["2026-12-01T16:00:00Z", "2026-12-01T16:00:00+02:00", "soon"])
def test_a_time_with_an_offset_or_unreadable_is_stored_as_received(tmp_path, text):
    assert ingested(tmp_path, "Asia/Tokyo", {"dateTime": text})["start"] == text


def test_a_stored_eastern_record_stays_until_its_event_is_imported_again(tmp_path):
    old = {"id": "old", "start": WALL, "end": WALL}
    (tmp_path / "meetings.jsonl").write_text(json.dumps(old) + "\n")
    ingested(tmp_path, "Asia/Tokyo", {"dateTime": WALL})
    cfg = {"data_dir": str(tmp_path), "meetings_file": "meetings.jsonl"}
    assert next(m for m in M.read_meetings(cfg) if m["id"] == "old") == old


# ---- project colors --------------------------------------------------------------------------

OWNERS = ("RatosBar", "comfort-assistant", "boardwright", "Meta-Tools")


def test_a_new_install_gives_no_name_a_preset_color(tmp_path):
    cfg = {"data_dir": str(tmp_path)}
    assert [WN.project_slot(cfg, p) for p in OWNERS] == [1, 2, 3, 4]     # by first sight


def test_an_existing_colors_file_keeps_every_slot(tmp_path):
    cfg = {"data_dir": str(tmp_path)}
    stored = {"Meta-Tools": 7, "boardwright": 6, "comfort-assistant": 5, "RatosBar": 8}
    path = tmp_path / "project-colors.json"
    path.write_text(json.dumps({"schema": "nw.projectcolors.v1", "slots": stored}))
    assert {p: WN.project_slot(cfg, p) for p in stored} == stored
    assert WN.project_slot(cfg, "new") == 1
    assert json.loads(path.read_text())["slots"] == {**stored, "new": 1}
    assert project_colors.slots(cfg, list(stored)) == {p: n - 1 for p, n in stored.items()}


@pytest.mark.parametrize("persona", [False, True])
@pytest.mark.parametrize("damaged", [b'{"slots": {"a": 8},}', b"[]", b"{}", b"\xff\xfe"])
def test_a_damaged_file_colors_by_name_and_is_left_alone(tmp_path, monkeypatch, damaged, persona):
    if persona:
        monkeypatch.setenv(WN.PERSONA_ENV, "1")
    path = tmp_path / "project-colors.json"
    path.write_bytes(damaged)
    for name in OWNERS + ("a", "é"):
        assert WN.project_slot({"data_dir": str(tmp_path)}, name) == 1 + zlib.crc32(name.encode()) % 8
    assert path.read_bytes() == damaged and sorted(os.listdir(tmp_path)) == [path.name]


def test_an_unreadable_file_colors_by_name(tmp_path):
    (tmp_path / "project-colors.json").mkdir()                  # reading it raises OSError
    assert WN.project_slot({"data_dir": str(tmp_path)}, "boardwright") == 1 + zlib.crc32(b"boardwright") % 8


def test_a_persona_run_takes_the_next_free_slot_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv(WN.PERSONA_ENV, "1")
    cfg = {"data_dir": str(tmp_path / "data")}
    assert WN.project_slot(cfg, "boardwright") == 1
    assert not (tmp_path / "data").exists()


def test_an_unwritable_folder_takes_the_next_free_slot(tmp_path, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise PermissionError("read-only")

    monkeypatch.setattr(WN.Path, "mkdir", refuse)
    assert WN.project_slot({"data_dir": str(tmp_path / "data")}, "boardwright") == 1


# ---- folders ---------------------------------------------------------------------------------

def test_a_new_install_reads_and_writes_under_home_org(home):
    cfg = C.load_config()
    assert [cfg[k] for k in ORG_KEYS] == [["~/org"], "~/org/inbox.org", "~/org/ideas.org"]


def test_the_old_folder_keeps_its_old_values(home):
    (home / "work" / "org").mkdir(parents=True)
    cfg = C.load_config()
    assert [cfg[k] for k in ORG_KEYS] == [["~/work/org"], "~/work/org/inbox.org",
                                          "~/work/org/ai/ideas.org"]


def test_an_old_folder_that_is_a_file_changes_nothing(home):
    (home / "work").mkdir()
    (home / "work" / "org").write_text("")
    assert C.load_config()["org_files"] == ["~/org"]


@pytest.mark.parametrize("old_folder", [False, True])
def test_set_folder_values_are_never_replaced(home, old_folder):
    if old_folder:
        (home / "work" / "org").mkdir(parents=True)
    write_config(home, "org_files: [~/notes]\norg_capture_file: ~/notes/in.org\n"
                       "org_ideas_file: ~/notes/i.org\n")
    cfg = C.load_config()
    assert [cfg[k] for k in ORG_KEYS] == [["~/notes"], "~/notes/in.org", "~/notes/i.org"]


def test_only_the_unset_folder_keys_keep_the_old_values(home):
    (home / "work" / "org").mkdir(parents=True)
    write_config(home, "org_ideas_file: ~/notes/i.org\n")
    cfg = C.load_config()
    assert [cfg[k] for k in ORG_KEYS] == [["~/work/org"], "~/work/org/inbox.org", "~/notes/i.org"]


# ---- migrate-from-wt -------------------------------------------------------------------------

def test_migrate_defaults_follow_the_home_folder(tmp_path):
    out = subprocess.run(
        [sys.executable, "-c", "from nightwright import migrate as M;"
         "print(M.DEFAULT_OLD_CHECKOUT); print(M.DEFAULT_NEW_CHECKOUT)"],
        env={**os.environ, "HOME": str(tmp_path)}, capture_output=True, text=True, check=True)
    assert out.stdout.split() == [str(tmp_path / "work/wt"), str(tmp_path / "work/nightwright")]


def test_migrate_help_names_the_home_folder_and_no_other(tmp_path):
    out = CliRunner().invoke(cli, ["migrate-from-wt", "--help"], terminal_width=200).output
    assert "~/work/wt" in out and "~/work/nightwright" in out and "/home/" not in out


# ---- the old name ----------------------------------------------------------------------------

@pytest.mark.parametrize("module", ["specs.py", "spec_scope.py"])
def test_no_message_calls_nightwright_wt(module):
    tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
    docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                  if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                  and n.body and isinstance(n.body[0], ast.Expr)}
    found = [(n.lineno, n.value) for n in ast.walk(tree)
             if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings
             and re.search(r"\bwt\b", n.value)]
    assert not found
