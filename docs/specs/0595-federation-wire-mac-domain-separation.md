---
id: SPEC-0595
title: "Federation wire MAC: domain-separate request and response signatures"
status: done
owner: user
created: 2026-11-12
kind: feature
parent: SPEC-0310
depends_on: ["SPEC-0529"]
tags: [federation, security]
source_idea: none
---

## Context

[SPEC-0529](./0529-federation-enrolment-and-the-signed-host-channel.md) (done, merged 55710717)
signs requests and enrolled responses with one construction, HMAC-SHA256 over
`METHOD|PATH|BODYSHA|TS`. Review loop 7 domain-separated the two directions. Run 099 reverted
that because 0529's Design is frozen on the four-field formula. As shipped, a signed response
cannot be replayed as a request only because the host refuses a GET or HEAD that carries a body,
and today the host channel serves only GET and HEAD.

[SPEC-0532](./0532-exactly-once-mail-between-hub-and-host.md) adds `POST /v1/mail`. A signed
response to `POST /v1/mail` with body R would then verify as a request `POST /v1/mail` with body
R inside the timestamp window. A bearer-token holder without the secret could forge requests
that way. This is the reflection oracle 0529's security loop set out to close.

The human chose, via ESC-0072 on 2026-11-12, to fix this with a new small spec that lands before
SPEC-0532 opens. This spec amends only the wire-MAC part of 0529's Design. The rest of 0529 stands,
and 0529 stays `done`.

## Goals / Non-goals

**Goals**
- A request MAC and a response MAC can never verify in each other's place, for any method,
  path, body or status.
- The construction is documented precisely enough that a client built from the docs alone works
  against the host.

**Non-goals**
- Enrolment, tokens, the secret format, the timestamp window and the replay rules from 0529 are
  unchanged.
- No dual-version acceptance. Accepting the old construction would keep the oracle open.

## Decision

Prefix each signed string with a direction tag. A response also binds the status code of the
request it answers.

The signed line is ASCII, with fields joined by `|` and no trailing newline:

- Request line: `nw-req|METHOD|PATH|BODYSHA|TS`
- Response line: `nw-resp|STATUS|METHOD|PATH|BODYSHA|TS`

The fields are defined as follows. Everything not listed here is exactly as in 0529's Design.

| Field | Definition |
|---|---|
| METHOD | The request method, uppercase. On a response, the method of the request being answered. |
| PATH | Exactly what 0529 signs today: the host's `_path()` result on the host side, and the `target` passed to `HubClient.request` on the client side. On a response, the target of the request being answered. |
| BODYSHA | Lowercase hex SHA-256 of the raw body bytes: the request body for a request, the response body as sent for a response. HEAD responses sign the empty body. |
| TS | Decimal unix seconds, as in 0529. |
| STATUS | The response's decimal HTTP status code, e.g. `200`, `401`, `405`. |

The MAC is lowercase hex HMAC-SHA256 of the line's UTF-8 bytes, keyed with the secret's UTF-8
bytes. The header names are unchanged from 0529.

**Why STATUS is bound:** an on-path attacker without the secret can't relabel a signed reply's
status, for example turn a signed 401 into a 200 or a signed 503 into a terminal 4xx. Binding the
status does not stop a valid token holder from getting the host to sign a genuine 4xx. That is the
host's real answer, and 0529's token model already allows it.

**Version marker:** every authenticated request and every signed response carries
`X-NW-Sig-V: 2`. The header name is case-insensitive and the value must be exactly `2`. Unenrolled
replies (0529's unsigned `401 unauthorized`) are unchanged and carry no marker. There is no dual
acceptance; hub and hosts are the operator's own machines and upgrade together.

**Host check order:** 0529's existing order is unchanged. That includes the GET/HEAD-with-body
refusal before the MAC check. The one addition is a marker check right after the bearer-token
check: a missing marker, or one that isn't `2`, gets `401 {"error":"sig_version"}`, signed with
the new construction. An old four-field MAC then fails at the existing MAC check as a bad MAC.

Every signed host reply carries `X-NW-Sig-V: 2` and the new construction. That includes error
replies from `_reject_bad_request` and `_json_error`.

An old client only ever sees a 401, the same as any auth failure. The version error is for new
clients and for anyone reading the raw reply.

**`HubClient` check order** for every response. Today it raises `HTTP <n>` for a non-200 before
checking anything. The new order replaces that:
1. No `X-NW-Sig` headers on a 401 with body `{"error":"unauthorized"}`: raise
   `ConnectionError("host not enrolled")`. This is not terminal for callers; it is an operator
   fix.
2. Marker missing or not `2`: raise `ConnectionError("host uses an old signature version")`.
3. Signature headers missing, or a bad timestamp or MAC: keep 0529's existing messages
   (`missing response signature`, `stale signature`, `bad signature`). These are signature
   failures and never terminal outcomes, so a forged 4xx can't end a retry loop.
4. Verified non-200: raise `ConnectionError("HTTP <n>")`, as today.
5. Verified 200: return.

The GET/HEAD-with-body refusal from 0529 stays as defence in depth.

## Design

- `federation.sign` and `verify` take a required keyword `direction`, with no default.
  - A missing direction raises `TypeError`.
  - A value other than `"req"` or `"resp"` raises `ValueError`.
  - `status` is required (an int from 100 to 599) when `direction="resp"` and forbidden when
    `direction="req"`. Breaking either rule raises `ValueError`.
- An AST test parses every module under `src/nightwright`, including `federation.py` itself.
  It finds calls to `sign` or `verify` that refer to `nightwright.agentic.federation`: bare names
  inside `federation.py`, and `F.sign`/`F.verify` or `federation.sign`/`federation.verify` where
  the module is imported. It asserts that each call passes `direction=` as a keyword. Other
  `sign`/`verify` look-alikes (e.g. `hmac`) are ignored.
- `request_headers`, `response_headers`, the host handler and `HubClient` pass the direction and
  status.
- The protocol reference (`docs/product/reference/`, next to the existing host-channel section)
  documents the field table, both line formats and these two vectors. Both use secret `abc`,
  `GET /v1/status`, the empty body and ts `1700000000`. The steward computed them with
  `hmac`/`hashlib` alone, without nightwright, when writing this spec:
  - request `nw-req|GET|/v1/status|e3b0…b855|1700000000` gives
    `a4879c456e4e8357b2b486928f5d4ed18b6a92754b581fc173ba3e787f56f61b`
  - response at status 200 `nw-resp|200|GET|/v1/status|e3b0…b855|1700000000` gives
    `9a6a671ded7c7fdcd11b3b6fd50c812a6f0a8b73724caa3ae8b8106ee9e8b8dd`

  The tests pin `federation.sign` to these literal strings and replace the old `abc` vector test.
- `test_wire_mac_is_the_documented_four_field_formula` is replaced by a test that a client
  hand-built from the documented formula gets 200. Requests use the new tagged formula.
- **Ordering:** SPEC-0532's frontmatter `depends_on` now includes `SPEC-0595`, and its Context
  has one sentence that links here. The steward added both as a docs-only commit when this spec
  was accepted. This campaign does not edit 0532.
- **Reflection test route:** the host has no signed POST endpoint today, and no route table. The
  implementer adds the smallest seam that lets a test register one extra signed POST route on the
  host handler, `POST /v1/_test_echo`, which returns a signed 200 JSON body. Either a handler
  subclass in the test fixture or a private hook defaulting to no extra routes is fine. The seam
  ships no route, and As shipped records which one was used.

## Alternatives considered

- **Put the requirement into SPEC-0532:** rejected by the human (ESC-0072 choice 2). It would mix
  a security change into the mail work.
- **Keep the four-field MAC and refuse bodied requests on every path that also returns signed
  bodies:** fragile. Every new POST endpoint would reopen the oracle.
- **Accept both constructions for a transition window:** keeps the oracle open for that window.
  Not needed for a single operator.

## Acceptance criteria

- [x] Requests and responses are signed with the tagged formulas above. Tests pin the two
      vectors given in Design. A client built only from the documented formula gets 200.
- [x] A signed response replayed as a request fails verification. This is tested for a GET (the
      0529 case), for a bodied POST to the test-only route, and for a signed 401.
- [x] A response MAC for status S does not verify for status T ≠ S, and a signed 401 whose status
      is changed to 200 fails in `HubClient`.
- [x] The host keeps 0529's check order, plus the marker check. A missing or wrong marker gets
      the signed `sig_version` 401. A v2-marked request with an old four-field MAC gets
      `401 unauthorized`. Every signed reply, error replies included, carries the marker.
- [x] `HubClient` applies its check order as listed, so a forged or unsigned 4xx raises a
      signature error, never `HTTP 4xx`.
- [x] `sign` and `verify` reject a missing direction (`TypeError`), a bad direction or bad
      `status` usage (`ValueError`). The AST test finds no call site without `direction=`.
- [x] The 0529 tests still pass, apart from tests whose expected messages change under the new
      `HubClient` order and the replaced formula and vector tests. Those are updated, and As
      shipped lists each one. The reference docs show the field table, both formulas, both vectors
      and both check orders.

## Test plan

- **Automated:** extend `tests/test_federation_channel.py` with the direction, reflection
  (GET, POST and 401), status-binding, vector, doc-built-client and old-construction cases.
  Run the touched tests and the docs tests.
- **Gate:** the campaign's close gate on the box.
- **Manual:** none. Everything is checkable from the worktree.

### Test record (2026-11-12)

- `uv run pytest -q tests/test_federation_channel.py`: 55 passed.
- `uv run pytest -q tests/test_docs_product_reference.py tests/test_docs_product_ia.py tests/test_gate_docs.py`: 9 passed.
- `python3 tools/affected_tests.py --run uv run pytest -q`: 1307 passed, 1 skipped.
- `python3 tools/test_tiers.py --check`: exit 0. The full suite is left to gating.
- New tests: `test_wire_mac_is_the_documented_tagged_formula` (hand-built client gets 200; old
  four-field MAC is a bad MAC), `test_hmac_test_vector` (both pinned vectors),
  `test_sign_and_verify_demand_a_direction_and_valid_status`,
  `test_every_federation_sign_verify_call_passes_direction` (AST test),
  `test_signed_response_replayed_as_request_fails` (GET, bodied POST to the test route, signed 401),
  `test_response_mac_binds_the_status`, `test_host_demands_the_sig_version_marker`,
  `test_hubclient_check_order` (including a signed 401 relabelled 200).

## Rollout / migration

Hub and hosts upgrade together. A host enrolled under 0529 keeps its token and secret; only the
signing construction changes. If a peer is not upgraded, its requests fail with the construction
error until it is.

## Definition of done

Per AGENTS.md.

## Open questions

None.

## As shipped

_To be filled in by the implementing campaign._

### As shipped (2026-11-12)

Shipped as designed. Details:

- **Test seam:** a private `FederateServer.extra_routes` dict, `{(METHOD, route): fn(body) -> bytes}`,
  defaulting to empty. A matching route is served after the MAC check as a signed 200. Tests register
  `("POST", "/v1/_test_echo")`; no route ships.
- **Marker constants:** `federation.SIG_V_HEADER` / `SIG_VERSION`; `request_headers` and
  `response_headers` add the marker, so `HubClient` and the host send it without extra code.
  `response_headers` now requires `status`.
- **`HubClient` step 1** treats "no `X-NW-Sig` headers" as neither `X-NW-Sig` nor `X-NW-Sig-Ts`
  present, with the exact body `{"error":"unauthorized"}`.
- **Reference docs:** a new "Federation host channel wire MAC" section in
  `docs/product/reference/index.md` carries the field table, both lines, both vectors and both
  check orders.
- **0529 tests changed:**
  - `test_wire_mac_is_the_documented_four_field_formula` replaced by
    `test_wire_mac_is_the_documented_tagged_formula`.
  - `test_hmac_test_vector` now pins the two new vectors.
  - `test_reflected_signed_response_is_not_a_request` replaced by
    `test_signed_response_replayed_as_request_fails`.
  - `test_check_after_unenrol_reports_http_401`: the message is now `box unreachable: host not
    enrolled`.
  - `test_check_output_order_reasons_and_bad_documents`: an unsigned 200 now reports `host uses an
    old signature version` instead of `missing response signature`.
  - Helpers (`_resp_sig`, `_signed_reply`, `test_hubclient_rejects_bad_responses`,
    `test_request_mac_is_enforced`) pass `direction`/`status` and the marker.
