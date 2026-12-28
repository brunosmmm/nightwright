"""A temporary store for the SPEC-0677 resolver tests: internal, outbox and project specs, idea
headings and campaign states."""
import json
from pathlib import Path


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.repo = root / "repo"
        self.specs = self.repo / "docs" / "specs"
        self.board = root / "boardwright"
        self.outbox = root / "outbox"
        self.org = root / "org"
        for d in (self.specs, self.board / "docs" / "specs", self.outbox, self.org,
                  root / "data", root / "cfg"):
            d.mkdir(parents=True, exist_ok=True)
        self.cfg = {
            "org_files": [str(self.org)], "org_ideas_file": str(self.org / "ideas.org"),
            "org_capture_file": str(self.org / "inbox.org"),
            "org_todo_keywords": ["TODO", "|", "DONE"],
            "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "DROPPED",
                                  "RESEARCHED"],
            "data_dir": str(root / "data"), "config_dir": str(root / "cfg"),
            "specs_dir": str(self.specs), "nw_checkout": str(self.repo),
            "develops_nw": True,                    # SPEC-0861: nw's own project is listed
            "outbox_dir": str(self.outbox),
            "outbox_targets": {"boardwright": {"repo_path": str(self.board)}},
        }

    def spec(self, sid, *, where=None, body="", status="accepted", kind=None, **fm):
        """Write spec `sid` internally (`SPEC-N`) or to `where` (a directory)."""
        number = sid.split("-")[1]
        directory = where or self.specs
        directory.mkdir(parents=True, exist_ok=True)
        name = f"{number}-s.md" if sid.startswith("SPEC-") else f"{sid}-s.md"
        meta = {"id": sid, "title": sid, "status": status, "created": "2026-12-20",
                **({"kind": kind} if kind else {}), **fm}
        lines = [f"{k}: {json.dumps(v) if isinstance(v, list) else v}" for k, v in meta.items()]
        path = directory / name
        path.write_text("---\n" + "\n".join(lines) + "\n---\n" + body)
        return path

    def epic(self, sid, *items, **kw):
        body = "## Breakdown / sub-specs\n\n" + "".join(f"- [ ] {i}\n" for i in items)
        return self.spec(sid, kind="epic", body=body, **kw)

    def idea(self, iid, *, state="IDEA", created="2026-12-01", title=None, **props):
        props = {"ID": iid, "CREATED": f"[{created} Tue 10:00]",
                 **{k.upper(): v for k, v in props.items()}}
        drawer = "".join(f":{k}: {v}\n" for k, v in props.items())
        with open(self.org / "ideas.org", "a") as fh:
            fh.write(f"* {state} {title or iid}\n:PROPERTIES:\n{drawer}:END:\n")

    def campaign(self, cid, *, state="QUEUED", **fields):
        directory = self.root / "data" / "agentic" / "campaigns" / cid
        directory.mkdir(parents=True)
        doc = {"id": cid, "state": state, "created_at": "2026-12-20T00:00:00", **fields}
        (directory / "state.json").write_text(json.dumps(doc))
        return doc


def without_names_files(tree: dict) -> dict:
    """A data-dir listing without what a dashboard build may write (SPEC-0692): the link cache
    and the unmerged-spec cache (SPEC-0753), the colors file and its lock."""
    own = ("cache", "identity-links.json", "identity-unmerged.json", "project-colors.json",
           "project-colors.json.lock")
    return {k: v for k, v in tree.items() if Path(k).name not in own}
