import io

import pytest
import yaml

from nightwright import specmeta, yamlio

pytestmark = pytest.mark.fast

TEXTS = ["a: 1\nb: [x, y]\nc: 2026-12-26\n", "", "- yes\n- ~\n", "a:\tb\n", "x: " + "[" * 100 + "]" * 100]


@pytest.mark.parametrize("text", TEXTS + ["a: [", "a: 1\n b: 2", "!!python/name:os.system ''"])
def test_same_result_and_errors_as_the_pure_loader(text):
    def outcome(load, source):
        try:
            return "ok", load(source)
        except yaml.YAMLError as e:
            return type(e), str(e)

    assert outcome(yamlio.safe_load, text) == outcome(yaml.safe_load, text)
    assert outcome(yamlio.safe_load, text.encode()) == outcome(yaml.safe_load, text.encode())
    assert (outcome(yamlio.safe_load, io.StringIO(text))
            == outcome(yaml.safe_load, io.StringIO(text)))


def test_without_libyaml(monkeypatch):
    monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    assert yamlio.safe_load("a: 1") == {"a": 1}
    with pytest.raises(yaml.YAMLError):
        yamlio.safe_load("a: [")


def test_specmeta_uses_the_shared_helper():
    assert specmeta.load_yaml is yamlio.safe_load
