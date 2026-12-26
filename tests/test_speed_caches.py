"""SPEC-0687: the faster read paths answer as before, never serve stale data, and do bounded
work (counted parses and reads, not wall time)."""
import json
import os
import random
import re
import subprocess
import sys

import orgparse
import pytest
import yaml

from nightwright import explore as EX
from nightwright import org as O
from nightwright import specmeta as SM
from nightwright import workflow as WF
from nightwright.agentic import events as E
from nightwright.agentic import store as S

pytestmark = pytest.mark.fast


def _count(monkeypatch, module, name):
    calls = []
    real = getattr(module, name)
    monkeypatch.setattr(module, name, lambda *a, **k: calls.append(a) or real(*a, **k))
    return calls


def _outcome(fn, text):
    try:
        return "ok", repr(fn(text))
    except yaml.YAMLError as e:
        return type(e).__name__, str(e)


@pytest.mark.parametrize("text", [
    "id: SPEC-0001\ncreated: 2026-01-02\ntags: [a, b]\nn: 010\nflag: yes\n",
    "a: &x [1]\nb: *x\n", "- a\n- b\n", "", "status: [unclosed", "a:\tb", "a: b: c",
    "title: 'é — 🚀'\n", "k: |\n  block\n  text\n",
])
def test_load_yaml_gives_the_pure_loader_answer(text):
    assert _outcome(SM.load_yaml, text) == _outcome(yaml.safe_load, text)


@pytest.mark.parametrize("text", [
    "status: " + "[" * 100000, "a: " + "{" * 100000, "- " * 100000 + "a",
    "".join(" " * i + "k:\n" for i in range(3000)),
])
def test_deep_nesting_raises_and_does_not_crash(text):
    assert not SM._c_loader_safe(text)
    with pytest.raises((RecursionError, yaml.YAMLError)):
        SM.load_yaml(text)


def test_frontmatter_is_parsed_once_per_text_and_copies_are_private(monkeypatch):
    SM._parsed.cache_clear()
    calls = _count(monkeypatch, SM, "load_yaml")
    doc = "---\nstatus: draft\ntags: [a]\n---\nbody\n"
    fm, body = SM.split_frontmatter(doc)
    fm["tags"].append("mutated")
    assert SM.split_frontmatter(doc) == ({"status": "draft", "tags": ["a"]}, body)
    assert len(calls) == 1
    assert SM.split_frontmatter(doc.replace("draft", "done"))[0]["status"] == "done"
    assert len(calls) == 2


def test_epics_share_one_parse_of_each_spec(tmp_path, monkeypatch):
    def spec(n, extra):
        (tmp_path / f"{n:04d}-s.md").write_text(f"---\nid: SPEC-{n:04d}\nstatus: done\n{extra}---\nx\n")
    for n in (1, 2, 3):
        spec(n, "kind: epic\n")
    for n in range(4, 24):
        spec(n, f"parent: SPEC-000{n % 3 + 1}\n")
    SM._parsed.cache_clear()
    calls = _count(monkeypatch, SM, "load_yaml")
    cfg = {"specs_dir": str(tmp_path)}
    for n in (1, 2, 3):
        assert WF._child_specs(cfg, f"SPEC-000{n}", tmp_path / f"{n:04d}-s.md")
    assert len(calls) <= 23


def test_org_lines_are_read_once_until_the_file_changes(tmp_path, monkeypatch):
    path = tmp_path / "ideas.org"
    path.write_text("* IDEA one\n")
    EX._LINES_CACHE.clear()
    opens = []
    monkeypatch.setattr(EX, "open", lambda *a, **k: opens.append(a) or open(*a, **k),
                        raising=False)
    for _ in range(5):
        assert EX._file_lines(str(path)) == ("* IDEA one\n",)
    assert len(opens) == 1
    stamp = os.stat(path)
    path.write_text("* IDEA two\n")                       # same size
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert EX._file_lines(str(path)) == ("* IDEA two\n",)
    assert len(opens) == 2


def test_tag_cookie_split_matches_the_patterns():
    rng = random.Random(687)
    alphabet = "ab é_@:- .:::  \t7"
    for extra, pattern in (("", r"(.*?)\s*:([\w@:]+):\s*$"), ("-", r"(.*?)\s*:([\w@:-]+):\s*$")):
        for _ in range(20000):
            s = "".join(rng.choice(alphabet) for _ in range(rng.randrange(14)))
            m = re.search(pattern, s)
            assert O._split_tag_cookie(s, extra) == ((m.group(1), m.group(2)) if m else None), s


def test_orgparse_parents_tags_and_timestamps():
    root = orgparse.loads("#+FILETAGS: :f:\n* a :x:\n*** b :y:\n** c\ntext <2026-01-02 Fri>\n* d\n")
    a, b, c, d = root[1:]
    assert (b.parent, c.parent, a.parent, d.parent) == (a, a, root, root)
    assert b.tags >= {"x", "y"} and c.tags >= {"x"} and "x" not in d.tags
    assert [str(t) for t in c.datelist] == ["<2026-01-02 Fri>"]


def _log(tmp_path):
    cfg = {"data_dir": str(tmp_path)}
    path = E.events_path(cfg)
    path.parent.mkdir(parents=True)
    return cfg, path


def _line(n, type_="merged"):
    return json.dumps({"id": n, "type": type_}) + "\n"


def test_events_log_parses_only_new_lines(tmp_path, monkeypatch):
    cfg, path = _log(tmp_path)
    path.write_text("".join(_line(n) for n in range(1, 501)) + "junk\n\n")
    assert E._last_id(path) == 500
    calls = _count(monkeypatch, E, "_event_line")
    assert E.read_since(cfg, 500) == [] and E._last_id(path) == 500
    assert calls == []
    with open(path, "a") as f:
        f.write(_line(501, "parked"))
    assert [e["id"] for e in E.read_since(cfg, 499)] == [500, 501]
    assert len(calls) == 3                               # one to index, two to return
    assert [e["id"] for e in E.read_since(cfg, 0, types=["parked"])] == [501]


def test_events_log_rewrite_truncation_and_partial_line(tmp_path):
    cfg, path = _log(tmp_path)
    path.write_text(_line(1) + _line(2))
    assert E._last_id(path) == 2
    path.write_text(_line(7))                            # shorter: indexed again
    assert [e["id"] for e in E.read_since(cfg, 0)] == [7]
    path.write_text(_line(8) + _line(9))                 # longer, different content
    assert [e["id"] for e in E.read_since(cfg, 0)] == [8, 9]
    with open(path, "a") as f:
        f.write(_line(10).rstrip("\n"))                  # no newline yet
    assert E._last_id(path) == 10
    with open(path, "a") as f:
        f.write("\n" + _line(11))
    assert [e["id"] for e in E.read_since(cfg, 9)] == [10, 11]
    path.unlink()
    assert E._last_id(path) == 0 and E.read_since(cfg, 0) == []


def test_projection_reads_a_ledger_again_only_when_it_changes(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path)}
    S.create_campaign(cfg, {"id": "SPEC-0001-a", "spec_id": "SPEC-0001", "state": "QUEUED"})
    proj = {"seen": {}, "warned": [], "conditions": {}}
    sett = E.settings(cfg)
    E._project(cfg, proj, sett)
    calls = _count(monkeypatch, S, "read_ledger")
    assert E._project(cfg, proj, sett) == []
    assert calls == []
    S.append_event(cfg, "SPEC-0001-a", "park", {"reason": "x", "detail": "y", "resume_to": "QUEUED"})
    calls.clear()
    assert [e["type"] for e in E._project(cfg, proj, sett)] == ["parked"]
    proj["seen"] = {}                                    # a lost projector file replays
    assert [e["type"] for e in E._project(cfg, proj, sett)] == ["parked"]


def test_filtered_out_campaigns_are_not_copied_and_changes_show(tmp_path, monkeypatch):
    import marshal
    cfg = {"data_dir": str(tmp_path)}
    for n, state in enumerate(("MERGED", "MERGED", "QUEUED")):
        S.create_campaign(cfg, {"id": f"c{n}", "spec_id": "SPEC-0001", "state": state})
    assert [s["id"] for s in S.list_campaigns(cfg)] == ["c2"]
    calls = _count(monkeypatch, marshal, "loads")
    assert [s["id"] for s in S.list_campaigns(cfg)] == ["c2"]
    assert len(calls) == 1
    S.write_state(cfg, "c0", {**S.read_state(cfg, "c0"), "state": "PARKED"})
    assert sorted(s["id"] for s in S.list_campaigns(cfg)) == ["c0", "c2"]


def test_agentic_commands_load_only_when_looked_up():
    code = """
import sys, click
from nightwright.cli import cli, projects_group
assert cli.get_command(None, "idea") and "nightwright.agentic.queue" not in sys.modules
ctx = click.Context(cli)
assert cli.get_command(ctx, "queue") and "nightwright.agentic.queue" in sys.modules
assert {"queue", "campaign", "gate", "idea"} <= set(cli.list_commands(ctx))
assert projects_group.get_command(ctx, "config")
"""
    subprocess.run([sys.executable, "-c", code], check=True)
    listed = "import click; from nightwright.cli import cli, projects_group; " \
             "assert 'config' in projects_group.list_commands(click.Context(projects_group))"
    subprocess.run([sys.executable, "-c", listed], check=True)
