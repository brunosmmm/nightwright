"""`nw hosts` (SPEC-0529): federation enrolment and the hub host registry."""
from __future__ import annotations

import http.client
import json
import os
import socket
import sys

import click

from .. import completion as C
from . import federation as F
from . import federation_host as FH
from . import hosts as H
from . import serve_common as SC
from .store import now_iso


@C._soft
def complete_host_name(ctx, param, incomplete):
    """Registered host names (the hub's hosts.json)."""
    names = [r["name"] for r in H.load(C._cfg_from_ctx(ctx))
             if isinstance(r, dict) and isinstance(r.get("name"), str)]
    return C._items(names, incomplete)


@click.group("hosts")
def hosts_group():
    """Federated project hosts (SPEC-0529).

    \b
    nw hosts add NAME --url URL     register and print a one-time enrolment blob
    nw hosts list                   names, URLs, and enabled state
    nw hosts check                  overlap and reachability of enabled hosts
    nw hosts on|off NAME            enable or disable a host
    nw hosts rm NAME                unregister (reminder to unenrol on the host)
    nw hosts enrol                  read the blob from stdin on a host
    nw hosts unenrol                remove host-side federation credentials
    """


def _update(cfg, fn):
    try:
        return H.update(cfg, fn)
    except (OSError, ValueError, TypeError, AttributeError, RecursionError) as e:
        raise click.ClickException(str(e))


def __getattr__(name):
    """`_MAX_CAMPAIGNS` on demand: binding it here would import federation at startup."""
    if name == "_MAX_CAMPAIGNS":
        return F.MAX_CAMPAIGNS
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@hosts_group.command("add")
@click.argument("name")
@click.option("--url", required=True, metavar="URL", help="base URL of `nw serve --federate`")
@click.pass_obj
def hosts_add(cfg, name, url):
    if not H.NAME_RE.fullmatch(name):
        raise click.UsageError(f"NAME must match {H.NAME_RE.pattern}")
    try:
        url = H.validate_url(url)
    except ValueError as e:
        raise click.UsageError(str(e))
    if any(isinstance(r, dict) and r.get("name") == name for r in H.load(cfg)):
        raise click.ClickException(f"host {name!r} already registered")
    token, secret = F.new_host_credential()
    rec = {"name": name, "url": url, "token_sha256": SC.token_hash(token),
           "secret_ref": F.host_secret_ref(name), "enabled": True, "status_cache": None}
    p = H.path(cfg)
    fd = H._acquire_lock(cfg)
    try:
        try:
            recs = H.read_strict(cfg)
        except (OSError, ValueError) as e:
            raise click.ClickException(f"{p}: {e}")
        if any(isinstance(r, dict) and r.get("name") == name for r in recs):
            raise click.ClickException(f"host {name!r} already registered")
        try:
            F.write_host_secrets(cfg, name, token, secret)
        except OSError as e:
            raise click.ClickException(f"cannot write host secrets: {e}")
        try:
            recs.append(rec)
            H._write_fsync(p, recs)
        except OSError as e:
            F.drop_host_secrets(cfg, name)
            raise click.ClickException(f"cannot write {p}: {e}")
        except Exception:
            F.drop_host_secrets(cfg, name)
            raise
    finally:
        os.close(fd)
    blob = {"hub_name": socket.gethostname(), "host_name": name, "token": token, "secret": secret}
    click.echo(json.dumps(blob, separators=(",", ":")))


@hosts_group.command("list")
@click.pass_obj
def hosts_list(cfg):
    for r in H.load(cfg):
        if not isinstance(r, dict) or not isinstance(r.get("name"), str):
            continue
        en = "on" if r.get("enabled", True) else "off"
        click.echo(f"{r['name']}\t{r.get('url', '')}\t{en}")


@hosts_group.command("rm")
@click.argument("name", shell_complete=complete_host_name)
@click.pass_obj
def hosts_rm(cfg, name):
    if not H.NAME_RE.fullmatch(name):
        raise click.UsageError(f"NAME must match {H.NAME_RE.pattern}")
    if not any(isinstance(r, dict) and r.get("name") == name for r in H.load(cfg)):
        raise click.ClickException(f"no host {name!r}")
    p = H.path(cfg)
    fd = H._acquire_lock(cfg)
    removed = False
    try:
        try:
            recs = H.read_strict(cfg)
            before = len(recs)
            recs[:] = [r for r in recs if not (isinstance(r, dict) and r.get("name") == name)]
            removed = len(recs) < before
            if removed:
                H._write_fsync(p, recs)
                F.drop_host_secrets(cfg, name)
        except (OSError, ValueError) as e:
            raise click.ClickException(f"{p}: {e}")
    finally:
        os.close(fd)
    if not removed:
        raise click.ClickException(f"no host {name!r}")
    click.echo("run nw hosts unenrol on the host")


@hosts_group.command("on")
@click.argument("name", shell_complete=complete_host_name)
@click.pass_obj
def hosts_on(cfg, name):

    def fn(recs):
        H.find(recs, name)["enabled"] = True

    try:
        _update(cfg, fn)
    except ValueError as e:
        raise click.ClickException(str(e))


@hosts_group.command("off")
@click.argument("name", shell_complete=complete_host_name)
@click.pass_obj
def hosts_off(cfg, name):

    def fn(recs):
        H.find(recs, name)["enabled"] = False

    try:
        _update(cfg, fn)
    except ValueError as e:
        raise click.ClickException(str(e))


@hosts_group.command("check")
@click.pass_obj
def hosts_check(cfg):
    try:
        recs = H.read_strict(cfg)
    except (OSError, ValueError) as e:
        raise click.ClickException(f"{H.path(cfg)}: {e}")
    if not recs:
        return
    try:
        hub_projects = set(FH.status_document(cfg)["projects"])
    except Exception as e:
        raise click.ClickException(f"cannot read the hub's own projects: {e}")
    host_projects: dict[str, set[str]] = {}
    exit_code = 0
    for rec in recs:
        name = rec.get("name") if isinstance(rec, dict) else None
        if not isinstance(name, str) or not name:
            click.echo("? unreachable: malformed host record")
            exit_code = 1
            continue
        if not rec.get("enabled", True):
            click.echo(f"{name} off")
            continue
        try:
            client = F.HubClient(rec, cfg)
            doc = client.get_json("/v1/status")
        except (ConnectionError, ValueError, OSError, http.client.HTTPException, RecursionError) as e:
            click.echo(f"{name} unreachable: {e}")
            exit_code = 1
            continue
        if doc.get("schema") != "nw.federation.status.v1":
            click.echo(f"{name} unreachable: bad schema")
            exit_code = 1
            continue
        raw_projects = doc.get("projects")
        if not isinstance(raw_projects, list):
            click.echo(f"{name} unreachable: bad status document")
            exit_code = 1
            continue
        projects = [p for p in map(F.clean_str, raw_projects) if p]
        campaigns = F.clean_campaigns(doc.get("campaigns"))

        def store_cache(recs_):
            for r in recs_:
                if isinstance(r, dict) and r.get("name") == name:
                    r["status_cache"] = {"fetched_at": now_iso(), "projects": projects,
                                         "campaigns": campaigns}

        try:
            H.update(cfg, store_cache)
        except (OSError, ValueError, TypeError, AttributeError, RecursionError) as e:
            click.echo(f"{name} unreachable: {e}")
            exit_code = 1
            continue
        click.echo(f"{name} ok")
        host_projects[name] = set(projects)
    for p in sorted(hub_projects):
        for name, projs in host_projects.items():
            if p in projs:
                click.echo(f"project {p} on hub and {name}")
                exit_code = 1
    seen = sorted(host_projects)
    for i, a in enumerate(seen):
        for b in seen[i + 1:]:
            shared = host_projects[a] & host_projects[b]
            for p in sorted(shared):
                pair = sorted([a, b])
                click.echo(f"project {p} on {pair[0]} and {pair[1]}")
                exit_code = 1
    if exit_code:
        raise SystemExit(1)


@hosts_group.command("enrol")
@click.pass_obj
def hosts_enrol(cfg):
    line = sys.stdin.readline()
    if not line.strip():
        raise click.ClickException("empty enrolment blob on stdin")
    try:
        doc = json.loads(line)
    except (ValueError, RecursionError) as e:
        raise click.ClickException(f"not JSON: {e}")
    if not isinstance(doc, dict):
        raise click.ClickException("enrolment blob must be a JSON object")
    keys = ("hub_name", "host_name", "token", "secret")
    if set(doc) != set(keys) or not all(isinstance(doc[k], str) and doc[k] for k in keys):
        raise click.ClickException("enrolment blob needs hub_name, host_name, token, secret")
    F.write_federation(cfg, doc)


@hosts_group.command("unenrol")
@click.pass_obj
def hosts_unenrol(cfg):
    F.federation_path(cfg).unlink(missing_ok=True)
