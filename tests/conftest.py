"""Shared fixtures."""
import json
import os
import re
import shlex
import subprocess
import sys

import pytest


def pytest_configure(config):
    """SPEC-0409: the TUI runtime budget. Registered here rather than via `pytest_plugins`, which
    pytest rejects in a non-top-level conftest; a run that already loaded it with `-p tui_budget`
    is left alone."""
    if not config.pluginmanager.has_plugin("tui_budget"):
        import tui_budget
        config.pluginmanager.register(tui_budget, "tui_budget")
    # SPEC-0988: where a `-m integration` run's time went; the controller gets every worker's reports
    if config.option.markexpr.strip() == "integration" and not hasattr(config, "workerinput"):
        import timing_summary
        config.pluginmanager.register(timing_summary.TimingSummary(), "timing_summary")


def pytest_ignore_collect(collection_path, config):
    """SPEC-0984: a run of `-m integration` does not import files that hold no integration test."""
    import collect_filter
    return collect_filter.ignores(collection_path, config.option.markexpr)


class CodeRepo:
    """A throwaway git repo shaped like a nightwright checkout (SPEC-0231 follower code watch)."""

    def __init__(self, root):
        self.root = root
        self._git("init", "-q")
        self._git("config", "user.email", "t@example.com")
        self._git("config", "user.name", "t")
        self.commit({"src/nightwright/x.py": "x = 1\n", "skills/nw-conduct/SKILL.md": "a\n",
                     "docs/a.md": "a\n"})

    def _git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, files):
        for rel, text in files.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "c")
        return self.head()

    def head(self):
        return self._git("rev-parse", "HEAD")


@pytest.fixture
def code_repo(tmp_path):
    root = tmp_path / "wtcode"
    root.mkdir()
    return CodeRepo(root)


@pytest.fixture(autouse=True)
def _org_task_cache_dir(monkeypatch, tmp_path_factory):
    """SPEC-0652: `load_tasks` caches parsed files under the cache dir. No test (or subprocess of
    one) may read or write the user's cache."""
    monkeypatch.setenv("NW_ORG_CACHE_DIR", str(tmp_path_factory.mktemp("org-tasks")))
    monkeypatch.setenv("NW_CACHE_DIR", str(tmp_path_factory.mktemp("nw-cache")))     # SPEC-0695
    yield
    from nightwright import fileindex
    fileindex.use(None)                             # SPEC-0700: loading a config turned it on


@pytest.fixture(autouse=True)
def _git_guard_installed(monkeypatch, tmp_path_factory):
    """SPEC-0550: `conductor-launch` refuses a claude conductor without the git-guard hook entry
    in `~/.claude/settings.json` and the `nw-conductor-git-guard` script on PATH. No test may read
    the real settings file or depend on the host's PATH, so every test starts with a tmp settings
    file that already has the entry and a fake executable; the tests of the check override both."""
    from nightwright import agent_permissions as AP
    path = tmp_path_factory.mktemp("claude-home") / "settings.json"
    path.write_text(json.dumps({"hooks": {"PreToolUse": [AP.GIT_GUARD_ENTRY]}}))
    monkeypatch.setattr(AP, "default_settings_path", lambda: path)
    monkeypatch.setattr(AP, "git_guard_executable",
                        lambda env=None: "/fake/bin/nw-conductor-git-guard")


@pytest.fixture(autouse=True)
def _project_colors_dir(monkeypatch, tmp_path_factory):
    """SPEC-0682: a project tag rendered without a config stores its color slot under the data
    dir. No test may write the user's."""
    from nightwright import worknames
    colors = str(tmp_path_factory.mktemp("project-colors"))
    monkeypatch.setattr(worknames, "_data_dir", lambda: colors)


@pytest.fixture(autouse=True)
def _queue_links_not_required(monkeypatch):
    """SPEC-0726: `nw queue add` refuses a new spec or idea without its links. Fixtures are dated
    "today", so put the rule out of reach; `tests/test_queue_add_links.py` sets the real day back."""
    from nightwright import spec_links
    monkeypatch.setattr(spec_links, "LINKS_REQUIRED_FROM", "9999-12-31")


@pytest.fixture(autouse=True)
def _pi_answers_forgotten():
    """SPEC-0891: the model check's answers are process-wide; a fault one test's run reports
    must not hold a later test's gate."""
    ask = sys.modules.get("nightwright.agentic.pi_ask")
    if ask is not None:
        ask.reset()


@pytest.fixture(autouse=True)
def _gates_not_stopping():
    """IDEA-1727: `gates.terminate_all()` stops every later gate of the process until `reset()`. A
    test that leaves it set would fail each later test on its xdist worker that runs a gate."""
    gates = sys.modules.get("nightwright.agentic.gates")
    if gates is not None:
        gates.reset()


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch):
    """Hermetic commits: many tests build throwaway repos and `git commit` in them. A sandbox with
    no global user.name/user.email (the queue's gate runner) would exit 128, so give every test an
    identity through the environment (tests that need a different one set their own)."""
    for k, v in (("GIT_AUTHOR_NAME", "nightwright test"), ("GIT_AUTHOR_EMAIL", "nightwright@test"),
                 ("GIT_COMMITTER_NAME", "nightwright test"),
                 ("GIT_COMMITTER_EMAIL", "nightwright@test")):
        monkeypatch.setenv(k, v)


@pytest.fixture(autouse=True)
def _no_persona_run(monkeypatch):
    """SPEC-0272: pytest run by a campaign agent inherits NW_PERSONA_RUN=1; behave as on a
    human shell. Tests that exercise the guard opt in with monkeypatch.setenv. Likewise
    SPEC-0291's NW_RUNNER_LOG, should pytest run under a detached runner."""
    monkeypatch.delenv("NW_PERSONA_RUN", raising=False)
    monkeypatch.delenv("NW_RUNNER_LOG", raising=False)
    # SPEC-0425: `nw campaign note` attributes from these; a test sets the ones it needs
    # SPEC-0863: any of these makes an agent session, and NW_EVENT_SCOPE widens its scope
    for k in ("NW_PERSONA", "NW_MAILBOX_ADDR", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID",
              "CURSOR_CONVERSATION_ID", "PI_SESSION_ID", "CURSOR_AGENT", "NW_CAMPAIGN",
              "NW_RUN_ID", "NW_EVENT_SCOPE"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture(autouse=True)
def _no_runner_unit(monkeypatch, tmp_path_factory):
    """SPEC-0483: a host with nw-runner.service installed must not make `nw queue run`,
    `--detach`, `stop` or `restart` delegate to the human's systemd in tests: the unit dir is an
    empty temp dir unless a test installs a unit there, and no test runs as the unit."""
    monkeypatch.setenv("NW_SYSTEMD_USER_DIR", str(tmp_path_factory.mktemp("systemd-user")))
    monkeypatch.delenv("NW_RUNNER_UNIT", raising=False)
    from nightwright.agentic import backend_preflight as BP, credentials as CR
    BP.reset_noted()
    CR.reset()


@pytest.fixture(autouse=True)
def _no_tick_scout(monkeypatch):
    """SPEC-0823: the order scout's `auto` is on by default, so a tick of any test's queue loop
    would start a call in a daemon thread that can outlive the test. A test module that needs the
    tick's call overrides this fixture with one of the same name that does nothing."""
    from nightwright.agentic import ordering_scout
    monkeypatch.setattr(ordering_scout, "start", lambda *a, **kw: None)


@pytest.fixture(autouse=True)
def _no_local_memory_scope(monkeypatch):
    """SPEC-0721: no test starts its gates in scopes of the human's systemd user manager; the
    tests of the limit turn it on."""
    monkeypatch.setenv("NW_LOCAL_MEMORY_OFF", "1")


@pytest.fixture(autouse=True)
def _no_idle_sampler(monkeypatch):
    """SPEC-0907: no test's job leaves a sampler running after it; the tests of the sampler
    unset this."""
    monkeypatch.setenv("NW_IDLE_SAMPLES", "0")


@pytest.fixture(autouse=True)
def _no_crontab(monkeypatch):
    """SPEC-0963: no test reads or writes a real crontab; the tests of the restart line name a
    stand-in."""
    monkeypatch.setenv("NW_CRONTAB", "")


@pytest.fixture(autouse=True)
def _nobody_lingers(monkeypatch):
    """SPEC-0969: no test's job writes a boot unit unless the test names a linger directory."""
    monkeypatch.setenv("NW_LINGER_DIR", "")


@pytest.fixture(autouse=True)
def _no_background_scout(monkeypatch):
    """SPEC-0824: `scout.auto` is on by default, so a tick of a runner in this process would start
    a model call in a thread nobody waits for, which outlives its test.
    `test_order_scout_integration.py` overrides this to run the real `start`."""
    from nightwright.agentic import ordering_scout
    monkeypatch.setattr(ordering_scout, "start", lambda cfg, facts: None)


@pytest.fixture(autouse=True)
def _no_ambient_herdr_env(monkeypatch):
    """SPEC-0365: pytest run from a herdr pane inherits HERDR_*; a conductor follower under test
    would then auto-start a real `nw herdr watch` against the human's herdr. Tests that want a
    herdr env set it themselves (the contract tests read their socket from a capture taken at
    import)."""
    import os
    for k in [k for k in os.environ if k.startswith("HERDR_")]:
        monkeypatch.delenv(k)


_SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh"})
_WRAPPERS = frozenset({"env", "exec", "command", "nohup", "nice", "setsid", "sudo", "time",
                       "timeout", "stdbuf"})
_WRAPPER_FLAGS_WITH_ARG = frozenset({"-s", "-k", "-n", "-u", "-g", "-i", "-o", "-e"})
_SHELL_KEYWORDS = frozenset({"then", "do", "else", "{", "!"})
_SEP_CHARS = frozenset(";&|()\n")
_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_DURATION = re.compile(r"\d+(\.\d+)?[smhd]?\Z")
_SHELL_C_FLAG = re.compile(r"-[A-Za-z]*c[A-Za-z]*\Z")


def _as_text(x):
    if isinstance(x, (bytes, bytearray)):
        return os.fsdecode(bytes(x))
    if isinstance(x, os.PathLike):
        return os.fsdecode(os.fspath(x))
    return str(x)


def _shell_words(line):
    """Words of a shell command line; unquoted `;&|()` and newlines come out as separators."""
    lex = shlex.shlex(line, posix=True, punctuation_chars=";&|()\n<>")
    lex.whitespace_split = True
    lex.whitespace = " \t\r"
    try:
        return list(lex)
    except ValueError:  # unbalanced quote
        return re.sub(r"([;&|()\n])", r" \1 ", line).split()


def _simple_is_notify_send(words, depth):
    """Is the simple command `words` (after env assignments and wrappers) `notify-send`, or a
    shell whose `-c` script is?"""
    i, n = 0, len(words)
    while i < n:
        w = words[i]
        base = os.path.basename(w)
        if _ASSIGN.match(w) or w in _SHELL_KEYWORDS:
            i += 1
        elif base in _WRAPPERS:
            i += 1
            while i < n:
                if words[i] in _WRAPPER_FLAGS_WITH_ARG and base != "env":
                    i += 2
                elif words[i].startswith("-") or _DURATION.match(words[i]):
                    i += 1
                else:
                    break
        else:
            break
    if i >= n:
        return False
    cmd = os.path.basename(words[i])
    if cmd == "notify-send":
        return True
    if cmd in _SHELLS and depth > 0:
        for j in range(i + 1, n - 1):
            if _SHELL_C_FLAG.match(words[j]):
                return _line_is_notify_send(words[j + 1], depth - 1)
    return False


def _line_is_notify_send(line, depth):
    cmds, cur = [], []
    for tok in _shell_words(line):
        if set(tok) <= _SEP_CHARS:
            cmds.append(cur)
            cur = []
        else:
            cur.append(tok)
    cmds.append(cur)
    return any(_simple_is_notify_send(c, depth) for c in cmds)


def _is_notify_send(cmd, depth=3):
    """SPEC-0499/0589: would this `Popen` argv exec `notify-send`? Decodes `bytes`/`PathLike`,
    treats a `str` as a shell command line, and looks through shell wrappers (`sh -c`, `env`,
    `&&`) to the command they run. A small command-position scan, not a shell interpreter."""
    if isinstance(cmd, (list, tuple)):
        return _simple_is_notify_send([_as_text(x) for x in cmd], depth)
    if isinstance(cmd, (str, bytes, bytearray)):
        return _line_is_notify_send(_as_text(cmd), depth)
    if isinstance(cmd, os.PathLike):
        return os.path.basename(_as_text(cmd)) == "notify-send"
    return False


@pytest.fixture(autouse=True)
def _no_desktop_notify(monkeypatch):
    """SPEC-0499: default `notify=auto` must not spawn the session's `notify-send`; any test that
    still reaches `notify-send` through subprocess fails before the process starts."""
    from nightwright.agentic import escalations as ESC

    class _Done:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(ESC, "_run_notify", lambda argv: _Done())

    _real_init = subprocess.Popen.__init__

    def _guarded_init(self, args, *a, **kw):
        # Sets no instance state before raising: `Popen._child_created` is a class attribute,
        # so the half-built object's `__del__` returns at once (SPEC-0589).
        if _is_notify_send(args):
            raise AssertionError(f"notify-send blocked in tests: {args!r}")
        _real_init(self, args, *a, **kw)

    # One class-level patch covers `run`/`call`/`check_output`, every subclass (`gates._MeteredPopen`)
    # and every `popen=subprocess.Popen` default bound at import (SPEC-0589).
    monkeypatch.setattr(subprocess.Popen, "__init__", _guarded_init)


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch):
    """Tests build throwaway repos and `git commit` in them; a host with no global
    user.name/user.email (the remote gate worker) would fail with "Author identity unknown"
    (exit 128). Give every test the same identity as test_agentic_e2e's ENV. Global config
    itself is left alone: other tests may rely on it."""
    for k, v in (("GIT_AUTHOR_NAME", "nightwright test"), ("GIT_AUTHOR_EMAIL", "nightwright@test"),
                 ("GIT_COMMITTER_NAME", "nightwright test"),
                 ("GIT_COMMITTER_EMAIL", "nightwright@test")):
        monkeypatch.setenv(k, v)


@pytest.fixture(autouse=True)
def _cost_policy_off(monkeypatch):
    """SPEC-0422: the cost-cap policy ships on, but the tests written before it assert today's
    pessimistic cap checks and `cost_cap` parks (AC4). Every test starts with the policy's
    default off; tests of the policy opt in with the `cost_policy_on` fixture (or set
    `agentic.cost_cap_policy.enabled: true` in their config)."""
    from nightwright.agentic import cost_policy as CP
    monkeypatch.setitem(CP.DEFAULTS, "enabled", False)


@pytest.fixture
def cost_policy_on(monkeypatch):
    """SPEC-0422: the shipped default (the policy on)."""
    from nightwright.agentic import cost_policy as CP
    monkeypatch.setitem(CP.DEFAULTS, "enabled", True)


@pytest.fixture(autouse=True)
def _no_host_tmp_state(monkeypatch):
    """SPEC-0713: no test may depend on the host's disk quota, scan the real /tmp or mount over
    it. `test_private_tmp.py` and `test_tmp_quota.py` put the real functions back."""
    from nightwright.agentic import private_tmp, tmp_space
    monkeypatch.setattr(tmp_space, "_quota_block", lambda path: None)
    monkeypatch.setattr(tmp_space, "largest", lambda cfg, root: {})
    monkeypatch.setattr(private_tmp, "launch_info", lambda env: None)


@pytest.fixture(autouse=True)
def _no_background_order_scout(monkeypatch):
    """SPEC-0825: a runner tick starts the order scout in a daemon thread that nothing waits for.
    It outlives its test and fails later tests on the same xdist worker, so no test starts one.
    `test_order_scout_integration.py` overrides this and keeps the real function."""
    from nightwright.agentic import ordering_scout
    monkeypatch.setattr(ordering_scout, "start", lambda cfg, facts: None)


@pytest.fixture(autouse=True)
def _no_background_work_suggestions(monkeypatch):
    """SPEC-0870: a snapshot build or watermark starts a daemon thread that reads the backlog. It
    would be counted by the build-cost tests and can outlive its test, so no test starts one.
    `test_dashboard_work_suggestions.py` overrides this and keeps the real function."""
    from nightwright.agentic.dashboard import work_suggestions
    monkeypatch.setattr(work_suggestions, "_start", lambda cfg, held: None)


@pytest.fixture(autouse=True)
def _no_background_item_summaries(monkeypatch):
    """SPEC-0961: a runner tick starts the item summaries in a daemon thread that nothing waits
    for, so no test starts one. `test_item_summaries.py` overrides this and keeps the real
    function."""
    from nightwright.agentic import item_summaries
    monkeypatch.setattr(item_summaries, "on_tick", lambda cfg, pool, draining=False: None)


@pytest.fixture(autouse=True)
def _own_ssh_dirs_removed(monkeypatch):
    """SPEC-0713: a data dir with a long path puts its ssh control folder in the real /tmp
    (`nw-ssh-<uid>-<hash>`). Remove the ones this test created, and only those."""
    import shutil
    from nightwright.agentic import workers
    made, real = [], workers.ensure_ssh_dir

    def ensure(cfg, extra=0):
        want = workers.ssh_dir(cfg, extra)
        new = want is not None and want == workers.tmp_ssh_dir(cfg) and not os.path.lexists(want)
        d = real(cfg, extra)
        if new:
            made.append(d)
        return d
    monkeypatch.setattr(workers, "ensure_ssh_dir", ensure)
    yield
    for d in made:
        if not d.is_symlink():
            shutil.rmtree(d, ignore_errors=True)
