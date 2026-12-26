"""`yaml.safe_load` through libyaml when that is available and safe (~10x faster). Stdlib and
PyYAML only, so any module can import it. Errors are `yaml.YAMLError`, worded as the pure
Python loader words them."""
import re

import yaml

_C_MAX_FLOW = 64
# A line that opens with a long run of indentation / block indicators (each can nest a level).
_DEEP_PREFIX_RE = re.compile(r"(?m)^[ \-?:]{64}")


def c_loader_safe(text) -> bool:
    """True when libyaml gives the same answer as the pure Python loader without risk. libyaml's
    composer recurses in C with no depth check (deep nesting kills the process), so only text
    whose nesting is bounded (few flow brackets, shallow indentation) goes to it. Tabs are
    accepted by libyaml where PyYAML rejects them. Anything but `str` stays on the pure loader."""
    return (isinstance(text, str)
            and "\t" not in text
            and text.count("[") + text.count("{") <= _C_MAX_FLOW
            and _DEEP_PREFIX_RE.search(text) is None)


def safe_load(source):
    """`yaml.safe_load(source)` for a string, bytes or file. Any libyaml error is re-run through
    the pure Python loader, so errors are unchanged."""
    stream = source if hasattr(source, "read") else None
    text = stream.read() if stream is not None else source
    loader = getattr(yaml, "CSafeLoader", None)
    if loader is not None and c_loader_safe(text):
        try:
            return yaml.load(text, Loader=loader)
        except yaml.YAMLError:
            pass
    if stream is not None:
        stream.seek(0)                  # the pure loader reads it itself: errors name the file
    return yaml.safe_load(source)
