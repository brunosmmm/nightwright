"""`nw worker` (SPEC-0336): the commands a remote gate worker answers over SSH. The logic is in
`worker.py`; `nw worker ssh-command` is the forced command that reaches only these."""
from __future__ import annotations

import json
import sys

import click

from . import cli_constants as K
from ..report import _dump_json
from . import worker as W
from . import worker_job as WJ
from . import worker_update as WU


@click.group("worker")
def worker_group():
    """Remote gate worker (SPEC-0336): run gate jobs sent over SSH.

    Runs on the worker host. The coordinator's registry is `nw workers` (SPEC-0337).

    \b
    nw worker info --json              protocol, version, tools, free space
    nw worker have --repo KEY SHA...   which commits the object cache holds
    nw worker gate-job                 one job, run here (`local` executor; not over SSH)
    nw worker submit                   the same job, detached: prints `accepted` and exits
    nw worker attach JOB --from N      follow a submitted job's frames after N
    nw worker poll JOB --from N        the frames after N once, plus a status line
    nw worker cancel JOB               stop a submitted job
    nw worker jobs --json              the jobs on this worker and their states
    nw worker gc --keep-days 2         age out job dirs and cached objects
    nw worker update [--force]         install the wheel on stdin (SPEC-0369)
    nw worker config-set get           allowlisted host config.yaml keys (SPEC-0538)
    nw worker config-set get executor
    nw worker config-set set executor local
    nw worker config-set set executor slurm
    nw worker idle-off                 end this box's idle sampling (SPEC-0963)
    nw worker slurm-check [--json]     can this user run Slurm jobs (SPEC-0510)
    nw worker slurm-jobs --json        this worker's live nw Slurm jobs (SPEC-0512)
    nw worker slurm-ctl VERB JOB [ARG] hold|release|top|requeue|cancel|nice|class
    nw worker ssh-command              the forced command for the worker's SSH key
    """


@worker_group.command("info")
@click.option("--json", "as_json", is_flag=True, help="emit nw.worker.info.v1 JSON")
@click.pass_obj
def worker_info(cfg, as_json):
    """What this worker runs: protocol, nightwright version, git, uv, free space."""
    rec = W.info(cfg)
    if as_json:
        _dump_json(rec)
        return
    for k, v in rec.items():
        click.echo(f"{k}: {v}")


@worker_group.command("claude-check")
@click.option("--auth", is_flag=True, help="also run a 1-token `claude -p` auth probe (costs money)")
@click.pass_obj
def worker_claude_check(cfg, auth):
    """SPEC-0344: whether this worker's `claude` works (and, with --auth, is logged in): one
    nw.worker.claude_check.v1 JSON line; exit 1 when it fails."""
    rec = W.claude_check(auth)
    click.echo(json.dumps(rec))
    if not rec["ok"]:
        raise SystemExit(1)


@worker_group.command("cursor-check")
@click.pass_obj
def worker_cursor_check(cfg):
    """SPEC-0436: whether this worker's `cursor-agent` works and is logged in: one
    nw.worker.cursor_check.v1 JSON line; exit 1 when it fails. Not a paid `-p`."""
    rec = W.cursor_check()
    click.echo(json.dumps(rec))
    if not rec["ok"]:
        raise SystemExit(1)


@worker_group.command("config-set", context_settings={"ignore_unknown_options": True})
@click.argument("argv", nargs=-1)
@click.pass_obj
def worker_config_set(cfg, argv):
    """SPEC-0538: read or write allowlisted keys in this host's config.yaml (one JSON line).
    `get [executor]`; `set executor local|slurm`. Exit 2 refuses; exit 3 leaves the file."""
    from . import worker_host_config as WHC
    raise SystemExit(WHC.run(list(argv), cfg))


@worker_group.command("slurm-check")
@click.option("--json", "as_json", is_flag=True, help="emit one nw.worker.slurm_check.v1 line")
@click.pass_obj
def worker_slurm_check(cfg, as_json):
    """SPEC-0510: whether this user can run Slurm jobs here: version, node, config, and two
    small test jobs (2 cpus + 1 GiB seen inside the cgroup; a 200 MiB job allocating 600 MiB
    ends OUT_OF_MEMORY). Exit 1 when a check fails. Submits real jobs (a minute or two)."""
    from . import executor_slurm as ES
    rec = ES.slurm_check(cfg)
    if as_json:
        click.echo(json.dumps(rec))
    else:
        for c in rec["checks"]:
            click.echo(f"{'ok  ' if c['ok'] else 'FAIL'} {c['name']}: {c['detail']}")
    if not rec["ok"]:
        raise SystemExit(1)


@worker_group.command("slurm-jobs")
@click.option("--json", "as_json", is_flag=True, help="emit one nw.worker.slurm_jobs.v1 line")
@click.pass_obj
def worker_slurm_jobs(cfg, as_json):
    """SPEC-0512: this worker's pending and running nw jobs in Slurm (this user's, named by an
    nw job id of this worker). Exit 1 when the executor is not slurm, 3 when Slurm cannot be
    asked."""
    from . import slurm_govern as SG
    rc, rec = SG.listing(cfg)
    if as_json:
        click.echo(SG.dumps(rec))
    elif not rec["ok"]:
        click.echo(f"error: {rec['error']}", err=True)
    else:
        for r in rec["jobs"]:
            click.echo(f"{r['job_id']} {r['class'] or '-'} {r['state']} ({r['reason'] or '-'}) "
                       f"slurm {r['slurm_job_id']}")
    raise SystemExit(rc)


@worker_group.command("slurm-ctl")
@click.argument("verb", type=click.Choice(["hold", "release", "top", "requeue", "cancel",
                                           "nice", "class"]))
@click.argument("job")
@click.argument("arg", required=False)
@click.pass_obj
def worker_slurm_ctl(cfg, verb, job, arg):
    """SPEC-0512: act on one of this worker's nw Slurm jobs (an nw job id or a Slurm id):
    `hold|release|top|requeue|cancel JOB`, `nice JOB 0..10000`, `class JOB CLASS`. One
    nw.worker.slurm_ctl.v1 line; exit 1 refused (not an nw job, bad argument, executor not
    slurm), 3 Slurm refused."""
    from . import slurm_govern as SG
    if verb == "nice":
        try:
            arg = int(arg)
        except (TypeError, ValueError):
            arg = None
    elif verb in SG.JOB_VERBS and arg is not None:
        raise click.UsageError(f"{verb} takes no argument")
    rc, rec = SG.control(cfg, verb, job, arg)
    click.echo(SG.dumps(rec))
    raise SystemExit(rc)


@worker_group.command("pi-check")
@click.pass_obj
def worker_pi_check(cfg):
    """SPEC-0465: Pi package import and map provider credentials: one JSON line.
    Optional stdin JSON `{"providers":["anthropic",...]}` from the coordinator."""
    import sys

    providers = None
    if not sys.stdin.isatty():
        raw = sys.stdin.read()
        if raw.strip():
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                rec = {"schema": W.PI_CHECK_SCHEMA, "ok": False, "missing": [],
                       "error": "invalid stdin JSON"}
                click.echo(json.dumps(rec))
                raise SystemExit(1)
            if not isinstance(payload, dict):
                rec = {"schema": W.PI_CHECK_SCHEMA, "ok": False, "missing": [],
                       "error": "stdin JSON must be an object with a non-empty providers array"}
                click.echo(json.dumps(rec))
                raise SystemExit(1)
            raw_providers = payload.get("providers")
            if not isinstance(raw_providers, list) or not raw_providers:
                rec = {"schema": W.PI_CHECK_SCHEMA, "ok": False, "missing": [],
                       "error": "stdin JSON must be an object with a non-empty providers array"}
                click.echo(json.dumps(rec))
                raise SystemExit(1)
            providers = [str(p) for p in raw_providers if p]
            if not providers:
                rec = {"schema": W.PI_CHECK_SCHEMA, "ok": False, "missing": [],
                       "error": "stdin JSON must be an object with a non-empty providers array"}
                click.echo(json.dumps(rec))
                raise SystemExit(1)
    rec = W.pi_check(cfg, providers=providers)
    click.echo(json.dumps(rec))
    if not rec["ok"]:
        raise SystemExit(1)


@worker_group.command("have")
@click.option("--repo", "repo", required=True, help="the repo_key of the object cache")
@click.argument("shas", nargs=-1, required=True)
@click.pass_obj
def worker_have(cfg, repo, shas):
    """Print the given shas whose commit is in the repo's object cache, one per line."""
    try:
        present = W.have(cfg, repo, list(shas))
    except ValueError as e:
        raise click.UsageError(str(e))
    for sha in present:
        click.echo(sha)


@worker_group.command("gate-job")
@click.pass_obj
def worker_gate_job(cfg):
    """Run one gate job: a nw.job.v1 header line and bundle on stdin, nw.job.frame.v1 frames
    on stdout. Exit 0 after `done`, 3 after `error`; EOF on stdin before `done` cancels.
    A local command for the `local` executor only (SPEC-0520): not reachable over SSH."""
    raise SystemExit(W.gate_job(cfg, sys.stdin.buffer, sys.stdout.buffer))


def _stream(fn, *args) -> None:
    """Run a frame-printing command; a dropped connection (closed stdout) or ^C just exits."""
    try:
        code = fn(*args)
    except BrokenPipeError:
        code = 1
    except KeyboardInterrupt:
        code = 130
    raise SystemExit(code)


@worker_group.command("submit")
@click.pass_obj
def worker_submit(cfg):
    """Submit one job (SPEC-0340): header + bundle on stdin as for gate-job. Starts a detached
    job process and prints `{type: status, state: accepted, n: 0}`. A resubmit with the same
    header prints the current state; a different header exits 3."""
    raise SystemExit(WJ.submit(cfg, sys.stdin.buffer, sys.stdout.buffer))


@worker_group.command("run-job", hidden=True)
@click.argument("jobdir", type=click.Path(file_okay=False))
def worker_run_job(jobdir):
    """SPEC-0503: run a claimed job dir's body (checkout, gates or persona run, frames,
    result.json) in this process. Started by the worker's executor on the host, never over SSH
    (not in the forced-command grammar). A rerun of the same dir is a new attempt
    (`NW_JOB_ATTEMPT`, else `job.json` `run_attempts` + 1) that starts from fresh scratch."""
    raise SystemExit(WJ.main([jobdir]))


@worker_group.command("attach")
@click.argument("job_id")
@click.option("--from", "after", type=click.IntRange(min=0), default=0, show_default=True,
              help="print the frames whose n is above this")
@click.pass_obj
def worker_attach(cfg, job_id, after):
    """Print a job's frames after --from and follow them, renewing its lease. Exit 0 after
    `done`, 3 after `error`, 4 when the job is lost. Never cancels the job."""
    _stream(WJ.attach, cfg, job_id, after, sys.stdout.buffer)


@worker_group.command("poll")
@click.argument("job_id")
@click.option("--from", "after", type=click.IntRange(min=0), default=0, show_default=True,
              help="print the frames whose n is above this")
@click.option("--renew", is_flag=True, help="renew the job lease")
@click.pass_obj
def worker_poll(cfg, job_id, after, renew):
    """Print a job's frames after --from once, then a `status` line (state, heartbeat age)."""
    _stream(WJ.poll, cfg, job_id, after, renew, sys.stdout.buffer)


@worker_group.command("cancel")
@click.argument("job_id")
@click.pass_obj
def worker_cancel(cfg, job_id):
    """Cancel a submitted job; a finished one is left as it is, a lost one is killed."""
    _stream(WJ.cancel, cfg, job_id, sys.stdout.buffer)


def _human_bytes(n) -> str:
    if not isinstance(n, int):
        return "?"
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024


@worker_group.command("jobs")
@click.option("--json", "as_json", is_flag=True, help="emit a JSON list")
@click.pass_obj
def worker_jobs(cfg, as_json):
    """The job dirs on this worker with their state and on-disk size (SPEC-0388)."""
    rows = WJ.jobs(cfg)
    if as_json:
        _dump_json(rows)
        return
    for r in rows:
        click.echo(f"{r['job_id']}\t{r['state']}\t{_human_bytes(r.get('size_bytes'))}")


@worker_group.command("gc")
@click.option("--keep-days", type=click.IntRange(min=0), default=K.WORKER_DEFAULT_KEEP_DAYS,
              show_default=True, help="keep job dirs and cached commits used this recently")
@click.pass_obj
def worker_gc(cfg, keep_days):
    """Delete old job dirs and `refs/nw/have/*` refs, then prune the caches' objects.
    Exits 1 when a repo's cache, or the reap of a lost job, failed (listed in `errors`);
    the rest still ran."""
    rec = W.gc(cfg, keep_days)
    click.echo(json.dumps(rec))
    if rec["errors"]:
        raise SystemExit(1)


@worker_group.command("update")
@click.option("--force", is_flag=True, help="install even while jobs are live (never kills one)")
@click.pass_obj
def worker_update(cfg, force):
    """SPEC-0369: install a wheel with `uv tool install --reinstall`, as this user, no sudo.
    stdin: one nw.worker.update.v1 JSON line, then `size` wheel bytes. stdout: one
    nw.worker.update.result.v1 JSON line. Exit 0 updated/unchanged, 3 failed, 5 busy (live
    jobs without --force, or another update running)."""
    raise SystemExit(WU.update(cfg, force, sys.stdin.buffer, sys.stdout.buffer))


@worker_group.command("idle-off")
@click.pass_obj
def worker_idle_off(cfg):
    """SPEC-0963: remove the `nightwright idle samples` crontab line and the boot unit
    (SPEC-0969), and end the idle sampler of this host; the rows stay. A later job puts them
    back."""
    from . import worker_samples as WS
    if not WS.idle_off(cfg):
        raise click.ClickException("could not end idle sampling: the crontab, the boot unit or "
                                   "the sampler's lock file could not be changed")


@worker_group.command("idle-on")
@click.pass_obj
def worker_idle_on(cfg):
    """SPEC-0972: start the idle sampler of this host when a job left its lock file and none
    runs; else nothing. The runner asks for this, so a restarted box is sampled without a job."""
    from . import worker_samples as WS
    WS.idle_on(cfg)


@worker_group.command("ssh-command")
def worker_ssh_command():
    """The SSH forced command: exec `nw worker
    <info|have|gc|submit|attach|poll|cancel|jobs|claude-check|cursor-check|update|
    slurm-check|slurm-jobs|slurm-ctl|config-set|idle-off|idle-on>` from SSH_ORIGINAL_COMMAND,
    refuse anything else (exit 2).

    Allowed `config-set` shapes: `config-set get`, `config-set get executor`,
    `config-set set executor local`, `config-set set executor slurm`."""
    raise SystemExit(W.ssh_command())


@click.command("serve")
@click.option("--federate", "federate", is_flag=True,
              help="serve the federation host API (SPEC-0529; default bind 127.0.0.1:8792)")
@click.option("--dashboard", "dashboard", is_flag=True,
              help="serve the dashboard and decisions inbox (SPEC-0400). Default bind "
                   "`auto:8791` (SPEC-0432): 127.0.0.1:8791 always (no login), plus this "
                   "host's tailnet address:8791 behind the tailscale whois identity gate "
                   "whenever Tailscale has one (re-checked every 15 s, bound and closed live; "
                   "a logged-out Tailscale is never an exit)")
@click.option("--bind", default=None, metavar="ADDR:PORT",
              help="--federate: loopback or a Tailscale address without TLS; --dashboard: "
                   "`auto[:PORT]` (the default: loopback + tailnet), a loopback address "
                   "(loopback only), or `tailscale[:PORT]` / one of this host's own tailnet "
                   "addresses (tailnet only; exits 3 when there is none)")
@click.option("--tls-cert", default=None, type=click.Path(exists=True, dir_okay=False))
@click.option("--tls-key", default=None, type=click.Path(exists=True, dir_okay=False))
@click.option("--code-root", default=None, hidden=True,       # SPEC-0404 (tests)
              type=click.Path(exists=True, file_okay=False),
              help="--dashboard: watch this checkout for code changes instead of nightwright's own")
@click.option("--no-code-watch", is_flag=True, hidden=True,
              help="--dashboard: do not exit 0 when nightwright's code changes")
@click.option("--tailnet-wait", "tailnet_wait", type=click.FloatRange(min=0), default=0,
              metavar="SECONDS",
              help="--dashboard with a tailnet-only bind: when there is no tailnet address "
                   "yet, retry for up to SECONDS before exiting 3 (SPEC-0427; a tailscale unit "
                   "passes 60). The default `auto` bind never needs it")
@click.pass_obj
def serve_cmd(cfg, dashboard, federate, bind, tls_cert, tls_key, code_root, no_code_watch,
              tailnet_wait):
    """Serve the federation host API (--federate, SPEC-0529) or the dashboard (--dashboard,
    SPEC-0400). Exactly one mode flag is required."""
    if dashboard == federate:
        raise click.UsageError("give exactly one of --dashboard and --federate")
    if federate and (code_root or no_code_watch or tailnet_wait):
        raise click.UsageError("--federate does not take --code-root, --no-code-watch, or "
                               "--tailnet-wait (they are --dashboard options)")
    if dashboard:
        return _serve_dashboard(cfg, bind, tls_cert, tls_key, code_root=code_root,
                                no_code_watch=no_code_watch, tailnet_wait=tailnet_wait)
    from . import federation as F
    from . import federation_host as FH
    p = F.federation_path(cfg)
    if not F.read_federation(cfg):
        raise click.ClickException(f"missing or invalid {p}")
    try:
        srv = FH.make_federate_server(cfg, bind or FH.DEFAULT_BIND, tls_cert=tls_cert,
                                      tls_key=tls_key)
    except (ValueError, OSError) as e:
        raise click.ClickException(str(e))
    host, port = srv.server_address[:2]
    if ":" in host:
        host = f"[{host}]"
    try:
        # Echo inside the try: a SIGINT sent on seeing this line must reach the handler.
        click.echo(f"nw serve: federation on {'https' if tls_cert else 'http'}://{host}:{port}",
                   err=True)
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.stopping.set()
        srv.server_close()


class _TailnetMissingExit(click.ClickException):
    """No tailnet address on this host: exit 3 (SPEC-0416), distinct from a usage error (2)."""
    exit_code = 3


def _serve_dashboard(cfg, bind, tls_cert, tls_key, *, code_root=None,
                     no_code_watch=False, tailnet_wait=0):
    """`nw serve --dashboard` (SPEC-0414, SPEC-0416, SPEC-0404, SPEC-0432). The default bind
    `auto[:PORT]` serves loopback at once and the tailnet whenever this host has an address (a
    missing tailnet is never an exit). Exit 2: `BindRefused` or a TLS flag; exit 3:
    `TailnetMissing` (tailnet-only binds); exit 1: an OSError from binding; exit 0:
    SIGTERM/SIGINT or nightwright's code changed (a supervisor restarts it onto the new code)."""
    import signal
    import threading
    import time

    from .codewatch import AUTO
    from .dashboard import auth as DA
    from .dashboard import lifecycle as LC
    from .dashboard import server as DS
    spec = bind or DS.DEFAULT_SERVE_BIND
    try:
        auto_port = DS.auto_port(spec)
    except DA.BindRefused as e:
        raise click.UsageError(str(e))
    if auto_port is not None and (tls_cert or tls_key):
        raise click.UsageError("TLS is not supported with --dashboard")
    waiting_rec = False
    # SPEC-0427 `--tailnet-wait` (tailnet-only binds): retry a missing tailnet address every 5 s
    # for up to that long; while waiting, server.json says so (SPEC-0432). Other errors
    # propagate at once.
    deadline, said = time.monotonic() + tailnet_wait, False

    def _term(*_):                                  # SIGTERM while waiting: a clean stop
        raise KeyboardInterrupt
    prev_term = signal.signal(signal.SIGTERM, _term)
    try:
        while True:
            try:
                host, port = DA.resolve_bind(f"127.0.0.1:{auto_port}" if auto_port is not None
                                             else spec)
                break
            except DA.TailnetMissing as e:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise
                if not said:
                    said = True
                    click.echo(f"nw serve: {e}; retrying for up to {tailnet_wait:g}s", err=True)
                    reason, hint = DA.tailnet_reason()
                    LC.write_server_record(cfg, LC.build_record(
                        None, code_watch=False, code_sha=None, bind=spec,
                        listeners=[DS.listener_entry("tailnet", auth="whois", state="waiting",
                                                     reason=reason, hint=hint)]))
                    waiting_rec = True
                time.sleep(min(5.0, left))
    except KeyboardInterrupt:
        return
    except DA.BindRefused as e:
        raise click.UsageError(str(e))
    except DA.TailnetMissing as e:
        raise _TailnetMissingExit(str(e))
    finally:
        signal.signal(signal.SIGTERM, prev_term)
        if waiting_rec:
            DS.remove_server_json(cfg)
    if tls_cert or tls_key:
        raise click.UsageError("TLS is not supported with --dashboard")
    # SPEC-0871: before the server and its saved documents, so both carry the settings stamp
    from .dashboard.livecfg import LiveConfig
    live = LiveConfig(cfg)
    try:
        if auto_port is not None:                   # SPEC-0432: one cache, hub and CSRF secret
            from .dashboard import stream as DST
            from .dashboard.snapshot import serving_cache
            cache = serving_cache(cfg)
            hub = DST.Hub(cache, DST.SlotPool(lambda: DST.max_clients(cfg)))
            srv = DS.make_server(cfg, f"{host}:{port}", cache=cache, mode="local", hub=hub)
        else:
            hub = None
            srv = DS.make_server(cfg, f"[{host}]:{port}" if ":" in host else f"{host}:{port}")
    except DA.BindRefused as e:
        raise click.UsageError(str(e))
    except DA.TailnetMissing as e:
        raise _TailnetMissingExit(str(e))
    except OSError as e:
        raise click.ClickException(str(e))
    live.bind(srv.cache)
    srv.cache.warm(after=srv.ideas.warm)            # SPEC-0663, 0797: before the first request
    stop = threading.Event()
    signalled = []
    # The handler must not touch `stop`: `Event.set` takes the Condition's lock, which the main
    # thread may hold inside `stop.wait`, and the handler runs on the main thread (deadlock).
    # `list.append` is a single atomic call, and the loop below polls `signalled`.
    for sig in (signal.SIGTERM, signal.SIGINT):     # before server.json, so it is always cleaned up
        signal.signal(sig, lambda *_: signalled.append(sig))
    watch = None
    t = None
    sup = None
    secure = None
    notifier = None
    try:
        check_s = 0 if no_code_watch else LC.code_check_s(cfg)
        if check_s > 0:
            def on_change(change):
                try:
                    stop.set()                      # first: a dead stderr must not keep stale code
                finally:
                    try:
                        click.echo(LC.code_changed_line(change), err=True)
                    except OSError:
                        pass
            watch = LC.CodeWatchThread(stop, on_change, check_s,
                                       AUTO if code_root is None else code_root)
            if not watch.enabled:                   # no checkout, or git cannot read its HEAD
                watch = None
        listeners = None
        if auto_port is not None:
            sup = DS.TailnetSupervisor(cfg, srv.server_address[1], cache=srv.cache, hub=hub,
                                       csrf=srv.csrf)
            listeners = [DS.listener_entry("local", srv, auth="local"), sup.listener()]
        # SPEC-0836: HTTPS for phones, only when push is on and the bind reaches the tailnet
        from .dashboard import push_settings
        push = push_settings(cfg)
        if push["enabled"] and (auto_port is not None or srv.mode == "whois"):
            from .dashboard.https import HttpsSupervisor
            secure = HttpsSupervisor(cfg, push["https_port"], cache=srv.cache, hub=hub,
                                     csrf=srv.csrf)
            listeners = (listeners or [DS.listener_entry("tailnet", srv, auth="whois")]) \
                + [secure.listener()]
        # the watcher's own baseline, so the record and the comparison cannot disagree
        # one write: a second one could overwrite a record another server wrote in between
        recorded = live.state()                     # SPEC-0871
        rec = DS.write_server_json(cfg, srv, code_watch=watch is not None, config=recorded,
                                   code_sha=None if watch is None else watch.sha,
                                   bind=spec, listeners=listeners,
                                   # SPEC-0427: status compares against it
                                   code_root=None if watch is None else watch.root)
        click.echo(f"nw serve: dashboard on {rec['url']} ("
                   + ("loopback, no login" if srv.mode == "local" else
                      "tailnet, tailscale whois identity gate") + ")", err=True)
        if watch is None:
            click.echo("nw serve: no code watch (will not restart itself on a code change)",
                       err=True)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2},
                             daemon=True)
        t.start()
        if watch is not None:
            watch.start()
        refresher = LC.RecordRefresher(cfg, rec, srv.client_count)
        def log(line):
            try:
                click.echo(f"nw serve: {line}", err=True)
            except OSError:
                pass

        if sup is not None or secure is not None:
            def on_listener(entry):
                try:
                    refresher.set_listener(entry)
                except Exception as e:              # noqa: BLE001 - keep serving
                    log(f"server.json update failed: {e}")
            for s_ in (sup, secure):
                if s_ is not None:
                    s_.log, s_.on_change = log, on_listener
                    s_.start()
        from .dashboard.watch import Watcher
        notifier = Watcher(cfg, log=log)
        notifier.start()
        last_tick, warned = 0.0, False
        while not (stop.is_set() or signalled):
            time.sleep(0.2)
            if time.monotonic() - last_tick >= 1.0:
                last_tick = time.monotonic()
                try:
                    live.check()                    # SPEC-0871: also with no request coming
                    if live.state() != recorded and refresher.update(config=live.state()):
                        recorded = live.state()
                    refresher.tick()
                except Exception as e:              # a failed refresh must not take the server down
                    if not warned:
                        warned = True
                        click.echo(f"nw serve: server.json refresh failed: {e}", err=True)
    finally:
        stop.set()
        if notifier is not None:
            notifier.stop()
        if secure is not None:
            secure.stop()
        if sup is not None:
            sup.stop()
        if t is not None:                           # stop serve_forever before closing its socket
            srv.shutdown()
            t.join()
        for cache in (srv.cache, srv.roadmap):      # SPEC-0705: for the next process
            cache.save_last()
        DS.remove_server_json(cfg)
        srv.server_close()
        if hub is not None:
            hub.close()
