"""SPEC-0791: what four roles are told about pictures in a project with a system map, unless its
`docs/specs/map/_map.yaml` says `pictures: false` (SPEC-0793). The texts are beside the persona
templates."""
from __future__ import annotations

from pathlib import Path

from .. import pictures, system_map
from . import gitops as git

PERSONAS = ("spec_writer", "spec_reviewer", "implementer", "conformance_reviewer")
RULES = "picture_rules.md"
_DIR = Path(__file__).resolve().parent / "personas"
_HEADING = "### Picture against changed files"


def _text(name) -> str:
    return (_DIR / name).read_text(encoding="utf-8").strip()


def note(persona, root, *, worktree=None, base=None, spec_path=None) -> str:
    """The picture note of `persona` for the project at `root`: the role's text, then the shared
    rules. "" when the switch is off or the role gets none. The conformance reviewer's note also
    compares the picture of the spec at `spec_path` with what `worktree` changed since `base`."""
    if persona not in PERSONAS or not system_map.pictures_on(root):
        return ""
    texts = [_text(f"pictures_{persona}.md"), _text(RULES)]
    if persona == "conformance_reviewer":
        texts.insert(1, _against(worktree, base, spec_path))
    return "\n\n".join(t for t in texts if t)


def append(prompt, text) -> str:
    return prompt.rstrip("\n") + "\n\n" + text + "\n"


def _changed(worktree, base) -> dict:
    """`{path: A, M or D}` of the worktree against its merge base with `base`: committed,
    uncommitted and untracked; a rename is a delete and an add."""
    fork = git.git(worktree, "merge-base", base, "HEAD").stdout.strip()
    fields = git.git(worktree, "diff", "--name-status", "--no-renames", "-z", fork,
                     "--").stdout.split("\0")
    changed = {path: status if status in ("A", "D") else "M"
               for status, path in zip(fields[::2], fields[1::2])}
    new = git.git(worktree, "ls-files", "--others", "--exclude-standard", "-z").stdout
    changed.update((path, "A") for path in new.split("\0") if path)
    return changed


def _against(worktree, base, spec_path) -> str:
    """The comparison section, or "" without a spec (a red-base fix) or for a spec with no
    `design change` picture. It never raises: whatever cannot be read leaves the files not
    compared."""
    if spec_path is None:
        return ""
    try:
        content, _ = pictures.read(Path(spec_path).read_text(encoding="utf-8"))
        if not any(p["type"] == "design change" for p in (content or {}).get("pictures", [])):
            return ""
        changed = _changed(worktree, base)
        files = system_map._current_files(worktree)
        if files is None:
            raise OSError("the project's files cannot be listed")
        lines = pictures.compare(content, changed, files)
    except Exception:           # a hint for a reviewer must not stop a campaign step
        return f"{_HEADING}\n\nThe files were not compared."
    body = "\n".join(f"- {line}" for line in lines) if lines else "No mismatch."
    return f"{_HEADING}\n\n{body}"
