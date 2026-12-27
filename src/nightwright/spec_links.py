"""SPEC-0677: the one reader of the link fields (`source_idea`, `parent`, `:EPIC:`).

The literal `none` records a decided absence. Every reader that treats a link field as an id goes
through `link_value`; only `nightwright.identity` tells `none` from a missing link. No imports:
`tools/spec_lint.py` loads this file by path, without the package."""

NONE = "none"
KEYS = ("source_idea", "parent")
# SPEC-0726, SPEC-0730: `nw queue add`, `nw spec new` and `nw spec reserve` refuse a missing or
# conflicting link on an item created on or after this day; an older or undated one passes with a
# warning. Read at call time (tests move it).
LINKS_REQUIRED_FROM = "2026-12-28"


def raw_value(mapping, key) -> str:
    """The stripped text of a link field, `none` included; "" when absent."""
    return str((mapping or {}).get(key) or "").strip()


def is_none(mapping, key) -> bool:
    """The absence was decided: the value is the literal `none`."""
    return raw_value(mapping, key).lower() == NONE


def link_value(mapping, key) -> str | None:
    """The stripped value of a link field, or None when it is absent or `none`."""
    value = raw_value(mapping, key)
    return None if not value or value.lower() == NONE else value


def missing_link_keys(mapping) -> list:
    """SPEC-0707: the required link keys a spec lacks (line absent or value empty). `source_idea`
    is not required beside a `source_request`, nor `parent` on an epic."""
    exempt = {"source_idea": bool(raw_value(mapping, "source_request")),
              "parent": raw_value(mapping, "kind") == "epic"}
    return [k for k in KEYS if not exempt[k] and not raw_value(mapping, k)]


def missing_link_message(key) -> str:
    return f"missing '{key}' (write `{key}: {NONE}` to record that there is none)"
