"""SPEC-0804: the dependency cache of agent test jobs. The built step command is run as a worker
runs it (`/bin/sh -c` in a fresh checkout) with a fake install that counts its calls."""
import base64
import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from nightwright.agentic import dep_cache as DC
from nightwright.agentic import worker as W

pytestmark = pytest.mark.fast

INSTALL = ('echo x >> "$CALLS"; mkdir -p deps/sub && cat lock > deps/sub/out '
           '&& ln -s sub/out deps/rel')


class Box:
    """One worker: a config, a repository cache directory and checkouts of one project."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.cfg_dir = tmp / "cfg"
        self.cfg_dir.mkdir()
        self.floor(0)
        self.cfg = {"data_dir": str(tmp / "data"), "agentic": {"workers": {"min_free_gb": 0}}}
        self.cache = DC.root_dir(self.cfg) / "demo-abc"
        self.calls = tmp / "calls"
        self.jobs = 0
        self.spec = {"install": [INSTALL], "key": ["lock"], "toolchain": ['cat "$TOOL"'],
                     "paths": ["deps"]}
        self.tool = tmp / "tool"
        self.tool.write_text("v1\n")
        self.lock = "one\n"
        self.path = os.environ["PATH"]

    def floor(self, gb):
        (self.cfg_dir / "config.yaml").write_text(
            json.dumps({"agentic": {"workers": {"min_free_gb": gb}}}))

    def checkout(self) -> Path:
        self.jobs += 1
        tree = self.tmp / f"job{self.jobs}" / "tree"
        tree.mkdir(parents=True)
        (tree.parent / "tmp").mkdir()
        if self.lock is not None:
            (tree / "lock").write_text(self.lock)
        return tree

    def env(self, tree: Path, **over) -> dict:
        env = {**os.environ, "PATH": self.path, "TMPDIR": str(tree.parent / "tmp"),
               "NW_CONFIG_DIR": str(self.cfg_dir), "NW_DATA_DIR": self.cfg["data_dir"],
               "CALLS": str(self.calls), "TOOL": str(self.tool),
               DC.DIR_ENV: str(self.cache), DC.PY_ENV: sys.executable, **over}
        return {k: v for k, v in env.items() if v is not None}

    def run(self, tree=None, **over):
        tree = tree or self.checkout()
        p = subprocess.run(["/bin/sh", "-c", DC.step_command(self.spec)], cwd=tree,
                           env=self.env(tree, **over), capture_output=True, text=True)
        lines = p.stdout.rstrip().splitlines()
        status = lines[-1].partition(DC.MARK)[2] if lines else ""
        return SimpleNamespace(rc=p.returncode, status=status, tree=tree,
                               out=p.stdout + p.stderr)

    def installs(self) -> int:
        return len(self.calls.read_text().splitlines()) if self.calls.exists() else 0

    def entries(self) -> list:
        return sorted(p.name for p in self.cache.iterdir()) if self.cache.is_dir() else []

    def fake_cp(self, script: str):
        """A `cp` first on PATH; `$REAL` is the real one."""
        d = self.tmp / "bin"
        d.mkdir(exist_ok=True)
        (d / "cp").write_text(f"#!/bin/sh\nREAL={shutil.which('cp')}\n{script}\n")
        (d / "cp").chmod(0o755)
        self.path = f"{d}{os.pathsep}{os.environ['PATH']}"


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def _tree_of(path: Path) -> dict:
    return {str(p.relative_to(path)): p.read_bytes() for p in path.rglob("*") if p.is_file()}


# ---- hit and miss ---------------------------------------------------------------------------

def test_unchanged_inputs_install_once_and_the_second_job_sees_the_files(box):
    first = box.run()
    second = box.run()
    assert first.rc == second.rc == 0, first.out + second.out
    assert box.installs() == 1
    key, = box.entries()
    assert first.status == f"installed and saved ({key[:12]})"
    assert second.status == f"reused ({key[:12]})"
    assert (second.tree / "deps" / "sub" / "out").read_text() == "one\n"
    assert os.readlink(second.tree / "deps" / "rel") == "sub/out"
    manifest = json.loads((box.cache / key / "manifest.json").read_text())
    assert manifest["paths"] == ["deps"] and manifest["size"] > 0


@pytest.mark.parametrize("change", ["key file", "toolchain", "install", "paths"])
def test_each_key_input_changes_the_key_and_installs(box, change):
    assert box.run().rc == 0
    if change == "key file":
        box.lock = "two\n"
    elif change == "toolchain":
        box.tool.write_text("v2\n")
    elif change == "install":
        box.spec["install"] = [INSTALL, "true"]
    else:
        box.spec["install"] = [INSTALL + " && mkdir more"]
        assert box.run().rc == 0                        # the new install command alone
        box.spec["paths"] = ["deps", "more"]
    before = box.installs()
    r = box.run()
    assert r.status.startswith("installed and saved"), r.out
    assert box.installs() == before + 1
    assert len(box.entries()) == (3 if change == "paths" else 2)


def test_what_a_job_writes_is_absent_from_the_next_copy(box):
    first = box.run()
    (first.tree / "deps" / "sub" / "out").write_text("dirty")
    second = box.run()
    (second.tree / "deps" / "sub" / "out").write_text("dirtier")
    (second.tree / "deps" / "new").write_text("x")
    third = box.run()
    assert (third.tree / "deps" / "sub" / "out").read_text() == "one\n"
    assert not (third.tree / "deps" / "new").exists() and box.installs() == 1


def test_nested_paths_and_several_of_them_are_restored(box):
    box.spec.update(install=["mkdir -p a/b/c a/d && echo 1 > a/b/c/f && echo 2 > a/d/g"],
                    paths=["a/b/c/", "a/d"])
    box.run()
    r = box.run()
    assert r.status.startswith("reused"), r.out
    assert _tree_of(r.tree / "a") == {"b/c/f": b"1\n", "d/g": b"2\n"}


# ---- nothing is saved -----------------------------------------------------------------------

def test_a_failed_install_fails_the_step_and_saves_nothing(box):
    box.spec["install"] = [INSTALL, "exit 7", 'echo x >> "$CALLS"']
    r = box.run()
    assert r.rc == 7 and box.entries() == [] and DC.MARK not in r.out
    assert box.installs() == 1                          # the command after the failed one


@pytest.mark.parametrize("case, reason", [
    ("missing key file", "cannot read key file lock"),
    ("toolchain", "toolchain command failed: cat"),
    ("missing directory", "deps is missing after the install"),
    ("a file", "deps is missing after the install, or is not a directory"),
    ("pyvenv", "pyvenv.cfg"),
    ("absolute symlink", "absolute symlink into the checkout"),
    ("low disk", "not enough free disk"),
    ("rewritten key file", "changed during the install"),
])
def test_an_unsaveable_job_installs_normally_and_stores_nothing(box, case, reason):
    if case == "missing key file":
        box.lock = None
        box.spec["install"] = ["mkdir deps"]
    elif case == "toolchain":
        box.tool.unlink()
    elif case == "missing directory":
        box.spec["install"] = ["true"]
    elif case == "a file":
        box.spec["install"] = ["touch deps"]
    elif case == "pyvenv":
        box.spec["install"] = ["mkdir -p deps/venv && touch deps/venv/pyvenv.cfg"]
    elif case == "absolute symlink":
        box.spec["install"] = ['mkdir deps && ln -s "$PWD/lock" deps/link']
    elif case == "low disk":
        box.floor(10**9)
    else:
        box.spec["install"] = [INSTALL + " && echo more >> lock"]
    r = box.run()
    assert r.rc == 0, r.out
    assert r.status.startswith("installed, not saved: ") and reason in r.status, r.out
    assert box.entries() == []


def test_the_size_of_the_copy_counts_against_the_free_space_floor(box, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "deps").mkdir()
    (tmp_path / "deps" / "big").write_bytes(os.urandom(1 << 20))
    (tmp_path / "state").mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp_path / "state"))
    monkeypatch.setattr(DC.tempfile, "tempdir", None)
    monkeypatch.setenv(DC.DIR_ENV, str(box.cache))
    monkeypatch.setattr(DC, "_floor_bytes", lambda: 1000 * 4096)
    spec = {"install": ["true"], "key": ["deps/big"], "toolchain": ["true"], "paths": ["deps"]}
    DC._state_path().write_text(json.dumps({"key": DC.compute_key(spec)}))
    monkeypatch.setattr(DC, "_free", lambda p: 1000 * 4096 + (1 << 19))   # above the floor
    with pytest.raises(DC.Skip, match="not enough free disk"):
        DC._save(spec)
    assert box.entries() == []
    monkeypatch.setattr(DC, "_free", lambda p: 1000 * 4096 + (1 << 21))
    assert DC._save(spec).startswith("installed and saved")


def test_a_symlink_to_outside_the_checkout_is_saved(box):
    box.spec["install"] = ['mkdir deps && ln -s /usr deps/link']
    assert box.run().status.startswith("installed and saved")


def test_a_path_already_in_the_checkout_is_neither_restored_nor_saved(box):
    assert box.run().rc == 0
    tree = box.checkout()
    (tree / "deps").mkdir()
    (tree / "deps" / "mine").write_text("m")
    r = box.run(tree)
    assert r.status == "installed, not saved: deps already in the checkout", r.out
    assert box.installs() == 2 and (tree / "deps" / "mine").read_text() == "m"
    assert len(box.entries()) == 1 and not (box.cache / box.entries()[0] / "bad").exists()


def test_a_failing_save_leaves_the_step_passing_and_no_partial_entry(box):
    box.fake_cp('mkdir -p "$5" && echo half > "$5/half"; echo no space >&2; exit 1')
    r = box.run()
    assert r.rc == 0, r.out
    assert r.status.startswith("installed, not saved: the save failed") and "no space" in r.status
    assert box.entries() == []


def test_an_unusable_cache_directory_installs(box):
    box.cache.parent.mkdir(parents=True)
    box.cache.write_text("not a directory")
    r = box.run()
    assert r.rc == 0 and box.installs() == 1, r.out
    assert r.status.startswith("installed, not saved: cache unavailable"), r.out


def test_a_key_already_saved_by_another_job_keeps_the_first_entry(box):
    """Two jobs missed at once: the second one's copy is discarded."""
    saved = box.tmp / "saved"
    box.run()
    key, = box.entries()
    (box.cache / key).rename(saved)
    # the other job's entry lands while this one installs
    box.spec["install"] = [f'{INSTALL} && if [ -d "{saved}" ]; then mv "{saved}" '
                           f'"$NW_DEP_CACHE_DIR/$OTHER"; fi']
    probe = box.checkout()
    other = subprocess.run(
        [sys.executable, "-c", "import json,sys; from nightwright.agentic import dep_cache as D;"
         "print(D.compute_key(json.loads(sys.argv[1])))", json.dumps(box.spec)],
        cwd=probe, env=box.env(probe), capture_output=True, text=True, check=True).stdout.strip()
    r = box.run(OTHER=other)
    assert r.rc == 0 and r.status == "installed, not saved: already in the cache", r.out
    assert box.entries() == [other]


def test_an_entry_that_lands_during_the_copy_wins(box):
    box.run()
    key, = box.entries()
    shutil.rmtree(box.cache / key)
    other = box.cache / key
    box.fake_cp(f'mkdir -p {other}; echo theirs > {other}/theirs; exec "$REAL" "$@"')
    r = box.run()
    assert r.rc == 0 and r.status == "installed, not saved: already in the cache", r.out
    assert box.entries() == [key] and [p.name for p in other.iterdir()] == ["theirs"]


def test_a_save_without_the_restores_record_stores_nothing(box, monkeypatch, tmp_path):
    monkeypatch.setattr(DC.tempfile, "tempdir", str(tmp_path))
    with pytest.raises(DC.Skip, match="no record of the restore"):
        DC._save(box.spec)


def test_a_helper_that_crashes_leaves_the_install(box):
    py = box.tmp / "py"
    py.write_text('#!/bin/sh\ncase "$*" in *" -c "*) exit 0;; esac\nexit 1\n')
    py.chmod(0o755)
    r = box.run(**{DC.PY_ENV: str(py)})
    assert r.rc == 0 and box.installs() == 1, r.out
    assert r.status == "installed, not saved: the cache helper failed", r.out


def test_read_only_directories_and_links_are_removed_without_following(tmp_path):
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "keep").write_text("k")
    tree = tmp_path / "tree"
    (tree / "ro").mkdir(parents=True)
    (tree / "ro" / "f").write_text("f")
    (tree / "ro").chmod(0o500)
    (tmp_path / "link").symlink_to(tmp_path / "outside")
    DC._remove(tree)
    DC._remove(tmp_path / "link")
    assert not tree.exists() and not os.path.lexists(tmp_path / "link")
    assert (tmp_path / "outside" / "keep").exists()


# ---- a restore that fails -------------------------------------------------------------------

@pytest.mark.parametrize("script", [
    # copies only part, then fails
    'case "$4" in */files/*) mkdir -p "$5"; echo half > "$5/half"; exit 1;; esac\n'
    'exec "$REAL" "$@"',
    # succeeds, but another job marked the entry bad meanwhile
    'case "$4" in */files/*) "$REAL" "$@"; touch "${4%/files/*}/bad"; exit 0;; esac\n'
    'exec "$REAL" "$@"',
], ids=["failed copy", "marked during the copy"])
def test_a_failed_restore_marks_the_entry_bad_and_installs(box, script):
    assert box.run().rc == 0
    key, = box.entries()
    files = _tree_of(box.cache / key / "files")
    box.fake_cp(script)
    r = box.run()
    assert r.rc == 0 and box.installs() == 2, r.out
    assert r.status == "installed, not saved: the saved entry is marked bad", r.out
    assert (box.cache / key / "bad").exists()
    assert _tree_of(box.cache / key / "files") == files         # left in place
    assert _tree_of(r.tree / "deps") == {"sub/out": b"one\n", "rel": b"one\n"}
    assert not (r.tree / "deps" / "half").exists()


def test_a_marked_entry_is_a_miss_until_gc_removes_it(box):
    box.run()
    key, = box.entries()
    (box.cache / key / "bad").touch()
    r = box.run()
    assert box.installs() == 2 and r.status.endswith("marked bad"), r.out
    assert DC.evict(box.cfg) == [f"demo-abc/{key}"]
    assert box.run().status.startswith("installed and saved") and box.entries() == [key]


@pytest.mark.parametrize("broken", ["files/n/b", "manifest.json"])
def test_a_broken_entry_is_marked_bad_and_nothing_it_wrote_stays(box, broken):
    box.spec.update(install=['echo x >> "$CALLS"; mkdir -p n/a n/b'], paths=["n/a", "n/b"])
    box.run()
    key, = box.entries()
    part = box.cache / key / broken
    shutil.rmtree(part) if part.is_dir() else part.unlink()
    tree = box.checkout()
    spec = base64.b64encode(json.dumps(box.spec).encode()).decode()
    p = subprocess.run([sys.executable, "-P", "-m", DC.MODULE, "restore", spec], cwd=tree,
                       env=box.env(tree), capture_output=True, text=True)
    assert p.returncode == DC.MISS and "restore failed" in p.stdout
    assert not (tree / "n").exists() and (box.cache / key / "bad").exists()


# ---- the fallback ---------------------------------------------------------------------------

@pytest.mark.parametrize("over", [
    {DC.DIR_ENV: None}, {DC.PY_ENV: None}, {DC.PY_ENV: "/bin/false"},
], ids=["no cache dir", "no interpreter", "helper does not import"])
def test_without_a_usable_helper_the_step_is_the_install(box, over):
    r = box.run(**over)
    assert r.rc == 0 and box.installs() == 1, r.out
    assert (r.tree / "deps" / "sub" / "out").exists()
    assert DC.MARK not in r.out and box.entries() == []
    box.spec["install"] = ["exit 5"]
    assert box.run(**over).rc == 5


def test_the_checkout_cannot_shadow_the_helper(box):
    tree = box.checkout()
    (tree / "nightwright").mkdir()
    (tree / "nightwright" / "__init__.py").write_text("raise SystemExit(9)\n")
    assert box.run(tree).status.startswith("installed and saved")


# ---- eviction -------------------------------------------------------------------------------

def _entry(cfg, repo, name, *, age_days=0.0, size=1, bad=False, manifest=True) -> Path:
    e = DC.root_dir(cfg) / repo / name
    (e / "files").mkdir(parents=True)
    if manifest:
        m = e / "manifest.json"
        m.write_text(json.dumps({"size": size}))
        when = time.time() - age_days * 86400
        os.utime(m, (when, when))
    if bad:
        (e / "bad").touch()
    return e


def _cfg(tmp_path, **workers) -> dict:
    return {"data_dir": str(tmp_path / "data"),
            "agentic": {"workers": {"min_free_gb": 0, **workers}}}


GB = 2**30


def test_eviction_removes_junk_then_old_then_the_least_recently_used_over_the_cap(tmp_path):
    cfg = _cfg(tmp_path, dep_cache_max_gb=2, dep_cache_keep_days=3)
    _entry(cfg, "r1", "used-now", age_days=0, size=GB)
    _entry(cfg, "r2", "used-2d", age_days=2, size=GB)
    _entry(cfg, "r1", "used-1d", age_days=1, size=GB)
    _entry(cfg, "r2", "old", age_days=4)
    _entry(cfg, "r2", "marked", bad=True)
    _entry(cfg, "r1", "no-manifest", manifest=False)
    _entry(cfg, "r1", "tmp-left", manifest=False)
    removed = DC.evict(cfg)
    assert removed == ["r1/no-manifest", "r1/tmp-left", "r2/marked", "r2/old", "r2/used-2d"]
    root = DC.root_dir(cfg)
    assert sorted(str(p.relative_to(root)) for p in root.glob("*/*")) == ["r1/used-1d",
                                                                          "r1/used-now"]


def test_eviction_defaults_are_14_days_and_20_gb(tmp_path):
    cfg = _cfg(tmp_path)
    _entry(cfg, "r", "d13", age_days=13, size=10 * GB)
    _entry(cfg, "r", "d15", age_days=15)
    _entry(cfg, "r", "new", size=10 * GB)
    assert DC.evict(cfg) == ["r/d15"]                   # exactly the cap stays
    _entry(cfg, "r", "newer", size=1)
    assert DC.evict(cfg) == ["r/d13"]


def test_the_configured_keep_days_alone_removes_an_old_entry(tmp_path):
    cfg = _cfg(tmp_path, dep_cache_keep_days=3)         # far under the cap, no disk floor
    _entry(cfg, "r", "d4", age_days=4)
    _entry(cfg, "r", "d2", age_days=2)
    assert DC.evict(cfg) == ["r/d4"]
    assert (DC.root_dir(cfg) / "r" / "d2").is_dir()


def test_a_hit_counts_as_a_use_so_eviction_keeps_the_entry(box):
    assert box.run().rc == 0
    key, = box.entries()
    long_ago = time.time() - 99 * 86400
    os.utime(box.cache / key / "manifest.json", (long_ago, long_ago))
    before = time.time()
    r = box.run()
    assert r.status.startswith("reused"), r.out
    assert (box.cache / key / "manifest.json").stat().st_mtime >= before - 5
    assert DC.evict(box.cfg) == [] and box.entries() == [key]


def test_low_disk_evicts_until_there_is_room_or_nothing_is_left(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, min_free_gb=5)
    for name, age in (("a", 3), ("b", 2), ("c", 1)):
        _entry(cfg, "r", name, age_days=age)
    free = iter([1 * GB, 9 * GB])
    monkeypatch.setattr(DC, "_free", lambda p: next(free))
    assert DC.evict(cfg) == ["r/a"]
    monkeypatch.setattr(DC, "_free", lambda p: 1 * GB)
    assert DC.evict(cfg) == ["r/b", "r/c"]


def test_a_repository_a_job_holds_keeps_everything(tmp_path):
    cfg = _cfg(tmp_path, dep_cache_max_gb=1)
    held = [_entry(cfg, "busy", "old", age_days=99), _entry(cfg, "busy", "bad", bad=True),
            _entry(cfg, "busy", "tmp-x", manifest=False),
            _entry(cfg, "busy", "big", size=GB)]
    _entry(cfg, "idle", "new", size=1)
    fd = os.open(DC.root_dir(cfg) / "busy", os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        # the held entries still count towards the cap
        assert DC.evict(cfg) == ["idle/new"]
    finally:
        os.close(fd)
    assert all(e.is_dir() for e in held)
    assert "busy/old" in DC.evict(cfg)


def test_restore_and_save_hold_the_shared_lock(box):
    probe = box.tmp / "probe.py"
    probe.write_text("import fcntl, os, sys\n"
                     "fd = os.open(os.environ['NW_DEP_CACHE_DIR'], os.O_RDONLY)\n"
                     "def take(how):\n"
                     "    try: fcntl.flock(fd, how | fcntl.LOCK_NB)\n"
                     "    except BlockingIOError: return 'held'\n"
                     "    return 'free'\n"
                     "print(take(fcntl.LOCK_EX), take(fcntl.LOCK_SH))\n")
    seen = box.tmp / "seen"
    box.fake_cp(f'{sys.executable} {probe} >> {seen}; exec "$REAL" "$@"')
    box.run()                                           # save
    box.run()                                           # restore
    assert seen.read_text().splitlines() == ["held free", "held free"]


def test_an_unreadable_cache_is_listed_and_gc_goes_on(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _entry(cfg, "r", "old", age_days=20)
    (DC.root_dir(cfg) / "a-file").write_text("x")
    errors = []
    assert DC.evict(cfg, errors=errors) == ["r/old"]
    assert [e["dep_cache"] for e in errors] == ["a-file"]

    def broken(*a, **kw):
        raise PermissionError("no access")

    monkeypatch.setattr(DC, "evict", broken)
    rec = W.gc(cfg)
    assert rec["errors"] == [{"dep_cache": None, "error": "no access"}]


def test_evict_without_a_cache_and_bad_settings(tmp_path):
    assert DC.evict(_cfg(tmp_path)) == []
    cfg = _cfg(tmp_path, dep_cache_max_gb="x", dep_cache_keep_days=-1)
    _entry(cfg, "r", "new")
    assert DC.evict(cfg) == []


def test_worker_gc_trims_the_dependency_cache(tmp_path):
    cfg = _cfg(tmp_path)
    assert "deps_removed" not in W.gc(cfg)
    _entry(cfg, "r", "old", age_days=20)
    rec = W.gc(cfg)
    assert rec["deps_removed"] == ["r/old"] and rec["errors"] == []


def test_a_removal_that_fails_is_listed_and_the_rest_still_go(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _entry(cfg, "r", "stuck", age_days=20)
    _entry(cfg, "r", "gone", age_days=30)
    real = DC._remove
    monkeypatch.setattr(DC, "_remove",
                        lambda p: None if Path(p).name.endswith("stuck") else real(p))
    errors = []
    assert DC.evict(cfg, errors=errors) == ["r/gone"]
    assert [e["dep_cache"] for e in errors] == ["r/stuck"]
    assert not (DC.root_dir(cfg) / "r" / "stuck").exists()      # not left under its key
