"""SPEC-0795: the one rules text on human approval steps, and how it and the campaign's human
notes reach the spec writer's and spec reviewer's prompts."""
from pathlib import Path

import pytest

from nightwright.agentic import personas as PS
from nightwright.agentic import sessions as SS
from nightwright.agentic import spec_review as SR
from test_agentic_personas import _cfg, _project_cfg, _state

pytestmark = pytest.mark.fast

PERSONAS = ("spec_writer", "spec_reviewer")
TEMPLATES = Path(PS.__file__).resolve().parent / "personas"


def _rules() -> str:
    return (TEMPLATES / "approval_rules.md").read_text(encoding="utf-8").rstrip("\n")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _template(persona) -> str:
    return (TEMPLATES / f"{persona}.md").read_text(encoding="utf-8")


def _section(prompt: str, heading: str) -> str:
    """The body under the `## heading` line, up to the next `## ` heading."""
    assert prompt.count(f"\n## {heading}\n") == 1
    return prompt.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0].strip("\n")


def _spec_file(tmp_path):
    spec = tmp_path / "docs" / "specs" / "0001-x.md"
    spec.parent.mkdir(parents=True)
    spec.write_text("---\nid: SPEC-0001\n---\n\n## Decision\n\nx\n")
    return spec


NOTES_HEADING = "Human notes of this campaign"


@pytest.mark.parametrize("phrase", [
    # what a step is
    "anything in a spec that makes the work wait for a person to approve, confirm, accept or "
    "sign off",
    "A mockup the human must approve before live files change is one.",
    "are not steps of a spec and are not meant here",
    "A spec has such a step only in two cases:",
    # case 1: the human asked
    "**The human asked for it.** Their own words ask for it",
    "What a role wrote is not the human asking, wherever it stands: a spec (an epic included), "
    "an exploring agent's summary",
    "Such text counts only as far as it quotes the human.",
    "In an idea or an epic, words are the human's only where the text quotes them or says that "
    "the human asked.",
    "a `(conductor)` note counts only as far as it quotes them",
    # case 2: an approved layout changes
    "**An approved layout changes.**",
    "something on it moves, is resized, removed or rearranged, or a new area",
    "Text, values or lines added inside an existing area do not change it.",
    # the basis line
    '`Approval basis: the human asked: "WORDS" (WHERE)`',
    "`Approval basis: changes the approved layout of PAGE: WHAT`",
    "Otherwise there is no step",
    # where it applies
    "This holds for a spec you write or revise, a part of a split, the scope of a "
    "`## Split remainders` line and the scope of a suggested split.",
    "A part of a split keeps a step of the original only if the step passes this test.",
])
def test_rules_file_states_the_rule(phrase):
    assert phrase in _flat(_rules())


@pytest.mark.parametrize("persona", PERSONAS)
def test_a_template_includes_the_rules_and_the_notes_once(persona):
    template = _template(persona)
    assert template.count("{{approval_rules}}") == 1
    assert template.count("{{human_notes}}") == 1
    assert f"## {NOTES_HEADING}\n\n{{{{human_notes}}}}\n" in template


@pytest.mark.parametrize("persona", PERSONAS)
def test_a_campaign_prompt_holds_the_rules_exactly_once(tmp_path, persona):
    ctx = PS.build_context(_cfg(tmp_path), _state(tmp_path), _project_cfg())
    prompt = PS.build_prompt(persona, ctx)
    assert prompt.count(_rules()) == 1
    assert "{{approval_rules}}" not in prompt and "{{human_notes}}" not in prompt
    assert _section(prompt, NOTES_HEADING) == "(none)"      # a state without the list


def test_review_context_gives_the_rules_and_no_notes(tmp_path):
    """`nw spec review`: no campaign, so no notes."""
    ctx = SR.review_context(_spec_file(tmp_path), "SPEC-0001", idea_text="an idea",
                            root=tmp_path)
    assert ctx["approval_rules"] == _rules() and ctx["human_notes"] == "(none)"
    prompt = PS.build_prompt("spec_reviewer", ctx)
    assert prompt.count(_rules()) == 1
    assert _section(prompt, NOTES_HEADING) == "(none)"


def test_review_context_takes_the_rendered_notes(tmp_path):
    ctx = SR.review_context(_spec_file(tmp_path), "SPEC-0001", idea_text="an idea",
                            root=tmp_path, human_notes="- (human) ask me first")
    prompt = PS.build_prompt("spec_reviewer", ctx)
    assert _section(prompt, NOTES_HEADING) == "- (human) ask me first"


@pytest.mark.parametrize("notes", [None, []])
def test_no_notes_render_as_none(notes):
    assert PS.render_human_notes(notes) == "(none)"


@pytest.mark.parametrize("persona", PERSONAS)
def test_campaign_notes_are_marked_and_kept_in_order(tmp_path, persona):
    notes = [{"by": "human", "text": "I want to approve the mockup.\nUse {{braces}}.\n"},
             {"by": "conductor", "text": "they said: \"go\""}]
    st = _state(tmp_path, human_notes=notes, pending_brief=None)    # the brief was cleared
    ctx = PS.build_context(_cfg(tmp_path), st, _project_cfg())
    assert _section(PS.build_prompt(persona, ctx), NOTES_HEADING) == (
        "- (human) I want to approve the mockup.\n  Use {{braces}}.\n"
        "- (conductor) they said: \"go\"")


@pytest.mark.parametrize("cont", [SS.SPEC_WRITER_CONTINUATION, SS.SPEC_REVIEWER_CONTINUATION])
def test_a_continuation_shows_the_notes(cont):
    assert cont.count("{{human_notes}}") == 1
    assert f"## {NOTES_HEADING}\n\n{{{{human_notes}}}}\n" in cont


def test_the_reviewer_sends_an_unasked_approval_step_back():
    template = _template("spec_reviewer")
    check = template.split("\n## Check\n", 1)[1].split("\n## ", 1)[0]
    bullet = _flat(check.split("- **Approval steps**", 1)[1].split("\n- **", 1)[0])
    assert "with no `Approval basis:` line, or with one that does not hold, is a `must_fix` " \
           "finding" in bullet
    assert "also in the scope of a `## Split remainders` line" in bullet
    assert "The verdict is then `revise` (or `split` when the spec is also too big)" in bullet
    assert "no `suggested_splits` scope carries the step" in bullet
    assert template.index("{{approval_rules}}") < template.index("\n## Check\n")
