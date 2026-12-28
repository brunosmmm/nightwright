"""SPEC-0813: an epic's children that sit in other projects' repos.

A spec names such an epic with `parent: <Project>/<id>` (SPEC-0807). This reads the specs of every
other registered project's checkout, from its main working tree. `tools/spec_lint.py` imports it,
and so do `nw spec verify`, the next hints and the Roadmap (SPEC-0819).
A bad file or config is never raised: the project is listed in `unreadable`. A missing dependency
(ImportError) is raised, so the caller can say why nothing was read."""
import os
import subprocess
from pathlib import Path

from .rules import INTERNAL_PROJECT, registered_projects
from .spec_links import link_value
from .specmeta import list_specs, open_remainders, read_spec

# set inside a git hook, where they would override `git -C`
_GIT_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR")


def _main_tree(directory) -> Path:
    """Where `directory` is in the main working tree of its repository, resolved; `directory`
    itself, resolved, when it is in none."""
    path = Path(directory).resolve()
    probe = next(p for p in (path, *path.parents) if p.is_dir())
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV}
    try:
        run = subprocess.run(["git", "-C", str(probe), "rev-parse", "--path-format=absolute",
                              "--show-toplevel", "--git-common-dir"],
                             capture_output=True, text=True, timeout=5, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return path
    if run.returncode != 0:
        return path
    top, common = (Path(line) for line in run.stdout.splitlines())
    if common.name != ".git":                   # a bare repository or a submodule
        return path
    return common.parent.resolve() / path.relative_to(top.resolve())


def _directory(cfg, project) -> tuple:
    """`(spec directory in the main working tree or None, readable)` of a project."""
    if project == INTERNAL_PROJECT:
        # not `_repo_specs`: its probe lists the directory, over the one-listing budget of
        # `nw next` and `nw hub` (SPEC-0696), and `_read` lists what it reads anyway
        from .specs import _specs_dir
        return _main_tree(_specs_dir(cfg)), True
    from .agentic.spec_write import _repo_specs
    directory, readable = _repo_specs(cfg, project)
    if not readable or directory is None:
        return None, readable
    return _main_tree(directory), True


def _names(cfg) -> list:
    """The registered projects, the internal one first: it wins a directory two names share."""
    return sorted(registered_projects(cfg), key=lambda name: (name != INTERNAL_PROJECT, name))


def project_of(cfg, specs_dir) -> str | None:
    """The registered project whose spec directory `specs_dir` stands for, or None. Both sides are
    compared in their main working tree."""
    try:
        want, names = _main_tree(specs_dir), _names(cfg)
    except Exception:                           # noqa: BLE001 - a bad config names no project
        return None
    for name in names:
        try:
            directory = _directory(cfg, name)[0]
        except ImportError:
            raise
        except Exception:                       # noqa: BLE001 - this project cannot be it
            continue
        if directory == want:
            return name
    return None


def _read(directory) -> dict | None:
    """`{id: (front matter, body)}` of the specs in `directory`, or None when it is not there.
    Raises when it or one of its spec files cannot be read."""
    if not directory.is_dir():
        return None
    os.listdir(directory)                       # `list_specs` swallows a permission error
    specs = {}
    for path in list_specs(directory):
        fm, body = read_spec(path)
        if isinstance(fm, dict) and fm.get("id"):
            specs[str(fm["id"])] = (fm, body)
    return specs


class OtherRepos:
    """The specs of every registered project beside `project`, the epic's."""

    def __init__(self, project):
        self.project = project
        self.read: set = set()                  # names whose spec directory was read in full
        self.unreadable: set = set()
        self.own: set = set()                   # other names of the epic project's directory
        self._specs: dict = {}                  # name -> `_read` of its directory, once each
        self._holder: dict = {}                 # name -> the `_specs` name of its directory

    @classmethod
    def load(cls, cfg, project):
        repos = cls(project)
        try:
            names = _names(cfg)
        except Exception:                       # noqa: BLE001 - no registry, nothing read
            return repos
        try:
            own = _directory(cfg, project)[0]
        except ImportError:
            raise
        except Exception:                       # noqa: BLE001 - nothing to skip
            own = None
        found = {own: True} if own else {}      # directory -> read, False: unreadable, None: gone
        holders: dict = {}                      # directory -> the name that holds its specs
        for name in names:
            try:
                directory, readable = _directory(cfg, name)
            except ImportError:
                raise
            except Exception:                   # noqa: BLE001 - reported as unreadable
                directory, readable = None, False
            if directory is not None:
                if directory not in found:
                    try:
                        specs = _read(directory)
                    except Exception:           # noqa: BLE001 - reported as unreadable
                        found[directory] = False
                    else:
                        found[directory] = None if specs is None else True
                        if specs:
                            repos._specs[name] = specs
                            holders[directory] = name
                readable = found[directory] is not False
                if found[directory]:
                    repos.read.add(name)
                    if directory in holders:
                        repos._holder[name] = holders[directory]
                if directory == own and name != project:
                    repos.own.add(name)
            if not readable:
                repos.unreadable.add(name)
        return repos

    def status(self, project, spec_id) -> str:
        """The `status` of a spec as read for `project`, under any name of its directory; "" when
        the project was not read or has no such spec."""
        specs = self._specs.get(self._holder.get(project), {})
        return str(specs.get(spec_id, ({},))[0].get("status") or "")

    def children(self, epic_id) -> list:
        """`(project, spec id, front matter)` of each spec whose `parent` is the qualified id."""
        ref = f"{self.project}/{epic_id}"
        return sorted(((name, sid, fm) for name, specs in self._specs.items()
                       for sid, (fm, _) in specs.items() if link_value(fm, "parent") == ref),
                      key=lambda child: child[:2])

    def remainders(self, epic_id) -> list:
        """The open split remainders of those children as `(<Project>/<id>, line)`, each project
        judged over its own specs."""
        ref = f"{self.project}/{epic_id}"
        return [(f"{name}/{sid}", line) for name, specs in sorted(self._specs.items())
                for sid, line in open_remainders(ref, specs)]
