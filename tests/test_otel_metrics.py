"""SPEC-0599: the OpenTelemetry facade (`agentic/otel.py`) -- enablement, no-op fallback, the
outcome and tier mapping, the instruments and their labels, exception isolation and the
`session` flush hook. Metrics are read back through the SDK's `InMemoryMetricReader`."""
import json
import subprocess
import sys

import pytest

from nightwright.agentic import gate_jobs as J
from nightwright.agentic import otel as OT

pytestmark = pytest.mark.fast

metrics_sdk = pytest.importorskip("opentelemetry.sdk.metrics")


def points(reader, name):
    """`[(attributes, data point)]` of the metric `name` in `reader`."""
    data = reader.get_metrics_data()
    out = []
    for rm in (data.resource_metrics if data else []):
        for sm in rm.scope_metrics:
            for m in sm.metrics:
                if m.name == name:
                    out += [(dict(p.attributes), p) for p in m.data.data_points]
    return out


@pytest.fixture
def reader():
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    OT._reset()
    r = InMemoryMetricReader()
    assert OT.start({}, "gate", reader=r)
    yield r
    OT._reset()


def _rec(**kw):
    rec = {"id": "GATEJOB-0007", "project": "Proj", "tier": "close", "status": "passed",
           "exit": 0, "duration": 12.5, "adhoc": False, "gate_cfg": [{"name": "g"}]}
    rec.update(kw)
    return rec


# ---- outcome and tier mapping ----------------------------------------------------------------

@pytest.mark.parametrize("status,out,code", [
    ("passed", "green", 0), ("failed", "red", 1), ("error", "cannot-start", 2),
    ("unavailable", "box-unavailable", 3), ("transport_error", "box-unavailable", 4),
    ("cancelled", "cancelled", 130)])
def test_outcome_and_exit_code_per_final_status(status, out, code):
    assert OT.outcome(status) == out and J.EXIT[status] == code
    assert OT.outcome_for_exit(code) == out
    assert OT.outcome("lost") == "-"


@pytest.mark.parametrize("rec,label", [
    ({"adhoc": True, "tier": "loop"}, "adhoc"), ({"adhoc": False, "tier": "loop"}, "loop"),
    ({"tier": "close"}, "close"), ({"adhoc": False, "tier": "all"}, "all"), ({}, "-")])
def test_tier_label(rec, label):
    assert OT.tier_label(rec) == label


def test_settings_defaults_and_bad_values():
    assert OT.settings({}) == {"enabled": None, "export_interval_s": 15.0,
                               "service_name": "nightwright"}
    s = OT.settings({"agentic": {"otel": {"enabled": True, "export_interval_s": 5,
                                          "service_name": "x"}}})
    assert s == {"enabled": True, "export_interval_s": 5.0, "service_name": "x"}
    bad = OT.settings({"agentic": {"otel": {"enabled": "yes", "export_interval_s": -1,
                                            "service_name": ""}}})
    assert bad == OT.settings({})


def test_enablement_is_auto_from_the_endpoint_env(monkeypatch):
    for k in OT.ENDPOINT_ENV:
        monkeypatch.delenv(k, raising=False)
    assert not OT.enabled({})
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", "http://c:4318")
    assert OT.enabled({})
    assert not OT.enabled({"agentic": {"otel": {"enabled": False}}})
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT")
    assert OT.enabled({"agentic": {"otel": {"enabled": True}}})


# ---- finished jobs ---------------------------------------------------------------------------

@pytest.mark.parametrize("status", sorted(OT.OUTCOMES))
def test_record_finish_labels_duration_and_outcome(reader, status):
    OT.record_finish(_rec(status=status, exit=J.EXIT[status]))
    (a, p), = points(reader, "nw.gate.job.duration")
    assert a == {"project": "Proj", "tier": "close", "outcome": OT.OUTCOMES[status]}
    assert p.count == 1 and p.sum == 12.5
    assert list(p.explicit_bounds) == OT.BUCKETS["nw.gate.job.duration"]
    (a, p), = points(reader, "nw.gate.job.outcomes")
    assert a == {"project": "Proj", "tier": "close", "outcome": OT.OUTCOMES[status],
                 "exit_code": J.EXIT[status]} and p.value == 1


def test_an_adhoc_job_reports_the_adhoc_tier(reader):
    OT.record_finish(_rec(adhoc=True, tier="loop"))
    (a, _p), = points(reader, "nw.gate.job.outcomes")
    assert a["tier"] == "adhoc"


@pytest.mark.parametrize("code,out", [(2, "cannot-start"), (3, "box-unavailable")])
def test_pre_record_exit_counts_an_outcome_and_no_duration(reader, code, out):
    OT.record_exit(None, "adhoc", code)
    (a, p), = points(reader, "nw.gate.job.outcomes")
    assert a == {"project": "-", "tier": "adhoc", "outcome": out, "exit_code": code}
    assert points(reader, "nw.gate.job.duration") == []


# ---- ad-hoc resources ------------------------------------------------------------------------

def test_adhoc_job_records_cpus_mem_and_licenses(reader):
    OT.record_adhoc(_rec(adhoc=True, gate_cfg=[
        {"name": "cmd-1", "resources": {"cpus": 4, "mem": "8G", "licenses": ["matlab:2"]}}]))
    (a, p), = points(reader, "nw.gate.adhoc.cpus")
    assert a == {"project": "Proj", "tier": "adhoc"} and p.sum == 4
    (_a, p), = points(reader, "nw.gate.adhoc.mem")
    assert p.sum == 8192 and list(p.explicit_bounds) == OT.BUCKETS["nw.gate.adhoc.mem"]
    (a, p), = points(reader, "nw.gate.adhoc.licenses")
    assert a["license"] == "matlab" and p.value == 2


def test_no_flags_and_project_gates_record_no_resources(reader):
    OT.record_adhoc(_rec(adhoc=True, gate_cfg=[{"name": "cmd-1"}]))
    OT.record_adhoc(_rec(adhoc=False, gate_cfg=[{"name": "g", "resources": {"cpus": 4}}]))
    for n in ("cpus", "mem", "licenses"):
        assert points(reader, f"nw.gate.adhoc.{n}") == []


def test_partial_flags_record_only_what_was_asked(reader):
    OT.record_adhoc(_rec(adhoc=True, gate_cfg=[{"name": "cmd-1", "resources": {"mem": "512M"}}]))
    assert points(reader, "nw.gate.adhoc.cpus") == []
    assert points(reader, "nw.gate.adhoc.licenses") == []
    (_a, p), = points(reader, "nw.gate.adhoc.mem")
    assert p.sum == 512


def test_no_attribute_value_is_an_id_path_or_requester(reader):
    OT.record_finish(_rec(requester="alice@Proj", branch="feat/x", worker="box",
                          repo="/home/u/repo"))
    OT.record_adhoc(_rec(adhoc=True, requester="alice@Proj", gate_cfg=[
        {"name": "cmd-1", "resources": {"cpus": 2, "licenses": ["lic"]}}]))
    seen = set()
    for n in ("nw.gate.job.duration", "nw.gate.job.outcomes", "nw.gate.adhoc.cpus",
              "nw.gate.adhoc.licenses"):
        for a, _p in points(reader, n):
            seen |= {str(v) for v in a.values()}
    assert seen and not any("GATEJOB-" in v or "/" in v or "@" in v or v in ("feat/x", "box")
                            for v in seen)


# ---- isolation -------------------------------------------------------------------------------

def test_a_failing_instrument_never_raises_or_changes_the_record(reader, monkeypatch):
    class Boom:
        def record(self, *a, **k):
            raise RuntimeError("exporter down")
        add = record
    for k in ("duration", "outcomes", "cpus", "mem", "licenses"):
        monkeypatch.setitem(OT._state, k, Boom())
    rec = _rec(adhoc=True, gate_cfg=[{"resources": {"cpus": 1, "mem": "1G", "licenses": ["l"]}}])
    before = json.dumps(rec, sort_keys=True)
    OT.record_finish(rec)
    OT.record_adhoc(rec)
    OT.record_exit("P", "loop", 3)
    assert json.dumps(rec, sort_keys=True) == before


def test_flush_never_raises(reader, monkeypatch):
    def boom(**_k):
        raise RuntimeError("down")
    monkeypatch.setattr(OT._state["provider"], "force_flush", boom)
    OT.flush(timeout_s=1)


def test_a_failing_reader_makes_start_a_noop():
    OT._reset()

    class Bad:
        pass
    assert OT.start({}, "gate", reader=Bad()) is False
    OT.record_finish(_rec())                        # no state: a no-op
    OT._reset()


# ---- session ---------------------------------------------------------------------------------

def test_session_flushes_once_on_return_and_on_systemexit(monkeypatch):
    calls = []
    monkeypatch.setattr(OT, "flush", lambda timeout_s=0: calls.append(("flush", timeout_s)))
    with OT.session({}, "gate"):
        pass
    assert calls == [("flush", 5)]
    calls.clear()
    with pytest.raises(SystemExit) as e:
        with OT.session({}, "gate"):
            raise SystemExit(3)
    assert e.value.code == 3 and calls == [("flush", 5)] and OT._pending == {}


def test_a_ctrl_c_in_flush_cannot_replace_the_exit_code(reader, monkeypatch):
    def boom(**_k):
        raise KeyboardInterrupt
    monkeypatch.setattr(OT._state["provider"], "force_flush", boom)
    with pytest.raises(SystemExit) as e:
        with OT.session({}, "gate"):
            raise SystemExit(1)
    assert e.value.code == 1


def test_session_starts_telemetry_on_the_first_record_only(monkeypatch):
    OT._reset()
    started = []
    monkeypatch.setattr(OT, "start", lambda cfg, role, reader=None: started.append(role) or False)
    with OT.session({}, "gate"):                    # records nothing: no exporter is built
        pass
    assert started == []
    with OT.session({}, "gate"):
        OT.record_exit("P", "loop", 3)
        OT.record_exit("P", "loop", 3)
    assert started == ["gate"]                      # once, however many records


def test_start_is_idempotent(reader):
    provider = OT._state["provider"]
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    assert OT.start({}, "gate", reader=InMemoryMetricReader()) is True
    assert OT._state["provider"] is provider


def _resource_attrs(rd):
    return dict(rd.get_metrics_data().resource_metrics[0].resource.attributes)


def test_each_process_gets_its_own_service_instance_id(monkeypatch):
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    monkeypatch.delenv("OTEL_SERVICE_NAME", raising=False)
    monkeypatch.delenv("OTEL_RESOURCE_ATTRIBUTES", raising=False)
    ids = []
    for pid in (101, 102):
        OT._reset()
        monkeypatch.setattr(OT.os, "getpid", lambda pid=pid: pid)
        r = InMemoryMetricReader()
        assert OT.start({}, "gate", reader=r)
        OT.record_exit("P", "loop", 3)
        attrs = _resource_attrs(r)
        assert attrs["service.name"] == "nightwright"
        ids.append(attrs["service.instance.id"])
    OT._reset()
    assert ids[0] != ids[1] and ids[0].startswith("gate@") and ":101-" in ids[0]
    # the same pid twice (pid reuse) still differs
    assert OT.instance_id("gate") != OT.instance_id("gate")


def test_standard_env_variables_win_over_the_defaults(monkeypatch):
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    monkeypatch.setenv("OTEL_SERVICE_NAME", "from-env")
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "service.instance.id=mine,team=x")
    OT._reset()
    r = InMemoryMetricReader()
    assert OT.start({"agentic": {"otel": {"service_name": "cfg"}}}, "gate", reader=r)
    OT.record_exit("P", "loop", 3)
    attrs = _resource_attrs(r)
    OT._reset()
    assert attrs["service.name"] == "from-env" and attrs["service.instance.id"] == "mine"
    assert attrs["team"] == "x"


def test_a_bad_resource_value_records_none_of_the_three(reader):
    OT.record_adhoc(_rec(adhoc=True, gate_cfg=[
        {"name": "cmd-1", "resources": {"cpus": 4, "mem": "not-a-size"}}]))
    assert points(reader, "nw.gate.adhoc.cpus") == []


def test_pyproject_declares_the_otel_extra_and_the_dev_sdk():
    import tomllib
    from pathlib import Path
    doc = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())
    extra = doc["project"]["optional-dependencies"]["otel"]
    assert any(x.startswith("opentelemetry-sdk") for x in extra)
    assert any(x.startswith("opentelemetry-exporter-otlp-proto-http") for x in extra)
    assert any(x.startswith("opentelemetry-sdk") for x in doc["dependency-groups"]["dev"])
    assert not any("opentelemetry" in d for d in doc["project"]["dependencies"])


def test_disabled_session_is_inert(monkeypatch):
    OT._reset()
    for k in OT.ENDPOINT_ENV:
        monkeypatch.delenv(k, raising=False)
    with OT.session({}, "gate"):
        pass
    assert OT._state == {}


# ---- no SDK / import hygiene -----------------------------------------------------------------

def test_start_is_a_noop_when_the_sdk_cannot_be_imported(monkeypatch):
    OT._reset()
    for mod in [m for m in sys.modules if m.startswith("opentelemetry")]:
        monkeypatch.setitem(sys.modules, mod, None)     # `import` of a None entry raises
    monkeypatch.setattr(OT, "enabled", lambda cfg: True)
    assert OT.start({}, "gate") is False
    OT.record_finish(_rec())
    OT.record_exit("P", "loop", 3)
    assert OT._state == {}


def test_importing_nightwright_loads_no_opentelemetry():
    code = ("import sys, nightwright, nightwright.cli, nightwright.agentic.otel, "
            "nightwright.agentic.gate_jobs; "
            "print([m for m in sys.modules if m.startswith('opentelemetry')])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"
