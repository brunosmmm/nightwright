# Lean mode: detailed reference

The rules for each lean flag, the flag table, and the full standard and lean flowcharts. For the plain explanation, read [Lean mode](lean.md).


Lean mode is five opt-in flags under `agentic.lean`. They change the review half of the loop
and how sessions are kept. The idea, from SPEC-0552: cheap marshal steps prepare and route
information, so judge reviewers read less and the implementer fixes less, and each persona
keeps one session per campaign where the backend can resume it. Every flag is off by
default.

## The five flags

| Flag | Config key | Needs | What it changes | Personas |
|---|---|---|---|---|
| `tiers` | `agentic.lean.tiers` | nothing | Each persona's model and effort follow its role tier (marshal, judge, deep) instead of its profile alias. The size/tone profile is capped at `agentic.default_profile`. A hand-raised campaign gets one deep adversarial pass after a passing review. | No persona added. Models change |
| `packet` | `agentic.lean.packet` | nothing | Code builds a review packet at the start of each review loop, and `review_marshal` maps the acceptance criteria to hunks and tests. From loop 2 the reviewers review only the delta. The delta rule (SPEC-0596) applies to new findings. | Adds `review_marshal`. Reviewers read the packet |
| `collator` | `agentic.lean.collator` | `packet` | After every reviewer of a loop has a valid verdict, `findings_collator` merges duplicates and scopes each finding in or out. Out-of-scope findings go to a follow-up idea at once. | Adds `findings_collator` |
| `sessions` | `agentic.lean.sessions` | `packet`, `collator` | The implementer and the three builtin code reviewers resume one backend session per campaign with a short continuation prompt. A resume that fails runs once in a fresh session. | No persona added. Runs resume |
| `spec_sessions` | `agentic.lean.spec_sessions` | nothing | In idea campaigns, `spec_writer` and `spec_reviewer` keep a session across the write, review and revise steps. | No persona added. Spec runs resume |

Two things stay the same with the flags off or on. The effort ceiling
(`agentic.effort_ceiling`, default `high`) applies to every campaign. The security rule
(SPEC-0597), where a `major` or `must_fix` finding in a security category always blocks,
is not a lean flag either.

## When a flag applies

- **Pinned at open.** A campaign copies its flags when it opens (`state.lean`, and the
  `open` event). It never re-reads the config. A config change applies to campaigns opened
  after it.
- **For all campaigns.** `agentic.lean: {tiers: true}` turns a flag on for every project.
  `agentic.project_lean: {Meta-Tools: {tiers: true}}` turns it on for one project.
- **For one campaign.** `nw queue add SPEC-NNNN --lean --yes` turns on all five flags.
  `nw queue add SPEC-NNNN --lean-flags tiers,packet --yes` turns on only the named flags.
  The choice replaces the config for that campaign only and is kept in `state.lean_request`.
  `--cohort NAME` tags the campaign for the A/B measurement (default `lean` when opted in).
  Without either option a campaign follows the config exactly as before.
- **Dependencies.** `collator` needs `packet`, and `sessions` needs `packet` and `collator`.
  A flag whose dependency is off is switched off, and the reason is recorded.

## The standard loop

The review path and the steps around it, with no lean flag on. Model choice is not shown.

```mermaid
flowchart TB
    Q["QUEUED<br/>admitted to a slot"] --> O["OPENING<br/>worktree and branch"]
    O -->|"idea campaign"| SW["SPEC_WRITING<br/>spec_writer"]
    SW --> SR["SPEC_REVIEW<br/>spec_reviewer"]
    SR -->|"approved or changed revision"| I
    O -->|"spec campaign"| I["IMPLEMENTING<br/>implementer"]
    I --> G["GATING<br/>project gates"]
    G -->|"required gate red"| TR["TRIAGING<br/>gate_triager"]
    TR -->|"fix"| I
    TR -->|"retry_gate, once per loop"| G
    TR -->|"escalate"| PK(["PARKED"])
    G -->|"all required green"| RV["REVIEWING<br/>conformance, test and adversarial reviewers in parallel"]
    RV --> TRI{"deterministic triage<br/>score and must_fix"}
    TRI -->|"score-only fix, triager on"| RT["review_triager<br/>waives minor and nit"]
    RT --> TRI
    TRI -->|"fix"| L{"loops below loop_max?"}
    L -->|"yes"| I
    L -->|"no"| PK
    TRI -->|"not converging"| DV["DIVERGENCE_TRIAGE<br/>divergence_triager"]
    DV -->|"one extra round"| I
    DV -->|"escalate"| PK
    TRI -->|"pass"| C["CLOSING<br/>rebase, re-gate, spec DoD"]
    C -->|"rebase conflict"| CR["conflict_resolver"]
    CR --> C
    C -->|"merge or PR"| M(["MERGED or HANDED_OFF"])
```

## The lean loop

The same graph with all five flags on. Yellow nodes exist only in lean mode. Blue nodes run
in both modes but change under lean: the implementer, the reviewers and the spec steps resume
sessions, and reviewers review the delta from loop 2. `tiers` changes models, not the graph,
so it has no node.

```mermaid
flowchart TB
    Q["QUEUED<br/>admitted to a slot"] --> O["OPENING<br/>worktree and branch"]
    O -->|"idea campaign"| SW["SPEC_WRITING<br/>spec_writer, resumed session"]
    SW --> SR["SPEC_REVIEW<br/>spec_reviewer, resumed session"]
    SR -->|"approved or changed revision"| I
    O -->|"spec campaign"| I["IMPLEMENTING<br/>implementer, resumed session"]
    I --> G["GATING<br/>project gates"]
    G -->|"required gate red"| TR["TRIAGING<br/>gate_triager"]
    TR -->|"fix"| I
    TR -->|"retry_gate, once per loop"| G
    TR -->|"escalate"| PK(["PARKED"])
    G -->|"all required green"| PKT["LEAN packet pre-step<br/>code writes the packet, review_marshal maps ACs"]
    PKT --> RV["REVIEWING<br/>reviewers in parallel; loop 2+ in delta mode, resumed sessions"]
    RV --> CO["LEAN collator sub-step<br/>findings_collator scopes in or out"]
    CO --> TRI{"deterministic triage<br/>score and must_fix"}
    TRI -->|"score-only fix, triager on"| RT["review_triager<br/>waives minor and nit"]
    RT --> TRI
    TRI -->|"fix"| L{"loops below loop_max?"}
    L -->|"yes"| I
    L -->|"no"| PK
    TRI -->|"not converging"| DV["DIVERGENCE_TRIAGE<br/>divergence_triager"]
    DV -->|"one extra round"| I
    DV -->|"escalate"| PK
    TRI -->|"pass, first time for a raised campaign"| DP["LEAN tiers: one deep adversarial pass"]
    DP --> RV
    TRI -->|"pass"| C["CLOSING<br/>rebase, re-gate, spec DoD"]
    C -->|"rebase conflict"| CR["conflict_resolver"]
    CR --> C
    C -->|"merge or PR"| M(["MERGED or HANDED_OFF"])
    classDef lean fill:#fff3bf,stroke:#b58900,color:#000
    classDef leanmod fill:#dbeafe,stroke:#2563eb,color:#000
    class PKT,CO,DP lean
    class SW,SR,I,RV leanmod
```

Reading the lean loop:

- **Packet pre-step.** Inside REVIEWING, before the reviewers of each loop. Code writes the
  packet first, then `review_marshal` adds the AC map. A failed marshal does not park.
- **Collator sub-step.** After every reviewer's verdict is valid and before routing. Only
  in-scope findings reach the implementer's brief. Out-of-scope findings are filed as a
  follow-up idea.
- **Resumed sessions.** The implementer and the three code reviewers resume their session
  when the backend, model, tier, worktree and host still match and the context is under the
  limit. Otherwise the run is fresh.
- **Spec-phase sessions.** Only idea campaigns: the spec writer and the spec reviewer keep
  their session across the write, review and revise steps.
- **Deep pass.** A hand-raised campaign gets one extra adversarial run at tier `deep` after its
  first passing review. Its verdict routes like any other review.

For which persona runs in each step, and the model each one gets, see [Personas](personas.md).

## Rules, flag by flag

The detailed rules, moved from the agentic loop page, for each flag.

### Role tiers and the size/tone cap (`agentic.lean.tiers`)

Off by default. `agentic.lean: {tiers: true}` (or per project,
`agentic.project_lean: {Meta-Tools: {tiers: true}}`) changes two things for the campaigns
opened while it is on; a campaign pins the flags at open (`state.lean`, the `open` event) and
never re-reads them.

- **Tiers.** Each persona declares a tier in its builtin definition: `marshal` (the gate
  triager, the review triager, the review marshal and the findings collator) or `judge`
  (everything else, including the three reviewers, the implementer and the spec and conflict
  personas); a declared persona may set `tier:` (default `judge`). The adversarial reviewer's
  deep pass is the one `deep` run. `src/nightwright/agentic/tier_map.yaml` maps tiers to models per
  backend (Claude: `claude-haiku-5-5` / `claude-sonnet-5-5` / `claude-opus-5-5` for
  marshal / judge / deep), with overlays `<config_dir>/tier_map.yaml`, `agentic.tiers` in
  config and `<project>/.nw/tier_map.yaml`. A `model:` set for the persona in a user,
  config or project profile layer, a model set's per-persona `model:`, or a `cursor_model:`
  on a Cursor spawn still wins. Runs record `tier` (`run.json`, `run.start`, the runs
  export).
- **Cap.** The review's size/tone and `--profile` never pick a profile stronger than
  `agentic.default_profile` (`frugal < balanced < thorough`; other profiles rank as the
  builtin they extend). Only `size:` / `tone:` written by hand into the spec frontmatter,
  as committed on the base branch when the campaign opens, raise it. A raised campaign gets
  one extra fresh `adversarial_reviewer` run at tier `deep` when its review passes; that
  verdict routes like any review. A size/tone written inside the campaign is ignored and
  logged as `cap_ignored`.

### Review packet and delta reviews (`agentic.lean.packet`)

Off by default; pinned per campaign like `tiers`. With it on, each review loop starts with a
pre-step inside REVIEWING: code writes `<campaign_dir>/packet-loop-N.json`
(`nw.review_packet.v1`: the spec's ACs verbatim as `AC1..`, the diff stat against base and the
delta since the previous loop's reviewed head with the full text in `packet-loop-N.diff` /
`.delta.diff`, condensed gate results, every earlier finding with status `open` / `fixed` /
`waived` and evidence, pointers), then the `review_marshal` persona (tier `marshal`,
read-only, $0.25 default budget) adds only the AC -> hunks/tests map (`ac_map`, with
`coverage: none` entries). A file with more than 20 hunks (or 50 tests) is listed for the marshal
once, as `path (384 hunks)`, and the map may name a whole file that way or by its bare path; over
400 hunk names (200 tests) the largest files are collapsed the same way, so one file never hides
another (SPEC-0981). Reviewers read the packet first. From loop 2 they run in `delta`
mode: their diff is the delta, they see only their own open findings and return a
`prior_status` for each; a new finding needs `basis: delta_regression` (a file in the delta)
or `missed_ac` (a packet AC id), otherwise a `minor` / `nit` / `info` finding is demoted to
advisory (recorded and filed, never blocking; counted as `demoted` on `review_outcome`). A
`major` or `must_fix` with an invalid basis is never demoted (SPEC-0596): it is scored like any
finding and marked `basis_outside_delta` (listed under that key in the triage result, counted
as `outside_delta` on `review_outcome`). A failed marshal leaves
`ac_map: null` and `ac_map_error`, unless the claude CLI had accepted its answer before the
budget ran out: that map is used and the `review_packet` event says `recovered`. A packet that cannot be built leaves today's prompt. Neither
parks. Runs export `loop` and `packet`; campaigns export `demoted_findings` and
`outside_delta_findings`.

### Findings collator and out-of-scope follow-ups (`agentic.lean.collator`)

Off by default; needs `packet`; pinned per campaign like `tiers`. With it on, once every
reviewer of a loop left a valid verdict, the `findings_collator` persona (tier `marshal`,
read-only, $0.40 default budget) collates the loop's findings: per canonical finding the ids it
merged, a tie (`AC<n>`, `decision`, `design`, `diff:<file>` or `none`), `scope: in|out` with a
one-line reason, and the reviewer's severity. Code keeps every finding's text verbatim and
enforces the scope rule: a finding tied to an AC / the Decision / the Design, citing a file the
campaign changed, a `must_fix` or one on an unmet AC is never out; a dropped finding is restored
in (`collator_dropped`); a changed severity is reverted. The result is
`<campaign_dir>/findings-loop-N.json` (`nw.collated_findings.v1`). Only in-scope findings are
scored and reach the implementer (once something is scoped out, the brief is the in-scope
findings with their tie, not the reviewers' free-text briefs). Out-of-scope findings are filed
at once into the campaign's grouped follow-up idea (`nwfug:<campaign>`, a `followup` event
with origin `out_of_scope`), the next loop's packet marks them `waived`, and the close does not
file them again. A loop without findings writes the file with no run (`skipped`). A failed,
malformed or cost-capped collator routes every finding as before and records
`collator_failed`; it never parks. Campaigns export `out_of_scope_findings` and
`collator_fallbacks`; findings export `scope` and `tie`.

### Resumable implementer and reviewer sessions (`agentic.lean.sessions`)

Off by default; needs `packet` and `collator`; pinned per campaign like `tiers`. With it on,
the `implementer` and the three builtin code reviewers keep one backend session per campaign
and persona (`state.sessions`: backend, session id, host, model, tier, context tokens). A
later run resumes it with a short continuation prompt (the implementer: the in-scope brief,
the gate results and the packet / `findings-loop-N.json` paths; a reviewer in a delta review:
the delta, the packet note and its own open findings) when backend, model, tier, worktree and
host still match and the last run's context is under `agentic.lean_session_max_tokens`
(400k). Otherwise the run is fresh: today's prompt plus a findings history (the latest packet
and each loop's in-scope findings). A resume that fails (missing or expired session, backend
error, another session id) runs once more in the same step in a fresh session
(`session_fallback`); it never parks. Resumable backends: `claude` (`--resume`; a resumed run
is charged its cumulative `total_cost_usd` minus the session's cost before it) and `pi`
(file-backed sessions under `<campaign_dir>/sessions/pi`, local runs only); `cursor`
(`Agent.resume`) is built but not enabled until its real call is checked. A remote claude run
resumes only on the worker that holds the session. Triagers, the marshal, the collator, spec
personas (unless `spec_sessions` is on, below) and the deep close pass never resume. Runs export
`resumed` and `session_fallback`.

### Spec-phase sessions (`agentic.lean.spec_sessions`)

Off by default; needs no other flag; pinned per campaign (and listed in `state.lean` only when
on). With it on, an idea campaign's `spec_writer` and `spec_reviewer` keep a session the same
way (not in a split campaign). A later writer run (the revise after the review, a retry after
rejected problems, a resume after a park) resumes with a short continuation: the write rules
of this attempt, the problems and the pending brief (the reviewer's findings), without the
idea, the template or the schema again. A second spec review of a changed spec in the same
campaign (rare: one review per campaign, SPEC-0230) resumes with the spec diff since the
reviewed text and its prior findings, each marked `section changed` or `section unchanged`;
without that text in the spec's recent history, or for a diff over 400 lines, it runs fresh.
The fresh prompt of both is today's and is the fallback of a resume that fails (once, in the
same step, `session_fallback`; never a park). `nw queue add --lean` turns it on together with
the four flags above (all five flags).

### Per-campaign lean opt-in (`nw queue add --lean`)

The lean flags above can also be chosen for one campaign, so lean and normal campaigns run
side by side as an A/B test. `nw queue add SPEC-NNNN --lean --yes` turns all of them on for that
campaign; `--lean-flags tiers,packet` turns on only the named ones (unmet dependencies switch
off with a reason, as above). The choice replaces `agentic.lean` / `agentic.project_lean` for
that campaign only and is pinned into `state.lean` when it is created (`state.lean_request`
keeps what was asked). `--cohort NAME` tags the campaign for the measurement (default `lean`
with an opt-in, none otherwise); campaigns export `cohort` and `lean_request`. Without these
options a campaign follows the config exactly as before.

