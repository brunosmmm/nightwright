"""Parallel gate groups inside one worker job (SPEC-0714).

Neighboring gates with the same `parallel: <group>` run at the same time. Each takes its own
request out of the job's allocation, in config order, and waits while it does not fit; a
request larger than the allocation is cut to it, so the head of the line always starts."""
from __future__ import annotations

import contextvars
import threading
from concurrent.futures import ThreadPoolExecutor

KEY = "parallel"


def steps(gates) -> list[list]:
    """`gates` as the steps a worker runs one after another: a group's gates, or one gate."""
    out: list[list] = []
    for g in gates or []:
        if out and g.get(KEY) and out[-1][-1].get(KEY) == g[KEY]:
            out[-1].append(g)
        else:
            out.append([g])
    return out


def check(problems: list, gates, tiers) -> None:
    """Config validation: a group's gates are neighbors in every tier (`tiers`: the gate list
    of each), and none declares `writes`."""
    for g in gates:
        if g.get(KEY) and g.get("writes"):
            problems.append(f"gate {g.get('name')!r}: writes cannot be combined with parallel "
                            f"(the group's other gates would see the tree change)")
    split = set()
    for tier in tiers:
        names = [s[0][KEY] for s in steps(tier) if s[0].get(KEY)]
        split.update(n for n in names if names.count(n) > 1)
    for name in sorted(split):
        problems.append(f"gates: the gates of parallel group {name!r} must be next to each other")


def run(members: list, needs: list, budget: tuple, fn):
    """`fn(member, cut)` for every member, in threads; yields the results in config order.
    `needs` holds a tuple per member, in the units of `budget`. When a member raises, or the
    caller stops iterating, `cut` is set: `gates.run_gate` then ends the other members."""
    needs = [tuple(min(n, b) for n, b in zip(need, budget)) for need in needs]
    cond, cut = threading.Condition(), threading.Event()
    free, turn = list(budget), [0]

    def work(i):
        with cond:
            cond.wait_for(lambda: turn[0] == i and all(f >= n for f, n in zip(free, needs[i])))
            turn[0] += 1
            free[:] = [f - n for f, n in zip(free, needs[i])]
            cond.notify_all()
        try:
            return fn(members[i], cut)
        except BaseException:
            cut.set()
            raise
        finally:
            with cond:
                free[:] = [f + n for f, n in zip(free, needs[i])]
                cond.notify_all()

    with ThreadPoolExecutor(len(members), thread_name_prefix="gate") as pool:
        futures = [pool.submit(contextvars.copy_context().run, work, i)
                   for i in range(len(members))]
        try:
            for f in futures:
                yield f.result()
        finally:
            if not all(f.done() for f in futures):
                cut.set()
