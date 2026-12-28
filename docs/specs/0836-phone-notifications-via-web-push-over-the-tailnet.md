---
id: SPEC-0836
title: "Notifications when a decision waits or the queue is stuck: Web Push to the phone over the tailnet, and the desktop"
short_title: Phone and desktop notifications
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
kind: feature
parent: SPEC-0400
source_idea: IDEA-878
milestone: "M9: agentic workflow"
tags: [agentic, dashboard, notify, web-push, tailscale]
depends_on: [SPEC-0232, SPEC-0404, SPEC-0427, SPEC-0428, SPEC-0429, SPEC-0432, SPEC-0606]
---

## Context

This is the last child of [SPEC-0400](./0400-remote-web-dashboard-live-view-of-active-queue.md)
(goal G7: the phone is told when a decision is waiting). In ESC-0113 the human queued it together
with IDEA-059 (desktop notifications): the spec covers both, with "a notification when a decision
waits for the human or the queue is stuck".

What exists today:

- A new escalation runs the desktop notifier, and followers repeat it every `remind_s`
  (`escalations.notify` / `remind_due`, SPEC-0232; sender in `nightwright/notify.py`, SPEC-0606).
- A human-owned park with no escalation (for example `main_not_on_base`) notifies nobody.
- A stuck queue (dead or stale runner, silent journal) is only an event for followers
  (`events.watchdog_checks`, `events.py:1519`). Nobody tells the human.
- The dashboard serves plain HTTP on loopback and the tailnet address (SPEC-0432). Web Push needs
  a secure context, so a phone cannot subscribe over that address.
- Python's standard library has no ECDH, ES256 or AES-GCM, and `cryptography` is not a dependency.

## Goals / Non-goals

**Goals**
- A phone that opted in gets a content-free notification when a decision waits or the queue is
  stuck. Tapping it opens the inbox over the tailnet.
- The host desktop gets a notification for the cases that have none today: human-owned parks
  without an escalation, and a stuck queue.
- Phone push is off by default and enabled per device.

**Non-goals**
- Any public exposure of the dashboard. The only outside traffic is the push request to the
  browser vendor's push service, and the certificate issued by `tailscale cert`.
- Answering from the notification itself.
- Changing the escalation desktop notice or its reminders (SPEC-0232).
- Other channels (mail, SMS, chat).

## Decision

1. **One watcher in the dashboard server** decides what to notify. The dashboard is the
   supervised, always-on process (SPEC-0427), so it still runs when the runner or the conductor is
   down. It reads current state, not the event stream: watchdog events exist only while some
   follower runs `events.sync`, and the dashboard must not call it. This replaces the epic's "own
   `--for dashboard` events cursor", and relaxes the epic's "no queue reads with zero clients" for
   the watcher only.
2. **Web Push, opt-in:** `agentic.dashboard.push.enabled` (default `false`) plus an "Enable
   notifications" tap on each device. The payload carries only a count and a stuck flag.
3. **HTTPS is served by the dashboard itself** on a second tailnet listener (port 8792) with a
   `tailscale cert` certificate. The plain HTTP listeners stay as they are. `tailscale serve` is
   rejected: a proxy to loopback would skip the whois gate.
4. **Desktop** notices are on while the dashboard runs, only for items that have no escalation
   notice of their own.
5. **New dependency `cryptography`** for RFC 8291 (`aes128gcm`, ECDH P-256) and RFC 8292 (VAPID,
   ES256).

## Design

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: The dashboard can tell you a decision waits or the queue is stuck
    inside: Dashboard
    parts:
      - {name: Queue}
      - {name: History}
      - {name: Questions}
      - {name: Web server, mark: changed, says: "Adds HTTPS and turning a device on or off", file: server.py}
      - {name: Waiting watcher, mark: new, says: "Looks for what waits on you or is stuck", file: watch.py}
      - {name: Phone subscriptions, mark: new, says: "Which devices asked to be told", file: push_store.py}
      - {name: Push sender, mark: new, says: "Used only if phone push is turned on", file: webpush.py}
      - {name: Push service, mark: new, says: "Run by Apple, Google or Mozilla"}
      - {name: Your phone}
    links:
      - [Waiting watcher, Queue, reads parks]
      - [Waiting watcher, History, reads stuck signs]
      - [Waiting watcher, Questions, reads and notifies]
      - [Web server, Phone subscriptions, saves]
      - [Waiting watcher, Phone subscriptions, reads and prunes]
      - [Waiting watcher, Push sender, asks to send]
      - [Push sender, Push service, sends a count]
      - [Push service, Your phone, delivers]
```

### What is notified (`agentic/dashboard/watch.py`)

| item | source | key | held before first notice |
|---|---|---|---|
| decision | each open escalation the inbox lists | `esc:<id>` | none |
| decision | a `PARKED` campaign with `queue.park_owner(reason) == "human"` and reason other than `human_decision` | `park:<cid>:<park_seq>` | `confirm_s` |
| stuck | `watchdog_checks` of type `runner_dead`, `lease_stale`, `runner_journal_silent` | `stuck:<type>` | `confirm_s` |
| stuck | `park_undecided` with owner `conductor` while no conductor reader holds (`events.reader_holder`) | `stuck:park:<cid>` | `confirm_s` |

- `watchdog_checks` gains `save_facts=True`; the watcher passes `False`, so it writes nothing
  outside `agentic/dashboard/`. It does not call `dashboard_payload`.
- The hold (`confirm_s`, default 120 s) keeps a runner restart from being reported as stuck.
- An item is due when it is past its hold and either was never sent or was last sent at least
  `agentic.escalations.remind_s` ago (`remind_s: 0` means never repeat). Gone items are dropped
  from `push/watch.json`, so one that comes back is new.
- The watcher sends to a push service only while `push.enabled` is true. Disabling push keeps
  the stored subscriptions and sends nothing. `nw dashboard push test` with push disabled sends
  nothing, says so and exits 1.
- Phone and desktop are two channels with separate sent times. The phone channel covers every row
  of the table; the desktop channel covers only the park and stuck rows, never `esc:` items.
- One pass sends at most one push per device and one desktop notice. A channel sends only if at
  least one of its items is due. The message then describes every current item of that channel
  that is past its hold, due or not, and all of these items get the channel's new sent time. For
  the phone, `waiting` is the number of decision items and `stuck` is true if there is any stuck
  item.
- A push counts as sent when at least one device
  accepted it. With no subscription, nothing is marked sent for the phone. A failed send is
  retried no sooner than 60 s later.
- A pass runs every `interval_s` (15 s), only if desktop notices are on, or push is enabled and a
  subscription exists.
  Every error is caught and logged; the server keeps serving.
- A non-blocking lock `push/watch.lock` makes only one dashboard process send.
- `nw serve --dashboard` starts the watcher; `make_server` does not.

**Desktop** uses `notify.auto_argv` / `run_argv`. It is silent when
`agentic.dashboard.notify.desktop` is false or `agentic.escalations.notify` is not `"auto"`
(the human turned it off or replaced it). The title is `nightwright: decision waiting` when the
message has any decision item (here a park), else `nightwright: the queue is stuck`. The body
names every park and stuck condition in the message, one per line, parks first:
`<cid>: parked (<reason>)`, the runner check type, or `<cid>: park undecided`.

### Phone push (`webpush.py`, `push_store.py`)

- Files under `agentic/dashboard/push/` (directory 0700, files 0600): `vapid.pem` (created on
  first use), `subscriptions.json` (`endpoint, p256dh, auth, login, node, created, last_ok,
  last_error`), `watch.json`, `tls.crt`, `tls.key`.
- Payload: `{"v": 1, "waiting": N, "stuck": bool}`, no campaign, spec or question text. The
  service worker shows `nightwright: N decision(s) waiting`, `nightwright: the queue is stuck`,
  or both joined by `; `.
- The request is a `POST` to the endpoint with `TTL: 86400`, `Urgency: high`, `Topic:
  nightwright`, `Content-Encoding: aes128gcm` and `Authorization: vapid t=…, k=…`; 10 s timeout,
  no redirects. The VAPID `sub` is `push.contact` (default `mailto:nightwright@example.com`; the
  user's address is never used).
- 404 or 410 removes the subscription. Any other failure keeps it and records `last_error`.
- `cryptography` is added to `pyproject.toml` and `uv.lock`, and imported only by push code.

### Server, HTTPS and page

- Routes, behind the existing identity, Host, Origin and CSRF checks:
  - `GET /api/push/key` → `{enabled, public_key, secure_url, reason}`.
  - `POST /api/push/subscribe` `{subscription}` and `/unsubscribe` `{endpoint}`. Both write an
    audit line (`subscribe` / `unsubscribe`, login, node, endpoint host only).
- Subscribe refuses (400) an endpoint that is not `https` on `fcm.googleapis.com`,
  `*.push.services.mozilla.com`, `*.push.apple.com` or `*.notify.windows.com`, a `p256dh` that is
  not a P-256 point, or an `auth` that is not 16 bytes. A repeat endpoint replaces its entry. A
  17th device gets 409. With push disabled both routes return 409.
- **HTTPS listener** (only with push enabled and a tailnet address): gets the certificate with
  `tailscale cert --cert-file … --key-file … <MagicDNS name>` in a background thread (90 s
  timeout), refreshes daily, retries hourly on failure. It binds the own tailnet IP on
  `push.https_port`, uses the same whois gate, snapshot cache and CSRF secret, accepts only the
  MagicDNS `Host` and an `https://` Origin (`check_host_origin` / `check_same_origin` take the
  scheme), and does the TLS handshake in the handler thread under the handler timeout. Its state
  (or the failure reason) is a `listeners` entry named `https` in `server.json`.
- **Static:** `sw.js` (push → notification; click → focus or open `/`), `manifest.webmanifest`,
  original icons (192, 512, apple-touch) and `push.js`, added to `assets.ROUTES`. The CSP gains
  `manifest-src 'self'; worker-src 'self'`.
- **Page:** one small icon button in the header's existing status row, beside the theme picker,
  hidden unless push is enabled. It toggles this device. On the plain-HTTP address it shows the
  `secure_url` in the existing banner. On iOS outside a home-screen app it says to add the page to
  the home screen first.

### Settings, CLI, docs

- `agentic.dashboard.push`: `{enabled: false, https_port: 8792, contact: …}`.
  `agentic.dashboard.notify`: `{desktop: true, interval_s: 15, confirm_s: 120}`. A malformed
  value falls back to its default, as other dashboard keys do. Changes apply on server restart.
- `nw dashboard status [--json]` gains `push`: enabled, secure URL or reason, subscription count,
  last successful send.
- `nw dashboard push test` sends one test push to every subscribed device and prints node and
  HTTP status per device, never the endpoint or keys. It exits 1 if any send fails, no device
  is subscribed or push is disabled (then it sends nothing).
- `docs/WORKFLOW.md` documents the settings and the one-time steps: enable MagicDNS and HTTPS
  certificates in the Tailscale admin console (the host name then appears in public Certificate
  Transparency logs), `tailscale set --operator=$USER`, open the HTTPS address, and on iPhone add
  it to the home screen.

### Map changes

- `Dashboard`: The web pages and your notifications
- `_records.yaml`: add record `Phone subscription`, where `dashboard folder`, fields `which
  device`, `where to send`.

## Alternatives considered

- **Payload-less push.** Still needs ES256, and the service worker would have to reach the host
  to say anything.
- **`pywebpush`.** Pulls several more packages for two small standards.
- **A notifier in the conductor follower or a new timer unit.** The first dies with the
  conductor; the second adds a unit beside an always-on server.

## Acceptance criteria

- [x] With default settings, or with `push.enabled: false` and stored subscriptions, there is no
      HTTPS listener, the header button is hidden and nothing is sent to a push service
      (including by `push test`).
- [x] An open escalation, a human-owned park without an escalation, a dead or stale or silent
      runner, and an overdue conductor park with no conductor each produce a notice as in the
      table; holds, repeat after `remind_s`, coalescing, retry, `waiting`, `stuck`, title and body
      follow the Design. A `human_decision` campaign counts once (its escalation), an escalation
      produces no second desktop notice from the watcher, and the desktop notice is silent with
      `notify.desktop: false` or a non-`auto` `escalations.notify`.
- [x] The push body decrypts with the subscriber's keys to exactly `v`, `waiting`, `stuck`; the
      encryption reproduces the RFC 8291 section 5 example; the VAPID JWT verifies with the
      public key, with the endpoint's origin as `aud` and an expiry under 24 h. A 404 or 410
      removes the subscription; other failures keep it.
- [x] Subscribe and unsubscribe require the CSRF value and same origin, are audited without the
      full endpoint, and refuse the invalid inputs listed in Design.
- [x] With push enabled, the HTTPS listener serves the page and API to an allowed tailnet peer,
      refuses a denied peer or a wrong Host or Origin, and a failing `tailscale cert` leaves the
      HTTP listeners working with the reason in `server.json` and `nw dashboard status`.
- [x] A running `nw serve --dashboard` process sends a push to a subscribed endpoint when an
      escalation is open, and changes no file outside `agentic/dashboard/`.
- [x] The manifest, service worker and icons are served and packaged; the header has the same
      height with the button shown as hidden at 390 px and 360 px widths.
- [x] The header button subscribes and unsubscribes this device; on the plain-HTTP address it
      shows `secure_url` in the banner and on iOS outside a home-screen app it shows the
      add-to-home-screen message; `sw.js` shows the decision, stuck and joined texts for the three
      payload shapes, and a click focuses or opens `/`.
- [x] `nw dashboard push test` and `status` behave as in Design.
- [x] `docs/WORKFLOW.md` and the system map carry the changes above;
      `python3 tools/spec_lint.py` exits 0.

## Test plan

- **Automated tests** (no real network, desktop notifier or `tailscale`: fake executables and
  injected senders):
  - `tests/test_webpush.py` (`pytestmark = pytest.mark.fast`): RFC 8291 section 5 vector,
    round trip with a generated subscriber key, VAPID JWT verification, request headers, key and
    file modes, 404/410 pruning.
  - `tests/test_dashboard_notify.py` (`pytestmark = pytest.mark.fast`): a seeded data dir and a
    fixed clock cover every table row, hold, reminder, `remind_s: 0`, coalescing, retry,
    no-subscription, desktop off modes, push disabled with stored subscriptions (nothing sent,
    subscriptions kept), `waiting`, `stuck`, title and body for a pass with old and new items of
    both kinds, the lock, and no write outside `agentic/dashboard/`.
  - `tests/test_dashboard_push.py` (`pytestmark = pytest.mark.fast`): in-process server with real
    sockets: key, subscribe, unsubscribe, refusals, audit, defaults, assets and CSP, HTTPS
    listener (self-signed certificate, injected whois gate and address, failing cert command),
    `status` and `push test` (also with push disabled and stored subscriptions).
  - `tests/test_dashboard_push_page.py` (`pytestmark = pytest.mark.fast`): runs `push.js` and
    `sw.js` under node (as `tests/test_dashboard_page.py` runs page scripts) with stubbed browser
    APIs: subscribe and unsubscribe, the `secure_url` banner, the add-to-home-screen message, the
    three notification texts, and a click that focuses or opens `/`.
  - `tests/test_dashboard_push_e2e.py` (`pytestmark = pytest.mark.integration`): start
    `nw serve --dashboard --bind 127.0.0.1:0` as a subprocess with push enabled, `interval_s`
    small, desktop off, an open escalation and a seeded subscription pointing at a local fake push
    server; receive the request and decrypt it. Waits use `tests/waits.py`.
  - `tests/test_dashboard_layout.py` (extended): header height at 390 and 360 px with the button
    shown and hidden.
  - `tests/test_dashboard_assets.py` and `tests/test_dashboard_packaging.py` (extended): new
    routes and files.
- **Manual verification:** none required before merge. Delivery through a real push service needs
  the human's tailnet settings and phone; `nw dashboard push test` checks it whenever wanted, and
  `### As shipped` states that it was not exercised.
- **Regression guard:** `tests/test_dashboard_auth.py`, `tests/test_dashboard_server.py`,
  `tests/test_dashboard_readonly.py`, `tests/test_dashboard_imports.py` and
  `tests/test_dashboard_e2e.py` pass; `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-28)

- AC1: `tests/test_dashboard_push.py::test_disabled_push`, `tests/test_dashboard_push_e2e.py::test_serve_has_an_https_listener_only_with_push_on`, `tests/test_dashboard_notify.py::test_push_disabled_sends_nothing_and_keeps_subscriptions`, `tests/test_dashboard_push_page.py::test_button_hidden_unless_push_is_enabled`
- AC2: `tests/test_dashboard_notify.py::test_every_row_holds_coalesces_and_repeats` (and `test_one_accepting_device_is_enough_to_count_as_sent`, `test_watchdog_types`, `test_failed_send_is_retried_after_60s`, `test_stuck_only_title_and_an_item_that_comes_back_is_new`, `test_desktop_off_modes`)
- AC3: `tests/test_webpush.py::test_rfc8291_section_5_example`, `::test_send_body_headers_and_vapid_jwt`, `::test_send_all_prunes_only_gone_subscriptions`
- AC4: `tests/test_dashboard_push.py::test_writes_need_csrf_and_same_origin`, `::test_subscribe_refuses_invalid_input`, `::test_seventeenth_device_is_409`, `::test_key_subscribe_unsubscribe_and_audit`
- AC5: `tests/test_dashboard_push.py::test_https_serves_page_and_api_to_an_allowed_peer`, `::test_https_refuses_a_denied_peer`, `::test_failing_cert_waits_with_the_reason_and_retries_hourly`
- AC6: `tests/test_dashboard_push_e2e.py::test_serve_pushes_an_open_escalation`
- AC7: `tests/test_dashboard_push.py::test_assets_and_csp`, `tests/test_dashboard_packaging.py`, `tests/test_dashboard_layout.py::test_the_notifications_button_does_not_grow_the_header`
- AC8: `tests/test_dashboard_push_page.py` (all), `tests/js/page_logic.test.js` ("a push note stays in the banner")
- AC9: `tests/test_dashboard_push.py::test_status_and_push_test`, `::test_a_listening_https_url_reaches_status_and_the_page`, `::test_disabled_push`
- AC10: `python3 tools/spec_lint.py` exits 0.

The new and extended test files and the regression guard passed, and
`python3 tools/test_tiers.py --check` exits 0. The layout cases for header height ran on a
worker (`nw gate test`). `tests/test_dashboard_server.py::test_snapshot_serves_full_inbox` and
`::test_ledger_only_change_gives_a_new_etag_after_refresh` failed intermittently on a loaded
machine, both here and with `main`'s source. The affected tests were left to gating.

After the first gate run, on a worker (`nw gate test`), every `tests/test_dashboard_*.py` and
`tests/test_system_map.py` passed, the layout tests included. The tree guards,
`tests/test_rich_output_guard.py` and `tests/test_federation_channel.py` passed locally.
Existing tests updated for this change, with no assertion removed:

- `test_dashboard_server_assets.py`: the `check_host_origin` stub takes the new `scheme`.
- `test_dashboard_layout.py` and `test_system_map.py`: the list of records has the new
  `Phone subscription` (Map changes).
- `test_dashboard_http_readonly.py`: the dashboard folder may hold `push/`, where the watcher
  keeps `watch.json` and `watch.lock`. A new assertion allows nothing else there with push off.

### As shipped

- The HTTPS listener is its own module, `dashboard/https.py`, part of the Web server.
- It starts only for the `auto` bind or a tailnet bind. An explicit loopback `--bind` has none.
- A failed daily certificate refresh keeps the listener on the old certificate and shows the
  reason in its `listeners` entry.
- Subscribe also refuses an endpoint with a port other than 443, user info, whitespace or more
  than 2048 characters.
- The 60 s retry delay applies to a failed desktop notice too.
- Both texts together read `nightwright: N decision(s) waiting; the queue is stuck`. A
  `push test` shows as `nightwright: test notification`.
- `push test` and the watcher's messages print through the shared console helpers
  (`tests/test_rich_output_guard.py`). The watcher's default log is tested by
  `test_dashboard_notify.py::test_without_a_log_a_problem_goes_to_stderr`.
- `app.js` keeps the bell's message in the banner while it has nothing of its own to say.
- A TLS socket cannot be peeked, so over HTTPS any readable byte on a live stream ends it and
  the page reconnects. A test shows an idle stream stays open.
- Not exercised: delivery through a real push service, a real `tailscale cert`, and a phone.
- The picture as built: the watcher asks the subscription store to send, and the store calls
  the push sender. The web server also uses the sender, for the public key.

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: The dashboard can tell you a decision waits or the queue is stuck
    inside: Dashboard
    parts:
      - {name: Queue}
      - {name: History}
      - {name: Questions}
      - {name: Web server, mark: changed, says: "Adds HTTPS and turning a device on or off", file: server.py}
      - {name: Waiting watcher, mark: new, says: "Looks for what waits on you or is stuck", file: watch.py}
      - {name: Phone subscriptions, mark: new, says: "Which devices asked to be told, and sends to each", file: push_store.py}
      - {name: Push sender, mark: new, says: "Used only if phone push is turned on", file: webpush.py}
      - {name: Push service, mark: new, says: "Run by Apple, Google or Mozilla"}
      - {name: Your phone}
    links:
      - [Waiting watcher, Queue, reads parks]
      - [Waiting watcher, History, reads stuck signs]
      - [Waiting watcher, Questions, reads and notifies]
      - [Web server, Phone subscriptions, saves and reads]
      - [Web server, Push sender, reads public key]
      - [Waiting watcher, Phone subscriptions, asks to send]
      - [Phone subscriptions, Push sender, sends through]
      - [Push sender, Push service, sends a count]
      - [Push service, Your phone, delivers]
```

## Rollout / migration

No data migration; `push/` is created on first use. After merge the dashboard restarts on the new
code (SPEC-0404) with desktop notices on. The installed `nw` needs the new dependency (a normal
reinstall). Phone push stays off until the settings and steps in `docs/WORKFLOW.md` are done.

## Split remainders

- IDEA-2054 — Notify on mail addressed to the human — IDEA-059 also lists mail sent to `human`, which this spec does not notify; send the same desktop and phone notice for unread human mail (project: Meta-Tools) (needs: this)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests and the queue's gates pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

_None._
