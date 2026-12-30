"""Spec-number allocator (SPEC-0208): reservations that see every branch and worktree.

`specs.next_spec_number` only lists one directory, so concurrent writers (sessions, headless
spec writers in campaign worktrees) collide. `allocate` instead takes the max over every
worktree's working tree, every local branch and the live reservations for the same
(repository, spec directory) key, under a cross-process flock, and records the new number in
`<data_dir>/spec-reservations.json`.

A reservation is pruned once its number is committed on a local branch (the branch scan then
keeps it used) or its campaign is ABANDONED. Outside a git repository the key is the realpath
of the directory and nothing but `release` prunes.

SPEC-0753: `unmerged_heads`, `unmerged_specs` and `peek_reservations` read the specs that are not
merged yet, for names on display. They take no lock and write nothing."""
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
from pathlib import Path
from .legacy import schema_ok

import yaml

from .specs import _NUM_RE, _specs_dir

STORE_SCHEMA = "nw.spec.reservations.store.v1"
_SPEC_ID_RE = re.compile(r"^(?:SPEC-)?(\d+)$", re.I)


# ---- key + scan ----------------------------------------------------------------------------

def _git(cwd, *args, stdin=None):
    """stdout of `git -C cwd args`, or None when git fails or is missing. With `stdin` (bytes)
    the output is bytes too."""
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True,
                           input=stdin, text=stdin is None)
    except OSError:
        return None
    return r.stdout if r.returncode == 0 else None


def _existing(path):
    """`path`, or its nearest ancestor that exists: where git can run for it."""
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _resolve(cfg, specs_dir):
    """(specs_dir, key, top, rel_dir); `top`/`rel_dir` are None outside a git repository."""
    specs_dir = Path(os.path.realpath(specs_dir if specs_dir is not None else _specs_dir(cfg)))
    probe = _existing(specs_dir)
    # one process for both (SPEC-0985): --path-format applies only to what follows it
    lines = (_git(probe, "rev-parse", "--show-toplevel", "--path-format=absolute",
                  "--git-common-dir") or "").strip().splitlines()
    if len(lines) != 2:
        return specs_dir, str(specs_dir), None, None
    top, common = os.path.realpath(lines[0]), lines[1]
    rel_dir = os.path.relpath(specs_dir, top)
    return specs_dir, f"{os.path.realpath(common)}::{rel_dir}", top, rel_dir


def _numbers(names):
    return {int(m.group(1)) for n in names if (m := _NUM_RE.match(n))}


def _dir_numbers(d):
    try:
        return _numbers(p.name for p in Path(d).glob("*.md"))
    except OSError:
        return set()


def _worktree_numbers(top, rel_dir):
    nums = set()
    for path in _worktree_paths(top):
        nums |= _dir_numbers(Path(path) / rel_dir)
    return nums


def _scan_refs(top):
    """`[(ref, commit sha)]` for every local and remote-tracking ref (SPEC-0569), symbolic
    `*/HEAD` refs skipped, from the repository's files (SPEC-0987) or one `git for-each-ref`."""
    from .agentic import gitrefs                      # lazy: plain `nw spec` skips the package
    found = gitrefs.refs(top)
    if found is gitrefs.UNKNOWN:
        out = _git(top, "for-each-ref", "--format=%(refname) %(objectname)",
                   "refs/heads/", "refs/remotes/") or ""
        found = [line.partition(" ")[::2] for line in out.splitlines()]
    return [(ref, sha) for ref, sha in found if ref and sha and not ref.endswith("/HEAD")]


def _short_ref(ref):
    """The scan's location name for a full refname (`refs/heads/x` -> `x`, `refs/remotes/o/x` ->
    `o/x`); the one rule both the ref scan and `_own_refs` use."""
    return ref.split("/", 2)[2]


def _tree_names(data, hash_len):
    """Entry names of a raw git tree object (`<mode> <name>\\0<binary id>` repeated)."""
    names, i = [], 0
    while i < len(data):
        nul = data.index(b"\0", i)
        names.append(data[data.index(b" ", i) + 1:nul].decode("utf-8", "surrogateescape"))
        i = nul + 1 + hash_len
    return names


def _batch_trees(top, rel_dir, shas):
    """`{sha: names under rel_dir}` for as many of `shas` as one `git cat-file --batch` answers.
    A commit without the directory (missing, or not a tree) lists as empty."""
    path = "" if rel_dir == "." else rel_dir
    if not shas or "\n" in path:           # a newline would split the batch request
        return {}
    request = "".join(f"{sha}:{path}\n" for sha in shas).encode("utf-8", "surrogateescape")
    out = _git(top, "cat-file", "--batch", stdin=request) or b""
    found, parsed, i = {}, {}, 0
    for sha in shas:
        end = out.find(b"\n", i)
        if end < 0:
            break                           # cut off: the rest is read one by one
        header, i = out[i:end], end + 1
        if header.endswith(b" missing"):
            found[sha] = []
            continue
        fields = header.split()
        if len(fields) != 3 or not fields[2].isdigit():
            break
        oid, kind, size = fields[0], fields[1], int(fields[2])
        if i + size >= len(out):
            break
        if oid not in parsed:               # most commits share the directory's tree
            parsed[oid] = (_tree_names(out[i:i + size], len(oid) // 2)
                           if kind == b"tree" else [])
        found[sha] = parsed[oid]
        i += size + 1
    return found


def _read_trees(top, rel_dir, shas, cache):
    """Fill `cache` (commit sha -> filenames under `rel_dir`) for `shas`: one git process for all
    of them, and one `git ls-tree` each only for any the batch did not answer."""
    todo = [sha for sha in dict.fromkeys(shas) if sha not in cache]
    cache.update(_batch_trees(top, rel_dir, todo))
    for sha in todo:
        if sha not in cache:
            listing = _git(top, "ls-tree", "-z", "--name-only", sha, "--", f"{rel_dir}/") or ""
            cache[sha] = [os.path.basename(n) for n in listing.split("\0") if n]


class _RefScan:
    """One scan of every ref's spec filenames, built lazily on first use and shared by every
    consumer in a public call. `files` is `[(ref, [filename, ...])]`."""

    def __init__(self, top, rel_dir):
        self._top, self._rel_dir, self._files = top, rel_dir, None
        self.cache: dict = {}             # commit sha -> filenames, shared with other listings

    @property
    def files(self):
        if self._files is None:
            refs = _scan_refs(self._top)
            _read_trees(self._top, self._rel_dir, [sha for _, sha in refs], self.cache)
            self._files = [(ref, self.cache[sha]) for ref, sha in refs]
        return self._files

    def refresh(self):
        """Forget the ref list, keeping what each commit holds: the next use reads only commits
        not seen before."""
        self._files = None

    def numbers(self):
        return _numbers({name for _, names in self.files for name in names})


def _worktree_paths(top):
    from .agentic import gitrefs                      # lazy: plain `nw spec` skips the package
    found = gitrefs.worktrees(top)
    if found is not gitrefs.UNKNOWN:
        return [os.path.realpath(wt["path"]) for wt in found
                if not wt["prunable"] and os.path.isdir(wt["path"])]
    out = _git(top, "worktree", "list", "--porcelain") or ""
    paths = []
    for block in out.split("\n\n"):
        lines = block.splitlines()
        path = next((ln[len("worktree "):] for ln in lines if ln.startswith("worktree ")), None)
        if path is None or any(ln.split(" ", 1)[0] == "prunable" for ln in lines):
            continue
        if os.path.isdir(path):
            paths.append(os.path.realpath(path))
    return paths


def _number_files(top, rel_dir, scan):
    """`{number: {filename: [location, ...]}}` over every worktree's working tree (location
    `worktree:<path>`) and every local and remote-tracking ref (location: the ref name)."""
    out: dict = {}

    def add(name, location):
        if name.endswith(".md") and (m := _NUM_RE.match(name)):
            out.setdefault(int(m.group(1)), {}).setdefault(name, []).append(location)

    for path in _worktree_paths(top):
        try:
            names = [p.name for p in (Path(path) / rel_dir).glob("*.md")]
        except OSError:
            continue
        for name in names:
            add(name, f"worktree:{path}")
    for ref, names in scan.files:
        short = _short_ref(ref)
        for name in names:
            add(name, short)
    return out


# ---- store ---------------------------------------------------------------------------------

def _paths(cfg):
    d = Path(cfg["data_dir"])
    return d / "spec-reservations.json", d / "spec-reservations.lock"


@contextlib.contextmanager
def _locked(cfg):
    store, lock = _paths(cfg)
    store.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)                      # closing drops the flock


def _load(cfg) -> list:
    store, _ = _paths(cfg)
    fix = f"inspect {store}, then delete it"
    try:
        text = store.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    if not text.strip():
        return []
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValueError(f"spec reservation store {store} is not valid JSON ({e}); {fix}")
    if (not isinstance(data, dict) or not schema_ok(data.get("schema"), STORE_SCHEMA)
            or not isinstance(data.get("reservations"), list)):
        raise ValueError(f"spec reservation store {store} has the wrong schema "
                         f"(want {STORE_SCHEMA}); {fix}")
    return data["reservations"]


def _save(cfg, records):
    store, _ = _paths(cfg)
    tmp = store.with_name(f"{store.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"schema": STORE_SCHEMA, "reservations": records}, indent=2)
                   + "\n", encoding="utf-8")
    os.replace(tmp, store)


def _abandoned(cfg, campaign) -> bool:
    from .agentic import store as agentic_store       # lazy: plain `nw spec` skips the package
    try:
        # SPEC-0290: a split campaign reserves one number per part, keyed `<campaign>#k`
        return agentic_store.read_state(cfg, campaign.split("#")[0]).get("state") == "ABANDONED"
    except ValueError:
        return False


def _prune(cfg, records, key, scan):
    """Drop reservations whose number is committed on a ref (this key only) or whose campaign
    is ABANDONED. `scan` is a `_RefScan` (None outside git); it is only read, so a store with
    no record for the key costs no git command. Returns (live, changed)."""
    committed = None
    live = []
    for r in records:
        if r["key"] == key and scan is not None:
            if committed is None:
                committed = scan.numbers()
            if r["number"] in committed:
                continue
        if r.get("campaign") and _abandoned(cfg, r["campaign"]):
            continue
        live.append(r)
    return live, len(live) != len(records)


# ---- public API ----------------------------------------------------------------------------

def _prefetch(scan):
    """SPEC-0699: read the refs before taking the lock. The caller then holds it only for the ref
    list and the commits that appeared since."""
    if scan is not None:
        scan.files
        scan.refresh()


def _prefetch_for_prune(cfg, key, scan):
    """`_prefetch` only when `_prune` will need the refs. The unlocked read is whole (`_save`
    replaces the store atomically)."""
    if scan is not None and any(r["key"] == key for r in _load(cfg)):
        _prefetch(scan)

def allocate(cfg, *, by, note=None, campaign=None, specs_dir=None, idea=None) -> dict:
    """Reserve and return the next free spec number as a reservation record. `idea` is the id of
    the idea the number is for (SPEC-0753)."""
    specs_dir, key, top, rel_dir = _resolve(cfg, specs_dir)
    scan = _RefScan(top, rel_dir) if top else None
    _prefetch(scan)
    with _locked(cfg):
        records, changed = _prune(cfg, _load(cfg), key, scan)
        if campaign:
            for r in records:
                if r["key"] == key and r.get("campaign") == campaign:
                    if changed:
                        _save(cfg, records)
                    return r
        used = {r["number"] for r in records if r["key"] == key}
        if top:
            used |= _worktree_numbers(top, rel_dir) | scan.numbers()
        else:
            used |= _dir_numbers(specs_dir)
        number = max(used, default=0) + 1
        rec = {"number": number, "id": f"SPEC-{number:04d}", "key": key, "by": by,
               "note": note, "campaign": campaign,
               "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
               **({"idea": idea} if idea else {})}
        _save(cfg, records + [rec])
        return rec


def list_reservations(cfg, *, specs_dir=None, all_keys=False) -> list:
    """Live reservations for the key (every key with `all_keys`), ordered by number."""
    _, key, top, rel_dir = _resolve(cfg, specs_dir)
    scan = _RefScan(top, rel_dir) if top else None
    _prefetch_for_prune(cfg, key, scan)
    with _locked(cfg):
        records, changed = _prune(cfg, _load(cfg), key, scan)
        if changed:
            _save(cfg, records)
    return sorted((r for r in records if all_keys or r["key"] == key),
                  key=lambda r: (r["number"], r["key"]))


def parse_number(number) -> int:
    m = _SPEC_ID_RE.match(str(number).strip())
    if not m:
        raise ValueError(f"not a spec number: {number!r} (want NNNN or SPEC-NNNN)")
    return int(m.group(1))


def release(cfg, number, *, specs_dir=None) -> dict:
    """Delete the reservation for `number` under the key; ValueError when there is none."""
    n = parse_number(number)
    _, key, top, rel_dir = _resolve(cfg, specs_dir)
    scan = _RefScan(top, rel_dir) if top else None
    _prefetch_for_prune(cfg, key, scan)
    with _locked(cfg):
        records, _ = _prune(cfg, _load(cfg), key, scan)
        hit = next((r for r in records if r["key"] == key and r["number"] == n), None)
        if hit is None:
            _save(cfg, records)
            raise ValueError(f"SPEC-{n:04d} is not reserved under {key}")
        _save(cfg, [r for r in records if r is not hit])
        return hit


# ---- collision checks (SPEC-0569), read-only -----------------------------------------------

def _base_campaign(campaign):
    return campaign.split("#")[0] if campaign else None


def _tree_campaign(tree):
    """The base campaign id when `tree` is on branch `nw/<id>` (split suffix stripped)."""
    branch = (_git(tree, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    return _base_campaign(branch[len("nw/"):]) if branch.startswith("nw/") else None


def _own_refs(tree):
    """`(branch, upstream)`: the scan location names of the local branch `tree` is on and of its
    upstream, each `None` when detached or without one. Taken from full refnames so they match
    the scan even when a short name is ambiguous (a tag named like the branch)."""
    from .agentic import gitrefs                      # lazy: plain `nw spec` skips the package

    def name(*args, prefixes):
        ref = (_git(tree, *args) or "").strip()
        return _short_ref(ref) if ref.startswith(prefixes) else None
    head = gitrefs.head_ref(tree)
    if head is gitrefs.UNKNOWN:
        branch = name("symbolic-ref", "-q", "HEAD", prefixes=("refs/heads/",))
    else:
        branch = _short_ref(head) if head else None
    return (branch,
            name("rev-parse", "--symbolic-full-name", "@{upstream}",
                 prefixes=("refs/remotes/", "refs/heads/")))


def collisions(cfg, *, specs_dir=None, tree=None, campaign=None) -> list:
    """Spec files of `tree` (default: the checkout holding `specs_dir`) whose number is used by
    a different filename on another worktree or ref ("filename"), or held by a live reservation
    of another campaign ("reservation"). Read-only: takes no lock and never creates or writes
    the store (`_save` replaces it atomically, so an unlocked read is whole); sorted by number.

    A leftover or renamed-slug ref counts: delete the stale branch to clear it. The tree's own
    branch does not, nor do names its upstream already held at their merge-base: a rename there
    is the tree's own change. A name new on the upstream, or a second file in the tree itself,
    is reported."""
    specs_dir, key, top, rel_dir = _resolve(cfg, specs_dir)
    if not top:
        return []
    tree = os.path.realpath(tree) if tree is not None else top
    campaign = _base_campaign(campaign) or _tree_campaign(tree)
    branch, upstream = _own_refs(tree)
    scan = _RefScan(top, rel_dir)
    seen = _number_files(top, rel_dir, scan)
    records, _ = _prune(cfg, _load(cfg), key, scan)
    held = {r["number"]: r for r in records
            if r["key"] == key and r.get("campaign")
            and _base_campaign(r["campaign"]) != campaign}
    base_names: set = set()           # names the tree and its upstream inherited from history
    if upstream:
        fork = (_git(tree, "merge-base", "HEAD", "@{upstream}") or "").strip()
        if fork:
            _read_trees(top, rel_dir, [fork], scan.cache)
            base_names = set(scan.cache[fork])
    out = []
    for p in sorted(Path(tree, rel_dir).glob("*.md")):
        m = _NUM_RE.match(p.name)
        if not m:
            continue
        n = int(m.group(1))
        base = {"number": n, "id": f"SPEC-{n:04d}", "file": f"{rel_dir}/{p.name}"}
        others = {f: [loc for loc in locs if loc != branch
                      and not (loc == upstream and f in base_names)]
                  for f, locs in seen.get(n, {}).items() if f != p.name}
        others = {f: locs for f, locs in others.items() if locs}
        if others:
            out.append({**base, "kind": "filename",
                        "other": sorted({loc for locs in others.values() for loc in locs}),
                        "other_files": sorted(others)})
        if n in held:
            out.append({**base, "kind": "reservation",
                        "other": [_base_campaign(held[n]["campaign"])]})
    return sorted(out, key=lambda c: (c["number"], c["kind"]))


def number_taken(cfg, number, *, specs_dir=None, exclude_campaign=None) -> list:
    """Locations (`worktree:<path>` or ref names) where any filename carries `number`, ignoring
    the worktree holding `specs_dir` and the campaign's own `nw/<id>` ref. Needs no file in the
    checked tree, never reads reservations or writes the store; `[]` means free of files."""
    n = parse_number(number)
    _, _, top, rel_dir = _resolve(cfg, specs_dir)
    if not top:
        return []
    own = f"worktree:{top}"
    base = _base_campaign(exclude_campaign)
    locs = set()
    for names in _number_files(top, rel_dir, _RefScan(top, rel_dir)).get(n, {}).values():
        for loc in names:
            if loc == own or (base and (loc == f"nw/{base}" or loc.endswith(f"/nw/{base}"))):
                continue
            locs.add(loc)
    return sorted(locs)


# ---- unmerged specs (SPEC-0753), read-only -------------------------------------------------

def unmerged_heads(specs_dir, *, has_state=lambda campaign: False):
    """`(HEAD sha, [(ref, sha, commit time)])`: the local branches not merged into the `HEAD` of
    the checkout holding `specs_dir`, less the `nw/<campaign>` branches of campaigns `has_state`
    knows. `(None, [])` outside git."""
    probe = _existing(Path(os.path.realpath(specs_dir)))
    head = (_git(probe, "rev-parse", "--verify", "-q", "HEAD") or "").strip()
    if not head:
        return None, []
    out = _git(probe, "for-each-ref", "--no-merged=HEAD",
               "--format=%(refname) %(objectname) %(committerdate:unix)", "refs/heads/") or ""
    heads = []
    for line in out.splitlines():
        ref, sha, at = line.split(" ")
        if ref.startswith("refs/heads/nw/") and has_state(ref[len("refs/heads/nw/"):]):
            continue
        heads.append((ref, sha, int(at or 0)))
    return head, heads


def _batch_blobs(top, paths):
    """The content of each `<sha>:<path>` of `paths` from one `git cat-file --batch`, None for
    one that is not a blob."""
    paths = [p for p in paths if "\n" not in p]
    request = "".join(f"{p}\n" for p in paths).encode("utf-8", "surrogateescape")
    out = (_git(top, "cat-file", "--batch", stdin=request) if paths else None) or b""
    found, i = {}, 0
    for path in paths:
        end = out.find(b"\n", i)
        if end < 0:
            break
        fields, i = out[i:end].split(), end + 1
        if len(fields) != 3 or not fields[2].isdigit():
            continue                        # `<name> missing`: a header with no content
        size = int(fields[2])
        found[path] = out[i:i + size] if fields[1] == b"blob" else None
        i += size + 1
    return found


def unmerged_specs(specs_dir, head_sha, heads) -> list:
    """`[(spec_id, front matter)]` for each spec id that one of `heads` holds under `specs_dir`
    and `HEAD`'s tree does not. When several heads hold an id, the one with the newest commit
    wins (equal times: the first ref name)."""
    from . import identity as I                     # lazy: it owns what a spec file is

    def spec_id(name):
        if name.endswith(".contract.md"):
            return None
        if m := I._OUTBOUND_NAME_RE.match(name):
            return m.group(1)
        m = I._INTERNAL_NAME_RE.match(name)
        return f"SPEC-{m.group(1)}" if m else None

    _, _, top, rel_dir = _resolve(None, specs_dir)
    if not top or not head_sha or not heads:
        return []
    trees: dict = {}
    _read_trees(top, rel_dir, [head_sha, *(sha for _, sha, _ in heads)], trees)
    merged = {spec_id(name) for name in trees[head_sha]}
    picked: dict = {}
    for _ref, sha, _at in sorted(heads, key=lambda h: (-h[2], h[0])):
        for name in sorted(trees[sha]):
            sid = spec_id(name)
            if sid and sid not in merged and sid not in picked:
                picked[sid] = f"{sha}:{name if rel_dir == '.' else f'{rel_dir}/{name}'}"
    blobs = _batch_blobs(top, list(picked.values()))
    out = []
    for sid, path in picked.items():
        try:
            m = I._BLOCK_RE.match((blobs.get(path) or b"").decode("utf-8"))
            fm = yaml.load(m.group(1), Loader=I._LOADER) if m else None
        except (ValueError, yaml.YAMLError, RecursionError):
            continue
        if isinstance(fm, dict):
            out.append((sid, fm))
    return out


def peek_reservations(cfg, specs_dir) -> list:
    """The reservations stored under `specs_dir`'s key, without pruning them; [] for a store
    that cannot be read."""
    _, key, _, _ = _resolve(cfg, specs_dir)
    try:
        return [r for r in _load(cfg) if isinstance(r, dict) and r.get("key") == key]
    except (OSError, ValueError):
        return []
