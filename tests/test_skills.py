"""Agent workflow skills (SPEC-0017): nw skills install/list, frontmatter validity, and the
thinness guard (skills name nightwright commands + defer to --help, never hardcode flag lists).

ALL installs here use a tmp --dest — never the real ~/.claude/skills."""
import json
import re
import subprocess
import textwrap
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from nightwright import pictures
from nightwright import skills as SK
from nightwright.cli import cli

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
REPO_SKILLS_DIR = ROOT / "skills"


# ---- repo skill assets ---------------------------------------------------------------

def _repo_skill_names():
    return sorted(p.name for p in REPO_SKILLS_DIR.iterdir()
                  if p.is_dir() and (p / "SKILL.md").is_file())


def _frontmatter(text):
    assert text.startswith("---\n"), "SKILL.md must start with a YAML frontmatter block"
    _, fm, body = text.split("---\n", 2)
    return yaml.safe_load(fm), body


EXPECTED_SKILLS = ["nw-capture", "nw-seed", "nw-new-work", "nw-generate", "nw-export",
                   "nw-orient", "nw-explore", "nw-rework", "nw-implement-spec", "nw-related",
                   "nw-verify", "nw-sheet-sync", "nw-conduct", "nw-steward"]


def test_expected_skills_exist():
    names = _repo_skill_names()
    assert names == sorted(EXPECTED_SKILLS)


@pytest.mark.parametrize("name", EXPECTED_SKILLS)
def test_frontmatter_has_name_and_description(name):
    text = (REPO_SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
    fm, _ = _frontmatter(text)
    assert fm.get("name") == name
    assert isinstance(fm.get("description"), str) and fm["description"].strip()


@pytest.mark.parametrize("name", EXPECTED_SKILLS)
def test_thinness_references_help_not_flag_lists(name):
    """Skills must name real nightwright commands and defer to `nw <cmd> --help` for exact syntax,
    rather than hardcoding a full flag list that will rot when the CLI changes."""
    text = (REPO_SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
    assert "nw" in text
    assert "--help" in text, f"{name}/SKILL.md never points at `nw <cmd> --help`"

    # No fenced code block may enumerate a flag list (3+ lines starting with `--flag`) --
    # that's the CLI's own --help output, and duplicating it here is exactly what rots.
    for block in re.findall(r"```(?:bash)?\n(.*?)```", text, re.S):
        flag_lines = [ln for ln in block.splitlines() if re.match(r"^\s*--[\w-]+", ln)]
        assert len(flag_lines) < 3, (
            f"{name}/SKILL.md hardcodes a flag-list block:\n{block}")


def test_every_skill_names_a_real_nw_command():
    """Loose guardrail: each skill's procedure should mention at least one `nw <subcommand>`
    invocation, so it's grounded in the actual CLI surface rather than being pure prose."""
    for name in _repo_skill_names():
        text = (REPO_SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
        assert re.search(r"`nw [a-z]", text), f"{name}/SKILL.md never names a `nw <cmd>`"


# ---- installer ------------------------------------------------------------------------

def test_repo_skills_matches_disk():
    names = {n for n, _ in SK.repo_skills()}
    assert names == set(_repo_skill_names())


def test_install_symlinks_by_default(tmp_path):
    dest = tmp_path / "dest"
    results = SK.install(dest=dest)
    assert {n for n, _ in results} == set(_repo_skill_names())
    for name in _repo_skill_names():
        target = dest / name
        assert target.is_symlink()
        assert (target / "SKILL.md").is_file()
        assert target.resolve() == (REPO_SKILLS_DIR / name).resolve()


def test_install_copy_mode(tmp_path):
    dest = tmp_path / "dest"
    results = SK.install(dest=dest, mode="copy")
    assert {a for _, a in results} == {"copied"}
    for name in _repo_skill_names():
        target = dest / name
        assert not target.is_symlink()
        assert target.is_dir()
        assert (target / "SKILL.md").is_file()
        marker = json.loads((target / ".nw-skill.json").read_text())
        assert marker["hash"]


def test_install_idempotent_symlink(tmp_path):
    dest = tmp_path / "dest"
    SK.install(dest=dest)
    results = SK.install(dest=dest)
    assert all(action == "up-to-date" for _, action in results)


def test_install_idempotent_copy(tmp_path):
    dest = tmp_path / "dest"
    SK.install(dest=dest, mode="copy")
    results = SK.install(dest=dest, mode="copy")
    assert all(action == "up-to-date" for _, action in results)


def test_install_refuses_to_clobber_non_nw_dir(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "nw-capture").mkdir()
    (dest / "nw-capture" / "other.txt").write_text("not ours")
    with pytest.raises(ValueError):
        SK.install(dest=dest)


def test_install_force_clobbers_non_nw_dir(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "nw-capture").mkdir()
    (dest / "nw-capture" / "other.txt").write_text("not ours")
    results = SK.install(dest=dest, force=True)
    action_by_name = dict(results)
    assert action_by_name["nw-capture"] in ("linked", "relinked")
    assert (dest / "nw-capture").is_symlink()


def test_install_switch_link_to_copy_updates(tmp_path):
    dest = tmp_path / "dest"
    SK.install(dest=dest, mode="link")
    # Switching modes on an existing nightwright-managed symlink should be allowed without --force.
    results = SK.install(dest=dest, mode="copy")
    action_by_name = dict(results)
    assert action_by_name["nw-capture"] in ("copied", "updated")
    assert (dest / "nw-capture").is_dir()
    assert not (dest / "nw-capture").is_symlink()


def test_status_reports_not_installed(tmp_path):
    dest = tmp_path / "dest"
    entries = {e["name"]: e["state"] for e in SK.status(dest=dest)}
    assert all(state == "not installed" for state in entries.values())
    assert set(entries) == set(_repo_skill_names())


def test_status_reports_linked_and_copied(tmp_path):
    link_dest = tmp_path / "link_dest"
    SK.install(dest=link_dest)
    linked = {e["name"]: e["state"] for e in SK.status(dest=link_dest)}
    assert all(state == "linked" for state in linked.values())

    copy_dest = tmp_path / "copy_dest"
    SK.install(dest=copy_dest, mode="copy")
    copied = {e["name"]: e["state"] for e in SK.status(dest=copy_dest)}
    assert all(state == "copied" for state in copied.values())


def test_status_reports_stale_copy(tmp_path):
    dest = tmp_path / "dest"
    SK.install(dest=dest, mode="copy")
    # Tamper with the marker hash to simulate the repo source having moved on.
    marker_path = dest / "nw-capture" / ".nw-skill.json"
    marker = json.loads(marker_path.read_text())
    marker["hash"] = "deadbeef"
    marker_path.write_text(json.dumps(marker))
    entries = {e["name"]: e["state"] for e in SK.status(dest=dest)}
    assert entries["nw-capture"] == "copied (stale)"


def test_status_reports_occupied_not_ours(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "nw-capture").mkdir()
    entries = {e["name"]: e["state"] for e in SK.status(dest=dest)}
    assert entries["nw-capture"] == "occupied (not ours)"


# ---- CLI ------------------------------------------------------------------------------

def test_cli_skills_install(tmp_path):
    dest = tmp_path / "dest"
    r = CliRunner().invoke(cli, ["skills", "install", "--dest", str(dest)])
    assert r.exit_code == 0, r.output
    for name in _repo_skill_names():
        assert name in r.output
        assert (dest / name).is_symlink()


def test_cli_skills_install_copy(tmp_path):
    dest = tmp_path / "dest"
    r = CliRunner().invoke(cli, ["skills", "install", "--copy", "--dest", str(dest)])
    assert r.exit_code == 0, r.output
    assert not (dest / "nw-capture").is_symlink()
    assert (dest / "nw-capture" / "SKILL.md").is_file()


def test_cli_skills_install_clobber_guard(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "nw-capture").mkdir()
    (dest / "nw-capture" / "other.txt").write_text("not ours")
    r = CliRunner().invoke(cli, ["skills", "install", "--dest", str(dest)])
    assert r.exit_code != 0
    r2 = CliRunner().invoke(cli, ["skills", "install", "--dest", str(dest), "--force"])
    assert r2.exit_code == 0, r2.output
    assert (dest / "nw-capture").is_symlink()


def test_cli_skills_list(tmp_path):
    dest = tmp_path / "dest"
    r = CliRunner().invoke(cli, ["skills", "list", "--dest", str(dest)])
    assert r.exit_code == 0, r.output
    assert "not installed" in r.output

    CliRunner().invoke(cli, ["skills", "install", "--dest", str(dest)])
    r2 = CliRunner().invoke(cli, ["skills", "list", "--dest", str(dest)])
    assert r2.exit_code == 0, r2.output
    assert "linked" in r2.output


def test_cli_skills_list_counts_the_stop_hook_until_installed(tmp_path):     # SPEC-0828
    dest, settings = str(tmp_path / "dest"), str(tmp_path / "settings.json")
    listing = ["skills", "list", "--dest", dest, "--settings", settings]
    r = CliRunner().invoke(cli, listing)
    assert "hooks  5 missing (run nw skills install)" in r.output.splitlines(), r.output
    r = CliRunner().invoke(cli, ["skills", "install", "--dest", dest, "--settings", settings])
    assert r.exit_code == 0 and "question-guard hook" in r.output, r.output
    r = CliRunner().invoke(cli, listing)
    assert "hooks  present" in r.output.splitlines(), r.output


# SPEC-0830: `nw skills install/list` for the Cursor hooks and the Pi extension
@pytest.fixture
def agent_home(tmp_path, monkeypatch):
    """A temporary HOME, so the default folders are safe to use."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    return home


def _skills(*args):
    return CliRunner().invoke(cli, ["skills", *args], env={"COLUMNS": "400"})


def _written(folder):
    return sorted(p.name for p in folder.rglob("*") if p.name in ("hooks.json",
                                                                 "nw-skill-note.ts"))


def test_default_install_and_list_cover_cursor_and_pi(agent_home):
    (agent_home / ".cursor").mkdir()
    (agent_home / ".pi" / "agent").mkdir(parents=True)
    before = _skills("list")
    # 4 for Claude Code (conftest's settings file already has the git guard), 2 Cursor, 1 Pi,
    # and the SPEC-0838 question check: 1 Cursor, 1 Pi
    assert "hooks  9 missing (run nw skills install)" in before.output, before.output
    r = _skills("install")
    assert r.exit_code == 0, r.output
    for line in ("skill-note hooks  added", "Cursor skill-note hooks  added",
                 "Pi skill-note extension  added"):
        assert line in r.output, r.output
    assert _written(agent_home) == ["hooks.json", "nw-skill-note.ts"]
    assert "hooks  present" in _skills("list").output
    again = _skills("install")
    assert again.exit_code == 0 and "added" not in again.output, again.output


def test_absent_agent_folders_are_skipped_and_reported(agent_home):
    r = _skills("install")
    assert r.exit_code == 0, r.output
    assert "Cursor not found" in r.output and "Pi not found" in r.output
    assert not (agent_home / ".cursor").exists() and not (agent_home / ".pi").exists()
    listed = _skills("list").output
    assert "hooks  present" in listed
    assert "Cursor  not found" in listed and "Pi  not found" in listed


@pytest.mark.parametrize("flags", [["--dest"], ["--settings"], ["--no-permissions"],
                                   ["--dest", "--settings"]])
def test_nothing_for_cursor_or_pi_with_dest_settings_or_no_permissions(agent_home, tmp_path,
                                                                       flags):
    (agent_home / ".cursor").mkdir()
    (agent_home / ".pi" / "agent").mkdir(parents=True)
    args = []
    for flag in flags:
        args += [flag] + ([str(tmp_path / flag.strip("-"))] if flag != "--no-permissions" else [])
    r = _skills("install", *args)
    assert r.exit_code == 0, r.output
    assert _written(agent_home) == []
    assert "Cursor" not in r.output and "Pi skill" not in r.output


def test_no_permissions_beats_given_agent_folders(tmp_path):
    r = _skills("install", "--dest", str(tmp_path / "d"), "--no-permissions",
                "--cursor-dir", str(tmp_path / "c"), "--pi-dir", str(tmp_path / "p"))
    assert r.exit_code == 0, r.output
    assert not (tmp_path / "c").exists() and not (tmp_path / "p").exists()


def test_given_agent_folders_with_dest(agent_home, tmp_path):
    args = ["--dest", str(tmp_path / "d"), "--cursor-dir", str(tmp_path / "c"),
            "--pi-dir", str(tmp_path / "p")]
    assert "hooks  3 missing" in _skills("list", *args).output
    r = _skills("install", *args)
    assert r.exit_code == 0, r.output
    assert (tmp_path / "c" / "hooks.json").is_file()
    assert (tmp_path / "p" / "extensions" / "nw-skill-note.ts").is_file()
    assert not (agent_home / ".claude").exists()
    listed = _skills("list", *args).output
    assert "hooks  present" in listed and "allow rules" not in listed


@pytest.mark.parametrize("found", [None, "/bin/nw-skill-note"])
def test_install_warns_when_the_hook_script_is_not_on_path(tmp_path, monkeypatch, found):
    from nightwright import agent_permissions as AP
    monkeypatch.setattr(AP, "skill_note_executable", lambda env=None: found)
    dest = ["--dest", str(tmp_path / "d")]
    for flags in (["--settings", str(tmp_path / "s.json")], ["--pi-dir", str(tmp_path / "p")]):
        r = _skills("install", *dest, *flags)
        assert r.exit_code == 0, r.output
        assert ("nw-skill-note is not on PATH" in r.output) == (found is None), r.output
    r = _skills("install", *dest)                           # no hooks installed: nothing to warn
    assert r.exit_code == 0 and "nw-skill-note" not in r.output, r.output


def test_an_os_error_while_writing_hooks_is_a_clean_error(tmp_path):
    cursor, pi = tmp_path / "c", tmp_path / "p"
    (cursor / "hooks.json").mkdir(parents=True)             # a folder where the file goes
    pi.mkdir()
    (pi / "extensions").write_text("a file where the folder goes")
    dest = ["--dest", str(tmp_path / "d")]
    for action, flag, folder in (("install", "--cursor-dir", cursor),
                                 ("list", "--cursor-dir", cursor), ("install", "--pi-dir", pi)):
        r = _skills(action, *dest, flag, str(folder))
        assert r.exit_code == 1 and isinstance(r.exception, SystemExit), r.output
        assert "Error:" in r.output, r.output


def test_install_refuses_bad_cursor_and_foreign_pi_files(tmp_path):
    cursor, pi = tmp_path / "c", tmp_path / "p"
    cursor.mkdir()
    (cursor / "hooks.json").write_text("{nope")
    dest = ["--dest", str(tmp_path / "d")]
    r = _skills("install", *dest, "--cursor-dir", str(cursor))
    assert r.exit_code != 0 and "not valid JSON" in r.output, r.output
    assert (cursor / "hooks.json").read_text() == "{nope"
    r = _skills("list", *dest, "--cursor-dir", str(cursor))
    assert r.exit_code != 0 and "not valid JSON" in r.output, r.output

    foreign = pi / "extensions" / "nw-skill-note.ts"
    foreign.parent.mkdir(parents=True)
    foreign.write_text("// mine")
    r = _skills("install", *dest, "--pi-dir", str(pi))
    assert r.exit_code != 0 and "not nightwright's" in r.output, r.output
    assert foreign.read_text() == "// mine"
    r = _skills("install", *dest, "--pi-dir", str(pi), "--force")
    assert r.exit_code == 0 and foreign.read_text() != "// mine", r.output


def test_skills_never_claim_docs_outbox_path():
    """SPEC-0051: live skills must not point agents at the retired docs/outbox/ store."""
    for name in _repo_skill_names():
        text = (REPO_SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
        assert "docs/outbox" not in text, f"{name} still mentions docs/outbox"


def test_nw_generate_is_internal_only():
    """SPEC-0051: generate skill must not instruct generating outbound / PROJ- ids."""
    text = (REPO_SKILLS_DIR / "nw-generate" / "SKILL.md").read_text(encoding="utf-8")
    fm, body = _frontmatter(text)
    assert "internal" in body.lower()
    assert "outbound" in body.lower()
    # Must not claim generate works for outbound specs as a happy path
    assert "or an outbound" not in body.lower()
    assert re.search(r"do\s+\*\*not\*\*\s+generate|do not generate", body, re.I)


def test_superpowers_coexistence_guidance_spec_0138():
    """SPEC-0138: orient + AGENTS teach nightwright lifecycle vs Superpowers tactics."""
    orient = (REPO_SKILLS_DIR / "nw-orient" / "SKILL.md").read_text(encoding="utf-8")
    assert "Coexistence with Superpowers" in orient
    assert "docs/superpowers" in orient
    assert "nw hub" in orient or "`nw hub`" in orient
    assert "/nw-verify" in orient or "nw-verify" in orient
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "Superpowers" in agents
    assert "docs/superpowers" in agents
    for name in ("nw-seed", "nw-explore", "nw-new-work"):
        text = (REPO_SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
        assert "docs/superpowers" in text or "Superpowers" in text, name
    impl = (REPO_SKILLS_DIR / "nw-implement-spec" / "SKILL.md").read_text(encoding="utf-8")
    verify = (REPO_SKILLS_DIR / "nw-verify" / "SKILL.md").read_text(encoding="utf-8")
    assert "Superpowers" in impl or "nw-verify" in impl
    assert "Superpowers" in verify


def _ev(row):
    """A decision-table row without its leading `rule id` cell (SPEC-0301)."""
    parts = row.split("|", 2)
    return "|" + parts[2] if row.startswith("|") and len(parts) == 3 else row


def test_orient_carries_working_rules_and_session_skills_require_it():
    """Standing rules live in /nw-orient; conductor and steward must load it first."""
    orient = (REPO_SKILLS_DIR / "nw-orient" / "SKILL.md").read_text(encoding="utf-8")
    assert "Working rules" in orient
    assert "Decide, don't defer" in orient
    agents_md = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "Autonomy" in agents_md and "/nw-orient" in agents_md
    for phrase in ("worktree", "sub-agent", "missing", "heading"):
        assert phrase in orient, phrase
    for name in ("nw-steward", "nw-conduct"):
        text = (REPO_SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
        fm, body = _frontmatter(text)
        assert "/nw-orient" in fm["description"], name
        procedure = body.split("## Procedure", 1)[1]
        first = procedure.strip().splitlines()[0]
        assert first.startswith("0.") and "/nw-orient" in first, name
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    assert "Clear blockers yourself" in conduct
    assert "review_escalated" in conduct
    row = next(r for r in conduct.splitlines() if _ev(r).startswith("| `parked` `rebase_conflict`"))
    assert "park_undecided" in conduct                                       # SPEC-0222
    assert "resume to its `resume_to`" in row and "conflict_resolver" in row  # SPEC-0221, 0775
    assert "resume to `GATING`" not in row
    assert "follows merges by itself" in conduct and "code_changed" in conduct   # SPEC-0194
    for name in ("nw-orient", "nw-conduct"):
        text = (REPO_SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
        assert "fresh sub-agent" in text, name
        assert "Never use forks" in text, name


def test_conduct_skill_updates_a_parked_branch_spec_0775():
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    rules = conduct.split("**A branch behind the base (SPEC-0775).**", 1)[1] \
        .split("| rule id |", 1)[0]
    rules = " ".join(rules.split())
    for phrase in ("updated by `nw queue resume`", "without asking the user",
                   "decided by steward:Meta-Tools on 2026-12-27",
                   "a park with another cause keeps that reason's row",
                   "never updates a campaign branch with raw git (`merge`, `rebase` or `pull`)",
                   "leftover operation", "`nw escalations withdraw`",
                   "resumed to its `resume_to`, not always to `CLOSING`"):
        assert phrase in rules, phrase
    for reason in ("rebase_conflict", "base_moving"):
        row = next(r for r in conduct.splitlines() if r.startswith(f"| `parked.{reason}` |"))
        assert "from a base update in another state" in row, reason
        assert "`resume_to`" in row, reason


def test_conduct_skill_mentions_conductor_cost():
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    reporting = conduct.split("**Reporting:**", 1)[1].split("## Decision table", 1)[0]
    assert "nw queue conductor-cost" in reporting
    assert "$/merge" in reporting and "median context" in reporting


def test_conduct_skill_has_diverging_row_spec_0247():
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    row = next(r for r in conduct.splitlines() if _ev(r).startswith("| `parked` `diverging`"))
    for phrase in ("loop_divergence", "pending_brief", "nw queue resume <id>",
                   "nw queue abandon <id>", "/nw-rework",
                   "nw queue decision <id> --kind resume|abandon|escalate --rule parked.diverging"):
        assert phrase in row, phrase
    for option in ("continue", "rework", "escalate"):
        assert f"**{option}**" in row, option
    escalate = row[row.index("nw queue escalate"):]
    assert "--option continue --option rework --option split" in escalate
    assert "--recommend N --fact <evidence> --yes" in escalate


def test_conduct_skill_has_runner_draining_row_spec_0224():
    """SPEC-0224: the conductor table handles `runner_draining`, and `ready_not_admitted`
    points to it."""
    text = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    rows = [ln for ln in text.splitlines() if ln.startswith("| `")]
    (draining,) = [r for r in rows if _ev(r).startswith("| `runner_draining`")]
    for word in ("waiting_on", "ready", "lease_stale"):
        assert word in draining, word
    (rna,) = [r for r in rows if _ev(r).startswith("| `ready_not_admitted`")]
    assert "`runner_draining: true`" in rna


def test_conduct_skill_has_runner_config_invalid_row_spec_0226():
    """SPEC-0226: the conductor table handles `runner_config_invalid` for both scopes."""
    text = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    rows = [ln for ln in text.splitlines() if ln.startswith("| `")]
    (row,) = [r for r in rows if _ev(r).startswith("| `runner_config_invalid`")]
    assert "`scope: user`" in row and "do not edit their config" in row
    assert "`scope: project:<P>`" in row and "`config_invalid`" in row
    assert "steward" in row and "nw mailbox send" in row


def test_steward_skill_has_needs_user_flag():
    """SPEC-0769"""
    text = (ROOT / "skills" / "nw-steward" / "SKILL.md").read_text(encoding="utf-8")
    assert "--needs-user yes|no" in text


@pytest.mark.parametrize("name", ["nw-conduct", "nw-steward"])
def test_monitor_owner_skills_handle_code_changed(name):
    """SPEC-0231: the Monitor owners re-arm on `code_changed` and re-read changed skills."""
    text = (REPO_SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
    assert "code_changed" in text and "skills_changed" in text
    assert f"/{name}" in text and "/nw-orient" in text


def _conduct_rows():
    text = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    return [ln for ln in text.splitlines() if ln.startswith("| `")]


def _conduct_row(name):
    (row,) = [r for r in _conduct_rows() if _ev(r).startswith(f"| `{name}`")]
    return row


def test_new_watchdog_rows_present():
    """SPEC-0228: the conductor acts at once on both new watchdog events."""
    wna = _conduct_row("waiting_not_admitted")
    assert "within one event" in wna and "nw queue stop --yes" in wna and "`drain`" in wna
    silent = _conduct_row("runner_journal_silent")
    assert "immediately" in silent and "nw queue stop --yes" in silent and "`busy`" in silent


def test_close_guard_in_rows():
    """SPEC-0291: the guard is defined once (`runner_journal_silent`); the restart rows use
    `nw queue stop --yes`, which refuses inside it."""
    silent = _conduct_row("runner_journal_silent")
    assert "`busy.kind`" in silent and "`open` or `close`" in silent
    assert "no SIGTERM" in silent and "unparseable `since`" in silent
    for name in ("waiting_not_admitted", "ready_not_admitted", "runner_behind"):     # SPEC-0902
        row = _conduct_row(name)
        assert "`stop` refuses inside the close guard" in row, name
        assert "never SIGTERM" not in row, name


def test_conduct_skill_has_no_nohup_recipe():
    """SPEC-0291: start and restart go through `nw queue run --detach` / `nw queue stop`."""
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    assert "nohup" not in conduct
    assert "nw queue run --detach" in conduct and "nw queue stop" in conduct
    for name in ("runner_dead", "ready_not_admitted", "waiting_not_admitted",
                 "runner_journal_silent", "runner_behind"):     # SPEC-0902
        assert "nw queue run --detach" in _conduct_row(name), name


def test_rows_mention_new_fields():
    assert "`drain`" in _conduct_row("ready_not_admitted")
    ping = _conduct_row("conductor_ping")
    assert "waiting_not_admitted" in ping and "`runner`" in ping


def test_ready_not_admitted_row_names_slot_age_and_admission_blocked_spec_0268():
    row = _conduct_row("ready_not_admitted")
    assert "slot_free_s" in row and "admission_blocked" in row


def test_runner_draining_row_waits_on_in_process_work_spec_0229():
    row = _conduct_row("runner_draining")
    assert "gate, close or FakeRunner step" in row and "so wait" in row
    assert "`lease_stale`" in row and "`waiting_on[].timeout_s` + 5 min" in row


def test_conduct_skill_escalates_through_records_spec_0232():
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    assert "nw queue escalate" in conduct and "escalated ESC-NNNN" in conduct
    row = next(r for r in conduct.splitlines() if _ev(r).startswith("| `parked` `human_decision`"))
    assert "nw escalations withdraw" in row and "nw queue resume" in row
    assert any(_ev(r).startswith("| `escalation` / `escalation_withdrawn`")
               for r in conduct.splitlines())


def test_conduct_and_steward_route_merges_through_the_queue_spec_0234():
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    steward = (REPO_SKILLS_DIR / "nw-steward" / "SKILL.md").read_text(encoding="utf-8")
    rows = [ln for ln in conduct.splitlines() if ln.startswith("| `")]
    (request,) = [r for r in rows if _ev(r).startswith("| `message` (`kind` request)")]
    assert "(add, merge, prioritize, park, resume)" in request
    assert "nw queue merge <branch> --by steward:<Project> [--docs-only]" in request
    assert any(_ev(r).startswith("| `parked` `gates_failed` / `worktree_dirty`") for r in rows)
    (not_docs,) = [r for r in rows if _ev(r).startswith("| `parked` `not_docs_only`")]
    assert "nw queue abandon" in not_docs and "without `--docs-only`" in not_docs
    (rebase,) = [r for r in rows if _ev(r).startswith("| `parked` `rebase_conflict`")]
    assert "On a merge campaign" in rebase and "resumes to `CLOSING`" in rebase
    for gone in ("completing or retrying a merge", "merge repair", "git merge"):
        assert gone not in conduct, gone
    assert "go through `nw queue merge --by conductor`" in conduct
    assert "merge <branch>" in steward
    assert "Never merge into `main` by hand" in steward


def test_steward_scope_and_no_mechanical_requests_spec_0282():
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    steward = (REPO_SKILLS_DIR / "nw-steward" / "SKILL.md").read_text(encoding="utf-8")
    assert "## Scope" in steward
    assert "Decline mechanical coordination" in steward
    assert "nw spec reserve" in steward
    assert "Never ask a steward for mechanical work" in conduct
    assert "nw spec reserve" in conduct
    assert "| `message` (`kind` request)" in conduct
    assert "Never merge into `main` by hand" in steward


def test_conduct_and_steward_handle_escalation_answers_spec_0235():
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    (row,) = [r for r in conduct.splitlines() if _ev(r).startswith("| `escalation_answered`")]
    for word in ("choose", "override", "--to REVIEWING", "text", "nw queue escalate"):
        assert word in row, word
    steward = (REPO_SKILLS_DIR / "nw-steward" / "SKILL.md").read_text(encoding="utf-8")
    assert "nw escalations answer" in steward and "--by steward:" in steward


def test_skill_texts_no_steward_requirement():           # SPEC-0279
    steward = (REPO_SKILLS_DIR / "nw-steward" / "SKILL.md").read_text(encoding="utf-8")
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    assert "Spec work belongs to you" not in steward
    assert "never required" in steward
    assert "the author applies the findings" not in conduct
    assert "single-round admission rule ships" not in conduct
    assert "amends it headlessly" in conduct


# ---- SPEC-0300: quiet conductor stream ------------------------------------------------------

def test_conduct_skill_quiet_rules_match_code():
    from nightwright.agentic import quiet as QT
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    held = {t for t, r in QT.RULES.items() if r == "hold"}
    cond = {t for t, r in QT.RULES.items() if r == "cond"}
    line = next(ln for ln in conduct.splitlines() if ln.lstrip().startswith("- **Always held"))
    assert set(re.findall(r"`([a-z_]+)`", line.split(":**", 1)[1])) == held
    line = next(ln for ln in conduct.splitlines() if ln.lstrip().startswith("- **Held while"))
    assert set(re.findall(r"`([a-z_]+)`", line.split(":**", 1)[1])) == cond


def test_conduct_skill_blocked_long_row_has_the_campaign_check():
    assert "each `waiting on SPEC-X` has a campaign" in _conduct_row("backlog_blocked_long")


def test_conduct_skill_has_conductor_digest_row():
    row = _conduct_row("conductor_digest")
    assert "nw spec reconcile --apply" in row and "merged" in row and "held" in row
    assert "ping_items" in row and ".nw/project.yaml" in row


def test_conduct_skill_says_ping_only_digest_is_not_delivered():
    """SPEC-0317"""
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    phrase = "holding only pings without `ping_items` is not delivered"
    assert phrase in _conduct_row("conductor_digest")
    assert phrase in conduct.split("**Quiet stream", 1)[1].split("**Always held", 1)[0]


def test_conduct_skill_park_rows_look_up_run_failed():
    for name in ("run_failed", "parked` `loop_exhausted"):
        row = _conduct_row(name)
        assert "--type run_failed" in row, name
    # SPEC-0902: the runner records its own restart; only `runner_behind` reads its log
    assert "runner-log" not in _conduct_row("code_changed")
    assert "runner-log" in _conduct_row("runner_behind")
    assert "runner-log" not in _conduct_row("merged")


def test_conduct_skill_uses_brief_and_decisions():
    """SPEC-0301: the conductor orients from the brief and records decisions with `nw queue
    decision`, not free-text notes."""
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    step1 = next(l for l in conduct.splitlines() if l.startswith("1. **Situation report"))
    assert "nw queue conductor-brief" in step1
    assert "nw queue decision" in conduct and "--kind dispatch" in conduct
    park_rule = conduct.split("**Every park gets a decision**", 1)[1].split("\n- ", 1)[0]
    assert "nw queue decision" in park_rule
    assert "parked.<reason>" in conduct


def test_conduct_skill_has_compaction_rule():
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    section = conduct.split("## Compaction and handoff", 1)[1].split("\n## ", 1)[0]
    assert "compact_now" in section and "150000" in section and "compact_at_tokens" in section
    assert "nw queue conductor-brief" in section and "re-arm the" in section
    assert "Never re-read event history" in section


def test_conduct_skill_rule_ids():
    """SPEC-0301: every decision-table row leads with its rule id(s), each matching RULE_RE."""
    from nightwright.agentic.decisions import RULE_RE
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    table = conduct.split("## Decision table", 1)[1].split("\nExact flags:", 1)[0]
    lines = [l for l in table.splitlines() if l.startswith("|")]
    assert lines[0].startswith("| rule id |")
    rows = lines[2:]
    assert len(rows) > 30
    seen = set()
    for row in rows:
        cell = row.split("|")[1].strip()
        ids = [i.strip().strip("`") for i in cell.split(",")]
        assert cell and all(RULE_RE.match(i) for i in ids), row[:80]
        assert not seen & set(ids), f"duplicate rule id in {row[:80]}"
        seen.update(ids)
    assert {"run_failed.transient", "message.answer", "wt_broken", "parked.cost_cap",
            "conductor_ping"} <= seen


def test_conduct_skill_auto_parks():
    """SPEC-0302: the skill knows the queue's automatic resumes and the hand-back event."""
    from nightwright.agentic import autopark as AP
    from nightwright.agentic.decisions import RULE_RE
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    table = conduct.split("## Decision table", 1)[1].split("\nExact flags:", 1)[0]
    ids = {i.strip().strip("`") for row in table.splitlines() if row.startswith("|")
           for i in row.split("|")[1].split(",")}
    # every rule id the queue writes for an auto park is well-formed and in the table
    queue_rules = {AP.RULE_BASE_MOVING, AP.RULE_COST_CAP, "parked.config_invalid",
                   "auto_resume_failed"}
    assert all(RULE_RE.match(r) for r in queue_rules) and queue_rules <= ids
    assert {"parked.base_moving", "auto_resume_failed", "parked.config_invalid"} <= ids
    assert "the queue decided itself" in conduct and "SPEC-0302" in conduct


def test_conduct_skill_rebase_conflict_row():                       # SPEC-0303
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    (row,) = [r for r in conduct.splitlines() if _ev(r).startswith("| `parked` `rebase_conflict`")]
    assert "verified" not in row and "overtaken" not in row     # that case is `base_moving` now
    assert "base_moving" in row and "MAX_RESOLVE_RUNS" in row
    assert "failed twice" in row and "merge.resolver: false" in row


def test_conduct_skill_park_resume_decision_rules():                # SPEC-0318
    import re
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    assert "--by conductor" in conduct and "NW_MAILBOX_ADDR=conductor" in conduct
    assert "--decision" in conduct and "--rule <row id>" in conduct
    assert "decide before you resume" in conduct.lower()
    assert "record your `escalate` decision *after* the command" in conduct
    # every park / resume / abandon command carries its decision record
    spans = [m for m in re.findall(r"`(nw queue (?:park|resume|abandon) [^`]*)`", conduct)]
    assert len(spans) >= 8
    assert not [c for c in spans if "--decision" not in c], spans


def test_conduct_skill_split_rule_mentions_split_campaign():
    """SPEC-0294: the split rule queues the spec as is; a split campaign writes and queues the
    parts."""
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    bullet = next(ln for ln in conduct.splitlines() if ln.startswith("- **One spec review round"))
    assert "`split` ⇒ `nw queue add` the spec as is" in bullet
    assert "split campaign" in bullet and "SPEC-0294" in bullet and "`split_queued`" in bullet
    assert "each part gets its own single review" not in bullet


def test_conduct_skill_cost_cap_policy_rows():                     # SPEC-0422 AC7
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    rows = conduct.splitlines()
    (cost,) = [r for r in rows if r.startswith("| `parked.cost_cap` |")]
    assert "agentic.cost_cap_policy" in cost and "SPEC-0422" in cost
    assert "2×" not in cost and "nw queue cost-policy explain" in cost
    assert "Never raise a cap yourself" in cost and "nw escalations list" in cost
    (order,) = [r for r in rows if r.startswith("| `message.human_order` |")]
    assert "standing policy lives in config" in order and "agentic.cost_cap_policy" in order
    assert "cap_raised" in next(ln for ln in rows if ln.lstrip().startswith("- **Always held"))


def test_conduct_skill_has_red_main_rows_and_fixes_red_rule_spec_0420():
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    for rule in ("`red_main`", "`red_main_fix_opened`, `red_main_cleared`", "`close_held`",
                 "`parked.fixforward_weakens`, `parked.revert_conflict`",
                 "`escalation.red_main`"):
        assert any(line.startswith(f"| {rule} |") for line in conduct.splitlines()), rule
    assert "nw queue sentinel resume-fix --project <P> --yes" in conduct
    (request,) = [r for r in _conduct_rows() if r.startswith("| `message.request` |")]
    assert "--fixes-red" in request and "no human OK" in request
    steward = (REPO_SKILLS_DIR / "nw-steward" / "SKILL.md").read_text(encoding="utf-8")
    assert "merge <branch> fixes-red" in steward


def test_conduct_skill_says_not_to_repair_with_repair_off_spec_0856():
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    lines = conduct.splitlines()

    def row(name):
        (found,) = [r for r in lines if r.startswith(f"| `{name}` |")
                    and (name != "red_main" or "SPEC-0420" in r)]
        return found
    main = row("red_main")
    assert "`agentic.red_main.projects.<P>.repair`" in main and "**Repair off**" in main
    assert "neither fix its red main through a sub-agent nor run `resume-fix`" in main
    assert "never apply a timed-out recommendation" in row("escalation.red_main")
    request = row("message.request")
    assert "With the project's repair off, only when the human answered so" in request
    assert "a human's or steward's own `--fixes-red` request is unchanged" in request
    late = [r for r in lines if r.startswith(("| `red_main` |", "| `merge_held` |",
                                              "| `repeat_test` |")) and "SPEC-0420" not in r]
    assert sum("repair off" in r for r in late) == len(late) == 3
    flat = " ".join(conduct.split())
    rule = flat.split("**Repair off (SPEC-0856).**", 1)[1]
    for text in ("never fix its red main through a sub-agent and never run `resume-fix` unless "
                 "the human answered so", "without `--queue-owns`",
                 "`--fixes-red` request is unchanged"):
        assert text in rule, text


def test_operator_docs_state_the_repair_default_and_switch_spec_0856():
    text = (REPO_SKILLS_DIR.parent / "docs" / "product" / "loop" / "operate-reference.md") \
        .read_text(encoding="utf-8")
    section = " ".join(text.split("## When the base turns red", 1)[1].split("\n## ", 1)[0].split())
    for rule in ("**automatic repair is off** for every project", "projects:",
                 "{repair: true, revert: true}", "**one** repair attempt"):
        assert rule in section, rule


def test_conduct_skill_advisory_waiver_rows_spec_0540():
    conduct = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    loop = _conduct_row("parked` `loop_exhausted")
    specx = _conduct_row("parked` `spec_review_exhausted")
    cost = _conduct_row("parked` `cost_cap")
    route = conduct.split("- **Human-decision route**", 1)[1].split("\n- **Mail identity", 1)[0]
    route_flat = re.sub(r"\s+", " ", route.replace("\n", " "))
    escalate_opts = ('--option "waive the unresolved majors"', '--option "rework the spec"')
    loop_decision = (
        'nw queue decision <id> "Unresolved major findings remain after review" '
        "--kind escalate --rule parked.loop_exhausted --by conductor")
    specx_decision = (
        'nw queue decision <id> "Unresolved major findings remain after review" '
        "--kind escalate --rule parked.spec_review_exhausted --by conductor")
    loop_escalate = (
        'nw queue escalate <id> --question "Unresolved major findings remain after review" '
        f'{escalate_opts[0]} {escalate_opts[1]} --recommend 2 --topic scope '
        "--fact '<id> <severity> <title>' --from conductor --yes")
    for text in (loop, specx, route):
        assert "nw queue waive-advisory" in text
    for text in (loop, specx):
        assert "nw queue waive-advisory <id> --by conductor --yes" in text
        assert "already applied" in text
        assert "do not run `--yes`" in text
        assert "<id> is <state>, not PARKED" in text
        assert "stop and retry `nw queue waive-advisory <id> --by conductor --yes`" in text
        assert "`not an advisory-only review park`" in text or "not an advisory-only review park" in text
        assert "`worktree is dirty`" in text or "worktree is dirty" in text
        assert "continue with the rest of" in text
        assert loop_escalate in text
        assert escalate_opts[0] in text and escalate_opts[1] in text
        assert "Do not mail the steward" in text
    assert loop_decision in loop
    assert specx_decision in specx
    assert "nw queue events --campaign <id> --type run_failed" in loop
    assert ("When the command applies, stop: do not `nw mailbox send` and do not "
            "`nw queue escalate`.") in loop
    assert ("When the command applies, the campaign goes to `IMPLEMENTING` and the conductor "
            "does not `nw mailbox send` and does not `nw queue escalate`.") in specx
    for row in (loop, specx):               # reviewer titles never reach the shell unquoted
        assert '"<id> <severity> <title>"' not in row
        assert "write each `'` inside it as `'\\''`" in row
    assert "IMPLEMENTING" in specx
    assert "spec review verdict is split" in specx
    # a split verdict has no unresolved majors to ask about
    majors, split = specx.split("When it exits 1 with `spec review verdict is split`", 1)
    split = split.split("When it exits 1 with `not an advisory-only review park`", 1)[0]
    assert "verdict is split" not in majors and loop_escalate in majors
    assert ('nw queue escalate <id> --question "The spec review recommends splitting this spec" '
            '--option "split the spec" --option "keep one spec and rework it" --recommend 1 '
            "--topic scope --fact '<suggested split title>' --from conductor --yes") in split
    assert ('nw queue decision <id> "The spec review recommends splitting this spec" '
            "--kind escalate --rule parked.spec_review_exhausted --by conductor") in split
    assert "nresolved major" not in split
    for row in (loop, specx):
        assert "`asked to hold the campaign`, leave it parked and stop" in row
    assert "Do not run `nw queue waive-advisory`" in cost
    assert "do not mail a steward" in cost
    assert "does not call `nw queue escalate` for a `cost_cap` park" in cost
    assert "nw queue waive-advisory" in route
    assert "nw queue escalate --from conductor" in route_flat
    assert "does not call\n  `nw queue escalate` for a `cost_cap` park" in route or \
           "does not call `nw queue escalate` for a `cost_cap` park" in route
    assert "kind: cost" in route
    assert "no steward mail" in route_flat
    assert "loop_exhausted" in route_flat
    assert "spec_review_exhausted" in route_flat
    assert "do not open a second escalation" in route_flat
    assert "do not run `nw queue waive-advisory`" in route_flat
    assert "do not mail a steward" in route_flat
    assert "keeps that queue escalation" in route_flat
    for row, decision in ((loop, loop_decision), (specx, specx_decision)):
        assert row.index(loop_escalate) < row.index(decision)


def test_launch_stale_skill_rows():                                  # SPEC-0424
    row = _conduct_row("launch_stale")
    assert "steward:<P>" in row and "--rule launch_stale" in row and "data.fix" in row
    assert "Never stop, kill or relaunch" in row
    steward = (REPO_SKILLS_DIR / "nw-steward" / "SKILL.md").read_text(encoding="utf-8")
    assert "Stale launch notice" in steward and "dontAsk" in steward
    assert "../.nw-worktrees/<P>/<name>" in steward


def _skill(name):
    return " ".join((REPO_SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8").split())


def test_a_question_for_the_human_is_a_record_spec_0704():
    steward, conduct, orient = map(_skill, ("nw-steward", "nw-conduct", "nw-orient"))
    assert "**Asking the human (SPEC-0704):**" in steward
    for text in ("accepting a draft spec, a direct lane", "nw queue escalate --idea <IDEA-n>",
                 "--from steward:<P> --yes", "--human-said", "**at once**", "do not ask again",
                 "nw escalations withdraw <id>", "has no human-only record"):
        assert text in steward, text
    for text in ("--waits-on steward|conductor|queue|human", "`data.askers`",
                 "nw queue escalate <cid> --defer", "--human-said"):
        assert text in conduct, text
    row = _conduct_row("escalation_answered")
    steward_first = row.index("A `steward:<P>` carrier: do nothing, whatever")   # SPEC-0766
    assert steward_first < row.index("`topic: human_checkout`") < row.index("step 5, nothing else")
    assert "carries no topic" not in row
    (dirty,) = [r for r in _conduct_rows() if r.startswith("| `parked.main_dirty` |")]
    assert "nw queue escalate --from conductor --topic human_checkout" in dirty
    assert "not asked first by a `steward:<P>`" in dirty
    assert "not one whose first asker, `askers[0]` or else `by`, is a `steward:<P>`" in dirty
    assert "--kind wait --waits-on human --rule parked.main_dirty" in dirty
    assert "that is not an `ESC-NNNN` record does not exist (SPEC-0704)" in orient
    assert "--human-said" in orient


def test_every_relayed_answer_in_the_skills_quotes_the_human_spec_0704():
    for name in ("nw-steward", "nw-conduct", "nw-orient"):
        for m in re.finditer(r"`nw escalations answer [^`]*`", _skill(name)):
            assert "--auto" in m[0] or "--human-said" in m[0] or "--by" not in m[0], m[0]


@pytest.mark.parametrize("name", ["nw-steward", "nw-conduct"])
def test_session_skills_carry_out_answered_escalations_spec_0766(name):
    text = " ".join(_skill(name).split())
    for part in (
            "A notification or mail about an answer is not the approval", "nw escalations show",
            "nw escalations applied <id> --by", "nw escalations list --unapplied",
            "**without asking again**", "a permanent deletion is still confirmed with the human",
            "only what the chosen option says", "who pushes to `origin`",
            "authorizes nothing that needs the human's OK",
            "every accepted answer (auto, conductor, steward or agent session) is still applied",
            "without asking the human", "do not carry it out: open a new escalation",
            "sent to it as a `request` naming the ESC id",
            "also when there was nothing to do", "record that as the result"):
        assert part in text, part


def test_who_carries_out_an_answer_spec_0766():
    steward, conduct = map(_skill, ("nw-steward", "nw-conduct"))
    assert "The conductor applies the answer." not in steward
    assert "a record without a campaign is applied by its carrier" in steward
    lines = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8").splitlines()
    (row,) = [r for r in lines if _ev(r).startswith("| `escalation_answered`")]
    for part in ("`data.carrier`", "no steward request needed", "first asked by you or the queue"):
        assert part in row, part
    (request,) = [r for r in lines if r.startswith("| `message.request`")]
    assert "`human decision: yes` is acted on without asking" in request
    assert "reminder" in conduct and "apply_remind_s" in conduct


def test_the_conductor_applies_a_campaign_answer_spec_0821():
    steward, conduct = map(_skill, ("nw-steward", "nw-conduct"))
    raw = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    (row,) = [r for r in raw.splitlines() if _ev(r).startswith("| `escalation_answered`")]
    first, rest = row.split("**An event without a campaign (SPEC-0704)**", 1)
    for part in ("**An event with a campaign**", "always has `data.carrier` `conductor`",
                 "also when a steward asked (`by`, `data.askers`)",
                 "`no_action` for that reason is wrong"):
        assert part in first, part
    assert "A `steward:<P>` carrier: do nothing" in rest
    answered = raw.split("## Answered escalations (SPEC-0766)")[1].split("\n## ")[0]
    flat = " ".join(answered.split())
    for part in (
            "when you are the carrier of a record without a campaign, record that as the result",
            "(`carried out by:` names you) of a record without a campaign, record the result",
            "A record **with a campaign** (SPEC-0821) is always yours: move the campaign and "
            "record nothing",
            "`nw escalations applied` only when the answer keeps the campaign parked",
            "while it is still parked on that record",
            "refused once the campaign left the park or a newer question was opened",
            "`agentic.escalations.apply_remind_s` without a campaign, `park_apply_remind_s` "
            "with one",
            "for a campaign record only when the answer keeps it parked"):
        assert part in flat, part
    flat = " ".join(steward.split())
    for part in ("`carried out by: conductor`", "you do not apply it, also when you asked",
                 "the conductor applies it, and you do not, also when you asked"):
        assert part in flat, part


def test_explore_skill_describes_the_sketch_and_its_example_is_valid():      # SPEC-0791
    text = (REPO_SKILLS_DIR / "nw-explore" / "SKILL.md").read_text(encoding="utf-8")
    flat = " ".join(text.split())
    for needle in ("Optional sketch",
                   "with a `docs/specs/map/_map.yaml` that does not say `pictures: false`",
                   "exactly three backticks", 'exception to the "write org markup" rule'):
        assert needle in flat
    assert "`pictures: true`" not in flat
    content, problems = pictures.read(text)
    assert problems == [] and content["pictures"][0]["type"] == "design change"
    assert pictures.sketch_problems(text) == []


def test_explore_skill_passes_a_sketch_through_a_quoted_heredoc(tmp_path):   # SPEC-0791
    text = (REPO_SKILLS_DIR / "nw-explore" / "SKILL.md").read_text(encoding="utf-8")
    assert 'Never pass a Summary that holds this fence in a plain double-quoted `--set "…"`' \
        in " ".join(text.split())
    command = textwrap.dedent(re.search(r"^   ```sh\n(.*?)^   ```$", text, re.M | re.S).group(1))
    assert command.startswith("""nw idea summary <ID> --set "$(cat <<'EOF'\n""")
    assert command.endswith('\nEOF\n)"\n')
    # run it in bash, with `nw` printing its Summary argument: the fence arrives as written
    summary = "Sketch:\n\n```nw-picture\npart: Queue -> worker; $(touch ran) | it's\n```"
    script = "nw() { printf '%s' \"$5\"; }\n" + command.replace("<ID>", "IDEA-1").replace(
        "the whole Summary, with the sketch", summary)
    out = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True,
                         check=True).stdout
    assert out == summary and list(tmp_path.iterdir()) == []


def test_conduct_skill_has_a_usage_limit_lateness_row_spec_0872():
    """SPEC-0872: the reason table says to wait for the reset."""
    text = (REPO_SKILLS_DIR / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    (row,) = [ln for ln in text.splitlines() if ln.startswith("| `usage_limit` |")]
    assert "wait for the reset" in row and "never switch backends" in row
