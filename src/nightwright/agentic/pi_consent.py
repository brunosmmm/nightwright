"""SPEC-0891: the per-project permission to send a project's code to a Pi provider.

`agentic.pi_consent: {<project>: [<provider>, ...]}` is read from the merged host config only,
never from a project's `.nw/` files (an agent can edit those in its worktree). `anthropic`
needs no entry. `route` is the one place that decides whether a Pi run may go to its provider;
`refusal` is the backstop of every place that launches a `PiRunner` request."""
from __future__ import annotations

import re

from . import store

SETTING = "agentic.pi_consent"
FREE_PROVIDER = "anthropic"
STEP = "pi_not_permitted"
_PROVIDER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def check_shape(raw) -> dict[str, list[str]]:
    """`{project: [provider]}` of a raw `agentic.pi_consent` value; ValueError on a bad shape."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{SETTING} must be a mapping of project to a list of providers")
    out = {}
    for project, providers in raw.items():
        if not isinstance(providers, list) or not all(
                isinstance(p, str) and _PROVIDER_RE.match(p) for p in providers):
            raise ValueError(f"{SETTING}[{project}] must be a list of provider names, "
                             f"got {providers!r}")
        out[str(project)] = list(providers)
    return out


def settings(cfg) -> dict[str, list[str]]:
    agentic = (cfg or {}).get("agentic")
    return check_shape(agentic.get("pi_consent") if isinstance(agentic, dict) else None)


def permitted(cfg, project, provider) -> bool:
    if provider == FREE_PROVIDER:
        return True
    return bool(project) and provider in settings(cfg).get(str(project), [])


def route(cfg, project, kind: str, provider: str | None) -> tuple[str, str | None]:
    """`(backend, refused provider)`: a Pi run for a provider the project has not permitted is
    a `claude` run."""
    if kind == "pi" and provider and not permitted(cfg, project, provider):
        return "claude", provider
    return kind, None


def setting_name(project) -> str:
    return f"{SETTING}.{project or '<project>'}"


def refusal(cfg, req) -> str | None:
    """Why the Pi request `req` must not be launched, else None."""
    provider = getattr(req, "pi_provider", None)
    if not provider or permitted(cfg, getattr(req, "project", None), provider):
        return None
    project = getattr(req, "project", None)
    return (f"Pi provider {provider} is not permitted for "
            f"{f'project {project}' if project else 'a run with no known project'} "
            f"(add it to {setting_name(project)})")


def note(cfg, state: dict, provider: str) -> None:
    """One `pi_not_permitted` step per item and provider on the item's ledger. Never raises:
    the run itself is an ordinary Claude run."""
    cid = str((state or {}).get("id") or "")
    if not cid:
        return
    try:
        if not (store.campaign_dir(cfg, cid) / "state.json").is_file():
            return
        with store.item_lock(cfg, cid):
            if any(e.get("type") == STEP and e.get("provider") == provider
                   for e in store.read_ledger(cfg, cid)):
                return
            store.append_event(cfg, cid, STEP, {
                "provider": provider, "setting": setting_name(state.get("project"))})
    except (OSError, ValueError, KeyError, TypeError):
        pass
