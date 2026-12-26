#!/usr/bin/env python3
"""SPEC-0620: WCAG 2.1 contrast of the dashboard's declared colour token pairs, light and dark.

    python3 tools/dashboard_contrast.py [STYLESHEET]

Prints one line per pair and scheme. Exits 1, naming the pair, if a pair is below its threshold
or one of its tokens is missing (or is not a hex colour), else 0."""
from __future__ import annotations

import re
import sys
from pathlib import Path

DEFAULT_CSS = Path(__file__).resolve().parent.parent / "src/nightwright/agentic/dashboard/static/app.css"

TEXT, NON_TEXT = 4.5, 3.0
PAIRS: list[tuple[str, str, float]] = (
    [(fg, bg, TEXT)
     for fg in ("--fg", "--muted", "--c-ok", "--c-wait", "--c-repeat", "--c-fail", "--c-cost",
                "--c-cost-near")
     for bg in ("--bg", "--card")]
    + [("--c-on-ok", "--c-ok", TEXT), ("--c-on-fail", "--c-fail", TEXT),
       ("--c-on-wait", "--c-wait", TEXT)]
    + [("--fg", f"--c-time-{n}", TEXT) for n in range(1, 5)]
    + [("--c-queue", "--card", NON_TEXT), ("--grey", "--card", NON_TEXT)]
    # SPEC-0638: text on the roadmap's tinted blocks and on its inverted panel
    + [(fg, tint, TEXT) for fg in ("--fg", "--muted") for tint in ("--c-ok/12", "--c-wait/12")]
    # SPEC-0657: the code of a diff on its removed rows (added rows are the --c-ok tint above)
    + [(fg, "--c-fail/12", TEXT) for fg in ("--fg", "--muted")]
    + [("--card", "--fg", TEXT)]                # also the roadmap's tag without a slot (SPEC-0690)
    # SPEC-0692, SPEC-0690: a project tag (`--card` on its color; inverted on the needs-you bar)
    + [("--card", f"--pj-{n}", TEXT) for n in range(1, 9)]
    + [(f"--pj-{n}", "--c-on-wait", TEXT) for n in range(1, 9)]
)

ROOT = re.compile(r":root\s*\{([^{}]*)\}")                  # the bare block, never `:root[…]`
LIGHT_DARK = re.compile(r"light-dark\(\s*([^,()]+?)\s*,\s*([^,()]+?)\s*\)")


def _declarations(body: str) -> dict[str, str]:
    return {k.strip(): v.strip() for k, _, v in (d.partition(":") for d in body.split(";")) if k.strip()}


def schemes(css: str) -> dict[str, dict[str, str]]:
    """The declarations of the bare `:root` block per scheme. `light-dark(a, b)` gives `a` to
    light and `b` to dark; any other value is light's only, so a token without a dark value is
    missing there, not inherited."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    root = ROOT.search(css)
    light, dark = {}, {}
    for name, value in (_declarations(root.group(1)) if root else {}).items():
        both = LIGHT_DARK.fullmatch(value)
        if both:
            light[name], dark[name] = both.groups()
        else:
            light[name] = value
    return {"light": light, "dark": dark}


def luminance(colour: str) -> float:
    m = re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})", colour)
    if not m:
        raise ValueError(f"not a hex colour: {colour!r}")
    digits = m.group(1)
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    r, g, b = (int(digits[i:i + 2], 16) / 255 for i in (0, 2, 4))
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(a: str, b: str) -> float:
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def mix(colour: str, into: str, percent: int) -> str:
    """CSS `color-mix(in srgb, colour percent%, into)` of two hex colours."""
    def channels(c: str) -> list[int]:
        luminance(c)                                        # raises on anything but a hex colour
        digits = c[1:] if len(c) == 7 else "".join(d * 2 for d in c[1:])
        return [int(digits[i:i + 2], 16) for i in (0, 2, 4)]
    pairs = zip(channels(colour), channels(into))
    return "#" + "".join(f"{round((a * percent + b * (100 - percent)) / 100):02x}" for a, b in pairs)


def check(css: str) -> tuple[list[str], bool]:
    """`(report lines, all pairs pass)`."""
    lines, ok = [], True
    for scheme, tokens in schemes(css).items():
        for fg, bg, minimum in PAIRS:
            name = f"{scheme} {fg} on {bg}"
            bg_token, _, percent = bg.partition("/")          # `--token/N`: N% of it in --card
            missing = [t for t in (fg, bg_token, *(["--card"] if percent else [])) if t not in tokens]
            if missing:
                lines.append(f"FAIL {name}: missing {', '.join(missing)}")
                ok = False
                continue
            try:
                back = tokens[bg_token]
                if percent:
                    back = mix(back, tokens["--card"], int(percent))
                value = ratio(tokens[fg], back)
            except ValueError as e:
                lines.append(f"FAIL {name}: {e}")
                ok = False
                continue
            passed = value >= minimum
            ok = ok and passed
            lines.append(f"{'ok  ' if passed else 'FAIL'} {name}: {value:.2f}:1 (min {minimum}:1)")
    return lines, ok


def main(argv: list[str]) -> int:
    path = Path(argv[0]) if argv else DEFAULT_CSS
    lines, ok = check(path.read_text("utf-8"))
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
