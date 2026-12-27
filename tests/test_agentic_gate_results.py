"""SPEC-0284: gate result parsing (pytest summary line, JUnit XML)."""
import pytest

from nightwright.agentic import gate_results as GR

pytestmark = pytest.mark.fast


def test_pytest_full_summary_line():
    log = ("FAILED tests/a.py::test_x - assert 0\nFAILED tests/a.py::test_y\n"
           "=== 2 failed, 120 passed, 3 skipped in 4.50s ===\n")
    s = GR.parse_pytest(log)
    assert (s["format"], s["failed"], s["passed"], s["skipped"], s["errors"]) == \
        ("pytest", 2, 120, 3, 0)
    assert s["failing"] == ["tests/a.py::test_x", "tests/a.py::test_y"]


def test_pytest_quiet_summary_line_with_duration_suffix():
    s = GR.parse_pytest("1 failed, 4 passed in 0.12s\n")
    assert (s["failed"], s["passed"]) == (1, 4)
    s = GR.parse_pytest("2 passed in 1.00s (0:00:01)\n")
    assert (s["failed"], s["passed"]) == (0, 2)


def test_pytest_xdist_summary_line():
    """SPEC-0309: `-n 4` keeps the final summary line in the serial format; the per-worker
    banner and progress lines around it must not be taken for counts."""
    log = ("created: 4/4 workers\n4 workers [4077 items]\n"
           "...s......................................................... [  1%]\n"
           "FAILED tests/a.py::test_x - assert 0\n"
           "=========== 1 failed, 4076 passed, 3 skipped in 301.22s (0:05:01) ===========\n")
    s = GR.parse_pytest(log)
    assert (s["failed"], s["passed"], s["skipped"], s["errors"]) == (1, 4076, 3, 0)
    assert s["failing"] == ["tests/a.py::test_x"]
    s = GR.parse_pytest("4077 passed, 3 skipped in 301.22s (0:05:01)\n")      # the `-q` form
    assert (s["failed"], s["passed"], s["skipped"]) == (0, 4077, 3)


@pytest.mark.parametrize("line,n", [("=== 1 error in 0.1s ===", 1),
                                    ("=== 2 errors in 0.1s ===", 2),
                                    ("1 passed, 2 errors in 0.1s", 2)])
def test_pytest_error_forms(line, n):
    assert GR.parse_pytest(line)["errors"] == n


def test_pytest_last_summary_wins_and_no_summary_raises():
    s = GR.parse_pytest("=== 1 failed in 1s ===\nnoise\n=== 3 passed in 2s ===\n")
    assert (s["failed"], s["passed"]) == (0, 3)
    with pytest.raises(ValueError, match="no pytest summary line"):
        GR.parse_pytest("Traceback\nboom\n")
    with pytest.raises(ValueError):
        GR.parse_pytest("=== no tests ran in 0.01s ===")


def test_pytest_failing_ids_error_dedupe_and_cap():
    lines = ["FAILED t.py::a - x", "ERROR t.py::b", "FAILED t.py::a - again"]
    lines += [f"FAILED t.py::t{i}" for i in range(80)]
    s = GR.parse_pytest("\n".join(lines) + "\n=== 82 failed in 1s ===\n")
    assert s["failing"][:3] == ["t.py::a", "t.py::b", "t.py::t0"]
    assert len(s["failing"]) == GR.MAX_FAILING == 50


JUNIT_SUITE = """<testsuite name="s" tests="5">
  <testcase classname="m.A" name="ok"/>
  <testcase classname="m.A" name="bad"><failure message="x"/></testcase>
  <testcase classname="m.B" name="boom"><error message="y"/></testcase>
  <testcase classname="m.B" name="skip"><skipped/></testcase>
  <testcase classname="m.B" name="ok2"/>
</testsuite>"""


def test_junit_testsuite_and_testsuites(tmp_path):
    f = tmp_path / "r.xml"
    f.write_text(JUNIT_SUITE)
    s = GR.parse_junit(f)
    assert (s["passed"], s["failed"], s["errors"], s["skipped"]) == (2, 1, 1, 1)
    assert s["failing"] == ["m.A::bad", "m.B::boom"]
    f.write_text(f"<testsuites>{JUNIT_SUITE}{JUNIT_SUITE}</testsuites>")
    s = GR.parse_junit(f)
    assert (s["passed"], s["failed"]) == (4, 2)


def test_junit_cap_and_size_limit(tmp_path):
    f = tmp_path / "r.xml"
    cases = "".join(f'<testcase classname="c" name="t{i}"><failure/></testcase>' for i in range(70))
    f.write_text(f"<testsuite>{cases}</testsuite>")
    s = GR.parse_junit(f)
    assert s["failed"] == 70 and len(s["failing"]) == 50
    f.write_text(JUNIT_SUITE)
    with pytest.raises(ValueError, match="larger than"):
        GR.MAX_JUNIT_BYTES, old = 10, GR.MAX_JUNIT_BYTES
        try:
            GR.parse_junit(f)
        finally:
            GR.MAX_JUNIT_BYTES = old


def test_parse_dispatch_and_error_form(tmp_path):
    log = tmp_path / "g.log"
    log.write_text("garbage\n")
    assert GR.parse(None, log, tmp_path) is None
    err = GR.parse({"format": "pytest"}, log, tmp_path)
    assert err == {"format": "pytest", "error": "no pytest summary line"}
    (tmp_path / "bad.xml").write_text("<testsuite><oops")
    err = GR.parse({"format": "junit", "path": "bad.xml"}, log, tmp_path)
    assert err["format"] == "junit" and err["error"] and "failed" not in err
    err = GR.parse({"format": "junit", "path": "missing.xml"}, log, tmp_path)
    assert err["error"]
    (tmp_path / "ok.xml").write_text(JUNIT_SUITE)
    assert GR.parse({"format": "junit", "path": "ok.xml"}, log, tmp_path)["failed"] == 1


def test_pytest_xfail_xpass_warnings_are_not_counted():
    s = GR.parse_pytest("=== 1 failed, 2 passed, 3 xfailed, 1 xpassed, 4 warnings in 0.1s ===")
    assert (s["failed"], s["passed"], s["errors"], s["skipped"]) == (1, 2, 0, 0)


def test_junit_stale_file_is_refused(tmp_path):
    f = tmp_path / "r.xml"
    f.write_text("<testsuite><testcase classname='c' name='t'/></testsuite>")
    mtime = f.stat().st_mtime_ns
    assert GR.parse_junit(f, mtime)["passed"] == 1
    with pytest.raises(ValueError, match="stale"):
        GR.parse_junit(f, mtime + 1)
    assert "stale" in GR.parse({"format": "junit", "path": "r.xml"}, tmp_path / "x.log",
                               tmp_path, mtime + 1)["error"]


# ---- failure lines (SPEC-0784) ------------------------------------------------------------

def _lines(tmp_path, text, root=None, name="gate.log"):
    log = tmp_path / name
    log.write_text(text, encoding="utf-8")
    return GR.failure_lines(log, root or tmp_path / "wt")


@pytest.mark.parametrize("line,name", [
    # FAIL / FAILED / ERROR with a path, a `::` id or a file name
    (" FAIL  tests/pcb.test.ts > the pinned pcb has the flags",
     "tests/pcb.test.ts > the pinned pcb has the flags"),
    ("FAIL src/app.test.js", "src/app.test.js"),
    ("FAIL app.test.jsx", "app.test.jsx"),
    ("FAILED tests/test_a.py::test_x - assert 1 == 2", "tests/test_a.py::test_x"),
    ("FAILED tests/test_a.py::test_x[1 2] - boom", "tests/test_a.py::test_x[1 2]"),
    ("ERROR tests/test_a.py - ImportError: nope", "tests/test_a.py"),
    ("ERROR mod::test_y", "mod::test_y"),
    # ` - ` further along a name that is no pytest id is part of the name
    ("FAIL tests/a.ts > parses a - b", "tests/a.ts > parses a - b"),
    ("FAIL\texample.com/m/pkg\t0.012s", "example.com/m/pkg"),
    # FAIL: and --- FAIL:
    ("FAIL: test_x (tests.test_a.ATest)", "test_x (tests.test_a.ATest)"),
    ("--- FAIL: TestThing (0.00s)", "TestThing"),
    ("    --- FAIL: TestThing/sub_case (1.25s)", "TestThing/sub_case"),
    # unittest errors
    ("ERROR: test_x (tests.test_a.ATest.test_x)", "test_x (tests.test_a.ATest.test_x)"),
    ("ERROR: test_x (tests.test_a.ATest.test_x) (i=1)",
     "test_x (tests.test_a.ATest.test_x) (i=1)"),
    # cargo, jest
    ("test parser::tests::empty ... FAILED", "parser::tests::empty"),
    ("  ● Cart › adds an item (5 ms)", "Cart › adds an item"),
    # tsc, both layouts
    ("src/a.ts(3,7): error TS2322: Type 'x' is not assignable.",
     "src/a.ts error TS2322: Type 'x' is not assignable."),
    ("src/a.ts:3:7 - error TS2322: Type 'x' is not assignable.",
     "src/a.ts error TS2322: Type 'x' is not assignable."),
])
def test_failure_line_forms_with_and_without_color(tmp_path, line, name):
    assert _lines(tmp_path, line + "\n") == [name]
    colored = "\x1b[41m\x1b[1m" + line.replace(" ", " \x1b[22m", 1) + "\x1b[0m\x1b[K\n"
    assert _lines(tmp_path, colored) == [name]


@pytest.mark.parametrize("line", [
    "tests/test_a.py::test_x PASSED", " ✓ tests/pcb.test.ts (3 tests) 12ms",
    "ok  \texample.com/m/pkg\t0.012s", "test parser::tests::empty ... ok",
    "--- PASS: TestThing (0.00s)", "PASS src/app.test.js",
    "FAILED (failures=2)", " Test Files  1 failed | 3 passed (4)", "Tests  2 failed | 5 passed",
    "=== 1 failed, 2 passed in 0.10s ===", "test result: FAILED. 1 passed; 1 failed",
    "Error: script failed", "npm error code 1", "npm ERR! Test failed.",
    "ERROR: Command failed (see npm.log)", "ERROR: something broke", "FAIL", "● Console",
    "error TS5058: The specified path does not exist.",
])
def test_lines_of_no_form_give_nothing(tmp_path, line):
    assert _lines(tmp_path, line + "\n") == []


def test_failure_lines_ignore_what_differs_between_two_runs(tmp_path):
    real = tmp_path / "wt-a"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    other = tmp_path / "wt-b"
    one = (f"FAIL {link}/tests/a.test.ts > adds 0.012s\n"
           f"FAILED {real.resolve()}/tests/test_b.py::test_b - boom\n"
           f"{link}/src/c.ts(1,2): error TS1005: ';' expected.\n"
           "--- FAIL: TestD (0.10s)\n")
    two = ("\x1b[31m--- FAIL: TestD (3.00s)\x1b[0m\n"
           f"{other}/src/c.ts:40:9 - error TS1005: ';' expected.\n"
           f"FAILED {other}/tests/test_b.py::test_b - another message\n"
           f"FAIL   {other}/tests/a.test.ts  >  adds (5 ms)\n"
           f"FAIL {other}/tests/a.test.ts > adds 0.12s\n")
    want = ["TestD", "src/c.ts error TS1005: ';' expected.", "tests/a.test.ts > adds",
            "tests/test_b.py::test_b"]
    assert _lines(tmp_path, one, link) == want
    assert _lines(tmp_path, two, other) == want
    assert _lines(tmp_path, two.replace("test_b", "test_c"), other) != want


@pytest.mark.parametrize("one,two", [
    # a ` - ` in a title or a doctest name is no message
    ("● API - users › returns 404", "● API - users › rejects bad input"),
    ("test src/lib.rs - parse (line 3) ... FAILED", "test src/lib.rs - parse (line 9) ... FAILED"),
    ("test tests::a - should panic ... FAILED", "test tests::a ... FAILED"),
    ("--- FAIL: TestA - one", "--- FAIL: TestA - two"),
    # a title that ends in a whole number of seconds is no timing
    ("FAIL tests/a.ts > waits 5s", "FAIL tests/a.ts > waits 10s"),
    ("● Poll › retries after 200ms", "● Poll › retries after 500ms"),
])
def test_different_failures_keep_different_names(tmp_path, one, two):
    first = _lines(tmp_path, one + "\n")
    assert first and first != _lines(tmp_path, two + "\n", name="two.log")


def test_only_one_trailing_duration_is_cut(tmp_path):
    assert _lines(tmp_path, "--- FAIL: waits 1.5s (0.00s)\n") == ["waits 1.5s"]
    assert _lines(tmp_path, "FAIL src/a.test.js (5.2 s)\n") == ["src/a.test.js"]


def test_long_lines_are_cut_before_they_are_matched(tmp_path, monkeypatch):
    seen = []
    real = GR._failure_name

    def spy(line):
        seen.append(len(line))
        return real(line)
    monkeypatch.setattr(GR, "_failure_name", spy)
    long = ("FAIL " + "a::" * 100_000 + "\nFAIL: x" + " " * 100_000 + "y\n"
            "FAILED tests/a.py::t - " + "m" * 100_000 + "\n")
    assert _lines(tmp_path, long) == sorted([("a::" * 100)[:300], "tests/a.py::t", "x"])
    assert max(seen) == GR.MAX_LINE_CHARS


def test_failure_lines_are_sorted_distinct_and_bounded(tmp_path):
    assert _lines(tmp_path, "FAIL: test_a2\nFAIL: test_a1\nFAIL: test_a2\n") == \
        ["test_a1", "test_a2"]
    many = "".join(f"FAIL: t{i:03d}\n" for i in reversed(range(GR.MAX_FAILING + 5)))
    assert _lines(tmp_path, many) == [f"t{i:03d}" for i in range(GR.MAX_FAILING)]
    assert _lines(tmp_path, "FAIL: " + "x" * 400 + "\n") == ["x" * 300]


def test_failure_lines_of_an_empty_unreadable_or_binary_log(tmp_path):
    assert _lines(tmp_path, "") == []
    assert GR.failure_lines(tmp_path / "gone.log", tmp_path) == []
    assert GR.failure_lines(tmp_path, tmp_path) == []          # a directory
    log = tmp_path / "raw.log"
    log.write_bytes(b"\xff\xfe junk\nFAIL: test_\xff\nFAIL: test_ok\n")
    assert GR.failure_lines(log, tmp_path / "wt") == ["test_ok", "test_\ufffd"]


def test_failure_lines_when_the_root_cannot_be_resolved(tmp_path, monkeypatch):
    def refuse(self, *a, **kw):
        raise OSError("no")
    monkeypatch.setattr(GR.Path, "resolve", refuse)
    assert _lines(tmp_path, f"FAIL {tmp_path}/wt/tests/a.ts > x\n") == ["tests/a.ts > x"]
