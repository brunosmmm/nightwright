"""SPEC-0966: the review set of a campaign whose profile lists declared reviewers, and who
counts as a reviewer (the builtins plus the names the campaign recorded in its review sets).

`ensure` builds `state.review_set` once per loop; `profiles.reviewers_of(profile, state)` reads
it. Membership (`names`) needs no project files, so history survives a removed declaration."""
from __future__ import annotations

from . import store

FALLBACK = "conformance_reviewer"


def names(source=None) -> tuple:
    """The builtin reviewers, then the declared ones `source` recorded: a campaign state
    (`reviewer_names`) or its ledger events (`review.set`)."""
    if isinstance(source, dict):
        extra = set(source.get("reviewer_names") or [])
    else:
        extra = {p for e in source or () if e.get("type") == "review.set"
                 for p in e.get("personas") or []}
    from . import personas as PS      # personas' tables import modules that use this one
    builtin = tuple(PS.REVIEWER_PERSONAS)
    return builtin + tuple(sorted(extra - set(builtin)))


def advisory(profile) -> set:
    """The declared reviewers of `profile` with `required: false`."""
    declared = (profile or {}).get("declared_reviewers") or {}
    return {n for n, d in declared.items() if d.get("required") is False}


def advisory_names(events) -> set:
    """`advisory`, as the last `review.set` event of `events` recorded it: the set in force for
    what the ledger records next."""
    last = next((e for e in reversed(list(events)) if e.get("type") == "review.set"), {})
    return set(last.get("advisory") or [])


def _loop(state) -> int:
    return int((state.get("counters") or {}).get("loops", 0))


def current(state, profile) -> dict | None:
    """`state.review_set` when it is of this loop and was built from this `reviewers` list."""
    rs = (state or {}).get("review_set")
    if isinstance(rs, dict) and rs.get("loop") == _loop(state) \
            and rs.get("listed") == list(profile.get("reviewers") or []):
        return rs
    return None


def shown(state, profile) -> list:
    """The reviewers a view lists: this loop's whole set (dropped ones included), else
    `reviewers_of`."""
    from .profiles import reviewers_of
    rs = current(state, profile)
    return list(rs["personas"]) if rs else reviewers_of(profile)


def recorded_profile(state) -> dict:
    """What `reviewers_of` needs of a profile that no longer resolves, from the recorded set."""
    listed = list((state.get("review_set") or {}).get("listed") or [])
    declared = set(state.get("reviewer_names") or [])
    skip = set((state.get("review_set") or {}).get("advisory") or [])
    return {"reviewers": listed, "personas": {},
            "declared_reviewers": {n: {"required": n not in skip}
                                   for n in listed if n in declared}}


def judged(state, profile) -> list:
    """The reviewers whose stored verdicts are read back: `reviewers_of`, plus those of the last
    recorded set once the loop moved on (an added conformance reviewer is not listed)."""
    from .profiles import reviewers_of
    out = reviewers_of(profile, state)
    rs = (state or {}).get("review_set")
    if current(state, profile) is not None or not isinstance(rs, dict):
        return out
    gone = set(rs.get("dropped") or [])
    return [p for p in rs.get("personas") or [] if p not in out and p not in gone] + out


def dropped(state) -> list:
    """The advisory reviewers left out of this loop's set."""
    rs = (state or {}).get("review_set")
    if isinstance(rs, dict) and rs.get("loop") == _loop(state):
        return list(rs.get("dropped") or [])
    return []


def _changed_files(state):
    from . import gitops
    repo = state.get("repo") or {}
    return gitops.changed_files(repo.get("root"), repo.get("base"), head=repo.get("branch"),
                                renames=False)


def _spec_tags(state) -> set:
    from ..specmeta import split_frontmatter
    from .ordering_facts import _spec_text
    try:
        text = _spec_text(state)
        fm = split_frontmatter(text)[0] if text else None
    except Exception:                       # noqa: BLE001 — an unreadable spec has no tags
        return set()
    tags = (fm or {}).get("tags") if isinstance(fm, dict) else None
    return {str(t) for t in tags} if isinstance(tags, list) else set()


def select(state, profile) -> tuple:
    """`(personas, left_out, note)`: builtins and declared reviewers without `when` are in;
    `when.paths` and `when.labels` must both match when both are given. A set without a
    required reviewer also gets the conformance reviewer."""
    from .project import path_matches
    declared = profile.get("declared_reviewers") or {}
    personas, left_out, notes = [], [], []
    files, tags, failed = None, None, False
    for name in profile.get("reviewers") or []:
        when = (declared.get(name) or {}).get("when") or {}
        ok = True
        if "paths" in when:
            if files is None and not failed:
                try:
                    files = _changed_files(state)
                except Exception as e:      # noqa: BLE001 — never skip a review on a git error
                    failed = True
                    notes.append(f"changed files unknown ({e}): `when.paths` reviewers run")
            if not failed:
                ok = any(path_matches(when["paths"], f) for f in files)
        if ok and "labels" in when:
            tags = _spec_tags(state) if tags is None else tags
            ok = bool(tags & set(when["labels"]))
        (personas if ok else left_out).append(name)
    skip = advisory(profile)
    if all(p in skip for p in personas):
        notes.append(f"no required reviewer selected: {FALLBACK} added")
        if FALLBACK in left_out:
            left_out.remove(FALLBACK)
        personas.insert(0, FALLBACK)
    return personas, left_out, "; ".join(notes) or None


def ensure(cfg, state, profile) -> None:
    """Build and store this loop's review set, unless the campaign has it already or its profile
    lists no declared reviewer. Writes the `review.set` event; updates `state` in place."""
    declared = (profile or {}).get("declared_reviewers")
    if not declared or current(state, profile) is not None:
        return
    personas, left_out, note = select(state, profile)
    skip = advisory(profile)
    rs = {"loop": _loop(state), "listed": list(profile.get("reviewers") or []),
          "personas": personas, "left_out": left_out, "dropped": [], "note": note,
          "advisory": [p for p in personas if p in skip]}
    cid = state["id"]
    with store.item_lock(cfg, cid):
        on_disk = store.read_state(cfg, cid)
        if on_disk.get("state") != state.get("state"):
            return                          # a human moved it since it was read
        seen = list(on_disk.get("reviewer_names") or [])
        seen += [p for p in personas if p in declared and p not in seen]
        for doc in (on_disk, state):
            doc["review_set"], doc["reviewer_names"] = rs, seen
        store.append_event(cfg, cid, "review.set", {
            "loop": rs["loop"], "personas": personas, "left_out": left_out,
            "advisory": rs["advisory"], "note": note})
        store.write_state(cfg, cid, on_disk)


def drop(state, profile, failed, counters, retry_max) -> list:
    """Move the advisory reviewers among `failed` that are out of retries to
    `review_set.dropped`; returns them. They no longer hold up or park the review."""
    rs = current(state, profile)
    if rs is None:
        return []
    by = counters.get("review_retries_by_persona") or {}
    skip = advisory(profile)
    out = [p for p in failed if p in skip and int(by.get(p, 0)) >= retry_max]
    if out:
        state["review_set"] = {**rs, "dropped": [*(rs.get("dropped") or []), *out]}
    return out


def joined_late(cfg, state, persona) -> bool:
    """A reviewer of a declared-reviewer campaign with no verdict from an earlier loop, in a loop
    after the first: it reviews the whole diff, not the delta."""
    from .packet import loop_of
    if not state.get("review_set") or _loop(state) == 0:
        return False
    loop = loop_of(state)                     # what `run.start` records: `counters.loops + 1`
    events = store.read_ledger(cfg, state["id"], types=["run.start", "run.end"])
    ok = {e.get("run_id") for e in events
          if e.get("type") == "run.end" and e.get("persona") == persona and e.get("verdict_ok")}
    return not any(e.get("type") == "run.start" and e.get("run_id") in ok
                   and int(e.get("loop", loop)) < loop for e in events)
