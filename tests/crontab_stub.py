"""SPEC-0963: a stand-in `crontab`, named by `NW_CRONTAB`; the table is a file beside it."""
from pathlib import Path

_SCRIPT = """#!/bin/sh
d=$(dirname "$0")
echo "$1 $LC_ALL" >> "$d/calls"
if [ -f "$d/mode" ]; then . "$d/mode"; fi
if [ "$1" = -l ]; then
    [ -f "$d/tab" ] || { echo "no crontab for someone" >&2; exit 1; }
    cat "$d/tab"
else
    cat > "$d/tab"
fi
"""


class Crontab:
    def __init__(self, tmp: Path, monkeypatch):
        self.dir = tmp / "cron"
        self.dir.mkdir()
        script = self.dir / "crontab"
        script.write_text(_SCRIPT)
        script.chmod(0o755)
        monkeypatch.setenv("NW_CRONTAB", str(script))

    def put(self, text: bytes) -> None:
        (self.dir / "tab").write_bytes(text)

    def text(self) -> bytes | None:
        """The table; None when the user has none."""
        path = self.dir / "tab"
        return path.read_bytes() if path.exists() else None

    def lines(self) -> list:
        return (self.text() or b"").decode().splitlines()

    def calls(self) -> list:
        path = self.dir / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def writes(self) -> int:
        return sum(c.startswith("- ") for c in self.calls())

    def mode(self, snippet: str) -> None:
        """Shell run before the stand-in answers; `$1` is `-l` or `-`."""
        (self.dir / "mode").write_text(snippet + "\n")
