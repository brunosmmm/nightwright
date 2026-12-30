"""SPEC-0988: a run with `-m integration` says at its end where its time went."""
import platform
import time

import yaml

SLOWEST = 30


class TimingSummary:
    """The plugin `tests/conftest.py` registers in a serial run or the xdist controller."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._start = None          # when the session started
        self._first = None          # when the first test started
        self._tests = {}            # nodeid -> seconds
        self._workers = {}          # worker id -> [summed seconds, arrival of its last report]

    def pytest_sessionstart(self, session):
        self._start = self._clock()

    def pytest_runtest_logreport(self, report):
        now = self._clock()
        if self._first is None:
            self._first = now - report.duration
        node = getattr(report, "node", None)        # set by xdist; a serial run is one worker
        worker = self._workers.setdefault("" if node is None else node.gateway.id, [0.0, now])
        worker[0] += report.duration
        worker[1] = now
        self._tests[report.nodeid] = self._tests.get(report.nodeid, 0.0) + report.duration

    def lines(self):
        """The summary without its `timing: ` prefix; empty when no test reported."""
        if not self._tests:
            return []
        wall = self._clock() - self._start
        sums = [summed for summed, _ in self._workers.values()]
        ends = [end for _, end in self._workers.values()]
        phase = max(ends) - self._first
        summed = sum(sums)
        busy = summed / (len(sums) * phase) if phase > 0 else 0.0
        slowest = sorted(self._tests.items(), key=lambda item: (-item[1], item[0]))[:SLOWEST]
        return [
            f"workers={len(sums)} wall={wall:.1f}s test-phase={phase:.1f}s "
            f"tests={len(self._tests)} summed={summed:.1f}s busy={busy:.0%}",
            f"last report per worker spread {max(ends) - min(ends):.1f}s; "
            f"summed time per worker {min(sums):.1f}s to {max(sums):.1f}s",
            f"libyaml={'yes' if yaml.__with_libyaml__ else 'no'} "
            f"python={platform.python_version()}",
            "slowest tests (setup+call+teardown):",
            *(f"  {seconds:.1f}s {nodeid}" for nodeid, seconds in slowest),
        ]

    def pytest_terminal_summary(self, terminalreporter):
        for line in self.lines():
            terminalreporter.write_line(f"timing: {line}")
