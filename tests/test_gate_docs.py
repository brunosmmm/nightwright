"""SPEC-0383: `nw gate run` stays discoverable by agents (skill, AGENTS.md, CLI help)."""
from pathlib import Path

from click.testing import CliRunner

from nightwright.cli import cli
import pytest

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent


def test_orient_skill_documents_gate_run():
    t = (ROOT / "skills" / "nw-orient" / "SKILL.md").read_text(encoding="utf-8")
    assert "nw gate run" in t and "SPEC-0381" in t
    assert "130 cancelled" in t and "never falls back" in t


def test_agents_md_points_at_gate_run():
    t = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "nw gate run" in t and "SPEC-0381" in t


def test_agents_md_exempts_campaign_implementer_from_affected_selection():
    """SPEC-0645: the local affected-tests rule is for work outside a campaign."""
    t = " ".join((ROOT / "AGENTS.md").read_text(encoding="utf-8").split())
    assert "While iterating outside a campaign, run only the **affected tests**" in t
    assert ("A nightwright campaign implementer does **not** run the affected selection "
            "(SPEC-0645): it runs the test files it added or changed, those the Test plan names, "
            "those the last gate listed as failing and, in a red-base fix, the failing tests the "
            "brief lists.") in t
    assert "The queue's gates run the affected tests of the tiers they cover" in t
    assert ("A campaign implementer does not send the affected selection or the full suite "
            "there either (SPEC-0645).") in t


def test_agents_md_names_remote_as_a_close_suite_and_only_perf_as_cadence():
    """SPEC-0773: the Definition of Done states what the close gate runs."""
    t = " ".join((ROOT / "AGENTS.md").read_text(encoding="utf-8").split())
    assert ("the fast, tui, integration and remote suites pass at the queue's close gate "
            "(SPEC-0714, SPEC-0773)") in t
    assert "`perf` runs on the cadence (SPEC-0493)" in t


@pytest.mark.parametrize("doc, heading", [
    ("docs/WORKFLOW.md", "**Merge gates (SPEC-0660).**"),
    ("docs/product/guides/agentic-workflow.md", "### Merge gates\n\n"),
], ids=["workflow", "guide"])
def test_merge_gate_docs_name_the_worker_switch(doc, heading):
    """SPEC-0670: the merge-gate paragraph, not the rest of the file, states the four points."""
    text = (ROOT / doc).read_text(encoding="utf-8")
    assert heading in text
    para = " ".join(text.split(heading, 1)[1].split("\n\n", 1)[0].split())
    for needle in ("runs its final gates on a worker, bound to the commit that merges",
                   "rebase, merge and push stay on the coordinator",
                   "`placement.reason`",
                   "`agentic.workers.close_on_worker: false`",
                   "`gate_worker` names the box"):
        assert needle in para, needle


def test_cli_help_lists_gate_and_exit_codes():
    r = CliRunner().invoke(cli, ["--help"])
    assert any(ln.strip().startswith("gate ") for ln in r.output.splitlines())
    h = CliRunner().invoke(cli, ["gate", "run", "--help"]).output
    for needle in ("130 cancelled", "worker unavailable", "Example:"):
        assert needle in h
