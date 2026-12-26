"""SPEC-0696: one read and parse per spec and org file per command."""
import builtins
import collections
import hashlib
import io
import json
import os
import re

import pytest
from click.testing import CliRunner

from nightwright import explore as EX
from nightwright import org as O
from nightwright import specmeta as SM
from nightwright import specs as S
from nightwright.cli import cli

pytestmark = pytest.mark.fast

EPICS = 3


def _age(path):
    """Older than the racy window, so the entry may be kept."""
    os.utime(path, ns=(1_600_000_000 * 10**9, 1_600_000_000 * 10**9))


def _spec(specs, n, **fm):
    front = "".join(f"{k}: {v}\n" for k, v in {"id": f"SPEC-{n:04d}", "title": f"T{n}", **fm}.items())
    path = specs / f"{n:04d}-s.md"
    path.write_text(f"---\n{front}---\n\n## Context\nbody {n}\n", encoding="utf-8")
    _age(path)
    return path


@pytest.fixture(params=["1", "0"], ids=["index", "files"])       # SPEC-0700
def world(tmp_path, monkeypatch, request):
    monkeypatch.setenv("NW_INDEX", request.param)
    specs = tmp_path / "specs"
    specs.mkdir()
    ideas = ["#+TODO: IDEA INCUBATE SPECCED | PROMOTED DROPPED\n"]
    for n in range(1, EPICS + 1):
        _spec(specs, n, kind="epic", status="accepted", source_idea=f"IDEA-00{n}")
        _spec(specs, 10 + n, status="done", parent=f"SPEC-{n:04d}")
        ideas.append(f"* SPECCED epic {n}\n:PROPERTIES:\n:ID: IDEA-00{n}\n:SPEC: SPEC-{n:04d}\n"
                     f":CREATED: [2020-01-01]\n:END:\n** Summary\nwords {n}\n"
                     f"** Open questions\n*** OPEN q{n}\n")
    _age(specs)
    org = tmp_path / "ideas.org"
    org.write_text("".join(ideas), encoding="utf-8")
    config = tmp_path / "config.yaml"
    config.write_text(json.dumps({
        "org_files": [str(org)], "org_ideas_file": str(org), "specs_dir": str(specs),
        "outbox_dir": str(tmp_path / "outbox"), "cache_dir": str(tmp_path / "cache"),
        "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "DROPPED"]}))
    for name in ("CONFIG", "DATA", "CACHE"):
        monkeypatch.setenv(f"NW_{name}_DIR", str(tmp_path / name.lower()))
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(config.read_text())
    SM._SPECS.clear()
    SM._LISTINGS.clear()
    SM._parsed.cache_clear()
    EX._LINES_CACHE.clear()
    O.invalidate_tasks_cache()
    return {"specs": specs, "org": org, "cfg": json.loads(config.read_text())}


@pytest.fixture
def counts(world, monkeypatch):
    seen = collections.Counter()
    real_open, real_listdir, real_load = builtins.open, os.listdir, SM.load_yaml
    real_scandir = os.scandir
    real_reconcile = S.reconcile_ideas

    def counting_open(file, *a, **k):
        name = str(file)
        if name.startswith(str(world["specs"])) or name == str(world["org"]):
            seen[name] += 1
        return real_open(file, *a, **k)

    def listdir(path="."):
        if str(path) == str(world["specs"]):
            seen["listdir"] += 1
        return real_listdir(path)

    def scandir(path="."):               # what `Path.glob` lists with
        if str(path) == str(world["specs"]):
            seen["listdir"] += 1
        return real_scandir(path)

    def load(text):
        seen["parse"] += 1
        return real_load(text)

    def reconcile(*a, **k):
        seen["reconcile"] += 1
        return real_reconcile(*a, **k)

    monkeypatch.setattr(builtins, "open", counting_open)
    monkeypatch.setattr(io, "open", counting_open)     # what `Path.read_text` opens with
    monkeypatch.setattr(os, "listdir", listdir)
    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(SM, "load_yaml", load)
    monkeypatch.setattr(S, "reconcile_ideas", reconcile)
    # work names (SPEC-0682) read specs and ideas through identity.py's own cached link map
    monkeypatch.setattr("nightwright.identity.link_map",
                        lambda cfg: {"specs": {}, "ideas": {}, "unreadable": False})
    O.load_tasks(world["cfg"])                      # the task parse is not what is counted
    seen.clear()
    return seen


def _run(*argv):
    result = CliRunner().invoke(cli, list(argv))
    assert result.exit_code == 0, result.output + repr(result.exception)
    return result.output


@pytest.mark.parametrize("argv,reconciles", [(("hub", "--json"), 1), (("next",), 1),
                                             (("next", "--json"), 0), (("ideas",), 0),
                                             (("ideas", "--query", "words"), 0)])
def test_one_read_one_parse_one_listing(world, counts, argv, reconciles):
    specs = list(world["specs"].glob("*.md"))
    counts.clear()                          # on Python 3.12 that glob is a counted listing
    _run(*argv)
    for path in specs:
        assert counts[str(path)] <= 1, path
    assert counts["parse"] <= 2 * EPICS
    assert counts["listdir"] <= 1
    assert counts["reconcile"] == reconciles
    assert counts[str(world["org"])] <= 1


@pytest.mark.parametrize("argv", [("ideas",), ("ideas", "--tree")])
def test_tables_do_not_compute_next(world, monkeypatch, argv):
    def boom(*a, **k):
        raise AssertionError("next computed")

    monkeypatch.setattr("nightwright.workflow.next_step_for_idea", boom)
    _run(*argv)


def test_json_rows_keep_next_and_counts(world):
    hub = json.loads(_run("hub", "--json"))
    assert [r["next"] for r in hub["ideas"]] == [r["next"] for r in
                                                 json.loads(_run("ideas", "--json"))["ideas"]]
    assert all(r["next"] for r in hub["ideas"])
    cfg = world["cfg"]
    assert (hub["stale_ideas"], hub["ideas_with_open_questions"]) == (
        S.stale_idea_count(cfg), S.open_question_idea_count(cfg))


def test_edit_add_and_delete_are_seen(world):
    specs = world["specs"]
    first = specs / "0001-s.md"
    assert SM.read_spec(first)[0]["status"] == "accepted"
    assert S._find_spec(specs, "SPEC-0001") == first
    first.write_text(first.read_text().replace("accepted", "rejected"))
    assert SM.read_spec(first)[0]["status"] == "rejected"
    added = _spec(specs, 99, status="draft")
    assert added in SM.list_specs(specs)
    assert S._find_spec(specs, "SPEC-0099") == added
    added.unlink()
    assert added not in SM.list_specs(specs)
    with pytest.raises(ValueError):
        S._find_spec(specs, "SPEC-0099")
    with pytest.raises(OSError):
        SM.read_spec(added)


def test_each_caller_gets_its_own_frontmatter(world):
    path = world["specs"] / "0001-s.md"
    SM.read_spec(path)[0]["status"] = "mutated"
    assert SM.read_spec(path)[0]["status"] == "accepted"


def test_missing_specs_dir_lists_nothing(tmp_path):
    assert SM.list_specs(tmp_path / "nope") == ()


def test_listing_matches_glob(world):
    specs = world["specs"]
    (specs / "README.md").write_text("x")
    (specs / "0004-b.md").write_text("x")
    (specs / "0004-a.md").write_text("x")
    assert list(SM.list_specs(specs)) == sorted(specs.glob("[0-9]*.md"))
    assert S._find_spec(specs, "SPEC-0004") == specs / "0004-a.md"


def _entries(cfg):
    return sorted((O.Path(cfg["cache_dir"]) / "org-tasks").glob("*.json"))


def test_two_parser_stamps_keep_separate_entries(world, monkeypatch):
    cfg, org = world["cfg"], world["org"]
    _age(org)
    monkeypatch.delenv(O.CACHE_DIR_ENV, raising=False)
    parsed = []
    real = O._parse_file
    monkeypatch.setattr(O, "_parse_file", lambda *a: parsed.append(1) or real(*a))

    def load(stamp):
        monkeypatch.setattr(O, "_parser_stamp", lambda: stamp)
        O.invalidate_tasks_cache()
        return O.load_tasks(cfg)

    assert load("one") == load("two")
    parsed.clear()
    load("one")
    load("two")
    assert not parsed
    for n in range(6):
        load(f"stamp {n}")
    prefix = hashlib.sha256(os.fsencode(os.path.realpath(org))).hexdigest()
    assert len(_entries(cfg)) == O._STAMP_VERSIONS
    assert all(p.name.startswith(prefix + ".") for p in _entries(cfg))


@pytest.mark.parametrize("heading", [
    "plain heading", "a : b : c", "ratio 3:4", "x :tag:", "x :a:b:  ", "x:tag:", "x ::",
    "x :a-b:", "trailing colon:", "x :@w:_y:", ""])
def test_heading_tags_equal_orgparses_pattern(heading):
    from orgparse import node
    hit = re.search(r"(.*?)\s*:([\w@:]+):\s*$", heading)
    want = (hit.group(1), hit.group(2).split(":")) if hit else (heading, [])
    assert node.parse_heading_tags(heading) == want
