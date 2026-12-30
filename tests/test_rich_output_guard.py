"""SPEC-0185 guard: human output goes through Rich. A bare `print`, `click.echo`,
`sys.stdout.write` or `sys.stderr.write` in `src/nightwright` must be a listed machine-output path."""
import ast
from pathlib import Path
import pytest

pytestmark = [pytest.mark.fast, pytest.mark.tree_guard]

SRC = Path(__file__).resolve().parents[1] / "src" / "nightwright"

# (module relative to src/nightwright, enclosing function) -> why it may write raw
ALLOWED = {
    ("backlog.py", "_run"): "SPEC-0473: exact BacklogError line on stderr; Rich would mangle it",
    ("backlog.py", "add_cmd"): "SPEC-0473: bare REQ id on stdout for scripts; Rich would mangle it",
    ("config.py", "<module>"): "pyyaml missing: fails before rich can be relied on",
    ("report.py", "_dump_json"): "JSON emitter",
    ("explore.py", "dump_idea_show_json"): "JSON emitter",
    ("explore.py", "print_idea_show"): "idea show --plain / piped: exact org text",
    ("cli.py", "projects_list_cmd"): "JSON emitter (--json)",
    ("agentic/cli_idea_care.py", "care_group"): "JSON emitter (--json) (SPEC-0885)",
    ("cli.py", "migrate_from_wt_cmd"): "JSON emitter (--json)",
    ("cli.py", "projects_add_cmd"): "JSON emitter (--json)",
    ("cli.py", "projects_rename_cmd"): "JSON emitter (--json)",
    ("cli.py", "spec_status_cmd"): "JSON emitter (--json)",
    ("cli.py", "spec_verify_cmd"): "JSON emitter (--json)",
    ("cli.py", "spec_lint_cmd"): "JSON emitter (--json) / plain `<file>: <severity> [<code>] <msg>` "
                                 "report shared with tools/spec_lint.py --outbox (SPEC-0561)",
    ("cli.py", "spec_review_cmd"): "JSON emitter (--json)",
    ("cli.py", "_show_review"): "JSON emitter (--json)",
    ("cli.py", "spec_reviews_cmd"): "JSON emitter (--json)",
    ("cli.py", "spec_reserve_cmd"): "prints the bare SPEC-NNNN / JSON for scripts (SPEC-0208)",
    ("cli.py", "idea_publish_cmd"): "prints the bare IDEA-NNNN for scripts (SPEC-0480)",
    ("cli.py", "spec_reservations_cmd"): "JSON emitter (--json)",
    ("cli.py", "spec_check_numbers_cmd"): "collision report (plain/--json) for scripts; exit code carries the result (SPEC-0569)",
    ("cli.py", "ideas_group_followups_cmd"): "JSON emitter (--json)",
    ("cli.py", "backups_prune_cmd"): "JSON emitter (--json)",
    ("cli.py", "idea_spec_link_cmd"): "JSON emitter (--json)",
    ("cli.py", "sheet_plan_cmd"): "JSON-only by contract (SPEC-0125)",
    ("cli.py", "sheet_record_cmd"): "JSON-only by contract (SPEC-0125)",
    ("cli.py", "_print_completion"): "shell script for eval",
    ("agentic/cli_projects.py", "projects_config_cmd"): "JSON emitter (--json)",
    ("agentic/cli_mailbox.py", "_reexec"): "follower event line (code_changed, plain/JSON) read "
                                           "by the session's Monitor when execv fails (SPEC-0792)",
    ("agentic/cli_conduct.py", "_reexec"): "follower event line (code_changed, plain/JSON) read "
                                           "by the session's Monitor when execv fails (SPEC-0881)",
    ("agentic/cli_queue.py", "on_tick"): "queue run --json-lines stream",
    ("agentic/cli_campaign.py", "campaign_prompt"): "raw prompt meant to be piped",
    ("agentic/cli_campaign.py", "campaign_export"): "--stdout table for piping (SPEC-0236)",
    ("agentic/cli_worker.py", "worker_info"): "worker info: plain/JSON for ssh callers (SPEC-0336)",
    ("agentic/cli_worker.py", "worker_have"): "worker have: one sha per line for ssh callers (SPEC-0336)",
    ("agentic/cli_worker.py", "worker_gc"): "worker gc: JSON summary for ssh callers (SPEC-0336)",
    ("agentic/worker.py", "_gate_job_local"): "stderr diagnostic; stdout is the job frame protocol (SPEC-0336, SPEC-0503)",
    ("agentic/executors.py", "for_job"): "stderr diagnostic on the worker host, outside the frame protocol (SPEC-0503)",
    ("agentic/worker.py", "_fail"): "stderr diagnostic outside the frame protocol (SPEC-0336)",
    ("agentic/worker.py", "_write_fd"): "stderr diagnostic: a stalled frame stdout (SPEC-0336)",
    ("agentic/worker.py", "_start_gc"): "stderr diagnostic: the finish gc did not start (SPEC-0336)",
    ("agentic/worker.py", "make_room"): "stderr diagnostic: the gc before a claim failed; stdout is the frame protocol (SPEC-0833)",
    ("agentic/worker.py", "ssh_command"): "forced-command refusal on stderr (SPEC-0336)",
    ("agentic/cli_worker.py", "worker_jobs"): "worker jobs: plain/JSON listing for ssh callers (SPEC-0340)",
    ("agentic/cli_worker.py", "worker_claude_check"): "worker claude-check: one JSON line for ssh callers (SPEC-0344)",
    ("agentic/cli_worker.py", "worker_cursor_check"): "worker cursor-check: one JSON line for ssh callers (SPEC-0436)",
    ("agentic/cli_worker.py", "worker_pi_check"): "worker pi-check: one JSON line for ssh callers (SPEC-0465)",
    ("agentic/cli_worker.py", "worker_slurm_check"): "worker slurm-check: one JSON line (or a plain list) for ssh callers (SPEC-0510)",
    ("agentic/executor_slurm.py", "start"): "stderr diagnostic on the worker host: a clamped/dropped Slurm request (SPEC-0510)",
    ("agentic/executor_slurm.py", "cancel"): "stderr diagnostic on the worker host: scancel failed (SPEC-0510)",
    ("agentic/executor_slurm.py", "state"): "stderr diagnostic on the worker host: Slurm unavailable (SPEC-0510)",
    ("agentic/executor_slurm.py", "_pending"): "stderr diagnostic on the worker host (SPEC-0510)",
    ("agentic/executor_slurm.py", "_backstop"): "stderr diagnostic on the worker host (SPEC-0510)",
    ("agentic/gates.py", "_spawned"): "stderr diagnostic: a failed gate spawn hook (SPEC-0831)",
    ("agentic/worker_job.py", "_acct_extra"): "stderr diagnostic outside the frame protocol (SPEC-0514)",
    ("agentic/remote_gates.py", "accounting"): "stderr diagnostic of a best-effort merge (SPEC-0514)",
    ("agentic/cli_worker.py", "worker_slurm_jobs"): "machine JSON on stdout for the coordinator over SSH (SPEC-0512)",
    ("agentic/cli_worker.py", "worker_slurm_ctl"): "machine JSON on stdout for the coordinator over SSH (SPEC-0512)",
    ("agentic/worker_host_config.py", "_emit"): "one JSON line for the coordinator over SSH (SPEC-0538)",
    ("agentic/executor_slurm.py", "_sbatch"): "stderr warning when a class partition/QOS falls back (SPEC-0511)",
    ("agentic/worker_job.py", "on_term"): "stderr diagnostic from the Slurm job process (SPEC-0510)",
    ("agentic/worker_job.py", "reap"): "stderr diagnostic outside the frame protocol (SPEC-0340)",
    ("agentic/worker_job.py", "_unclaim"): "stderr diagnostic outside the frame protocol (SPEC-0340)",
    ("agentic/worker_job.py", "submit"): "stderr diagnostic outside the frame protocol (SPEC-0340)",
    ("agentic/worker_job.py", "cancel"): "stderr diagnostic: a gate-job is not cancelled here (SPEC-0340)",
    ("agentic/worker_job.py", "_watch"): "stderr diagnostic from the job process (SPEC-0340)",
    ("agentic/worker_job.py", "run_job"): "stderr diagnostic from the job process (SPEC-0340)",
    ("agentic/worker_job.py", "main"): "stderr diagnostic from the job process entry point (SPEC-0340)",
    ("agentic/cli_herdr.py", "herdr_watch"): "one-line no-op notice for the herdr pane/hook, outside the TTY render path (SPEC-0361)",
    ("agentic/cli_herdr.py", "parent_gone"): "one line into herdr_watch.log: the auto-started watcher's stdout is its log file (SPEC-0365)",
    ("agentic/herdr_watch.py", "_guard"): "stderr diagnostic from the herdr watch loop, outside the TTY render path (SPEC-0361/0363)",
    ("agentic/campaign_export.py", "export_tables"): "stderr diagnostic: conductor columns skipped; keeps the exported table on stdout clean",
    ("agentic/cli_conductor.py", "conductor_guard"): "PreToolUse hook JSON decision for the harness, not human output",
    ("agentic/cli_gate.py", "gate_logs"): "gate logs: verbatim log text for piping; Rich markup would mangle it",
    ("agentic/gate_agent_tests.py", "report"): "SPEC-0798: plain status and verbatim log lines for the calling agent, with the run-it-here line it acts on; Rich would mangle logs",
    ("agentic/gate_agent_tests.py", "follow"): "SPEC-0798: plain status and verbatim log lines for the calling agent: the `--attach` line to run next",
    ("agentic/gate_agent_tests.py", "_refuse"): "SPEC-0798: plain status and verbatim log lines for the calling agent: the refusal and the run-it-here line",
    ("agentic/gate_agent_tests.py", "run"): "SPEC-0798: plain status and verbatim log lines for the calling agent: the job id and `--attach` line",
    ("agentic/worker.py", "_run"): "stderr diagnostic: the disk watch failed; stdout is the frame protocol (SPEC-0336)",
    ("agentic/worker_update.py", "_stderr"): "stderr diagnostic to the ssh caller, outside the render path",
    ("agentic/cli_worker.py", "serve_cmd"): "daemon startup line on stderr (the server's log), not a TTY render (SPEC-0334)",
    ("agentic/cli_worker.py", "_serve_dashboard"): "daemon startup line on stderr (the server's log), not a TTY render (SPEC-0414)",
    ("agentic/cli_worker.py", "on_change"): "daemon code_changed line on stderr (the server's journal), not a TTY render (SPEC-0404)",
    ("agentic/cli_worker.py", "log"): "daemon tailnet listener state lines on stderr (the server's journal), not a TTY render (SPEC-0432)",
    ("agentic/cli_dashboard.py", "snapshot_cmd"): "dashboard snapshot: plain text/JSON for scripts and ssh callers (SPEC-0401)",
    ("agentic/cli_dashboard.py", "ntfy_server_script_cmd"): "the server setup script, byte for byte, redirected into a file (SPEC-0848)",
    ("agentic/dashboard/stream.py", "_log_error"): "server daemon log line on stderr (the snapshotter error, rate-limited), not a TTY render (SPEC-0402)",
    ("agentic/cli_queue.py", "queue_install"): "unit text and shell commands printed verbatim (--dry-run), no rich markup (SPEC-0483)",
    ("agentic/cli_queue.py", "queue_uninstall"): "shell commands printed verbatim (SPEC-0483)",
    ("agentic/cli_queue.py", "queue_unit_failed"): "one plain line for the systemd journal (SPEC-0483)",
    ("agentic/cli_dashboard.py", "install_cmd"): "unit text and shell commands printed verbatim (--dry-run), no rich markup (SPEC-0427)",
    ("agentic/cli_dashboard.py", "uninstall_cmd"): "shell commands printed verbatim (SPEC-0427)",
    ("agentic/cli_dashboard.py", "_sh"): "echoes the systemctl command and its output verbatim (SPEC-0427)",
    ("agentic/cli_dashboard.py", "_print_status"): "dashboard status: plain text for scripts and ssh callers (SPEC-0427)",
    ("agentic/cli_dashboard.py", "status_cmd"): "JSON emitter (--json) (SPEC-0427)",
    ("agentic/cli_data.py", "data_usage_cmd"): "nw data usage --json: machine-readable JSON document (SPEC-0580)",
    ("agentic/cli_attachments.py", "attachments_list_cmd"): "JSON emitter: nw.attachment.list.v1, always JSON (SPEC-0994)",
    ("agentic/cli_hosts.py", "hosts_add"): "prints the bare enrol blob on stdout for piping to `nw hosts enrol` (SPEC-0529)",
    ("agentic/cli_hosts.py", "hosts_list"): "tab-separated host lines for scripts (SPEC-0529)",
    ("agentic/cli_hosts.py", "hosts_rm"): "one-line unenrol reminder for scripts (SPEC-0529)",
    ("agentic/cli_hosts.py", "hosts_check"): "plain reachability and overlap lines for scripts (SPEC-0529)",
    ("agentic/cli_ordering.py", "_dump_json"): "JSON emitter (--json) (SPEC-0741)",
    ("agentic/cli_suggest.py", "queue_suggest"): "JSON emitter (--json) (SPEC-0829)",
    ("agentic/cli_summaries.py", "_dump_json"): "JSON emitter (--json) (SPEC-0906)",
    ("agentic/dep_cache.py", "_say"): "plain step-log lines on the worker, including the `nw-dep-cache:` status line that `nw gate test` parses (SPEC-0804)",
    ("agentic/git_guard.py", "_deny"): "PreToolUse hook decision: JSON on stdout for Claude Code, a light script that must not import rich (SPEC-0550)",
    ("agentic/chat_question_guard.py", "main"): "Stop hook decision: JSON on stdout for Claude Code, a light script that must not import rich (SPEC-0828)",
    ("skill_note.py", "changed"): "SPEC-0830: the one exact notice line on stderr; Rich would wrap "
                                  "it, and the module may not import rich",
    ("skill_note.py", "main"): "SPEC-0830: Cursor's hook answer, JSON on stdout",
}


def _is_raw_write(call: ast.Call) -> bool:
    f = call.func
    if isinstance(f, ast.Name) and f.id == "print":
        return True
    if isinstance(f, ast.Attribute):
        if f.attr == "echo" and isinstance(f.value, ast.Name) and f.value.id == "click":
            return True
        if (f.attr == "write" and isinstance(f.value, ast.Attribute)
                and f.value.attr in ("stdout", "stderr")
                and isinstance(f.value.value, ast.Name) and f.value.value.id == "sys"):
            return True
    return False


def raw_writes(path: Path, rel: str):
    """Yield (rel, innermost function, lineno) for each raw write in one module."""
    tree = ast.parse(path.read_text(encoding="utf-8"))

    def walk(node, func):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield from walk(child, child.name)
            else:
                if isinstance(child, ast.Call) and _is_raw_write(child):
                    yield rel, func, child.lineno
                yield from walk(child, func)

    yield from walk(tree, "<module>")


@pytest.mark.integration
def test_no_unlisted_raw_writes():
    bad = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        for rel_, func, line in raw_writes(path, rel):
            if (rel_, func) not in ALLOWED:
                bad.append(f"src/nightwright/{rel_}:{line} in {func}()")
    assert not bad, ("raw output outside the allowlist — print through nightwright.console / "
                     "nightwright.render (warn, print_code, …) or, for a machine path, add it to "
                     "ALLOWED with a reason:\n  " + "\n  ".join(bad))


def test_allowlist_has_no_stale_entries():
    seen = set()
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        seen.update((r, f) for r, f, _ in raw_writes(path, rel))
    assert not set(ALLOWED) - seen, set(ALLOWED) - seen


def test_guard_catches_a_bare_print(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("import sys\ndef f():\n    print('hi')\n    sys.stderr.write('x')\n")
    assert [(f, line) for _, f, line in raw_writes(p, "m.py")] == [("f", 3), ("f", 4)]
