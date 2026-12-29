"""SPEC-0984: the files a run with `-m integration` need not collect. A mark is written in the file
that applies it, so a test file without the word holds no integration test;
`tests/test_guard_registry.py` forbids the ways around that."""
from pathlib import Path

TESTS = Path(__file__).resolve().parent
MARK = "integration"


def ignores(path, markexpr, tests=TESTS):
    """True when a run with `-m <markexpr>` can skip collecting `path`, else None (pytest's "no
    opinion"): the expression is exactly `integration` and `path` is a `test_*.py` file under
    `tests` whose bytes never name the mark."""
    path = Path(path)
    if (markexpr.strip() != MARK or not path.name.startswith("test_") or path.suffix != ".py"
            or not path.is_relative_to(tests) or not path.is_file()):
        return None
    return None if MARK.encode() in path.read_bytes() else True
