"""Place the boxes of an agent-written picture: rows by who uses whom, order in a row by fewest crossings.

    layout(names, links) -> {name: [column, row]}   columns count half boxes, so that a short row is centered"""
import itertools


def rows_of(names, links):
    out = {n: [b for a, b, _ in links if a == n] for n in names}
    back, state = set(), {}

    def visit(n):
        state[n] = 1
        for m in out[n]:
            if state.get(m) == 1:
                back.add((n, m))
            elif m not in state:
                visit(m)
        state[n] = 2
    heads = {b for _, b, _ in links}
    for n in sorted(names, key=lambda n: (n in heads, names.index(n))):
        if n not in state:
            visit(n)
    fwd = [(a, b) for a, b, _ in links if (a, b) not in back and a != b]
    row = {n: 0 for n in names}
    for _ in names:
        for a, b in fwd:
            row[b] = max(row[b], row[a] + 1)
    for n in names:                              # a source sits just above the first part it uses
        if not any(b == n for _, b in fwd) and any(a == n for a, _ in fwd):
            row[n] = min(row[b] for a, b in fwd if a == n) - 1
    low = min(row.values())
    return {n: r - low for n, r in row.items()}, fwd


def layout(names, links, wide=4):
    row, fwd = rows_of(names, links)
    rows = [[n for n in names if row[n] == r] for r in range(max(row.values()) + 1)]
    split = []
    for r in rows:
        split += [r[i:i + wide] for i in range(0, len(r), wide)]
    rows = [r for r in split if r]
    if max(map(len, rows)) == 1 and len(rows) <= 3:      # a short chain reads better from left to right
        return {r[0]: [2 * i + 1, 1] for i, r in enumerate(rows)}, max(3, len(rows))
    cols = max(3, *map(len, rows))

    def place(rows):
        return {n: (2 * i + cols - len(r), k) for k, r in enumerate(rows) for i, n in enumerate(r)}

    def cost(rows):
        at = place(rows)
        e = [(at[a], at[b]) for a, b in fwd]
        cross = sum((p[0] - r[0]) * (q[0] - s[0]) < 0 and p[1] == r[1] for (p, q), (r, s) in itertools.combinations(e, 2))
        return cross * 20 + sum(abs(p[0] - q[0]) for p, q in e)
    for _ in range(4):
        for k in range(len(rows)):
            rows[k] = list(min(itertools.permutations(rows[k]), key=lambda o: cost(rows[:k] + [list(o)] + rows[k + 1:])))
    return {n: [c + 1, r + 1] for n, (c, r) in place(rows).items()}, cols
