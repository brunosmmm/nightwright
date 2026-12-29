"""SPEC-0840 §4, moved here by SPEC-0870: file a checked clean-up as one idea and close what it
folds in. `nw queue suggest cleanup` and the dashboard both call `file_cleanup`."""
from __future__ import annotations

import shlex

from .. import explore as EX
from .. import org_write as OW
from ..spec_links import NONE
from . import metered as M
from . import suggest as S
from . import suggest_cleanup as CL

CLEANUP_LOCK = "queue_suggestions_cleanup.lock"


def _summary(cand: dict, wanted: list) -> str:
    """The clean-up idea's summary: for each wanted member its id, heading, verdict and evidence,
    then its summary without the ticked checklist lines."""
    members = {m["id"]: m for m in cand["members"]}
    parts = []
    for row in wanted:
        member = members[row["id"]]
        kept = [ln for ln in member["summary"].splitlines() if not CL.TICKED_RE.match(ln)]
        parts.append("\n".join([f"{row['id']}: {member['heading']}",
                                f"Verdict: {row['verdict']} — {row['evidence']}", "",
                                *kept]).strip())
    return "\n\n".join(parts)


def file_cleanup(cfg, key: str) -> dict:
    """File the clean-up idea of group `key` and close its members (SPEC-0840 §4); queues
    nothing. `closed` holds `(id, how)`, `left` `(id, error, command)`. ValueError when nothing
    was closed."""
    with M.flock(cfg, CLEANUP_LOCK):
        cand = S.cleanup_group(cfg, key)
        rows = cand["check"]["members"]
        wanted = [r for r in rows if r["verdict"] in CL.WANTED]
        title = CL.title_for(cand["path"], len(wanted))
        try:
            new = OW.add_idea(cfg, title, project=cand["project"], kind="chore", epic=NONE)[2]
        except Exception as e:                  # noqa: BLE001 — reported, never lost
            raise ValueError(f"the clean-up idea was not filed, nothing changed: {e}")
        try:
            # verbatim: the members' summaries are already stored text
            EX.set_summary(cfg, new, _summary(cand, wanted), apply_markup=False)
        except Exception as e:                  # noqa: BLE001 — reported, never lost
            raise ValueError(f"filed {new} but could not write its summary: {e}; no member was "
                             f"closed. Drop it with: nw idea close {new} --as drop")
        closes = [(r["id"], {"folded_into": new}, f"folded into {new}",
                   f"--folded-into {new}") for r in wanted]
        for row in rows:
            if row["verdict"] == "already_built":
                why = f"already built: {row['built_by'][0]}"
                closes.append((row["id"], {"reason": why}, why, f"--reason {shlex.quote(why)}"))
        closed, left = [], []
        for iid, how, said, flag in closes:
            try:
                EX.close_idea(cfg, iid, "drop", **how)
            except Exception as e:                  # noqa: BLE001 — reported, never lost
                left.append((iid, str(e), f"nw idea close {iid} --as drop {flag}"))
                continue
            closed.append((iid, said))
    return {"idea_id": new, "title": title, "closed": closed, "left": left}
