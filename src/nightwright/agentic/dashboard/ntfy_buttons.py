"""SPEC-0855: the buttons of an ntfy notification: which questions get them, their one-time
codes, the message, and what a tap does. A code is 256 random bits for one question and one
option; `ntfy/codes.json` (0600) holds only its hash, so the plain code exists only in the
message. A tap can do one thing: choose that stored option, as the human
(`escalations.plan_answer` / `apply_answer`, `origin.via: ntfy`). The route that takes the tap
is in `server.py`, the watcher that sends is `watch.py`. Not imported by any queue-side
module."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import time

from .. import escalations as ESC
from .. import stories
from . import answers as ANS
from . import ntfy as NF
from . import push_store as PS

ROUTE = "/api/ntfy/answer"
# an allow list: a topic added later gets no buttons until it is named here
BUTTON_TOPICS = ("recovery", "judgment", "scope", "product", "manual_ac")
MAX_OPTIONS = 3
QUESTION_MAX = 1500
OPTION_MAX = 300
MESSAGE_MAX_BYTES = 3000
BUTTON_LABEL_MAX = 24
CODE_MAX = 128
CODE_TTL_S = 24 * 3600.0
MAX_PER_PASS = 5
PRIORITY_RESULT = 3
# the one reason the watcher treats on its own: buttons follow once the campaign has parked
PARK_PENDING = "the campaign has not parked yet"


# ---- which questions get buttons --------------------------------------------------------------

def _options(rec) -> list[dict]:
    opts = rec.get("options")
    return [o for o in opts if isinstance(o, dict)] if isinstance(opts, list) else []


def _question(rec) -> str:
    return str(rec.get("question") or "").strip()


def text_of(rec) -> str:
    """The message text: the whole question, every option and the recommendation."""
    lines = [f"{rec.get('id')} {rec.get('campaign') or rec.get('project') or '-'}",
             _question(rec)]
    lines += [f"{o.get('n')}. {o.get('label')}" for o in _options(rec)]
    if rec.get("recommendation") is not None:
        lines.append(f"Recommended: {rec['recommendation']}")
    return "\n".join(lines)


def _pending_park(cfg, rec) -> bool:
    st = ESC._campaign_state(cfg, rec["campaign"]) if rec.get("campaign") else None
    if st is None:
        return False
    parked = st.get("state") == "PARKED" \
        and (st.get("park") or {}).get("reason") == "human_decision"
    return not parked and (st.get("park_requested") or {}).get("reason") == "human_decision"


def eligible(cfg, rec, base=None) -> tuple[bool, str]:
    """`(ok, why)`: may this question have buttons now? `base` is the dashboard's tailnet URL
    when the caller has read it. The park is checked last, so `PARK_PENDING` means nothing else
    stands in the way."""
    if rec.get("status") != "open":
        return False, f"the question is {rec.get('status')}"
    topic = ESC.topic_of(rec)
    if topic not in BUTTON_TOPICS:
        return False, f"topic {topic or 'unknown'} gets no buttons"
    if rec.get("kind") in ESC.HUMAN_ONLY_KINDS:
        return False, f"kind {rec.get('kind')} gets no buttons"
    opts = _options(rec)
    if not 1 <= len(opts) <= MAX_OPTIONS or len(opts) != len(rec["options"]):
        return False, f"buttons need 1 to {MAX_OPTIONS} options"
    if any("waive" in o or "attest" in o for o in opts):
        return False, "an option waives or attests"
    if len(_question(rec)) > QUESTION_MAX \
            or any(len(str(o.get("label"))) > OPTION_MAX for o in opts) \
            or len(text_of(rec).encode("utf-8", "replace")) > MESSAGE_MAX_BYTES:
        return False, "the question does not fit in the message"
    if not (base or NF.click_base(cfg)):
        return False, "the dashboard has no tailnet listener"
    try:
        ANS.classify(cfg, rec)
    except ANS.Refusal as r:
        return False, PARK_PENDING if _pending_park(cfg, rec) else str(r.body.get("error"))
    return True, "ok"


# ---- the codes --------------------------------------------------------------------------------

def _path(cfg):
    return NF.root(cfg) / "codes.json"


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8", "surrogatepass")).hexdigest()


def _digest(rec) -> str:
    what = [rec.get("question"), rec.get("options"), rec.get("topic")]
    return hashlib.sha256(json.dumps(what, sort_keys=True).encode()).hexdigest()


@contextlib.contextmanager
def _locked(cfg):
    root = NF.root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root / "codes.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _load(cfg) -> dict:
    codes = PS.read_json(_path(cfg), {})
    return {k: v for k, v in codes.items()
            if isinstance(v, dict) and isinstance(v.get("sent_at"), (int, float))}


def _save(cfg, codes: dict, now: float) -> None:
    """Every write drops the codes that are 24 hours old."""
    PS.write_json(_path(cfg), {k: v for k, v in codes.items()
                               if now - v["sent_at"] < CODE_TTL_S})


def mint(cfg, rec, now: float) -> list[str]:
    """One new code per option of `rec`, in option order."""
    out = []
    with _locked(cfg):
        codes = _load(cfg)
        for o in _options(rec):
            code = secrets.token_urlsafe(32)
            codes[_hash(code)] = {"esc": rec["id"], "option": o["n"],
                                  "created": rec.get("created"), "digest": _digest(rec),
                                  "sent_at": now, "used": False}
            out.append(code)
        _save(cfg, codes, now)
    return out


def discard(cfg, plain: list[str], now: float) -> None:
    """Remove the codes of a message that was not sent."""
    with _locked(cfg):
        codes = _load(cfg)
        for code in plain:
            codes.pop(_hash(code), None)
        _save(cfg, codes, now)


# ---- the message ------------------------------------------------------------------------------

def message(title, rec, base, codes: list[str]) -> dict:
    """One question with one `http` action per option; `codes` as `mint` returned them."""
    actions = []
    for o, code in zip(_options(rec), codes):
        label = " ".join(str(o.get("label")).split())[:BUTTON_LABEL_MAX]
        actions.append({
            "action": "http", "label": f"{o['n']}. {label}", "method": "POST",
            "url": f"{base}{ROUTE}", "headers": {"Content-Type": "application/json"},
            "body": json.dumps({"esc": rec["id"], "option": o["n"], "code": code},
                               separators=(",", ":")),
            "clear": True})
    return {"title": title, "message": text_of(rec), "priority": NF.PRIORITY_DECISION,
            "click": NF.question_url(base, rec["id"]), "actions": actions}


def report(cfg, esc: str, text: str) -> None:
    """Tell the phone what became of a tap. A send that fails changes nothing."""
    NF.publish(cfg, result_message(cfg, esc, text))


def result_message(cfg, esc: str, text: str) -> dict:
    msg = {"title": "nightwright", "message": text, "priority": PRIORITY_RESULT}
    base = NF.click_base(cfg)
    if base:
        msg["click"] = NF.question_url(base, esc)
    return msg


# ---- the tap ----------------------------------------------------------------------------------

def _answer(cfg, entry, esc, option, identity, now) -> str | None:
    """Record the choice of a matched code: None, or why it is refused (nothing written)."""
    if entry.get("used"):
        return "the question was already answered from a button"
    if now - entry["sent_at"] >= CODE_TTL_S:
        return "the button is over 24 hours old"
    try:
        rec = ESC.read(cfg, esc)
    except ValueError as e:
        return str(e)
    if rec.get("created") != entry.get("created") or _digest(rec) != entry.get("digest"):
        return "the question changed since this notification"
    ok, why = eligible(cfg, rec)
    if not ok:
        return why
    try:
        plan = ESC.plan_answer(cfg, esc, choose=str(option), by=ANS.BY,
                               origin={"via": "ntfy", **identity.audit()})
        if plan.get("reverses"):        # an auto answer landed after the check above
            return "it was answered automatically; the phone never reverses an answer"
        ESC.apply_answer(cfg, plan)
    except ValueError as e:
        return str(e)
    return None


def _label(cfg, esc, option) -> str:
    try:
        return next(str(o.get("label")) for o in _options(ESC.read(cfg, esc))
                    if o.get("n") == option)
    except (ValueError, OSError, StopIteration):
        return ""


def redeem(cfg, esc: str, option: int, code: str, identity, now: float | None = None) \
        -> tuple[int, str | None, str | None]:
    """A tap: `(status, why it was refused, the result message's text)`. The text is None when
    the code did not match (status 403), so a guess sends nothing to the phone."""
    now = time.time() if now is None else now
    bad = (403, "bad_code", None)
    if not _path(cfg).is_file():            # never create the folder `ntfy remove` deleted
        return bad
    with _locked(cfg):                      # held across the write: two taps, one answer
        codes = _load(cfg)
        entry = codes.get(_hash(code))
        if entry is None or entry.get("esc") != esc or entry.get("option") != option:
            return bad
        try:
            status, why = 409, _answer(cfg, entry, esc, option, identity, now)
        except Exception as e:              # noqa: BLE001 - the phone is still told
            status, why = 500, f"nw failed ({type(e).__name__}); check the question"
        if why is None:
            status = 200
            for other in codes.values():
                if other.get("esc") == esc:
                    other["used"] = True
            with contextlib.suppress(OSError):  # answered: the record refuses the next tap
                _save(cfg, codes, now)
    if why is None:
        with contextlib.suppress(Exception):    # SPEC-0965: a tap is the human's visit
            stories.visit(cfg, now)
        return status, None, f"Recorded: {esc}, {option}. {_label(cfg, esc, option)}"
    said = re.sub(rf"^{re.escape(esc)}:?\s+", "", why)
    return status, why, f"Not recorded: {esc} {said}"
