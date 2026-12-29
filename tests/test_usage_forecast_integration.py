"""SPEC-0900: a fan-out the forecast trimmed, across a restart and a usage limit."""
import threading

import pytest
from fanout_support import (A, B, PersonaRunner, b_entry, drive, e2e,  # noqa: F401
                            impl_done, review as review_entry, second_reviewer, starts)
from test_usage_forecast import level
from waits import WAIT_S

from nightwright.agentic import persona_gate as PG
from nightwright.agentic import queue as Q
from nightwright.agentic import runner as R
from nightwright.agentic import runproc as RP
from nightwright.agentic import store as S

pytestmark = pytest.mark.integration


class Restartable(PersonaRunner):
    """A restart can be staged: the first run of each persona in `hang` stays in flight until
    the runner dies (`dead`) and gives no result; the adopting runner's call runs it."""
    detachable = True

    def __init__(self, scripts, hang):
        super().__init__(scripts)
        self.hang, self.dead = set(hang), threading.Event()

    def run(self, req, hooks=None):
        if req.persona not in self.hang:
            return super().run(req)
        self.hang.discard(req.persona)
        R._save_inputs(req)
        RP.write_json_atomic(req.run_dir / "request.json", R._request_doc(req, S.now_iso()))
        self.dead.wait(WAIT_S)
        return R.DETACHED


def to_reviewing(cfg, cid, runner):
    for _ in range(8):
        Q.tick(cfg, runner=runner)
        if S.read_state(cfg, cid)["state"] == "REVIEWING":
            return
    raise AssertionError(S.read_state(cfg, cid)["state"])


@pytest.mark.parametrize("cap", [None, 2])
@pytest.mark.parametrize("trimmed", [True, False])
def test_a_restarted_runner_knows_what_the_forecast_held(e2e, cap, trimmed):
    cfg, cid, repo, _ = e2e({})
    if cap:
        cfg["agentic"]["workers"] = {"max_personas": cap}
    runner = Restartable({"implementer": [impl_done()], A: [review_entry("pass")],
                          B: [b_entry("pass")]}, hang=(A,) if trimmed else (A, B))
    to_reviewing(cfg, cid, runner)
    if trimmed:
        level(cfg, 98)                                          # one reviewer of 0.78 fits
    pool = Q.StepPool()
    Q.tick(cfg, runner=runner, pool=pool)                       # the review starts
    Q.tick(cfg, runner=runner, pool=pool)                       # in flight: the gate is not asked
    assert pool.flights and PG.read_holds(cfg) == {}
    runner.dead.set()
    pool.detach_force()
    pool.shutdown()
    drive(cfg, runner)                                          # a new runner adopts
    st = S.read_state(cfg, cid)
    assert st["state"] == "MERGED", st
    assert starts(cfg, cid) == ["001-implementer", f"002-{A}", f"003-{B}"]
    assert [r for r in Q.read_journal(cfg) if r["kind"] == "adopt"]
    notes = [e["text"] for e in S.read_ledger(cfg, cid, types=["note"])
             if e["text"].startswith(("usage limit:", "persona cap:"))]
    assert notes == ([f"usage limit: {B} wait for room under the usage limit"] if trimmed
                     else [])
    assert not st["counters"].get("review_retries_by_persona")


WALLED = {"persona": A, "api_error": {"status": 429, "message": "You've hit your 5-hour limit"}}


@pytest.mark.parametrize("entry,used,after", [
    (WALLED, 0, 0), (WALLED, Q.REVIEW_RETRY_MAX, Q.REVIEW_RETRY_MAX),
    ({"persona": A, "malformed": True}, 0, 1)],
    ids=["usage-limit", "usage-limit-no-retry-left", "other-failure"])
def test_a_trimmed_fan_out_charges_no_retry_for_a_usage_limit(e2e, entry, used, after):
    cfg, cid, repo, runner = e2e({"implementer": [impl_done()], A: [entry]})
    to_reviewing(cfg, cid, runner)
    st = S.read_state(cfg, cid)
    st["counters"]["review_retries_by_persona"] = {A: used} if used else {}
    S.write_state(cfg, cid, st)
    level(cfg, 98)
    Q.tick(cfg, runner=runner)
    st = S.read_state(cfg, cid)
    assert (st["state"], st.get("park")) == ("REVIEWING", None)
    assert st["counters"].get("review_retries_by_persona", {}).get(A, 0) == after
    assert starts(cfg, cid)[-1] == f"002-{A}"
    assert (PG.usage_until(cfg) is not None) is (entry is WALLED)
