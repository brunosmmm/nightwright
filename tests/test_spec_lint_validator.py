"""spec_lint checks the schema once and reports what `jsonschema.validate` would (SPEC-0699)."""
import importlib.util
import json
import pathlib

import jsonschema
import pytest
import yaml

pytestmark = pytest.mark.fast

LINT = pathlib.Path(__file__).resolve().parent.parent / "tools" / "spec_lint.py"

OK = ("id: SPEC-0001\ntitle: x\nstatus: draft\nkind: feature\nowner: user\n"
      "created: 2026-01-01\n")
BAD = [
    "id: SPEC-0001\n",                                          # several required keys missing
    OK.replace("status: draft", "status: nope"),
    OK.replace("title: x", "title: 7").replace("kind: feature", "kind: [a]"),
    OK + "surprise: 1\ndepends_on: SPEC-0002\n",
    OK.replace("owner: user", "owner: ''"),
]


def _linter():
    spec = importlib.util.spec_from_file_location("spec_lint", LINT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _specs(mod, tmp_path, monkeypatch, fronts):
    for i, front in enumerate(fronts, 1):
        (tmp_path / f"{i:04d}-a.md").write_text(f"---\n{front}---\n\n## Context\n\nx\n")
    schema = json.loads(mod.SCHEMA.read_text())
    monkeypatch.setattr(mod, "SPECS", tmp_path)
    return schema, mod.load_specs()


def test_schema_is_checked_once(tmp_path, monkeypatch):
    mod = _linter()
    schema, specs = _specs(mod, tmp_path, monkeypatch, [OK] * 5)
    cls = jsonschema.validators.validator_for(schema)
    real, calls = cls.check_schema, []
    monkeypatch.setattr(cls, "check_schema",
                        lambda *a, **kw: (calls.append(1), real(*a, **kw))[1])
    mod.validate(specs)
    assert len(calls) == 1


def test_messages_equal_jsonschema_validate(tmp_path, monkeypatch):
    mod = _linter()
    schema, specs = _specs(mod, tmp_path, monkeypatch, [OK, *BAD])
    want = []
    for s in specs:
        try:
            jsonschema.validate(mod._normalize(s["fm"]), schema)
        except jsonschema.ValidationError as e:
            want.append(f"{s['file']}: schema: {e.message}")
    assert len(want) == len(BAD)
    assert [p for p in mod.validate(specs) if ": schema: " in p] == want


def test_frontmatter_parses_as_yaml_safe_load_does():
    mod = _linter()
    for front in [OK, *BAD]:
        assert mod.split_frontmatter(f"---\n{front}---\nbody")[0] == yaml.safe_load(front)
    with pytest.raises(yaml.YAMLError):
        mod.split_frontmatter("---\na: [\n---\nbody")
