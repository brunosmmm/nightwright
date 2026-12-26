"""SPEC-0698: a short `nw` command loads only what it uses; long-running ones stay eager."""
import json
import os
import subprocess
import sys
import textwrap

import click
import pytest
from click.testing import CliRunner

from nightwright import __version__
from nightwright import cli as CLI

pytestmark = pytest.mark.integration

LAZY = hasattr(sys, "set_lazy_imports")
needs_lazy = pytest.mark.skipif(not LAZY, reason="lazy imports need Python 3.15")

# Turns lazy mode on the way the `nw` entry point does, for code that is not that entry point.
_LAZY_PRELUDE = """
import sys
if hasattr(sys, "set_lazy_imports"):
    sys.set_lazy_imports("all")
"""


@pytest.fixture
def env(tmp_path):
    """An empty install: config, data, cache and HOME all under tmp_path."""
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "config.yaml").write_text(
        f"work_root: {tmp_path}/work\ntranscripts_root: {tmp_path}/transcripts\n"
        f"cursor_transcripts_root: null\norg_files: [{tmp_path}/org]\n"
        f"org_capture_file: {tmp_path}/org/inbox.org\n"
        f"org_ideas_file: {tmp_path}/org/ideas.org\nspecs_dir: {tmp_path}/specs\n")
    (tmp_path / "specs").mkdir()
    (tmp_path / "org").mkdir()
    (tmp_path / "org" / "ideas.org").write_text("#+TODO: IDEA | DROPPED\n* IDEA a synthetic idea\n")
    keep = {k: v for k, v in os.environ.items() if not k.startswith(("NW_", "XDG_"))}
    return {**keep, "HOME": str(tmp_path), "NW_CONFIG_DIR": str(cfg),
            "NW_DATA_DIR": str(tmp_path / "data"), "NW_CACHE_DIR": str(tmp_path / "cache")}


def _run(env, code, *args, argv0=None, tmp_path=None):
    """Run `code` in a fresh interpreter; with `argv0` as a script of that name."""
    if argv0:
        script = tmp_path / argv0
        script.write_text(code)
        cmd = [sys.executable, str(script), *args]
    else:
        cmd = [sys.executable, "-c", code, *args]
    return subprocess.run(cmd, env=env, cwd=env["HOME"], capture_output=True, text=True,
                          timeout=300)


def test_every_help_works_in_lazy_mode(env):
    code = _LAZY_PRELUDE + textwrap.dedent("""
        import contextlib, io, json
        import click
        from nightwright.cli import cli
        bad, seen = [], 0
        def walk(cmd, path):
            global seen
            seen += 1
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    cmd.main(["--help"], prog_name="nw", standalone_mode=False)
            except BaseException as e:
                bad.append([path, repr(e)])
            if isinstance(cmd, click.Group):
                for name, sub in cmd.commands.items():
                    walk(sub, path + [name])
        walk(cli, [])
        print(json.dumps([seen, bad]))
    """)
    res = _run(env, code)
    assert res.returncode == 0, res.stderr
    seen, bad = json.loads(res.stdout)
    assert bad == [] and seen > 200


READ_ONLY = [
    "ideas", "ideas list --json", "idea search synthetic", "next", "hub --json", "agenda",
    "tasks", "report", "topics", "review", "digest --pending --no-cache", "projects config",
    "queue list", "queue unqueued", "queue gates", "queue decisions", "queue graph",
    "queue flaky", "campaign list", "campaign history", "mailbox list", "workers list",
    "hosts list", "personas list", "profiles list", "profiles show balanced",
    "escalations list", "spec status", "spec schemes", "spec reviews", "links check",
    "data usage", "skills list", "completion bash",
]


def test_read_only_commands_behave_the_same_in_lazy_mode(env):
    code = textwrap.dedent(r"""
        import contextlib, io, json, re, sys
        if sys.argv[1] == "lazy" and hasattr(sys, "set_lazy_imports"):
            sys.set_lazy_imports("all")
        from click.testing import CliRunner
        from nightwright.cli import cli
        out = {}
        for line in json.loads(sys.argv[2]):
            r = CliRunner().invoke(cli, line.split(), prog_name="nw")
            crash = r.exception if not isinstance(r.exception, (SystemExit, type(None))) else None
            text = re.sub(r"\d{4}-\d\d-\d\d[T ][\d:.+Z-]+", "<time>", r.output)
            out[line] = [r.exit_code, repr(crash) if crash else None, text]
        print(json.dumps(out))
    """)
    results = {}
    for mode in ("eager", "lazy"):
        res = _run(env, code, mode, json.dumps(READ_ONLY))
        assert res.returncode == 0, res.stderr
        results[mode] = json.loads(res.stdout.splitlines()[-1])
    assert results["lazy"] == results["eager"]
    assert [k for k, (_, crash, _) in results["lazy"].items() if crash] == []


# A script named `nw`, so cli.py treats the process as the installed entry point.
_ENTRY = """
import atexit, gc, json, sys
def _report():
    mode = sys.get_lazy_imports() if hasattr(sys, "get_lazy_imports") else None
    loaded = sorted(m for m in sys.modules if m.startswith("nightwright"))
    personas = sys.modules.get("nightwright.agentic.personas")
    parsed = bool(personas) and "PERSONAS" in personas.__dict__
    print("\\n" + json.dumps([mode, gc.isenabled(), loaded, parsed]), file=sys.stderr)
atexit.register(_report)
from nightwright.cli import cli
cli()
"""


def _entry(env, tmp_path, *args):
    res = _run(env, _ENTRY, *args, argv0="nw", tmp_path=tmp_path)
    mode, gc_on, loaded, parsed = json.loads(res.stderr.splitlines()[-1])
    return res, mode, gc_on, loaded, parsed


@needs_lazy
def test_help_loads_no_heavy_module_and_parses_no_persona(env, tmp_path):
    res, mode, gc_on, loaded, parsed = _entry(env, tmp_path, "--help")
    assert res.returncode == 0, res.stderr
    assert mode == "all" and gc_on and not parsed
    for name in ("agentic.queue", "agentic.personas", "report", "org_write", "org", "config"):
        assert f"nightwright.{name}" not in loaded


@pytest.mark.parametrize("line", ["queue --help", "queue list --help", "idea --help"])
def test_group_help_loads_no_queue_and_parses_no_persona(env, tmp_path, line):
    res, _mode, gc_on, loaded, parsed = _entry(env, tmp_path, *line.split())
    assert res.returncode == 0, res.stderr
    assert gc_on
    if LAZY:                        # 3.12 imports the queue, and its personas, as before
        assert not parsed and "nightwright.agentic.queue" not in loaded


@needs_lazy
def test_long_running_entry_stays_eager(env, tmp_path):
    res, mode, gc_on, _loaded, _parsed = _entry(env, tmp_path, "tui", "--tab", "no-such-tab")
    assert res.returncode == 2
    assert mode == "normal" and gc_on


def test_importing_the_cli_leaves_the_process_alone(env):
    code = textwrap.dedent("""
        import gc, sys
        get = getattr(sys, "get_lazy_imports", lambda: None)
        before = (get(), gc.get_freeze_count())
        import nightwright.cli
        print(before == (get(), gc.get_freeze_count()) and gc.isenabled())
    """)
    res = _run(env, code, "--help")
    assert res.stdout.strip() == "True", res.stderr


@pytest.mark.parametrize("line", [
    "", "--split", "--help", "queue run --help", "--version", "report --week", "idea show IDEA-1",
    "queue list --json", "campaign show x", "mailbox send", "review", "digest --pending",
])
def test_short_lived_argv(line):
    assert CLI._is_short_lived(line.split())


@pytest.mark.parametrize("line", [
    "queue run", "queue tick", "queue watch", "queue events", "queue events --follow",
    "campaign log c -f", "mailbox follow", "dashboard", "serve", "tui", "herdr watch",
    "worker run-job d", "worker attach j", "gate run", "doctor", "review --fix",
    "digest --pending --prose", "spec review SPEC-0001", "queue", "no-such-command",
    "worker run-job d -- --help",
])
def test_long_running_or_unknown_argv_is_eager(line):
    assert not CLI._is_short_lived(line.split())


def test_short_lists_name_real_commands():
    assert CLI._SHORT_TOP <= set(CLI.cli.commands)
    for group, subs in CLI._SHORT_SUB.items():
        assert subs <= set(CLI.cli.commands[group].commands), group


def test_entry_point_names():
    assert CLI._is_nw_entry("/x/bin/nw") and CLI._is_nw_entry("nw.exe")
    for other in ("", "-c", "-m", "/x/pytest", "/x/nightwright/cli.py"):
        assert not CLI._is_nw_entry(other)


def test_version():
    res = CliRunner().invoke(CLI.cli, ["--version"], prog_name="nw")
    assert res.exit_code == 0
    assert res.output == f"nw, version {__version__}\n"


def test_moved_constants_equal_the_originals():
    from nightwright import org_write, report, specs
    from nightwright.agentic import (campaign_export, cli_constants as K, decisions, escalations,
                                   gate_jobs, mailbox, mvp_report, personas, queue, queue_jobs,
                                   worker, workers)
    originals = {
        "IDEA_KINDS": org_write.IDEA_KINDS,
        "TASK_SORT_NAMES": report.TASK_SORT_NAMES,
        "IDEA_SORT_NAMES": report.IDEA_SORT_NAMES,
        "SPEC_STATUSES": specs.SPEC_STATUSES,
        "EXPORT_FORMATS": campaign_export.FORMATS,
        "EXPORT_TABLES": campaign_export.TABLES,
        "MVP_DEFAULT_WINDOW": mvp_report.DEFAULT_WINDOW,
        "DECISION_KINDS": decisions.KINDS,
        "GATE_DEFAULT_WAIT_S": gate_jobs.DEFAULT_WAIT_S,
        "GATE_TIERS": gate_jobs.TIERS,
        "MAILBOX_KINDS": mailbox.KINDS,
        "WORKER_DEFAULT_KEEP_DAYS": worker.DEFAULT_KEEP_DAYS,
        "WORKER_MIN_SLOTS": workers.MIN_SLOTS,
        "WORKER_MAX_SLOTS": workers.MAX_SLOTS,
        "BUMP_DOWN_DEFAULT": queue_jobs.BUMP_DOWN_DEFAULT,
        "BUMP_DOWN_MAX": queue_jobs.BUMP_DOWN_MAX,
        "JOB_CLASSES": queue_jobs.CLASSES,
        "PRIORITY_DEFAULT": queue.PRIORITY_DEFAULT,
        "MERGE_PRIORITY_DEFAULT": queue.MERGE_PRIORITY_DEFAULT,
        "UNQUEUED_STATUSES": queue.UNQUEUED_STATUSES,
        "ESCALATION_TOPICS": escalations.TOPICS,
        "RESUMABLE_STATES": queue.RESUMABLE_STATES,
        "PERSONA_NAMES": sorted(personas.PERSONAS),
    }
    assert set(originals) == {n for n in vars(K) if n.isupper()}
    for name, value in originals.items():
        mine = getattr(K, name)
        assert (list(mine) == list(value)) if isinstance(mine, tuple) else (mine == value), name


def test_persona_files_are_parsed_once_on_first_use(env):
    code = textwrap.dedent("""
        from nightwright.agentic import persona_registry as PR
        calls, real = [], PR.load_builtin
        PR.load_builtin = lambda known: (calls.append(1), real(known))[1]
        from nightwright.agentic import personas as PS
        assert calls == []
        table = PS.PERSONAS
        assert PS.get_persona("implementer") is table["implementer"]
        assert PS.is_reviewer("test_reviewer") and PS.ADOPT_REGISTRY and PS.REVIEWER_PERSONAS
        assert PS.PERSONAS is table and calls == [1]
        print("ok")
    """)
    res = _run(env, code)
    assert res.stdout.strip() == "ok", res.stderr
