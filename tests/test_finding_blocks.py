"""SPEC-0657: the splitting of a finding's text into prose, diffs, lead and rest."""
from __future__ import annotations

import pytest

from nightwright.agentic import finding_blocks as FB

pytestmark = pytest.mark.fast

TWO_HUNKS = """--- a/src/x.py
+++ b/src/x.py
@@ -1,3 +1,3 @@
 keep
-old
+new
 tail
@@ -10,2 +10,1 @@ def f():
-gone
 stays"""


def _files(text, only=None):
    return [f for b in FB.split(text, only) if b["type"] == "diff" for f in b["files"]]


def _prose(text):
    return [b["text"] for b in FB.split(text) if b["type"] == "prose"]


def test_two_hunks_counts_and_line_numbers():
    [f] = _files(TWO_HUNKS)
    assert (f["name"], f["added"], f["removed"], len(f["hunks"])) == ("src/x.py", 1, 2, 2)
    assert [(r["op"], r["old"], r["new"], r["text"]) for r in f["hunks"][0]] == [
        (" ", 1, 1, "keep"), ("-", 2, None, "old"), ("+", None, 2, "new"), (" ", 3, 3, "tail")]
    assert [(r["old"], r["new"]) for r in f["hunks"][1]] == [(10, None), (11, 10)]
    assert _prose(TWO_HUNKS) == []


def test_text_before_and_after_and_fence():
    text = f"Before it.\n```diff\n{TWO_HUNKS}\n```\nAfter it."
    assert [b["type"] for b in FB.split(text)] == ["prose", "diff", "prose"]
    assert _prose(text) == ["Before it.", "After it."]


def test_new_file_takes_the_new_name_and_a_deleted_one_the_old():
    [f] = _files("--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+x")
    assert (f["name"], f["added"], f["hunks"][0][0]["new"]) == ("new.py", 1, 1)
    [f] = _files("--- a/dead.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x")
    assert f["name"] == "dead.py"


def test_no_header_uses_the_only_file():
    assert _files("@@ -1 +1 @@\n-a\n+b", "only.py")[0]["name"] == "only.py"
    assert _files("@@ -1 +1 @@\n-a\n+b")[0]["name"] is None


def test_bullet_after_a_complete_hunk_stays_prose():
    text = "@@ -1 +1 @@\n-a\n+b\n- a bullet"
    assert _files(text)[0]["removed"] == 1 and _prose(text) == ["- a bullet"]


def test_bad_header_stays_prose():
    text = "@@ not a hunk @@\n-a"
    assert _files(text) == [] and _prose(text) == [text]


def test_truncated_hunk_keeps_what_is_there():
    [f] = _files("@@ -1,9 +1,9 @@\n keep\n-a\n\\ No newline at end of file\nprose again")
    assert [r["op"] for r in f["hunks"][0]] == [" ", "-"]


@pytest.mark.parametrize("text,lead,rest", [
    ("The loop never ends here. It spins.", "The loop never ends here.", "It spins."),
    ("Short. Then more words come here. And more.", "Short. Then more words come here.", "And more."),
    ("The function is called twice! `run` then fails.", "The function is called twice!", "`run` then fails."),
    ("no sentence end in this text at all", "no sentence end in this text at all", ""),
    ("See e.g. the thing that is wrong. it goes on", "See e.g. the thing that is wrong. it goes on", ""),
    ("", "", ""),
])
def test_lead_and_rest(text, lead, rest):
    assert FB.lead_rest(text) == (lead, rest)


def test_blocks_of_a_finding():
    out = FB.blocks("A first sentence that is long. More.\n@@ -1 +1 @@\n-a\n+b\nLast words.",
                    "Do this:\n@@ -1 +1 @@\n-c\n+d", ["f.py"])
    assert out["lead"] == "A first sentence that is long." and out["rest"] == "More.\n\nLast words."
    assert out["diffs"][0]["files"][0]["name"] == "f.py"
    assert [b["type"] for b in out["fix_blocks"]] == ["prose", "diff"]


def test_title_only_and_long_text():
    assert FB.blocks(None, None) == {"lead": "", "rest": "", "diffs": [], "fix_blocks": []}
    out = FB.blocks("A sentence that goes on for a while. " * 200, None)
    assert out["lead"] == "A sentence that goes on for a while." and len(out["rest"]) > 5000


def test_an_unfenced_diff_leaves_the_next_code_block_alone():
    text = "@@ -1 +1 @@\n-a\n+b\n```python\ncode\n```"
    assert _prose(text) == ["```python\ncode\n```"]


def test_a_fence_around_two_hunks_is_not_prose():
    text = f"Before.\n```diff\n{TWO_HUNKS}\n```\nAfter."
    assert _prose(text) == ["Before.", "After."]


@pytest.mark.parametrize("header", ["new file mode 100644", "deleted file mode 100755", "old mode 100644\nnew mode 100755",
                                    "similarity index 90%\nrename from a.py\nrename to b.py"])
def test_git_mode_and_rename_lines_belong_to_the_header(header):
    text = f"diff --git a/x.py b/x.py\n{header}\nindex 0000000..1111111\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b"
    assert _prose(text) == [] and _files(text)[0]["name"] == "x.py"


@pytest.mark.parametrize("fence", ["```", ""])
def test_blank_lines_between_hunks_leave_one_diff_and_no_fence(fence):
    text = f"{fence}diff\n@@ -1 +1 @@\n-a\n+b\n\n@@ -5 +5 @@\n-c\n+d\n{fence}" if fence else \
        "@@ -1 +1 @@\n-a\n+b\n\n@@ -5 +5 @@\n-c\n+d"
    assert [b["type"] for b in FB.split(text)] == ["diff"]
    [f] = _files(text)
    assert len(f["hunks"]) == 2


def test_two_fenced_diffs_stay_apart():
    one = "```diff\n@@ -1 +1 @@\n-a\n+b\n```"
    assert [b["type"] for b in FB.split(f"{one}\n\n{one}")] == ["diff", "diff"]


def test_text_after_a_hunk_header_is_kept():
    [f] = _files("@@ -10,1 +10,1 @@ def build():\n-a\n+b")
    assert f["hunks"][0][0]["context"] == "def build():" and "context" not in f["hunks"][0][1]
    quoted = "@@ -1 +1 @@ is where it breaks."
    assert _files(quoted) == [] and _prose(quoted) == [quoted]
