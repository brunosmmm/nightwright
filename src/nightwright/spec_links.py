"""SPEC-0677: the one reader of the link fields (`source_idea`, `parent`, `:EPIC:`).

The literal `none` records a decided absence. Every reader that treats a link field as an id goes
through `link_value`; only `nightwright.identity` tells `none` from a missing link. No imports:
`tools/spec_lint.py` loads this file by path, without the package."""

NONE = "none"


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
