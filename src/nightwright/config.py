"""Config loading: merge user config.yaml (from the XDG config dir) over defaults and
attach resolved runtime paths (config/data/cache dirs, timezone, roots)."""
import os
import sys
from zoneinfo import ZoneInfo

try:
    import yaml
except ImportError:
    print("pyyaml required: pip install pyyaml", file=sys.stderr)
    sys.exit(1)

from . import fileindex, paths
from .specmeta import load_yaml

DEFAULT_CONFIG = {
    # SPEC-0862: the shown name of this computer, the one `local` stands for in stored data.
    # null: the short host name.
    "machine_name": None,
    "transcripts_root": "~/.claude/projects",
    "cursor_transcripts_root": "~/.cursor/projects",  # set to null to disable
    "work_root": "~/work",
    # SPEC-0861: true only for someone who develops nightwright itself. Until then its own project
    # is not listed and its code notices are not shown.
    "develops_nw": False,
    # SPEC-0166: path to this nightwright checkout (skills/, docs/specs, Meta-Tools research root).
    # Only needed for a non-editable install; `uv tool install --editable .` resolves it.
    "nw_checkout": None,
    # SPEC-0875: null = the system's zone (`system_timezone`), `UTC` when it names none.
    "timezone": None,
    "default_axis": "topic",   # report grouping when --by omitted ("topic" = base topics)
    "gap_minutes": 15,
    "min_block_seconds": 60,
    "meetings_file": "meetings.jsonl",
    "history_file": "history.jsonl",
    "meeting_filter": {"status": ["busy"], "response": ["accepted"], "allowlist": []},
    # org-mode task management (SPEC-0004/0005). Sources: files/dirs/globs; dirs -> **/*.org
    # (~/.emacs.d excluded). A user-supplied list REPLACES this default (lists don't merge).
    "org_files": ["~/org"],
    # Fallback TODO keyword set for org files that declare no `#+TODO`. `|` splits
    # active from done keywords (org syntax). A file's own `#+TODO` always wins.
    "org_todo_keywords": ["TODO", "|", "DONE"],
    # Default append target for `nw add` (SPEC-0010). Lives under ~/org so captured
    # tasks are immediately visible to `nw tasks`/`nw digest`.
    "org_capture_file": "~/org/inbox.org",
    # Idea capture (SPEC-0012): a dedicated file + its own idea vocabulary (`|` splits
    # active from done, same convention as org_todo_keywords). A task's state being in
    # this set marks it Task.is_idea, keeping ideas out of `nw tasks` by default.
    "org_ideas_file": "~/org/ideas.org",
    "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "EXPORTED", "SHIPPED",
                          "DROPPED", "RESEARCHED"],
    # Automatic rotation (SPEC-0071): once org_ideas_file crosses this many lines, the next
    # capture renames it to a dated historical file and starts a fresh one at the same path.
    "idea_rotation_max_lines": 1200,
    # Terminal-idea archival (SPEC-0072/0073): where archive_idea() moves a settled idea's
    # whole subtree once it's DROPPED/RESEARCHED/PROMOTED/EXPORTED-and-done. None (SPEC-0168) =
    # `ideas-archive.org` next to org_ideas_file, so relocating the ideas file moves the archive
    # with it instead of writing into the default folder (see org_write.ideas_archive_path).
    "org_ideas_archive_file": None,
    # Curated workstream lanes (SPEC-0090): closed list; empty = feature inert until configured.
    # A user-supplied list REPLACES this default (lists don't merge).
    "workstreams": [],
    # Hub tasks slice (SPEC-0092): drop these TODO states from hub task lists; cap open slice.
    "hub_noise_states": ["CATEGORIZE"],
    "hub_tasks_cap": 40,
    # Open-questions state vocabulary (SPEC-0054): questions under an idea's `** Open
    # questions` are `*** OPEN|RESOLVED` headlines, backed by a `#+TODO: OPEN | RESOLVED`
    # line in the ideas file. `|` splits active from done, same convention as above.
    "org_question_keywords": ["OPEN", "|", "RESOLVED"],
    # Outbound spec export targets (SPEC-0015): per-project destination repo for
    # `nw spec export`. { "<project>": { "repo_path": "~/work/<repo>", "spec_dir": "docs/specs" } }
    "outbox_targets": {},
    # Per-project idea extension schema (SPEC-0120): `{ "<project>": { required: [], properties: {} } }`.
    # No entry ⇒ freeform Ext under `** Ext <Project>` (SPEC-0119).
    "idea_extensions": {},
    # SPEC-0849: the project for new work (promote, reserve, queue add) from an idea that has no
    # `:PROJECT:` and no work yet. A registered project name; empty refuses and says how to set
    # one. Never used to display an idea.
    "default_project": "",
    # Entity association on capture (SPEC-0018): which mappings.yaml facet axis is treated
    # as "project". Known projects = distinct values of this axis across load_mappings(cfg).
    "project_axis": "bucket",
    # Pretty nw idea show (SPEC-0035/0036): Pygments style name for Rich Syntax.
    # Default `nord` (dark-terminal friendly); light themes like `manni` wash out.
    "idea_show_theme": "nord",
    # Org backup retention (SPEC-0271): per backed-up file, keep the newest `keep_last`
    # backups plus the newest of each day within `keep_days`; the rest is pruned on every
    # write and by `nw backups prune`. Invalid (non-integer/negative) values use these.
    "org_backups": {"keep_last": 50, "keep_days": 14},
    # Agentic workflow (SPEC-0169/0171): the loop's runner, service and profiles. `profiles`
    # holds deltas over the profiles in agentic/profile_defs/*.yaml (and over
    # <config_dir>/profiles/*.yaml); a project's .nw/profiles/*.yaml sits above them all
    # (SPEC-0237). load_config merges one level deep, so resolve_profile deep-merges the
    # layers in code. Scalar keys replace outright.
    "agentic": {
        "runner": "claude",            # claude | cursor | fake (tests; SPEC-0174 / SPEC-0436)
        "model_set": None,             # SPEC-0455: claude | grok | mixed; None keeps `runner`
        "fake_script": None,           # FakeRunner script path (SPEC-0174)
        "default_profile": "balanced",
        "spec_review_profile": None,   # `nw spec review` default profile; None = default_profile (SPEC-0278)
        "poll_interval_s": 20,
        "lease_ttl_s": 120,
        "pr_sweep": {"interval_s": 900},   # follower's HANDED_OFF PR sweep; 0 disables (SPEC-0283)
        # SPEC-0483: agent credentials the runner resolves itself, VAR -> `pass:<entry>` (first
        # line of `pass show <entry>`, non-interactive) or `env` (inherit only). The process env
        # wins; a failed resolution holds the steps that need it and is retried every tick.
        # e.g. {"CURSOR_API_KEY": "pass:cursor/sdk"}. Values are never written or logged.
        "credentials": {},
        # SPEC-0536: the campaign history cache is opt-in; cache=None readers stay pure unless true.
        "history": {"cache": False},
        "profiles": {},
        # SPEC-0675: optional automatic decisions, default off. `accept_postmerge` lets the close
        # step accept unticked `(post-merge)` criteria as tracked follow-ups. The project overlay
        # merges key by key (`{Meta-Tools: {accept_postmerge: true}}`). Only the user config is
        # read, never `.nw/project.yaml`, and only a literal boolean turns it on.
        "auto_decisions": {"accept_postmerge": False},
        "project_auto_decisions": {},
        # SPEC-0741: queue order suggestions, `suggest`, `auto` (SPEC-0809: the runner applies
        # the safe ones) or `off`; `project_ordering` overrides it per project
        # (`{Meta-Tools: {mode: off}}`). Only the user config is read.
        "ordering": {"mode": "suggest"},
        "project_ordering": {},
        # SPEC-0552/0553: the leaner campaign loop, one flag per phase, all off by default.
        # `project_lean` overlays per project (`{Meta-Tools: {tiers: true}}`) for A/B. A
        # campaign pins the effective flags at open (`state.lean`) and never re-reads them.
        "lean": {"tiers": False, "packet": False, "collator": False, "sessions": False,
                 "spec_sessions": False},                               # SPEC-0572
        "project_lean": {},
        # SPEC-0556: a persona session whose last run ended above this context (input + cache
        # read tokens) is not resumed; the next run starts fresh with the packet and history.
        "lean_session_max_tokens": 400000,
        # SPEC-0557: no persona run is sent above this effort on any backend. null = off.
        "effort_ceiling": "high",
    },
}


def _load_yaml(path, default):
    if not os.path.exists(path):
        return default
    with open(path) as f:
        return load_yaml(f) or default


# SPEC-0875: an install that has this folder predates the `~/org` defaults
_OLD_ORG_DIR = "~/work/org"
_OLD_ORG_DEFAULTS = {"org_files": [_OLD_ORG_DIR], "org_capture_file": f"{_OLD_ORG_DIR}/inbox.org",
                     "org_ideas_file": f"{_OLD_ORG_DIR}/ai/ideas.org"}


def _zone_of_path(path) -> str:
    """The zone name a file under a `zoneinfo/` folder stands for, "" for any other."""
    _, found, name = os.path.realpath(path).rpartition("zoneinfo/")
    return name if found else ""


def system_timezone(env=os.environ, localtime="/etc/localtime",
                    timezone_file="/etc/timezone") -> str | None:
    """The system's zone name (SPEC-0875): the first of `TZ`, the `localtime` link and the
    `timezone_file` line that `ZoneInfo` accepts; None when none does."""
    def candidates():
        tz = (env.get("TZ") or "").removeprefix(":")
        yield _zone_of_path(tz) if os.path.isabs(tz) else tz
        yield _zone_of_path(localtime)
        try:
            with open(timezone_file, encoding="utf-8") as f:
                yield f.readline().strip()
        except (OSError, UnicodeError):
            return

    for name in candidates():
        if not name:
            continue
        try:
            ZoneInfo(name)
        except (KeyError, ValueError, OSError):       # unknown, malformed, or a folder
            continue
        return name
    return None


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    config_dir = paths.config_dir()
    user = _load_yaml(os.path.join(config_dir, "config.yaml"), {})
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k] = {**cfg[k], **v}
        else:
            cfg[k] = v
    if os.path.isdir(os.path.expanduser(_OLD_ORG_DIR)):
        cfg.update({k: v for k, v in _OLD_ORG_DEFAULTS.items() if k not in user})
    if not cfg.get("timezone"):
        cfg["timezone"] = system_timezone() or "UTC"
    cfg["_tz"] = ZoneInfo(cfg["timezone"])
    cfg["_work"] = os.path.expanduser(cfg["work_root"]).rstrip("/")
    cfg["_home"] = os.path.expanduser("~").rstrip("/")
    cfg["_root"] = os.path.expanduser(cfg["transcripts_root"])
    cur = cfg.get("cursor_transcripts_root")
    cfg["_cursor_root"] = os.path.expanduser(cur) if cur else None
    cfg["config_dir"] = config_dir
    cfg["data_dir"] = paths.data_dir()
    cfg["cache_dir"] = paths.cache_dir()
    fileindex.use(cfg["cache_dir"])                 # SPEC-0700
    return cfg
