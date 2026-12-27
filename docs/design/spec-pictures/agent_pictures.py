"""Turn the agents' YAML into the mockup's picture data.   python3 agent_pictures.py OUT.js IDEAS.json FILE.yaml..."""
import json
import pathlib
import sys

import yaml

from layout import layout

ids = {"Command line and terminal app": "cli", "Dashboard": "dash", "Ideas and specs": "specs", "Queue": "queue",
       "Questions": "ask", "Agent runs": "runs", "Tests": "tests", "Merging": "merge", "History": "hist"}
idea = {i["s"]["id"]: i["id"] for i in json.loads(pathlib.Path(sys.argv[2]).read_text())["ideas"] if i.get("s")}
out, none = {}, []
seen = pathlib.Path(sys.argv[1]).with_name("checked.json")
checked = json.loads(seen.read_text()) if seen.exists() else {}
for name in sys.argv[3:]:
    d, spec = yaml.safe_load(open(name)), "SPEC-" + pathlib.Path(name).name[:4]
    pics = []
    for p in d.get("pictures") or []:
        if p["type"] == "order of events":
            a = p["actors"]
            steps = [[a.index(s["from"]), a.index(s["to"]), s["says"], s.get("mark")] if "from" in s
                     else ["end" if s.get("mark") else "note", a.index(s["at"]), s["says"]] for s in p["steps"]]
            pics.append({"type": "order", "title": p["title"], "built": 1, "actors": a, "steps": steps})
            continue
        rec = p["type"] == "stored data"
        nodes = p["records" if rec else "parts"]
        at, cols = layout([n["name"] for n in nodes], p["links"])
        pics.append({"type": "data" if rec else "change", "title": p["title"], "built": 1, "half": 1, "cols": cols, "chain": int(len({r for _, r in at.values()}) == 1),
                     "base": {"nodes": [{"id": n["name"], "name": n["name"], "at": at[n["name"]], "mod": (n.get("file") or "").rstrip("/").split("/")[-1],
                                         "where": n.get("where"), "f": n.get("fields")} for n in nodes], "links": p["links"]},
                     "marks": {n["name"]: [n["mark"], n.get("says", "")] for n in nodes if n.get("mark")}})
    if not pics:
        none.append(spec)
        continue
    out[idea.get(spec, spec)] = {"part": [ids[d["part"]]], "pics": pics, "agent": spec}
pathlib.Path(sys.argv[1]).write_text(f"const NO_PICTURE = {json.dumps(none)}, CHECKED = {json.dumps(checked)}, AGENT_PICS = " + json.dumps(out, ensure_ascii=False) + ";\nObject.assign(PICS, AGENT_PICS);\n")
print({k: [len(v["pics"]), v["agent"]] for k, v in out.items()})
