"""The docs state when an epic with rejected children may be closed (SPEC-0644)."""
import pathlib

import pytest

pytestmark = pytest.mark.fast

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _text(rel):
    return " ".join((ROOT / rel).read_text(encoding="utf-8").split())     # wrapping is free


@pytest.mark.parametrize("rel, rule", [
    ("docs/specs/SCHEMA.md",
     "a `done` epic requires all its children `done`, `superseded` or `rejected`, and not all "
     "`rejected`"),
    ("docs/specs/TEMPLATE-epic.md",
     "All child specs `done`, `superseded` or `rejected`, not all rejected"),
    ("skills/nw-rework/SKILL.md",
     "until children are `done`, `superseded` or `rejected`, and not all rejected"),
])
def test_doc_states_the_rule(rel, rule):
    assert rule in _text(rel)


def test_schema_states_the_breakdown_box_convention():
    text = _text("docs/specs/SCHEMA.md")
    assert "boxes are author-ticked" in text
    assert 'tick the line of a rejected child and write "rejected" on it' in text
