---
id: SPEC-0848
title: "Phone notifications through an own ntfy server"
short_title: Phone notices through ntfy
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
kind: feature
parent: SPEC-0400
source_idea: IDEA-2081
milestone: "M9: agentic workflow"
tags: [agentic, dashboard, notify, ntfy, tailscale]
depends_on: [SPEC-0404, SPEC-0427, SPEC-0432, SPEC-0836]
---

## Context

In ESC-0120 the human chose how nw notifies their phone: "ntfy on our own server, with buttons. I
have an android phone". The buttons are IDEA-2082. This spec covers the channel.

What exists today:

- The dashboard's watcher ([SPEC-0836](./0836-phone-notifications-via-web-push-over-the-tailnet.md),
  `agentic/dashboard/watch.py`) already decides what waits on the human or is stuck, holds new
  items, repeats old ones and groups them into one message per channel (`phone`, `desktop`).
- Web Push (IDEA-878 / SPEC-0836) stays off (`agentic.dashboard.push.enabled: false`). This spec
  does not change it.
- The page has no link that opens one question. `home.open("esc:<id>", true)` opens a question's
  preview (`static/app.js`, `static/home.js`), but no route calls it from the address.
- No ntfy is installed on this computer.

## Goals / Non-goals

**Goals**
- An Android phone on the tailnet is told when a decision waits or work is stuck, through a
  notification server that runs on this computer.
- One command sets the server up. A test command and `nw dashboard status` show that it works.
- A tap on the notification opens the question on the dashboard.

**Non-goals**
- Buttons that answer from the notification (IDEA-2082).
- Mail addressed to the human (IDEA-2054 / SPEC-0842).
- iPhone delivery. It needs an outside push service (`upstream-base-url`).
- Changing Web Push, the desktop notice or the escalation notifier.
- Public exposure, Tailscale Funnel, TLS for the notification server (the tailnet encrypts the
  traffic), or any message through `ntfy.sh`.

## Decision

1. **`ntfy` is a third channel of the existing watcher**, beside `phone` and `desktop`. What is
   due, the hold, the repeat and the grouping are SPEC-0836's, unchanged.
2. **nw runs its own ntfy server**: a pinned official release binary under a systemd user unit
   (`nw-ntfy.service`), listening only on this computer's own tailnet IPv4 address. Anonymous
   access is denied.
3. **Two users:** `nw` may only publish (access token in a 0600 file), `phone` may only read. The
   human types the phone's password at setup; nw never keeps, prints or logs it.
4. **One command, `nw dashboard ntfy setup`,** says what it will install, asks, installs, and
   prints what to enter in the app.
5. **Off by default.** The channel exists only after a successful setup. There is no config key
   to edit.
6. **Priority:** a waiting decision is sent with ntfy priority 4 (high), stuck work with 5 (max).
7. **The message names what waits.** It stays on this computer and the phone, so it carries each
   question's first line, unlike the content-free Web Push payload.

## Design

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: Your own notification server can tell your phone what waits
    inside: Dashboard
    parts:
      - {name: Waiting watcher, mark: changed, says: "Also tells the phone through ntfy", file: watch.py}
      - {name: Message sender, mark: new, says: "Writes the message and its link", file: ntfy.py}
      - {name: Setup command, mark: new, says: "Nothing is sent until you run it", file: ntfy_setup.py}
      - {name: Notification server, mark: new, says: "ntfy on this computer, tailnet only"}
      - {name: Dashboard page, mark: changed, says: "A link can open one question", file: static/app.js}
      - {name: Your phone}
    links:
      - [Waiting watcher, Message sender, asks to send]
      - [Message sender, Notification server, publishes]
      - [Setup command, Notification server, installs and starts]
      - [Your phone, Notification server, listens to]
      - [Your phone, Dashboard page, tap opens]
```

### Files

Everything nw keeps is under `agentic/dashboard/ntfy/` (directory 0700):

| file | content |
|---|---|
| `bin/ntfy` | the pinned binary (0755) |
| `server.yml` | server config (0600) |
| `auth.db`, `cache.db` | ntfy's own users and message cache |
| `publisher.token` | the publish-only access token (0600) |
| `channel.json` | `{url, topic, version, unit, created}` (0600); **its presence turns the channel on** |
| `last.json` | `{last_ok, last_error}` of sends |

New modules: `agentic/dashboard/ntfy.py` (channel record, message, send, status) and
`agentic/dashboard/ntfy_setup.py` (download, config, unit, users). The commands are in
`cli_dashboard.py`. Only the standard library is used.

### Server config

`server.yml` holds `listen-http: <tailnet-ip>:<port>` (default port 8793), `base-url:
http://<tailnet-ip>:<port>`, `auth-file`, `cache-file`, `auth-default-access: deny-all`,
`enable-signup: false` and `web-root: disable`. It never sets `upstream-base-url`, a TLS, Unix
socket or mail listener. The address is one that `auth.own_tailnet_ips` reports; setup refuses
(exit 2, with the fix) when there is none. It never listens on a wildcard, LAN or public address.
The function that writes the config takes the address as a parameter, so that the end-to-end test
can use loopback; the CLI has no option for it.

The unit runs `<bin> serve --config <server.yml>` with `Restart=always`, `RestartSec=10`,
`StartLimitIntervalSec=0` (it retries until the tailnet is up after a boot) and
`WantedBy=default.target`. The unit name, file and `systemctl --user` calls reuse the helpers in
`lifecycle.py` / `cli_dashboard.py`.

### Setup: `nw dashboard ntfy setup [--port N] [--yes] [--dry-run] [--new-phone-password]`

1. Preflight: Linux on x86_64 or aarch64, a systemd user manager, a tailnet IPv4 address. A
   failure exits 2, names the fix and changes nothing.
2. Print what will be installed (ntfy version, download URL, SHA-256, directory, unit, address)
   and ask `Proceed?`, default no. `--yes` skips this question only. `--dry-run` stops here,
   changes nothing and exits 0.
3. Ask for the phone's password, hidden and twice, at least 8 characters, unless the `phone` user
   exists and `--new-phone-password` was not given. No answer (closed input) aborts.
4. Download the pinned release from the ntfy project's GitHub releases, compare its SHA-256 with
   the constant for the architecture, extract only the `ntfy` program, and install it atomically.
   A mismatch aborts and installs nothing.
5. Write `server.yml` and the unit, `daemon-reload`, `enable --now` (restart if it runs), and
   wait up to 15 s for `GET /v1/health`.
6. With the installed binary's `user`, `access` and `token` commands, pointed at our
   `server.yml` / `auth.db` and never at `/etc/ntfy`: create `nw` (random password, discarded)
   with `write-only` on topic `nightwright`, create `phone` with `read-only` on it, and create the
   token for `nw` unless the stored one works. Passwords travel in the environment
   (`NTFY_PASSWORD`), never in argv. If the pinned binary has no non-interactive way through
   these commands, use `auth-users` / `auth-access` provisioning in `server.yml` with a bcrypt
   hash from `ntfy user hash`. The token is read from captured output and never echoed.
7. Write `channel.json`.
8. Print the steps for the phone: install the ntfy app; add the subscription with "use another
   server", the URL, topic `nightwright`, user `phone` and "the password you just typed"; keep
   instant delivery on; exclude ntfy from battery optimization; keep Tailscale connected (turn on
   always-on VPN); then run `nw dashboard ntfy test`. Also print the `loginctl enable-linger`
   command when linger is off (never run it), and say so when the dashboard service is not
   running, because only a running dashboard sends.

A failed step exits 1, names the step and leaves `channel.json` absent (or unchanged on a re-run).
A re-run is safe.

`nw dashboard ntfy remove` says what it deletes and asks (`--yes` skips): it disables and removes
the unit and deletes `agentic/dashboard/ntfy/`.

### Watcher and message

- `run_pass` also runs when `channel.json` exists. The `ntfy` channel covers every item of
  SPEC-0836's table, including `esc:` items, and has its own sent times and retry in
  `push/watch.json`. It works with Web Push off and needs no `cryptography`.
- Each item gains a `text`: `ESC-NNNN <campaign>: <first line of the question>` (cut at 200
  characters), `<cid>: parked (<reason>)`, or the stuck line the desktop notice uses.
- One pass sends at most one message, as JSON to the server root (so non-ASCII text works):
  `{topic, title, message, priority, click}` with `Authorization: Bearer <token>`, a 10 s timeout,
  no redirects and no proxy from the environment.
- `title` is `desktop_text`'s. `message` is one line per item, decisions first, at most 10 lines,
  then `and N more`.
- `priority` is 5 if the message holds any stuck item, else 4.
- `click` is built on the dashboard's tailnet URL from `server.json`. If exactly one question is
  due in this pass, it is `<url>/#/q/<id>`. Otherwise, a message with one item opens that item (a
  question as above, a park `<url>/#/c/<cid>`), and any other message opens `<url>/`, where the
  inbox lists all of them. Without a tailnet listener the message has no `click`.
- A 2xx answer marks the items sent. Anything else records `last_error`, is logged without the
  token and is retried after `RETRY_S`.

### Page route

`#/q/<ESC-id>` shows the home page and, after the first snapshot is drawn, opens that question's
preview with `home.open("esc:<id>", true)`. It then drops the fragment, so a reload does not reopen
it. Today `open` draws nothing for a question that is already closed (`fill` in `static/home.js`
says "No longer applicable" only for a preview that was already filled, or when a flash names the
id), so `home.js` changes: a preview opened from the address for a question that is not in the
snapshot says "No longer applicable". No layout changes.

### Test command and status

- `nw dashboard ntfy test` sends one message (title `nightwright: test`, priority 4, `click` the
  dashboard home) and prints the HTTP status. It exits 1 if the channel is not set up or the send
  fails.
- `nw dashboard status [--json]` gains `ntfy`: set up or not, server URL, unit state, whether
  `/v1/health` answers, last successful send and last error. Set up with a unit that is not
  active, or an address that is no longer this computer's (fix: run setup again), is a problem
  (exit 1). No password or token appears.
- `docs/WORKFLOW.md` documents the three commands, the phone steps and the priorities.

### Map changes

- `_records.yaml`: add record `Phone channel`, where `dashboard folder`, fields `server address`,
  `key for sending`.

## Alternatives considered

- **Web Push (SPEC-0836)** — the human chose ntfy.
- **A distribution package or a container** — a pinned, checksummed release needs no root and no
  image store, and runs the same on every systemd host.
- **Listening on loopback behind `tailscale serve`** — adds a proxy and host settings; the server
  can bind the tailnet address itself.
- **A generated phone password kept in a file** — the human would have to open and copy it; typing
  their own keeps nw from ever holding it.

## Acceptance criteria

- [x] Without a successful setup, the watcher sends nothing to any ntfy server and `nw dashboard
      status` says the channel is not set up.
- [x] `nw dashboard ntfy setup` lists what it will install and changes nothing when the answer is
      no or `--dry-run` is given. Without a tailnet address it exits 2. A checksum mismatch
      installs nothing and leaves the channel off.
- [x] After setup, the generated config listens only on the own tailnet address, denies anonymous
      access, has no `upstream-base-url`, and the unit restarts on failure. The output names the
      URL, topic and user to enter in the app.
- [x] With a real ntfy server: anonymous publish and read are refused, `nw`'s token can publish
      and cannot read, `phone` can read and cannot publish.
- [x] Neither the phone's password nor the token appears in command output, logs, argv,
      `status`, `server.yml`, `channel.json` or `last.json`.
- [x] The watcher sends a due decision or stuck item to ntfy with SPEC-0836's hold, repeat and
      grouping, also while Web Push is off. A failed send is retried and not marked sent.
- [x] A decision message has priority 4 and a message with stuck work has priority 5.
- [x] `click` follows the rule in *Watcher and message*, and `#/q/<id>` opens that question's
      preview, or says it is no longer applicable.
- [x] `nw dashboard ntfy test` sends one message and exits 1 when it cannot. `nw dashboard status`
      shows the channel as described. `nw dashboard ntfy remove` removes the unit and the files.

## Test plan

- **Automated tests:**
  - `tests/test_dashboard_ntfy.py` (`pytestmark = pytest.mark.fast`): the watcher channel against
    a stub HTTP server on loopback, with the injected clock (off without `channel.json`, hold,
    repeat, grouping, Web Push off, retry, priority, `click` cases, message cap); setup, remove
    and `test` through `CliRunner` with a fake command runner, a fake download (a small local
    archive) and a fake `tailscale` answer (refusals, decline, `--dry-run`, checksum mismatch,
    config and unit content, re-run); `status` output; no secret in any output, argv or file
    other than `publisher.token`. No test touches the real user's systemd.
  - `tests/test_dashboard_ntfy_page.py` (`pytestmark = pytest.mark.fast`): the `#/q/<id>` route
    in the page's JS under node, for an open and a gone question.
  - `tests/test_dashboard_ntfy_e2e.py` (`pytestmark = pytest.mark.integration`): a real
    `ntfy serve` on loopback with the generated config, users and token made by the setup
    functions; the four permission cases; one watcher pass whose message is read back as `phone`
    (`/nightwright/json?poll=1`) with its title, priority and `click`. The binary is
    `NW_TEST_NTFY`, else `ntfy` on `PATH`; the module skips only without one.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** the implementer fetches the pinned release into a temporary directory
  with the setup module's download function (which checks the SHA-256), runs the end-to-end file
  with `NW_TEST_NTFY` set to it, and records version, checksums and result under `### Test
  record`. A skipped end-to-end run does not satisfy this.
- **Regression guard:** `tests/test_dashboard_notify.py` and `tests/test_dashboard_push.py`, and
  the project's gates pass.

### Test record (2026-12-28)

`tests/test_dashboard_ntfy.py`, `tests/test_dashboard_ntfy_page.py` and
`tests/test_dashboard_ntfy_e2e.py` (with the real server) passed: 56 tests.
`tests/test_dashboard_notify.py` and `tests/test_dashboard_push.py` passed.
`python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0. The affected tests
were left to gating.

Manual verification: `ntfy_setup.download` fetched ntfy 2.40.0 for x86_64 into a temporary
directory and checked SHA-256
`bd35242484a6603988a1cde2a456275b7d28dabdf1ae2d87ef95e9bdc9555879`; the end-to-end file passed
with `NW_TEST_NTFY` set to that binary (not skipped). The aarch64 checksum
`0285621249b7e2539a7d0df96c34c73cc324dd7bbba2bb188883077832e37df8` is the digest GitHub's release
API reports; that archive was not downloaded. `systemd-analyze --user verify` accepted the
generated unit. Not exercised: `setup` against this computer's real systemd and tailnet address,
and a phone.

- AC1: `test_dashboard_ntfy.py::test_without_a_channel_nothing_is_sent_and_status_says_so`,
  `::test_status_shows_the_channel_and_its_problems`
- AC2: `::test_declined_or_dry_run_changes_nothing`, `::test_preflight_refusals_exit_2_and_change_nothing`,
  `::test_checksum_mismatch_installs_nothing`, `::test_setup_installs_the_server_users_and_channel`
- AC3: `::test_setup_installs_the_server_users_and_channel`,
  `::test_setup_names_the_linger_command_without_running_it`
- AC4: `test_dashboard_ntfy_e2e.py::test_permissions_and_one_watcher_pass_read_back_as_the_phone`
- AC5: `test_dashboard_ntfy.py::test_setup_installs_the_server_users_and_channel`,
  `::test_a_failed_step_exits_1_names_it_and_leaves_the_channel_off`,
  `::test_a_failed_send_is_not_marked_sent_and_is_retried`, `::test_status_shows_the_channel_and_its_problems`
- AC6: `::test_hold_grouping_priority_repeat_and_click_with_web_push_off`,
  `::test_a_failed_send_is_not_marked_sent_and_is_retried`
- AC7: `::test_hold_grouping_priority_repeat_and_click_with_web_push_off`,
  `::test_stuck_alone_has_the_stuck_title_and_priority_5`
- AC8: `::test_click_and_message_cap`, `::test_no_click_without_a_listening_tailnet_listener`,
  all of `test_dashboard_ntfy_page.py`
- AC9: `test_dashboard_ntfy.py::test_the_test_command`, `::test_status_shows_the_channel_and_its_problems`,
  `::test_remove`, `::test_remove_reports_a_failed_systemctl_and_still_removes`

### As shipped

- ntfy 2.40.0. Its `user`, `access` and `token` commands work without a terminal
  (`NTFY_PASSWORD`), so no `auth-users` provisioning is used. They need the server to have started
  once, which setup's order already does.
- `click` is built on the `url` of the `tailnet` item (state `listening`) in `server.json`'s
  `listeners`, never the top-level `url`. A single undecided-park stuck item also opens its
  campaign.
- A message is cut at 4000 bytes and sent as unescaped JSON: ntfy refuses a longer one unless
  attachments are on.
- `#/q/<id>`: a restored or held snapshot that lacks the question waits for the next one before
  saying "No longer applicable". A preview with nothing on the page to stand by is centered in the
  window.
- `status` also reports a problem when the computer has no tailnet address at all.
- Setup's notices (linger command, dashboard not running) are printed as designed, and
  `docs/WORKFLOW.md` documents the commands, phone steps and priorities.

## Rollout / migration

1. Nothing changes until the human runs `nw dashboard ntfy setup`. No data migration.
2. The dashboard restarts itself on the new code.
3. On the phone: the steps setup prints. `nw dashboard ntfy test` shows whether delivery works,
   for example with the screen off or on mobile data over Tailscale. Nothing waits on it.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

_None._
