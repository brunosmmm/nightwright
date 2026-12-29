"""Workflow profiles (SPEC-0171, SPEC-0237): which model / effort / budget each persona runs
with, how many loops and slots a campaign gets, and the campaign dollar cap.

A profile is a YAML document (`nw.profile.v1`). Four layers define them, lowest first: the
builtin files in `profile_defs/`, `<config_dir>/profiles/*.yaml`, the `agentic.profiles` deltas
in `config.yaml`, and `<project main checkout>/.nw/profiles/*.yaml`. A definition is complete,
or a delta over the same name in a lower layer, or over `extends:`. `load_config` merges user
config one level deep (config.py), so a user `agentic:` block would replace `profiles`
wholesale — `resolve_profile` therefore deep-merges the layers here, and users write only what
differs."""
from __future__ import annotations
from ..legacy import schema_ok
from .runner import CLAUDE_PERMISSION_MODES, LEGACY_PERMISSION_MODES

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from ..specmeta import load_yaml

# Canonical reviewer order (SPEC-0205, SPEC-0202): a profile's default `reviewers` list follows it.
REVIEWER_ORDER = ("conformance_reviewer", "test_reviewer", "adversarial_reviewer")

# SPEC-0203: severity weights and the pass threshold of the review triage score.
SEVERITIES = ("must_fix", "major", "minor", "nit")
DEFAULT_WEIGHTS = {"must_fix": 100, "major": 15, "minor": 4, "nit": 1}
DEFAULT_PASS_SCORE = 80
REVIEW_KEYS = frozenset({"pass_score", "weights", "triager", "followups", "followups_nits",
                           "followups_max"})

# SPEC-0597: finding categories that make a `major` / `must_fix` a security finding, which always
# blocks (no reviewer `pass` verdict, pass score, SPEC-0468 relief, collator scope-out or delta
# demotion lets it through). `data_loss` is deliberately not one (see the spec).
SECURITY_CATEGORIES = ("security", "injection", "path_traversal", "secrets", "subprocess")
SECURITY_BLOCKING_SEVERITIES = ("major", "must_fix")


def is_security_category(category) -> bool:
    return isinstance(category, str) and category.strip().lower() in SECURITY_CATEGORIES


def security_blocks(finding) -> bool:
    """SPEC-0597: a `major` / `must_fix` finding in a security category (any reviewer)."""
    return (isinstance(finding, dict)
            and finding.get("severity") in SECURITY_BLOCKING_SEVERITIES
            and is_security_category(finding.get("category")))


def deep_merge(base, delta):
    """Recursive dict merge: mappings merge key by key, anything else from `delta` wins."""
    if not isinstance(base, dict) or not isinstance(delta, dict):
        return copy.deepcopy(delta)
    out = {k: copy.deepcopy(v) for k, v in base.items()}
    for k, v in delta.items():
        out[k] = deep_merge(out[k], v) if k in out else copy.deepcopy(v)
    return out


def _agentic(cfg):
    return (cfg or {}).get("agentic") or {}


SCHEMA_ID = "nw.profile.v1"
PROFILE_KEYS = frozenset({"schema", "extends", "description", "slots", "loop_max",
                          "campaign_cap_usd", "run_timeout_s", "reviewers", "review", "personas"})
REQUIRED_KEYS = ("slots", "loop_max", "campaign_cap_usd", "run_timeout_s", "reviewers", "review",
                 "personas")
META_KEYS = ("schema", "extends", "description")      # in a file, not part of the resolved profile
PERSONA_SETTING_KEYS = frozenset({"model", "effort", "max_budget_usd", "permission_mode",
                                  "read_only", "cursor_model"})   # SPEC-0436: Cursor id for this persona
MODEL_ALIASES = ("opus", "sonnet", "haiku")
MODEL_RE = re.compile(r"^claude-[a-z0-9][a-z0-9.-]*(\[1m\])?$")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# SPEC-0593: the claude CLI's choices plus the deprecated alias `default` (launched as `manual`)
PERMISSION_MODES = (*CLAUDE_PERMISSION_MODES, *LEGACY_PERMISSION_MODES)
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
SCOPES = ("builtin", "user", "config", "project")     # layers, lowest first
_DEFS_DIR = Path(__file__).resolve().parent / "profile_defs"


@dataclass
class Def:
    """One profile definition in one layer: where it came from, its document, and the
    validation errors (a non-empty `errors` makes resolving this profile raise)."""
    origin: str
    doc: dict
    errors: list = field(default_factory=list)


@dataclass
class Layer:
    scope: str
    defs: dict


def _is_num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_profile_doc(doc, *, origin, in_file, allow_unknown_personas=False) -> list:
    """Messages `"<origin>: <key.path>: <problem>"` for a profile document (a file or a
    `config.yaml` delta); empty when it is valid. `schema` is required in files only.
    `allow_unknown_personas` lets an unknown name under `personas:` through (SPEC-0908: a
    project file may name its declared reviewers; `_resolve` checks those)."""
    from . import personas as PS      # personas imports this module
    out = []

    def bad(path, problem):
        out.append(f"{origin}: {path}: {problem}")

    if not isinstance(doc, dict):
        bad("<root>", f"must be a mapping, got {type(doc).__name__}")
        return out
    for key in doc:
        if key not in PROFILE_KEYS:
            bad(key, "unknown key")
    if in_file and not schema_ok(doc.get("schema"), SCHEMA_ID):
        bad("schema", f"must be {SCHEMA_ID!r}, got {doc.get('schema')!r}" if "schema" in doc
            else f"is required (schema: {SCHEMA_ID})")
    elif not in_file and "schema" in doc and not schema_ok(doc["schema"], SCHEMA_ID):
        bad("schema", f"must be {SCHEMA_ID!r}, got {doc['schema']!r}")
    for key in ("extends", "description"):
        if key in doc and not isinstance(doc[key], str):
            bad(key, f"must be a string, got {doc[key]!r}")
    for key in ("slots", "loop_max", "run_timeout_s"):
        if key in doc and (not _is_int(doc[key]) or doc[key] < 1):
            bad(key, f"must be an integer >= 1, got {doc[key]!r}")
    if "campaign_cap_usd" in doc:
        cap = doc["campaign_cap_usd"]
        if cap is not None and (not _is_num(cap) or cap <= 0):
            bad("campaign_cap_usd", f"must be a number > 0 or null, got {cap!r}")
    if "reviewers" in doc:
        rv = doc["reviewers"]
        if not isinstance(rv, list) or not all(isinstance(r, str) for r in rv):
            bad("reviewers", f"must be a list of strings, got {rv!r}")
    if "review" in doc:
        review = doc["review"]
        if review is None:
            bad("review", "must be a mapping, got None")
        else:
            for path, problem in _review_problems(review, partial=True):
                bad(path, problem)
    if "personas" in doc:
        personas = doc["personas"]
        if not isinstance(personas, dict):
            bad("personas", f"must be a mapping, got {type(personas).__name__}")
            personas = {}
        for pname, settings in personas.items():
            path = f"personas.{pname}"
            if pname not in PS.PERSONAS and not allow_unknown_personas:
                bad(path, f"unknown persona; known: {', '.join(sorted(PS.PERSONAS))}")
            if not isinstance(settings, dict):
                bad(path, f"must be a mapping, got {type(settings).__name__}")
                continue
            for key in settings:
                if key not in PERSONA_SETTING_KEYS:
                    bad(f"{path}.{key}", "unknown key")
            model = settings.get("model")
            if "model" in settings and not (isinstance(model, str) and (
                    model in MODEL_ALIASES or MODEL_RE.match(model))):
                bad(f"{path}.model", f"must be one of {', '.join(MODEL_ALIASES)} or a "
                    f"claude-* model id, got {model!r}")
            cursor_model = settings.get("cursor_model")
            if "cursor_model" in settings:
                if not (isinstance(cursor_model, str) and cursor_model.strip()):
                    bad(f"{path}.cursor_model", f"must be a Cursor model id, got {cursor_model!r}")
                elif MODEL_RE.match(cursor_model) or cursor_model.startswith("claude-"):
                    bad(f"{path}.cursor_model", f"must not be a Claude id, got {cursor_model!r}")
            if "effort" in settings and settings["effort"] not in EFFORTS:
                bad(f"{path}.effort", f"must be one of {', '.join(EFFORTS)}, "
                    f"got {settings['effort']!r}")
            if "max_budget_usd" in settings and (not _is_num(settings["max_budget_usd"])
                                                 or settings["max_budget_usd"] <= 0):
                bad(f"{path}.max_budget_usd", f"must be a number > 0, "
                    f"got {settings['max_budget_usd']!r}")
            if "permission_mode" in settings and settings["permission_mode"] not in PERMISSION_MODES:
                bad(f"{path}.permission_mode", f"must be one of {', '.join(PERMISSION_MODES)}, "
                    f"got {settings['permission_mode']!r}")
            if "read_only" in settings and not isinstance(settings["read_only"], bool):
                bad(f"{path}.read_only", f"must be true or false, got {settings['read_only']!r}")
    return out


# ---- layers ----------------------------------------------------------------------------------

_DIR_CACHE: dict = {}           # SPEC-0372: (dir, origin_of key) -> (signature, defs)


def _read_dir(directory, origin_of, *, allow_unknown_personas=False) -> dict:
    """Cached by the directory's file signature (name, mtime_ns, size): `nw queue watch` resolves
    a profile per campaign per refresh, and re-parsing the YAML each time burned a core. A
    changed, added or removed file invalidates. Callers get a private deep copy."""
    import pickle
    try:
        sig = tuple((p.name, (st := p.stat()).st_mtime_ns, st.st_size)
                    for p in sorted(directory.iterdir())) if directory.is_dir() else None
    except OSError:
        sig = None
    key = (str(directory), origin_of("") if origin_of is str else "builtin",
           allow_unknown_personas)
    if sig is not None:
        hit = _DIR_CACHE.get(key)
        if hit and hit[0] == sig:
            return pickle.loads(hit[1])
    defs = _read_dir_uncached(directory, origin_of, allow_unknown_personas)
    if sig is not None:
        _DIR_CACHE[key] = (sig, pickle.dumps(defs, pickle.HIGHEST_PROTOCOL))
    return defs


def _read_dir_uncached(directory, origin_of, allow_unknown_personas=False) -> dict:
    """`{name: Def}` for the `*.yaml` files of `directory` (missing directory: none). A `*.yml`
    file (or a `.yml` next to a `.yaml` of the same stem) or a file whose stem is not a valid
    name defines a broken profile; other files are ignored. An unreadable directory raises
    ValueError."""
    defs = {}
    try:
        if not directory.is_dir():
            return defs
        paths = sorted(directory.iterdir())
    except OSError as e:
        raise ValueError(f"{origin_of(directory)}: <dir>: {e.strerror or e}") from e
    for path in paths:
        if not path.is_file() or path.suffix not in (".yaml", ".yml"):
            continue
        name, origin = path.stem, origin_of(path)
        if path.suffix == ".yml":
            msg = "rename to .yaml" if name not in defs else \
                f"conflicts with {name}.yaml; remove or rename one"
            defs[name] = Def(origin, {}, [f"{origin}: <file>: {msg}"])
            continue
        if not NAME_RE.match(name):
            defs[name] = Def(origin, {}, [f"{origin}: <file>: profile name {name!r} must match "
                                         f"{NAME_RE.pattern}"])
            continue
        try:
            doc = load_yaml(path.read_text(encoding="utf-8"))
        except (yaml.YAMLError, OSError, UnicodeDecodeError) as e:
            defs[name] = Def(origin, {}, [f"{origin}: {' '.join(str(e).split())}"])
            continue
        errors = validate_profile_doc(doc, origin=origin, in_file=True,
                                      allow_unknown_personas=allow_unknown_personas)
        defs[name] = Def(origin, doc if isinstance(doc, dict) else {}, errors)
    return defs


def _builtin_layer() -> Layer:
    return Layer("builtin", _read_dir(_DEFS_DIR, lambda p: f"builtin:{p.name}"))


def load_layers(cfg, *, project_root=None) -> list:
    """The four layers, lowest first. Every file is read and validated on each call."""
    layers = [_builtin_layer()]
    cfg_dir = (cfg or {}).get("config_dir")
    user = _read_dir(Path(cfg_dir) / "profiles", str) if cfg_dir else {}
    layers.append(Layer("user", user))
    deltas = {}
    for name, doc in (_agentic(cfg).get("profiles") or {}).items():
        origin = f"config.yaml:agentic.profiles.{name}"
        doc = {} if doc is None else doc
        deltas[name] = Def(origin, doc if isinstance(doc, dict) else {},
                           validate_profile_doc(doc, origin=origin, in_file=False))
    layers.append(Layer("config", deltas))
    project = (_read_dir(Path(project_root) / ".nw" / "profiles", str,
                         allow_unknown_personas=True) if project_root else {})
    layers.append(Layer("project", project))
    return layers


def _chain(layers, name, top, stack=()) -> list | None:
    """`[(origin, delta), …]` lowest first for `name` as seen from layer index `top`, or None
    when no layer up to `top` defines it."""
    j = next((i for i in range(top, -1, -1) if name in layers[i].defs), None)
    if j is None:
        return None
    if (name, j) in stack:
        names = [n for n, _ in stack]
        raise ValueError("profile extends cycle: "
                         f"{' → '.join(names[stack.index((name, j)):] + [name])}")
    d = layers[j].defs[name]
    if d.errors:
        raise ValueError("; ".join(d.errors))
    here = stack + ((name, j),)
    extends = d.doc.get("extends")
    if extends and extends != name:
        base = _chain(layers, extends, len(layers) - 1, here)
        if base is None:
            raise ValueError(f"unknown profile {extends!r} (extended by {d.origin})")
    elif extends == name or any(name in layers[i].defs for i in range(j)):
        base = _chain(layers, name, j - 1, here) if j else None
        if base is None:
            raise ValueError(f"unknown profile {name!r} (extended by {d.origin}): "
                             f"no lower layer defines it")
    elif layers[j].scope == "config":                 # a config-only new name sits over balanced
        base = _chain(layers, "balanced", len(layers) - 1, here)
    else:
        base = []
    return (base or []) + [(d.origin, d.doc)]


def _chain_of(layers, name, project_root=None) -> list:
    chain = _chain(layers, name, len(layers) - 1)
    if chain is None:
        where = (f" (the project's own are read from {Path(project_root) / '.nw' / 'profiles'})"
                 if project_root else "")
        raise ValueError(f"unknown profile {name!r}; known: {', '.join(_known(layers))}{where}")
    return chain


def profile_chain(cfg, name, *, project_root=None) -> list:
    """The `(origin, delta)` pairs, lowest first, that make up profile `name`."""
    return _chain_of(load_layers(cfg, project_root=project_root), name, project_root)


def _prov_tree(value, origin):
    """The provenance of a value `origin` just set: a dict node per non-empty mapping, else the
    origin as a leaf (lists and empty mappings are leaves, as `deep_merge` replaces them whole)."""
    if isinstance(value, dict) and value:
        return {k: _prov_tree(v, origin) for k, v in value.items()}
    return origin


def _prov_merge(base, delta, origin):
    """`deep_merge` over provenance trees: the last layer to set a leaf owns it."""
    if not isinstance(base, dict) or not isinstance(delta, dict):
        return _prov_tree(delta, origin)
    out = dict(base)
    for k, v in delta.items():
        out[k] = _prov_merge(out[k], v, origin) if k in out else _prov_tree(v, origin)
    return out


def _prov_flatten(tree, prefix="") -> dict:
    out = {}
    for k, v in tree.items():
        path = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_prov_flatten(v, path + "."))
        else:
            out[path] = v
    return out


def profile_provenance(cfg, name, *, project_root=None) -> dict:
    """`{key.path: origin}` for every leaf of profile `name` (SPEC-0238): the origin of the last
    delta in `profile_chain` that set it. Paths are dot-joined (`personas.implementer.model`);
    lists are leaves. The keys are the leaf paths of `resolve_profile` minus `name`,
    `description` and `sources`, in the profile's key order. Origins are the full strings
    (`short_origin` shortens them for display)."""
    tree = {}
    for origin, delta in profile_chain(cfg, name, project_root=project_root):
        tree = _prov_merge(tree, {k: v for k, v in delta.items() if k not in META_KEYS}, origin)
    return _prov_flatten(tree)


def short_origin(cfg, origin, *, project=None) -> str:
    """A display form of a layer origin: `builtin`, `~/.config/nightwright/profiles/<f>`, `config.yaml`,
    or `<project>:.nw/profiles/<f>`. The full origin stays in JSON."""
    if origin.startswith("builtin:"):
        return "builtin"
    if origin.startswith("config.yaml:"):
        return "config.yaml"
    path = Path(origin)
    cfg_dir = (cfg or {}).get("config_dir")
    if cfg_dir and path.parent == Path(cfg_dir) / "profiles":
        home = str(Path.home())
        text = str(path)
        return "~" + text[len(home):] if text.startswith(home + "/") else text
    return f"{project or path.parents[2].name}:.nw/profiles/{path.name}"


def _known(layers) -> list:
    return sorted({n for layer in layers for n in layer.defs})


def known_profiles(cfg, *, project_root=None):
    """Names defined in any layer (broken ones included; resolving those raises), sorted."""
    return _known(load_layers(cfg, project_root=project_root))


def _persona_names() -> tuple:
    from . import personas as PS
    return tuple(PS.PERSONAS)


def _resolve(layers, name, cfg=None, project_root=None) -> dict:
    chain = _chain_of(layers, name, project_root)
    profile = {}
    for _, delta in chain:
        profile = deep_merge(profile, {k: v for k, v in delta.items() if k not in META_KEYS})
    profile["name"] = name
    profile["description"] = next((d["description"] for _, d in reversed(chain)
                                   if d.get("description") is not None), "")
    profile["sources"] = list(dict.fromkeys(origin for origin, _ in chain))
    top = chain[-1][0]

    def missing(path):
        raise ValueError(f"profile {name} ({top}): missing {path} "
                         f"(add it or `extends: <profile>`)")

    for key in REQUIRED_KEYS:
        if key not in profile:
            missing(key)
    declared = _project_declarations(cfg, project_root, profile)
    listed = next((origin for origin, delta in reversed(chain) if "reviewers" in delta), None)
    by_project = any(d.origin == listed for layer in layers if layer.scope == "project"
                     for d in layer.defs.values())
    _check_reviewers(profile, declared, by_project=by_project)
    _check_persona_names(profile, declared, chain)
    _check_review(profile)
    for persona in _persona_names():
        # SPEC-0554 / SPEC-0555: the marshal and the collator have default settings
        # (`packet.MARSHAL_SETTINGS`, `collator.SETTINGS`); a profile may set them but need not
        if persona not in profile["personas"] and persona not in DEFAULTED_PERSONAS:
            missing(f"personas.{persona}")
    listed_declared = [r for r in profile["reviewers"] or [] if r in declared]
    if listed_declared:                     # SPEC-0966: complete settings for the queue
        profile["declared_reviewers"] = {
            r: _declared_entry(profile, declared[r].persona) for r in listed_declared}
    return profile


def _declared_entry(profile, p) -> dict:
    from . import personas as PS      # personas imports this module
    d = p.declared or {}
    return {"settings": PS.declared_settings(profile, p),
            "required": d.get("required") is not False,
            "when": {k: list(v) for k, v in (d.get("when") or {}).items()}}


# Spec sizing and tone pick the profile (SPEC-0219): tone -> size -> profile. `xl` is "too big
# for one campaign" (the review verdict is `split`), so it has no cell.
SIZES = ("xs", "s", "m", "l", "xl")
TONES = ("cost-effective", "high-end", "critical")
# Review verdicts whose size and tone pick a profile; a split review sizes the unsplit work.
SIZING_VERDICTS = ("approve", "revise")
PROFILE_MATRIX = {
    "cost-effective": {"xs": "frugal", "s": "frugal", "m": "balanced", "l": "balanced"},
    "high-end": {"xs": "balanced", "s": "balanced", "m": "balanced", "l": "thorough"},
    "critical": {"xs": "thorough", "s": "thorough", "m": "thorough", "l": "thorough"},
}


def profile_matrix(cfg, *, project_root=None):
    """The builtin matrix with `agentic.profile_matrix` deep-merged over it. ValueError naming
    the cell for an unknown tone, size or profile, or for an `xl` cell."""
    delta = _agentic(cfg).get("profile_matrix") or {}
    matrix = deep_merge(PROFILE_MATRIX, delta)
    known = known_profiles(cfg, project_root=project_root)
    for tone, row in delta.items():
        if tone not in TONES:
            raise ValueError(f"profile_matrix: unknown tone {tone!r}; known: {', '.join(TONES)}")
        if not isinstance(row, dict):
            raise ValueError(f"profile_matrix[{tone}]: expected a mapping of size to profile")
        for size, name in row.items():
            if size == "xl":
                raise ValueError(f"profile_matrix[{tone}][xl]: xl has no profile "
                                 f"(too big for one campaign: split it)")
            if size not in SIZES:
                raise ValueError(f"profile_matrix[{tone}][{size}]: unknown size {size!r}; "
                                 f"known: {', '.join(s for s in SIZES if s != 'xl')}")
            if name not in known:
                raise ValueError(f"profile_matrix[{tone}][{size}]: unknown profile {name!r}; "
                                 f"known: {', '.join(known)}")
    return matrix


# SPEC-0553: hand-written spec frontmatter sizes (`xl` is never a campaign) and profile strength.
HAND_SIZES = ("xs", "s", "m", "l")
PROFILE_RANK = {"frugal": 0, "balanced": 1, "thorough": 2}


def profile_rank(cfg, name, *, project_root=None) -> int:
    """The strength of profile `name` (SPEC-0553): `frugal < balanced < thorough`; any other
    profile ranks as the builtin it `extends` (transitively; a config-only new name sits over
    balanced); a profile with no builtin ancestor ranks as `agentic.default_profile`."""
    default = _agentic(cfg).get("default_profile") or "balanced"
    try:
        layers = load_layers(cfg, project_root=project_root)
    except ValueError:
        layers = []

    def ancestor(n, seen=()):
        if n in PROFILE_RANK:
            return n
        if n in seen:
            return None
        defs = [layer for layer in layers if n in layer.defs]
        for layer in reversed(defs):
            ext = layer.defs[n].doc.get("extends")
            if isinstance(ext, str) and ext and ext != n:
                return ancestor(ext, seen + (n,))
        if defs and all(layer.scope == "config" for layer in defs):
            return "balanced"
        return None

    found = ancestor(name)
    if found is None:
        found = ancestor(default) if default != name else None
    return PROFILE_RANK.get(found, PROFILE_RANK["balanced"])


def hand_sizing(fm) -> dict | None:
    """`{size, tone}` written by hand in a spec's frontmatter (SPEC-0553), only the valid
    keys; None when it carries neither."""
    if not isinstance(fm, dict):
        return None
    out = {}
    if fm.get("size") in HAND_SIZES:
        out["size"] = fm["size"]
    if fm.get("tone") in TONES:
        out["tone"] = fm["tone"]
    return out or None


def _lean_pick(cfg, base: dict, *, flag, review, hand, project_root) -> dict:
    """SPEC-0553 cap over `select_profile`'s uncapped pick `base`: a review or `--profile`
    pick never ranks above `agentic.default_profile`; a hand-written size/tone (from the spec
    on the base branch at open; a key it lacks is `m` / `high-end`) picks its matrix cell uncapped and lifts the flag's cap to that
    cell. `raised` is true when the result ranks above the default."""
    default = _agentic(cfg).get("default_profile") or "balanced"

    def rank(n):
        return profile_rank(cfg, n, project_root=project_root)

    out = dict(base)
    if hand:
        matrix = profile_matrix(cfg, project_root=project_root)
        # the half the human did not write is the default, never the agent's estimate
        size = hand.get("size") or "m"
        tone = hand.get("tone") or "high-end"
        cell = matrix[tone][size]
        name, why = cell, f"hand-written size {size}, tone {tone} → {cell}"
        if flag and rank(flag) > rank(cell):
            ceiling = cell if rank(cell) >= rank(default) else default
            name = flag if rank(flag) <= rank(ceiling) else ceiling
            why = f"--profile {flag}" + ("" if name == flag else f" (capped at {name})")
        elif flag:
            name, why = flag, f"--profile {flag}"
        out.update(profile=name, source="hand", reason=why, size=size, tone=tone)
    elif rank(out["profile"]) > rank(default):
        out["capped_from"] = out["profile"]
        out["reason"] = f"{out['reason']} (capped at {default})"
        out["profile"] = default
    out["raised"] = rank(out["profile"]) > rank(default)
    return out


def cap_flag(cfg, flag, *, project_root=None) -> str:
    """SPEC-0553: a `--profile` name capped at `agentic.default_profile` (no hand values);
    for the creation paths that take a flag without a review (merge, idea campaigns)."""
    base = {"profile": flag, "source": "flag", "reason": f"--profile {flag}", "size": None,
            "tone": None}
    return _lean_pick(cfg, base, flag=flag, review=None, hand=None,
                      project_root=project_root)["profile"]


def select_profile(cfg, *, flag=None, review=None, project_root=None, hand=None,
                   lean=False) -> dict:
    """Pick the campaign profile: `--profile` flag > the approve or revise review's size and
    tone via the matrix > `agentic.default_profile`. Pure (no I/O beyond `cfg`). Returns
    `{profile, source: flag|review|default, reason, size, tone}`; size and tone are recorded
    whenever the review has valid ones, even when the flag wins.

    SPEC-0553: with `lean` (the campaign's pinned `lean.tiers`) the pick is capped at the
    default profile unless `hand` (`hand_sizing` of the spec on base at open) raises it; the
    result then also carries `raised` (and `capped_from` when the cap applied)."""
    base = _select_profile(cfg, flag=flag, review=review, project_root=project_root)
    if not lean:
        return base
    return _lean_pick(cfg, base, flag=flag, review=review, hand=hand,
                      project_root=project_root)


def _select_profile(cfg, *, flag=None, review=None, project_root=None) -> dict:
    matrix = profile_matrix(cfg, project_root=project_root)
    review = review or {}
    size, tone = review.get("size"), review.get("tone")
    verdict = review.get("verdict", "approve")
    sized = size in SIZES and tone in TONES and verdict in SIZING_VERDICTS
    if not sized:
        size = tone = None
    if flag:
        return {"profile": flag, "source": "flag", "reason": f"--profile {flag}",
                "size": size, "tone": tone}
    if sized and size != "xl":
        name = matrix[tone][size]
        why = f"size {size}, tone {tone} → {name}"
        if verdict == "revise":
            why += " (revise review, applied without re-review)"
        return {"profile": name, "source": "review", "size": size, "tone": tone, "reason": why}
    default = _agentic(cfg).get("default_profile") or "balanced"
    if not review:
        why = "no approving review (--force)"
    elif sized:
        why = f"size {size} has no profile (split recommended)"
    elif verdict in SIZING_VERDICTS:
        why = "review predates sizing (no size/tone)"
    else:
        why = f"review verdict {verdict} does not size a campaign"
    return {"profile": default, "source": "default", "reason": why, "size": size, "tone": tone}


def resolve_profile(cfg, name=None, *, project_root=None):
    """The effective profile dict, with `name`, `description` and `sources` (the origins that
    make it up, lowest layer first). `name` defaults to `agentic.default_profile`. A definition
    in a higher layer merges over the same name below, or over `extends:`; a `config.yaml`-only
    new name merges over `balanced`. Unknown names raise ValueError listing the known profiles.
    `project_root` is the project's main checkout, for its `.nw/profiles` layer."""
    name = name or _agentic(cfg).get("default_profile") or "balanced"
    return _resolve(load_layers(cfg, project_root=project_root), name, cfg, project_root)


def profile_sha256(profile: dict) -> str:
    """SPEC-0397: sha256 hex of the canonical JSON of a resolved profile without `sources`
    (origin paths differ per machine; they are recorded apart as `profile_sources`)."""
    doc = {k: v for k, v in profile.items() if k != "sources"}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def check_all(cfg, *, project_root=None) -> list:
    """`[{name, ok, error}]` for every profile visible from `project_root` plus
    `agentic.default_profile` (appended when no layer defines it), each resolved in turn.
    `nw profiles check` and `nw doctor` (SPEC-0349) both report these."""
    try:
        layers = load_layers(cfg, project_root=project_root)
    except ValueError as e:     # an unreadable profiles dir: report it, do not crash
        return [{"name": "<profiles>", "ok": False, "error": str(e), "layers": True}]
    names = _known(layers)
    default = _agentic(cfg).get("default_profile") or "balanced"
    if default not in names:
        names.append(default)
    results = []
    for name in names:
        try:
            _resolve(layers, name, cfg, project_root)
            results.append({"name": name, "ok": True, "error": None})
        except ValueError as e:
            results.append({"name": name, "ok": False, "error": str(e)})
    return results


def builtin_profiles() -> dict:
    """The resolved builtin layer, `{name: profile}` as deep copies, without the `name`,
    `description` and `sources` keys."""
    layers = [_builtin_layer()]
    return {n: {k: v for k, v in _resolve(layers, n).items()
                if k not in ("name", "description", "sources")} for n in sorted(layers[0].defs)}


def reviewers_of(profile, state=None):
    """The reviewer personas for REVIEWING (SPEC-0201, SPEC-0966), or
    `["conformance_reviewer"]` when none is left (SPEC-0187 behavior). With declared reviewers,
    a campaign's `state` that has this loop's review set gives that set without the dropped
    ones; else the whole listed set."""
    from . import personas as PS      # personas imports this module
    listed = profile.get("reviewers") or []
    declared = profile.get("declared_reviewers") or {}
    if declared and state:
        from . import review_set as RS
        rs = RS.current(state, profile)
        if rs is not None:
            out = set(rs.get("dropped") or [])
            return [r for r in rs["personas"] if r not in out]
    return [r for r in listed if r in PS.REVIEWER_PERSONAS or r in declared] \
        or ["conformance_reviewer"]


def _project_declarations(cfg, project_root, profile) -> dict:
    """`{name: persona_defs.Declared}` of the project's main checkout, valid or not
    (SPEC-0908). The declarations are read (uncached) only when the profile names a non-builtin
    persona; there are none without a `project_root`."""
    from . import persona_defs as PD
    from . import personas as PS
    named = [*(profile.get("reviewers") or []), *(profile.get("personas") or {})]
    if project_root is None or all(n in PS.PERSONAS for n in named):
        return {}
    return {d.name: d for d in PD.scan(project_root, user_dir=PD.user_personas_dir(cfg))
            if d.layer == "project"}


def _declared_reviewers(declared) -> list:
    return sorted(n for n, d in declared.items() if d.ok and d.role == "reviewer")


def _broken(d) -> str:
    return f"broken declaration: {d.problems[0]} (see nw personas validate)"


def _check_reviewers(profile, declared=None, *, by_project=False):
    """ValueError naming the persona and the profile for a `reviewers` entry that is unknown,
    duplicated, not a reviewer or not read-only; for a builtin with no settings in the profile;
    and for a declared reviewer (SPEC-0908, `declared` from `_project_declarations`) whose
    declaration is broken or whose list was not set by a `.nw/profiles` file (`by_project`).
    The first matching check wins."""
    from . import personas as PS      # personas imports this module
    name = profile.get("name")
    declared = declared or {}

    def bad(problem):
        raise ValueError(f"profile {name!r}: {problem}")

    seen = set()
    for r in profile.get("reviewers") or []:
        if r in seen:
            bad(f"reviewer {r!r} is listed twice")
        seen.add(r)
        settings = (profile.get("personas") or {}).get(r)
        if r in PS.PERSONAS:
            if r not in PS.REVIEWER_PERSONAS:
                bad(f"persona {r!r} is not a reviewer persona")
            if settings is None:
                bad(f"reviewer {r!r} has no persona settings")
            read_only = PS.PERSONAS[r].read_only
        else:
            d = declared.get(r)
            if d is None:
                known = [*PS.REVIEWER_PERSONAS, *_declared_reviewers(declared)]
                bad(f"unknown reviewer persona {r!r}; known reviewers: {', '.join(known)}")
            if not d.ok:
                bad(f"reviewer {r!r} has a {_broken(d)}")
            if d.role != "reviewer":
                bad(f"persona {r!r} is not a reviewer persona")
            if not by_project:
                bad(f"reviewer {r!r} is declared by the project; only a profile in its "
                    ".nw/profiles may list it")
            read_only = d.persona.read_only
        if not read_only or not (settings or {}).get("read_only", True):
            bad(f"reviewer {r!r} must be read_only")


def _check_persona_names(profile, declared, chain):
    """ValueError for a `personas:` entry that is neither builtin nor a valid declared reviewer
    of the project (SPEC-0908): only a `.nw/profiles` file gets such a name past
    `validate_profile_doc`."""
    from . import personas as PS      # personas imports this module
    for pname in profile["personas"]:
        if pname in PS.PERSONAS:
            continue
        d = declared.get(pname)
        if d is None:
            known = sorted([*PS.PERSONAS, *_declared_reviewers(declared)])
            problem = f"unknown persona; known: {', '.join(known)}"
        elif not d.ok:
            problem = _broken(d)
        elif d.role != "reviewer":
            problem = "not a reviewer persona"
        else:
            continue
        origin = next(o for o, delta in reversed(chain) if pname in (delta.get("personas") or {}))
        raise ValueError(f"profile {profile['name']!r}: {origin}: personas.{pname}: {problem}")


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _review_problems(review, *, partial=False) -> list:
    """`(key.path, problem)` pairs for a bad `review:` block (SPEC-0203): only `pass_score`
    (int 0..100), `weights` (exactly the four severities, ints >= 0; no bools), `triager`
    (bool, SPEC-0206) and the SPEC-0207 booleans `followups` / `followups_nits`, and the SPEC-0239 cap `followups_max` (int >= 0, 0 = no cap). A `partial`
    block (one layer's delta) may leave out weights; the merged profile may not."""
    if not isinstance(review, dict):
        return [("review", "must be a mapping")]
    out = [(f"review.{key}", "unknown key") for key in review if key not in REVIEW_KEYS]
    if "pass_score" in review:
        ps = review["pass_score"]
        if not _is_int(ps) or not 0 <= ps <= 100:
            out.append(("review.pass_score", f"must be an integer 0..100, got {ps!r}"))
    if "triager" in review and not isinstance(review["triager"], bool):
        out.append(("review.triager", f"must be true or false, got {review['triager']!r}"))
    for key in ("followups", "followups_nits"):
        if key in review and not isinstance(review[key], bool):
            out.append((f"review.{key}", f"must be a boolean, got {review[key]!r}"))
    if "followups_max" in review and (not _is_int(review["followups_max"])
                                      or review["followups_max"] < 0):
        out.append(("review.followups_max",
                    f"must be an integer >= 0, got {review['followups_max']!r}"))
    if "weights" in review:
        weights = review["weights"]
        if not isinstance(weights, dict):
            out.append(("review.weights", "must be a mapping"))
        else:
            out += [(f"review.weights.{key}", "unknown key") for key in weights
                    if key not in SEVERITIES]
            for key in SEVERITIES:
                if key not in weights:
                    if not partial:
                        out.append((f"review.weights.{key}", "is missing"))
                elif not _is_int(weights[key]) or weights[key] < 0:
                    out.append((f"review.weights.{key}",
                                f"must be an integer >= 0, got {weights[key]!r}"))
    return out


def _check_review(profile):
    """ValueError naming the profile and the key for a bad `review:` block (SPEC-0203)."""
    review = profile.get("review")
    if review is None:
        return
    for path, problem in _review_problems(review):
        raise ValueError(f"profile {profile.get('name')!r}: {path}: {problem}")


def review_params(profile) -> tuple:
    """`(pass_score, weights)` of `profile["review"]`; a hand-built profile without it (or
    with part of it) uses the `balanced` values."""
    review = (profile or {}).get("review") or {}
    ps = review.get("pass_score")
    weights = dict(DEFAULT_WEIGHTS)
    weights.update(review.get("weights") or {})
    return (DEFAULT_PASS_SCORE if ps is None else ps), weights


def triager_enabled(profile) -> bool:
    """Is the review triager (SPEC-0206) on? A hand-built profile without `review.triager`
    has it off."""
    review = (profile or {}).get("review")
    return isinstance(review, dict) and review.get("triager") is True


# Personas a profile need not list: their settings default in code (SPEC-0554, SPEC-0555, SPEC-0710).
DEFAULTED_PERSONAS = ("review_marshal", "findings_collator", "park_judge")


def followup_params(profile) -> tuple:
    """`(followups, followups_nits)` of `profile["review"]` (SPEC-0207); a hand-built profile
    without them behaves as the defaults (file follow-ups, no nits)."""
    review = (profile or {}).get("review") or {}
    return bool(review.get("followups", True)), bool(review.get("followups_nits", False))


def followup_cap(profile) -> int:
    """`review.followups_max` (SPEC-0239): findings listed per campaign, 0 = no cap; 10 when a
    hand-built profile lacks it."""
    review = (profile or {}).get("review") or {}
    cap = review.get("followups_max")
    return 10 if cap is None else cap


def persona_settings(profile, persona):
    """The settings of a declared reviewer (SPEC-0966), else `profile["personas"][persona]`, or
    ValueError naming the persona and the profile."""
    declared = (profile.get("declared_reviewers") or {}).get(persona)
    if declared:
        return dict(declared["settings"])
    personas = profile.get("personas") or {}
    if persona not in personas and persona == "review_marshal":      # SPEC-0554
        from .packet import MARSHAL_SETTINGS
        return dict(MARSHAL_SETTINGS)
    if persona not in personas and persona == "findings_collator":   # SPEC-0555
        from .collator import SETTINGS
        return dict(SETTINGS)
    if persona not in personas and persona == "park_judge":          # SPEC-0710
        from .park_judge import SETTINGS as judge
        return dict(judge)
    if persona not in personas:
        raise ValueError(f"profile {profile.get('name')!r} has no persona {persona!r}; "
                         f"known: {', '.join(sorted(personas))}")
    return personas[persona]
