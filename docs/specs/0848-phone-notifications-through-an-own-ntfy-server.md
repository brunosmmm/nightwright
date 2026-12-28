---
id: SPEC-0848
title: "Phone notifications through an own ntfy server"
short_title: Phone notices through ntfy
status: proposed
owner: user
created: 2026-12-28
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
preview with the existing `home.open`. It then drops the fragment, so a reload does not reopen it.
If the question is no longer open, the existing preview says "No longer applicable". No layout
changes.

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

- [ ] Without a successful setup, the watcher sends nothing to any ntfy server and `nw dashboard
      status` says the channel is not set up.
- [ ] `nw dashboard ntfy setup` lists what it will install and changes nothing when the answer is
      no or `--dry-run` is given. Without a tailnet address it exits 2. A checksum mismatch
      installs nothing and leaves the channel off.
- [ ] After setup, the generated config listens only on the own tailnet address, denies anonymous
      access, has no `upstream-base-url`, and the unit restarts on failure. The output names the
      URL, topic and user to enter in the app.
- [ ] With a real ntfy server: anonymous publish and read are refused, `nw`'s token can publish
      and cannot read, `phone` can read and cannot publish.
- [ ] Neither the phone's password nor the token appears in command output, logs, argv,
      `status`, `server.yml`, `channel.json` or `last.json`.
- [ ] The watcher sends a due decision or stuck item to ntfy with SPEC-0836's hold, repeat and
      grouping, also while Web Push is off. A failed send is retried and not marked sent.
- [ ] A decision message has priority 4 and a message with stuck work has priority 5.
- [ ] `click` follows the rule in *Watcher and message*, and `#/q/<id>` opens that question's
      preview, or says it is no longer applicable.
- [ ] `nw dashboard ntfy test` sends one message and exits 1 when it cannot. `nw dashboard status`
      shows the channel as described. `nw dashboard ntfy remove` removes the unit and the files.
- [ ] (post-merge) A test message and a real waiting question reach the human's Android phone,
      also with the screen off and with the phone away from home on mobile data over Tailscale,
      and a tap opens the question. Check: after `nw dashboard ntfy setup` on this computer, run
      `nw dashboard ntfy test` in those conditions and tap the next real question's notification;
      record what arrived. The idea asks for this check; it holds no work.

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

## Rollout / migration

1. Nothing changes until the human runs `nw dashboard ntfy setup`. No data migration.
2. The dashboard restarts itself on the new code.
3. On the phone: the steps setup prints.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

_None._
