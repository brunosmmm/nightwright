"""SPEC-0787: the `nw-picture` block's reader, `strip`, and the Context prefill."""
import re
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import yaml

from nightwright import org_write as W
from nightwright import pictures as P
from nightwright import specs as S
from nightwright.org import load_tasks

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
NONE_BLOCK = "part: Queue\npicture: none\n"


def fence(body, mark="```", close=None, info="nw-picture"):
    return f"{mark}{info}\n{body.rstrip(chr(10))}\n{mark if close is None else close}\n"


def design(**over):
    return {"type": "design change", "title": "A new part",
            "parts": [{"name": "Launcher"}, {"name": "Wrapper", "mark": "changed",
                                             "says": "Starts it", "file": "runproc.py"},
                      {"name": "Tmp", "mark": "new"}],
            "links": [["Launcher", "Wrapper", "starts"], ["Wrapper", "Tmp"]], **over}


def data(**over):
    return {"type": "stored data", "title": "Records",
            "records": [{"name": "Idea", "where": "org", "fields": ["title"]},
                        {"name": "Spec", "mark": "changed"}],
            "links": [["Idea", "Spec", "becomes"]], **over}


def events(**over):
    return {"type": "order of events", "title": "In order", "actors": ["Queue", "Writer"],
            "steps": [{"from": "Queue", "to": "Writer", "says": "starts it"},
                      {"at": "Queue", "says": "code arrives"},
                      {"at": "Queue", "says": "stops", "mark": "new"}], **over}


def block(*pictures, **top):
    content = {"part": "Agent runs", "pictures": list(pictures), **top}
    return fence(yaml.safe_dump(content, sort_keys=False, width=10000))


# ---- valid ---------------------------------------------------------------------------------

@pytest.mark.parametrize("pics", [[design(inside="system")], [data()], [events()],
                                  [design(), events()]],
                         ids=["design", "data", "events", "two"])
def test_a_valid_block_reads_back(pics):
    assert P.read("Text.\n\n" + block(*pics)) == ({"part": "Agent runs", "pictures": pics}, [])


def test_picture_none_and_no_block():
    assert P.read(fence(NONE_BLOCK)) == ({"part": "Queue", "pictures": []}, [])
    for text in ("", "no block here", "the word nw-picture in prose", fence("a: 1", info="yaml"),
                 None):
        assert P.read(text) == (None, [])


def test_the_values_at_the_limits_are_valid():
    parts = [{"name": "n" * 40, "says": "s" * 60, "file": "f" * 120}]
    parts += [{"name": f"p{i}"} for i in range(9)]
    links = [["p0", "p1", "w" * 40]] + [["p1", "p2", "one two three four"]] * 19
    records = [{"name": f"r{i}", "where": "w" * 60, "fields": ["x" * 60] * 6} for i in range(8)]
    steps = [{"at": "a", "says": "s"}] * 9
    for pic in (design(title="t" * 70, inside="i" * 40, parts=parts, links=links),
                data(records=records, links=[]),
                events(actors=["a", "b", "c", "d"], steps=steps)):
        content, problems = P.read(block(pic, part="p" * 40))
        assert problems == [] and content["pictures"] == [pic]
    head = NONE_BLOCK + "#"
    assert P.read(fence(head + "x" * (8000 - len(head))))[1] == []
    assert "longer than 8000 characters" in P.read(fence(head + "x" * (8001 - len(head))))[1][0]


def test_author_text_is_returned_unchanged():
    title = "<b>**bold** `code` ~x~</b>"
    assert P.read(block(design(title=title)))[0]["pictures"][0]["title"] == title


# ---- problems ------------------------------------------------------------------------------

def _part(**kw):
    return design(parts=[{"name": "Launcher", **kw}, {"name": "Wrapper"}, {"name": "Tmp"}])


def _step(step):
    return events(steps=[step, {"at": "Queue", "says": "a"}, {"at": "Queue", "says": "b"}])


BAD = {
    "unknown type": (design(type="flow"), "`type` must be one of"),
    "type not text": (design(type=["x"]), "`type` must be one of"),
    "no title": ({k: v for k, v in design().items() if k != "title"}, "`title` is missing"),
    "long title": (design(title="t" * 71), "`title` is longer than 70"),
    "long inside": (design(inside="i" * 41), "`inside` is longer than 40"),
    "long name": (_part(name="n" * 41), "`name` is longer than 40"),
    "empty name": (_part(name=""), "`name` is empty"),
    "no name": (design(parts=[{}, {"name": "Wrapper"}, {"name": "Tmp"}]), "`name` is missing"),
    "long says": (_part(says="s" * 61), "`says` is longer than 60"),
    "long file": (_part(file="f" * 121), "`file` is longer than 120"),
    "bad mark": (_part(mark="added"), "`mark` must be one of new, changed, removed"),
    "number as text": (_part(says=3), "`says` must be a single-line string"),
    "bool as text": (design(title=True), "`title` must be a single-line string"),
    "list as text": (_part(file=["a"]), "`file` must be a single-line string"),
    "two lines": (_part(says="a\nb"), "`says` must be a single-line string"),
    "part not mapping": (design(parts=["a", {"name": "Wrapper"}, {"name": "Tmp"}]),
                         "parts entry 1, it must be a mapping"),
    "parts not list": (design(parts="a"), "`parts` must be a list of 3 to 10"),
    "2 parts": (design(parts=[{"name": "Launcher"}, {"name": "Wrapper"}], links=[]),
                "`parts` has 2 entries"),
    "11 parts": (design(parts=[{"name": f"p{i}"} for i in range(11)], links=[]),
                 "`parts` has 11 entries"),
    "1 record": (data(records=[{"name": "Idea"}], links=[]), "`records` has 1 entries"),
    "9 records": (data(records=[{"name": f"r{i}"} for i in range(9)], links=[]),
                  "`records` has 9 entries"),
    "7 fields": (data(records=[{"name": "Idea", "fields": ["a"] * 7}, {"name": "Spec"}]),
                 "`fields` has 7 entries"),
    "long field": (data(records=[{"name": "Idea", "fields": ["a" * 61]}, {"name": "Spec"}]),
                   "`fields` is longer than 60"),
    "long where": (data(records=[{"name": "Idea", "where": "w" * 61}, {"name": "Spec"}]),
                   "`where` is longer than 60"),
    "1 actor": (events(actors=["Queue"], steps=[{"at": "Queue", "says": "a"}] * 3),
                "`actors` has 1 entries"),
    "5 actors": (events(actors=["Queue", "Writer", "c", "d", "e"]), "`actors` has 5 entries"),
    "long actor": (events(actors=["Queue", "Writer", "a" * 41]), "`name` is longer than 40"),
    "2 steps": (events(steps=[{"at": "Queue", "says": "a"}] * 2), "`steps` has 2 entries"),
    "10 steps": (events(steps=[{"at": "Queue", "says": "a"}] * 10), "`steps` has 10 entries"),
    "step not mapping": (_step("go"), "steps entry 1, it must be a mapping"),
    "step no to": (_step({"from": "Queue", "says": "a"}), "`to` is missing"),
    "step no says": (_step({"at": "Queue"}), "`says` is missing"),
    "step long says": (_step({"at": "Queue", "says": "s" * 61}), "`says` is longer than 60"),
    "step bad mark": (_step({"at": "Queue", "says": "a", "mark": "x"}), "`mark` must be one"),
    "step at and from": (_step({"at": "Queue", "from": "Queue", "says": "a"}), "not both"),
    "step end": (_step({"from": "Queue", "to": "Nobody", "says": "a"}),
                 "`Nobody` is not an actor"),
    "step at": (_step({"at": "Nobody", "says": "a"}), "`Nobody` is not an actor"),
    "step to itself": (_step({"from": "Queue", "to": "Queue", "says": "a"}),
                       "`from` and `to` are the same actor"),
    "link end": (design(links=[["Launcher", "Nobody"]]), "`Nobody` names nothing"),
    "link to itself": (design(links=[["Tmp", "Tmp"]]), "`Tmp` is linked to itself"),
    "link shape": (design(links=[["Tmp"]]), "it must be [from, to] or [from, to, label]"),
    "link end type": (design(links=[["Tmp", 2]]), "`to` must be a single-line string"),
    "links not list": (design(links="a"), "`links` must be a list"),
    "21 links": (design(links=[["Launcher", "Tmp"]] * 21), "`links` has 21 entries"),
    "long label": (design(links=[["Launcher", "Tmp", "l" * 41]]), "`label` is longer than 40"),
    "5 words": (design(links=[["Launcher", "Tmp", "a b c d e"]]), "longer than 4 words"),
    "duplicate part": (design(parts=[{"name": "Tmp"}] * 3, links=[]), "`Tmp` is used twice"),
    "duplicate record": (data(records=[{"name": "Idea"}] * 2, links=[]), "used twice"),
    "duplicate actor": (events(actors=["Queue", "Queue"],
                               steps=[{"at": "Queue", "says": "a"}] * 3), "used twice"),
    "unknown in picture": (design(colour="red"), "unknown key `colour`: the dashboard decides"),
    "color": (_part(color="red"), "unknown key `color`: the dashboard decides the look"),
    "size": (_part(size=3), "unknown key `size`: the dashboard decides the look"),
    "position": (_part(position="left"), "unknown key `position`: the dashboard decides"),
    "at in a part": (_part(at="x"), "unknown key `at`: the dashboard decides the look"),
    "other key": (_part(owner="me"), "unknown key `owner`."),
}


@pytest.mark.parametrize("name", BAD)
def test_each_broken_picture_is_a_problem(name):
    picture, expected = BAD[name]
    content, problems = P.read("One.\nTwo.\n" + block(picture))
    assert content is None
    assert any(expected in p for p in problems), problems
    assert all(p.startswith("nw-picture block at line 3: ") and p.endswith(".")
               for p in problems)


BAD_BODY = {
    "both": ("part: Q\npicture: none\npictures: []\n", "exactly one of"),
    "neither": ("part: Q\n", "exactly one of"),
    "picture value": ("part: Q\npicture: some\n", "`picture` can only be `none`"),
    "no part": ("picture: none\n", "`part` is missing"),
    "long part": (f"part: {'p' * 41}\npicture: none\n", "`part` is longer than 40"),
    "no pictures": ("part: Q\npictures: []\n", "`pictures` has 0 entries"),
    "picture not mapping": ("part: Q\npictures: [x]\n", "picture 1, it must be a mapping"),
    "top key": ("part: Q\npicture: none\nstyle: x\n", "unknown key `style`: the dashboard"),
    "not a mapping": ("- a\n", "must be a mapping"),
    "empty": ("", "must be a mapping"),
    "yaml": ("part: [\n", "not valid YAML"),
    "bad date": ("part: 2026-13-45\n", "not valid YAML"),
    "deep": ("part: " + "[" * 3000, "not valid YAML"),
}


@pytest.mark.parametrize("name", BAD_BODY)
def test_each_broken_block_is_a_problem(name):
    body, expected = BAD_BODY[name]
    content, problems = P.read(fence(body))
    assert content is None
    assert any(expected in p for p in problems), problems


@pytest.mark.parametrize("key, value", [("rows", [["Tmp"]]), ("quiet", [["Launcher", "Wrapper"]])])
def test_the_maps_drawing_keys_are_unknown_in_a_picture(key, value):
    """SPEC-0805: `rows` and `quiet` belong to the system map only."""
    for content_of in (block(design(**{key: value})), fence(NONE_BLOCK + f"{key}: []\n")):
        content, problems = P.read(content_of)
        assert content is None
        assert any(f"unknown key `{key}`" in p for p in problems), problems


def test_three_pictures_are_a_problem():
    content, problems = P.read(block(design(), data(), events()))
    assert content is None and any("`pictures` has 3 entries" in p for p in problems)


def test_a_yaml_error_names_the_line_in_the_file():
    (problem,) = P.read("a\nb\n" + fence("part: Q\npicture: [\n"))[1]
    assert "not valid YAML at line 5" in problem


def test_an_unclosed_block_is_a_problem():
    content, problems = P.read("x\n```nw-picture\n" + NONE_BLOCK)
    assert content is None
    assert problems == ["nw-picture block at line 2: the block is never closed."]


@pytest.mark.parametrize("heading", ["## Design", "## As shipped"])
def test_a_second_block_in_one_place_is_a_problem(heading):
    text = f"{heading}\n\n" + fence(NONE_BLOCK) + "\n" + fence(NONE_BLOCK)
    content, problems = P.read(text)
    assert content is None and len(problems) == 1 and "a second block" in problems[0]


# ---- where it stands ------------------------------------------------------------------------

OLD = fence("part: Old\npicture: none\n")
NEW = fence("part: New\npicture: none\n")


@pytest.mark.parametrize("heading", ["## As shipped", "### As shipped (2026-12-27)"])
def test_the_as_shipped_block_is_the_effective_one(heading):
    text = f"## Design\n\n{OLD}\n{heading}\n\n#### detail\n\n{NEW}"
    assert P.read(text) == ({"part": "New", "pictures": []}, [])


def test_as_shipped_ends_at_the_next_heading():
    text = f"## As shipped\n\n{NEW}\n## Rollout\n\n{OLD}"
    assert P.read(text) == ({"part": "New", "pictures": []}, [])
    assert P.read(f"## As shipped\n\n## Rollout\n\n{OLD}")[0]["part"] == "Old"


def test_a_heading_inside_a_fence_does_not_open_as_shipped():
    text = f"```\n## As shipped\n```\n{OLD}\n{NEW}"
    assert "a second block outside" in P.read(text)[1][0]


def test_a_broken_as_shipped_block_does_not_fall_back():
    content, problems = P.read(f"{OLD}\n### As shipped\n\n{fence('part: [')}")
    assert content is None and len(problems) == 1


def test_a_broken_older_block_is_reported_beside_a_good_as_shipped_one():
    content, problems = P.read(f"{fence('part: [')}\n### As shipped\n\n{NEW}")
    assert content["part"] == "New" and len(problems) == 1


@pytest.mark.parametrize("outer,close", [("````", "````"), ("~~~", "~~~"), ("```", "`````")])
def test_a_fence_inside_another_fence_is_ignored(outer, close):
    inner = fence("part: [", mark="~~~" if outer == "```" else "```")
    text = f"{outer}markdown\n{inner}{close}\n"
    assert P.read(text) == (None, [])
    assert P.read(text + NEW)[0]["part"] == "New"
    assert P.strip(text + NEW) == text


@pytest.mark.parametrize("text", [
    fence(NONE_BLOCK, mark="~~~"), fence(NONE_BLOCK, mark="````"),
    fence(NONE_BLOCK, close="`````"), fence(NONE_BLOCK, mark="~~~~", close="~~~~~"),
    "  ```nw-picture\n  part: Queue\n  picture: none\n  ```\n",
    "```  nw-picture \r\npart: Queue\r\npicture: none\r\n```\r\n"])
def test_the_commonmark_fence_forms_are_found(text):
    assert P.read(text) == ({"part": "Queue", "pictures": []}, [])


def test_four_spaces_or_a_shorter_close_is_no_fence_or_no_close():
    assert P.read("    ```nw-picture\n    part: [\n    ```\n") == (None, [])
    assert "never closed" in P.read("````nw-picture\n" + NONE_BLOCK + "```\n")[1][0]


def test_sketch_problems():
    assert P.sketch_problems(NEW) == [] and P.sketch_problems("") == []
    for text in (fence(NONE_BLOCK, mark="~~~"), fence(NONE_BLOCK, mark="````"),
                 fence(NONE_BLOCK, close="````")):
        (problem,) = P.sketch_problems(text)
        assert "exactly three backticks" in problem
    (problem,) = P.sketch_problems("````\n" + NEW + "````\n")
    assert "line 2: a Summary cannot store it inside another fence" in problem


# ---- strip and the Context prefill -----------------------------------------------------------

def test_strip():
    example = "````\n" + NEW + "````\n"
    text = f"before\n\n{OLD}between\n{example}{fence(NONE_BLOCK, mark='~~~')}after\n"
    assert P.strip(text) == f"before\n\nbetween\n{example}after\n"
    assert P.strip("plain") == "plain" and P.strip("") == ""


def test_strip_of_an_unclosed_block_keeps_the_prose():
    assert P.strip("a\n```nw-picture\npart: Q\n```nw-picture\nnotes\n") == "a\npart: Q\nnotes\n"


def _cfg(tmp_path):
    org, data_dir, specs = tmp_path / "org", tmp_path / "data", tmp_path / "specs"
    for d in (org, data_dir, specs):
        d.mkdir()
    for name in ("TEMPLATE.md", "TEMPLATE-epic.md"):
        (specs / name).write_text((ROOT / "docs" / "specs" / name).read_text())
    return {"org_files": [str(org)], "org_todo_keywords": ["TODO", "|", "DONE"],
            "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "DROPPED"],
            "timezone": "America/New_York", "_tz": ZoneInfo("America/New_York"),
            "data_dir": str(data_dir), "org_capture_file": str(org / "inbox.org"),
            "org_ideas_file": str(org / "ideas.org"), "specs_dir": str(specs),
            "config_dir": str(tmp_path / "config"), "outbox_dir": str(tmp_path / "outbox")}


def test_context_prefilled_from_an_idea_holds_no_block(tmp_path):
    from nightwright import explore as EX

    cfg = _cfg(tmp_path)
    W.add_idea(cfg, "a sketched idea")
    EX.set_summary(cfg, "IDEA-001", f"Durable finding.\n\n{NEW}\nAfter the sketch.")
    assert "#+begin_src nw-picture" in Path(load_tasks(cfg)[0].file).read_text()
    path, _ = S.scaffold_from_idea(cfg, "IDEA-001", force=True)
    context = path.read_text().split("## Context")[1].split("## Goals")[0]
    assert "nw-picture" not in context and "part: New" not in context
    assert "Durable finding." in context and "After the sketch." in context


def test_context_prefilled_from_a_request_holds_no_block():
    agreed = SimpleNamespace(req_id="REQ-1", title="t", summary=f"Wanted.\n\n{NEW}")
    context = S._request_context(agreed)
    assert context == "Promoted from request `REQ-1` (t).\n\nWanted.\n\n"
    agreed.summary = NEW
    assert S._request_context(agreed) == "Promoted from request `REQ-1` (t)."


def test_the_schema_example_reads_without_problems():
    text = (ROOT / "docs" / "specs" / "SCHEMA.md").read_text()
    section = text.split("## Picture blocks")[1].split("\n## ")[0]
    (example,) = re.findall(r"^````markdown\n(.*?)^````$", section, re.M | re.S)
    content, problems = P.read(example)
    assert problems == [] and content["pictures"][0]["type"] == "design change"
    assert P.read(text) == (None, [])
