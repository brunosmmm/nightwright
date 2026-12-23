"""SPEC-0634: `_upload` sends all of `data` to a child that reads late. Not `remote`: the
affected-tests gate leaves that tier out, and this runs on the gate's own interpreter."""
import sys
import threading

import pytest

from nightwright.agentic import remote_gates as RG

pytestmark = pytest.mark.fast

# reads nothing for several `_POLL_S`, then everything
_LATE = "import sys, time; time.sleep(1); print(len(sys.stdin.buffer.read()))"


def test_a_big_upload_reaches_a_child_that_reads_late():
    data = b"x" * (4 << 20)                 # far more than a pipe buffer
    p = RG._upload([sys.executable, "-c", _LATE], data, 20.0, threading.Event())
    assert p.returncode == 0 and p.stdout.split() == [str(len(data)).encode()]
