"""OpenTelemetry metrics facade (SPEC-0599): gate-job duration, outcome and ad-hoc resource
requests, exported as OTLP/HTTP.

The SDK is the optional `otel` extra and is imported lazily inside `start`, so `import
nightwright` never needs it. With telemetry not enabled, or the SDK absent, every function here
is a no-op. Nothing in this module raises into a caller: a telemetry failure never changes a
gate's status, exit code, record or event. Endpoint, headers and resource attributes come only
from the standard `OTEL_*` environment variables, so no credential lives in nw config."""
from __future__ import annotations

import os
import socket
import uuid
from contextlib import contextmanager

METER = "nightwright"
DEFAULT_INTERVAL_S = 15.0
DEFAULT_SERVICE = "nightwright"
FLUSH_TIMEOUT_S = 5
ENDPOINT_ENV = ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT")

# Views set explicit bucket boundaries: the SDK defaults are tuned for milliseconds.
BUCKETS = {
    "nw.gate.job.duration": [1, 5, 15, 30, 60, 120, 300, 600, 1200, 1800, 3600],
    "nw.gate.adhoc.mem": [512, 1024, 2048, 4096, 8192, 16384],
    "nw.gate.adhoc.cpus": [1, 2, 4, 8, 16],
}

# status (a `gate_jobs.FINAL` value) -> outcome; the exit code is `gate_jobs.EXIT[status]`.
OUTCOMES = {"passed": "green", "failed": "red", "error": "cannot-start",
            "unavailable": "box-unavailable", "transport_error": "box-unavailable",
            "cancelled": "cancelled"}
EXIT_OUTCOMES = {0: "green", 1: "red", 2: "cannot-start", 3: "box-unavailable",
                 4: "box-unavailable", 130: "cancelled"}

_state: dict = {}                       # provider + instruments once `start` has run
_pending: dict = {}                     # the open `session`: cfg + role, started on first record


def outcome(status) -> str:
    """The outcome label of a final gate-job status (`-` for any other)."""
    return OUTCOMES.get(status, "-")


def outcome_for_exit(code) -> str:
    """The outcome label of an `nw gate run` exit code (`-` for any other)."""
    return EXIT_OUTCOMES.get(code, "-")


def tier_label(rec) -> str:
    """`adhoc` for a job whose gates are `--cmd` gates, else the record's `tier`, so records
    written before `adhoc` existed keep their stored tier."""
    rec = rec if isinstance(rec, dict) else {}
    return "adhoc" if rec.get("adhoc") else (rec.get("tier") or "-")


def settings(cfg) -> dict:
    """`agentic.otel` over its defaults; a bad value falls back to its default. `enabled`
    None means auto: on when an OTLP endpoint is set in the environment."""
    try:
        raw = ((cfg.get("agentic") or {}).get("otel"))
    except AttributeError:
        raw = None
    raw = raw if isinstance(raw, dict) else {}
    out = {"enabled": None, "export_interval_s": DEFAULT_INTERVAL_S,
           "service_name": DEFAULT_SERVICE}
    if isinstance(raw.get("enabled"), bool):
        out["enabled"] = raw["enabled"]
    iv = raw.get("export_interval_s")
    if isinstance(iv, (int, float)) and not isinstance(iv, bool) and 0 < iv < float("inf"):
        out["export_interval_s"] = float(iv)
    sn = raw.get("service_name")
    if isinstance(sn, str) and sn.strip():
        out["service_name"] = sn.strip()
    return out


def enabled(cfg) -> bool:
    on = settings(cfg)["enabled"]
    if on is not None:
        return on
    return any(os.environ.get(k) for k in ENDPOINT_ENV)


def start(cfg, role: str, reader=None) -> bool:
    """Create the meter provider and instruments; idempotent. True when metrics are live.
    A no-op (False) when disabled, when the SDK or the OTLP exporter cannot be imported, or on
    any error. `reader` is the test seam: a metric reader that replaces the OTLP exporter (and
    skips the enablement check)."""
    if _state:
        return True
    provider = None
    try:
        if reader is None and not enabled(cfg):
            return False
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
        from opentelemetry.sdk.resources import Resource
        s = settings(cfg)
        if reader is None:
            from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
            from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
            reader = PeriodicExportingMetricReader(
                OTLPMetricExporter(timeout=FLUSH_TIMEOUT_S),   # bounds an unreachable endpoint
                export_interval_millis=int(s["export_interval_s"] * 1000))
        # One resource per process: gate processes are short-lived and export cumulative sums
        # from zero, so a shared identity would have a backend read them as one resetting series.
        attrs = {"service.instance.id": instance_id(role)}
        if not os.environ.get("OTEL_SERVICE_NAME"):
            attrs["service.name"] = s["service_name"]
        if "service.instance.id" in os.environ.get("OTEL_RESOURCE_ATTRIBUTES", ""):
            del attrs["service.instance.id"]                 # the operator's choice wins
        res = Resource.create(attrs)
        views = [View(instrument_name=n, aggregation=ExplicitBucketHistogramAggregation(b))
                 for n, b in BUCKETS.items()]
        provider = MeterProvider(resource=res, metric_readers=[reader], views=views,
                                 shutdown_on_exit=False)   # `flush` is the one bounded export
        meter = provider.get_meter(METER)
        _state.update(
            provider=provider,
            duration=meter.create_histogram("nw.gate.job.duration", unit="s",
                                            description="Gate job wall time"),
            outcomes=meter.create_counter("nw.gate.job.outcomes", unit="{job}",
                                          description="Gate jobs by outcome and exit code"),
            cpus=meter.create_histogram("nw.gate.adhoc.cpus", unit="{cpu}",
                                        description="Cpus an ad-hoc --cmd job requested"),
            mem=meter.create_histogram("nw.gate.adhoc.mem", unit="MiBy",
                                       description="Memory an ad-hoc --cmd job requested"),
            licenses=meter.create_counter("nw.gate.adhoc.licenses", unit="{license}",
                                          description="Licenses ad-hoc --cmd jobs requested"))
        return True
    except Exception:
        _state.clear()
        try:                                                # stop a half-built provider's reader
            if provider is not None:
                provider.shutdown()
        except Exception:
            pass
        return False


def instance_id(role: str) -> str:
    """`<role>@<host>:<pid>-<random>`: unique per process (the random part survives pid reuse)."""
    return f"{role}@{socket.gethostname()}:{os.getpid()}-{uuid.uuid4().hex[:8]}"


def _ensure() -> bool:
    """True when metrics are live; the first call inside an open `session` starts them (once),
    so a process that records nothing (the `--detach` parent, a reused job) never builds an
    exporter."""
    if _state:
        return True
    if _pending and not _pending.get("tried"):
        _pending["tried"] = True
        return start(_pending["cfg"], _pending["role"])
    return False


def flush(timeout_s: float = FLUSH_TIMEOUT_S) -> None:
    """Export what is buffered, bounded by `timeout_s`; never raises, a Ctrl-C included, so it
    cannot replace a gate's exit code."""
    try:
        p = _state.get("provider")
        if p is not None:
            p.force_flush(timeout_millis=int(timeout_s * 1000))
    except (Exception, KeyboardInterrupt):
        pass


def _reset() -> None:
    """Shut the provider down and forget it (tests)."""
    try:
        p = _state.get("provider")
        if p is not None:
            p.shutdown()
    except Exception:
        pass
    _state.clear()


@contextmanager
def session(cfg, role: str):
    """Telemetry for the body, flushed in a `finally` so a `sys.exit(...)` out of the body
    (SystemExit) still exports. Started on the first record (see `_ensure`); does nothing, and
    adds no latency, when disabled or when the body records nothing."""
    _pending.clear()
    _pending.update(cfg=cfg, role=role)
    try:
        yield
    finally:
        try:
            flush(timeout_s=FLUSH_TIMEOUT_S)
        finally:
            _pending.clear()


def _attrs(project, tier, **more) -> dict:
    return {"project": project or "-", "tier": tier or "-", **more}


def _count(project, tier, outcome_, code) -> None:
    c = _state.get("outcomes")
    if c is not None:
        c.add(1, _attrs(project, tier, outcome=outcome_, exit_code=int(code)))


def record_finish(rec) -> None:
    """One duration sample and one outcome increment for a job that reached a final status."""
    try:
        if not isinstance(rec, dict) or not _ensure():
            return
        project, tier = rec.get("project"), tier_label(rec)
        out, code = outcome(rec.get("status")), rec.get("exit")
        if out == "-" or code is None:
            return
        if rec.get("duration") is not None:
            _state["duration"].record(float(rec["duration"]),
                                      _attrs(project, tier, outcome=out))
        _count(project, tier, out, code)
    except Exception:
        pass


def record_exit(project, tier, code) -> None:
    """One outcome increment, no duration, for an `nw gate run` that ended before a job record
    existed (`project`/`tier` None or `-` when `resolve` did not get that far)."""
    try:
        if _ensure():
            _count(project, tier, outcome_for_exit(code), code)
    except Exception:
        pass


def record_adhoc(rec) -> None:
    """The cpus, memory and licenses an ad-hoc `--cmd` job requested: only the keys it set, so
    worker defaults are not reported as requests; nothing for a project-gate job."""
    try:
        if not isinstance(rec, dict) or not rec.get("adhoc") or not _ensure():
            return
        from . import gate_resources as GR
        res = (rec.get("gate_cfg") or [{}])[0].get("resources") or {}
        a = _attrs(rec.get("project"), tier_label(rec))
        # compute everything first, so a bad value records none of the three
        cpus = int(res["cpus"]) if res.get("cpus") is not None else None
        mem = GR.mem_mb(res["mem"]) if res.get("mem") is not None else None
        lic = GR.parse_licenses(res.get("licenses"))
        if cpus is not None:
            _state["cpus"].record(cpus, a)
        if mem is not None:
            _state["mem"].record(mem, a)
        for name, n in lic.items():
            _state["licenses"].add(n, {**a, "license": name})
    except Exception:
        pass
