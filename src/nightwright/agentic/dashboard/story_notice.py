"""SPEC-0977: the phone notification with the opening sentences of the away story. While nobody has
visited the dashboard, the watcher has the story of the running absence written (from the last visit
on) and sends one `ntfy` message about it, once per absence.

`<data_dir>/story/notice.json` holds `sent_from` (the `last_seen` of the absence sent), `next_look`
(epoch) and `asked` (`{from, projects}`: whose story was asked for in the absence from `from`)."""
from __future__ import annotations

from urllib.parse import quote

from .. import persona_gate as PG
from .. import stories as ST
from . import ntfy as NF

NOTICE = "notice.json"
LOOK_AGAIN_S = 10 * 60
TITLE = "nightwright: while you were away"
PRIORITY = 3                        # below a waiting question


def message(lines, base) -> dict:
    """One message about `lines`, `[(project, sentence)]` (non-empty)."""
    text = [f"{project}: {' '.join(sentence.split())}" for project, sentence in lines]
    if len(text) > NF.MAX_LINES:
        text = text[:NF.MAX_LINES] + [f"and {len(text) - NF.MAX_LINES} more"]
    body = "\n".join(text).encode("utf-8", "replace")[:NF.MESSAGE_MAX_BYTES]
    msg = {"title": TITLE, "message": body.decode("utf-8", "ignore"), "priority": PRIORITY}
    if base:
        msg["click"] = f"{base}/#/story/{quote(lines[0][0], safe='')}" if len(lines) == 1 \
            else f"{base}/"
    return msg


def run(cfg, now, warn) -> None:
    """One look, under the watcher's lock. `now` is the watcher's clock; `warn` takes a line."""
    settings, problems = ST.settings_for(cfg)
    hours = settings["phone_after_hours"]
    last = ST.visits(cfg).get("last_seen")
    seen_at, stamp = PG._epoch(last), now.timestamp()
    if not hours or problems or seen_at is None \
            or stamp - seen_at < max(hours, settings["min_away_hours"]) * 3600:
        return
    path = ST._dir(cfg) / NOTICE
    note = ST._read(path) or {}
    if note.get("sent_from") == last or stamp < note.get("next_look", 0):
        return
    asked = note.get("asked") or {}
    if asked.get("from") != last:
        asked = note["asked"] = {"from": last, "projects": []}

    def look_later():
        note["next_look"] = stamp + LOOK_AGAIN_S
        ST._write_doc(path, note)

    projects = ST.collect(cfg, stamp, away_from=last)[ST.AWAY][2]
    if sum(map(len, projects.values())) < settings["min_items"]:
        look_later()
        return
    several = sorted(project for project, items in projects.items() if len(items) > 1)
    for project in several:
        if project not in asked["projects"] \
                and ST.write(cfg, project, ST.AWAY, stamp, away_from=last):
            asked["projects"].append(project)
            ST._write_doc(path, note)               # at once: a restart must not ask again
    if any(ST.running(cfg, project, ST.AWAY) for project in several):
        return                                      # a later pass continues
    lines, told = [], False
    for project, items in sorted(projects.items()):
        doc = ST.kept(cfg, project, ST.AWAY, last) if len(items) > 1 else None
        if doc and doc.get("status") == "ok":
            sentence, told = doc["opening"], True
        else:
            sentence = items[0]["now"] or items[0]["title"]     # the latest merged item
        lines.append((project, sentence))
    if not told:
        look_later()
        return
    if ST.visits(cfg).get("last_seen") != last:
        return                                      # the human is back
    try:
        out = NF.publish(cfg, message(lines, NF.click_base(cfg)))
    except Exception as e:                          # noqa: BLE001 - the text could name the key
        out = {"ok": False, "error": type(e).__name__}
    if not out["ok"]:
        warn(f"ntfy send failed: {out['error']}")
        look_later()
        return
    note["sent_from"] = last
    ST._write_doc(path, note)
