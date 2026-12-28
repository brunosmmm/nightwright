"""Choices and defaults that click decorators need, copied from the modules that own them, so that
registering a command does not import those modules (SPEC-0698). No imports here;
`tests/test_cli_startup.py` holds every value equal to its original."""

# nightwright.org_write / report / specs
IDEA_KINDS = ("idea", "bug", "improvement", "chore")
TASK_SORT_NAMES = ("freshness", "priority", "state", "project", "id")
IDEA_SORT_NAMES = ("freshness", "priority", "state", "project", "kind", "questions", "created", "id")
SPEC_STATUSES = ("draft", "proposed", "accepted", "in-progress", "done", "superseded", "rejected")
# campaign_export
EXPORT_FORMATS = ("jsonl", "csv", "parquet")
EXPORT_TABLES = ("campaigns", "runs", "findings")
# mvp_report / decisions / gate_jobs / mailbox / worker / workers
MVP_DEFAULT_WINDOW = 20
DECISION_KINDS = ("resume", "abandon", "escalate", "ask_steward", "dispatch", "restart_runner",
                  "wait", "reconcile", "apply_answer", "merge", "no_action",
                  "reorder", "other")
GATE_DEFAULT_WAIT_S = 1800.0
GATE_TIERS = ("loop", "close", "all")
MAILBOX_KINDS = ("question", "answer", "request", "info")
WORKER_DEFAULT_KEEP_DAYS = 2
WORKER_MIN_SLOTS = 1
WORKER_MAX_SLOTS = 16
# queue_jobs / queue / escalations
BUMP_DOWN_DEFAULT = 1000
BUMP_DOWN_MAX = 10000
JOB_CLASSES = ("campaign", "gatejob", "persona", "bulk")
PRIORITY_DEFAULT = 3
MERGE_PRIORITY_DEFAULT = 2
UNQUEUED_STATUSES = ("accepted", "proposed", "draft")
ESCALATION_TOPICS = ("recovery", "judgment", "scope", "product", "spend_ceiling",
                     "spend_diverging", "manual_ac", "push_main", "pr_merge", "human_checkout",
                     "human_settings", "security")
RESUMABLE_STATES = ("SPEC_WRITING", "SPEC_REVIEW", "IMPLEMENTING", "GATING", "REVIEWING",
                    "DIVERGENCE_TRIAGE", "CLOSING", "QUEUED")
# personas (sorted builtin names)
PERSONA_NAMES = ("adversarial_reviewer", "conflict_resolver", "conformance_reviewer",
                 "divergence_triager", "findings_collator", "gate_triager", "implementer",
                 "park_judge",
                 "review_marshal", "review_triager", "spec_reviewer", "spec_writer",
                 "test_reviewer")
