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
have an android phone". The buttons are IDEA-2082. This spec covers the channel and enrollment.

Amended on 2026-12-28, on the human's order. The first text put the server on nw's own computer
and kept the key in a plain file. The human said: "the server must run on morais-server";
"Plaintext passwords are not secure"; and, on a send-only key kept encrypted (ESC-0122), "that is
OK but then enrollment becomes a process that is manual and we need documentation for".

What exists today:

- The dashboard's watcher ([SPEC-0836](./0836-phone-notifications-via-web-push-over-the-tailnet.md),
  `agentic/dashboard/watch.py`) already decides what waits on the human or is stuck, holds new
  items, repeats old ones and groups them into one message per channel (`phone`, `desktop`).
- Web Push (IDEA-878 / SPEC-0836) stays off. This spec does not change it.
- The page has no link that opens one question. `home.open("esc:<id>", true)` opens a question's
  preview (`static/app.js`, `static/home.js`), but no route calls it from the address.
- The human's ntfy server runs on a second computer in the tailnet: tailnet address only, port
  2586, `deny-all`, topic `nw-alerts`, user `nw` (send only) and user `phone` (read only). A test
  message reached the phone. nw's computer has systemd 262 and a TPM;
  `systemd-creds encrypt --user --with-key=host+tpm2` and its `decrypt` work there with no prompt
  (`--with-key=tpm2` alone is refused for a user).

## Goals / Non-goals

**Goals**
- An Android phone on the tailnet is told when a decision waits or work is stuck, through an ntfy
  server on another computer of the tailnet.
- nw holds no password. Its only secret is a send-only key, never on disk in plain text.
- Enrolling a server, nw's computer and a phone is guided by commands and one written guide, which
  also covers a lost phone, a new key and removal.
- A tap on the notification opens the question on the dashboard.

**Non-goals**
- Buttons that answer from the notification (IDEA-2082).
- nw connecting to the ntfy computer to install or administer it: a person runs one script there.
- Mail addressed to the human (IDEA-2054 / SPEC-0842).
- iPhone delivery. It needs an outside push service (`upstream-base-url`).
- Changing Web Push, the desktop notice or the escalation notifier.
- Public exposure, Tailscale Funnel, TLS for the notification server (the tailnet encrypts the
  traffic), or any message through `ntfy.sh`.
- A fallback that stores the key unencrypted, on any system.

## Decision

1. **`ntfy` is a third channel of the existing watcher**, beside `phone` and `desktop`. What is
   due, the hold, the repeat and the grouping are SPEC-0836's, unchanged.
2. **The server is the human's**, on any computer of the tailnet. nw ships the script that sets it
   up and never runs it. No host name is written in nw's code.
3. **nw uses an ntfy access key (`tk_...`), never a password.** It is encrypted with
   `systemd-creds --user`, bound to this computer (`host+tpm2`, or `host` without a TPM). Where
   that does not work, enrollment refuses and the channel stays off.
4. **Off by default.** The channel exists only after a successful enrollment. There is no config
   key to edit.
5. **Priority:** a waiting decision is sent with ntfy priority 4 (high), stuck work with 5 (max).
6. **The message names what waits.** It goes only to the human's own server and phone, so it
   carries each question's first line, unlike the content-free Web Push payload. The guide says
   that ntfy keeps messages on the server for a while (12 hours by default).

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
      - {name: Enrollment command, mark: new, says: "Checks the server and locks away the key", file: ntfy_enroll.py}
      - {name: Dashboard page, mark: changed, says: "A link can open one question", file: static/app.js}
      - {name: Notification server, says: "Your ntfy, on another computer"}
      - {name: Your phone}
    links:
      - [Waiting watcher, Message sender, asks to send]
      - [Message sender, Notification server, publishes]
      - [Enrollment command, Notification server, checks]
      - [Your phone, Notification server, listens to]
      - [Your phone, Dashboard page, tap opens]
```

### Files

Everything nw keeps is under `agentic/dashboard/ntfy/` (directory 0700, files 0600):

| file | content |
|---|---|
| `key.cred` | the send-only key, encrypted by `systemd-creds` |
| `channel.json` | `{url, topic, key_bound_to, created}`; **its presence turns the channel on** |
| `last.json` | `{last_ok, last_error}` of sends |

New modules: `agentic/dashboard/ntfy.py` (channel record, key, message, send, status) and
`agentic/dashboard/ntfy_enroll.py` (checks and enrollment), and the package file
`agentic/dashboard/ntfy_server_setup.sh`. The commands are in `cli_dashboard.py`. Only the
standard library is used. The dashboard service decrypts the key when it needs it first and when
`key.cred` changes, and keeps it in memory only.

### Step 1, the server: `nw dashboard ntfy server-script`

Prints the script to standard output and does nothing else. The person copies it to the other
computer, reads it and runs it with sudo. The script (Linux with systemd, ntfy already installed;
it says how to install it when missing):

- installs Tailscale if missing and connects it with `--accept-dns=false`;
- keeps the existing `server.yml` once as `server.yml.before-nw`, and writes one that listens on
  the tailnet IPv4 address only, with `auth-default-access: deny-all`, no `upstream-base-url`, no
  signup and no web app; a drop-in keeps ntfy retrying until the address exists after a boot;
- with firewalld active, opens the port for that one address only;
- stops ntfy and fails if it listens on any other address or accepts a message without a login;
- creates `nw` (send only) with a random password that is neither shown nor stored, and `phone`
  (read only) with a password the person types; an existing `nw` password is replaced the same way;
- creates a key for `nw` and shows it once, at the end, on the terminal only.

A re-run is safe: it keeps the phone's password and an existing key. `--new-key` cancels all keys
of `nw` and shows a new one. `--new-phone-password` asks for a new one. It needs a terminal, and
passwords never appear in process arguments.

### Step 2, nw's computer: `nw dashboard ntfy enroll URL [--topic nw-alerts]`

1. Refuse (exit 2, with the fix, changing nothing) unless `URL` is `http://<tailnet IP>:<port>`
   (`auth.is_tailnet_ip`; no host names, so that the key can only go to that address), and a
   dummy value survives `systemd-creds` encrypt and decrypt for this user.
2. `GET /v1/health` answers. A message and a read without a login are both refused; otherwise stop
   and say that the server is open to anyone on the tailnet.
3. Ask for the key, hidden, on a terminal only. Something that is not `tk_...` is refused with
   "this is not a key; do not enter a password here".
4. Check that the key cannot read the topic; a key that can is refused. Send a test message with
   it. A refusal names the likely cause.
5. Encrypt the key through standard input, decrypt it back to compare, then write `key.cred` and,
   last, `channel.json`, each atomically. A failed step leaves a previous enrollment as it was.
6. Print step 3.

A second run replaces the key or the address after asking.

### Step 3, the phone: `nw dashboard ntfy phone`

Prints the steps with the real address and topic, also at the end of enrollment: connect
Tailscale; install the ntfy app; add the server with user `phone` and its password; subscribe to
the topic with "use another server"; choose WebSockets as the connection protocol; allow
notifications and unrestricted battery use; then run `nw dashboard ntfy test`. It never asks for
or shows the phone's password.

### Removal: `nw dashboard ntfy remove`

Says what it deletes and asks (`--yes` skips), deletes `agentic/dashboard/ntfy/`, and reminds the
person to cancel the key on the server, with the command.

### The guide

`docs/product/guides/phone-notifications.md`, linked from the guide index and navigation, from
`docs/WORKFLOW.md` and from the output of the commands. It is written for someone who has never
seen nw's code, and names no computer of the author. Sections: what you get and what it needs;
the three steps, with expected output; a second phone; **a lost or replaced phone** (remove the
device in Tailscale, then `--new-phone-password`); **a new key**, and when nw's computer is
replaced (the stored key does not work on another computer: enroll again); updating ntfy;
removing everything; what is stored where, who could read it, and what someone with the key or the
phone's password could and could not do; and what to do for each problem that `status` can report.

### Watcher and message

- `run_pass` also runs when `channel.json` exists. The `ntfy` channel covers every item of
  SPEC-0836's table, including `esc:` items, and has its own sent times and retry in
  `push/watch.json`. It works with Web Push off and needs no `cryptography`.
- Each item gains a `text`: `ESC-NNNN <campaign>: <first line of the question>` (cut at 200
  characters), `<cid>: parked (<reason>)`, or the stuck line the desktop notice uses.
- One pass sends at most one message, as JSON to the server root (so non-ASCII text works):
  `{topic, title, message, priority, click}` with `Authorization: Bearer <key>`, a 10 s timeout,
  no redirects and no proxy from the environment.
- `title` is `desktop_text`'s. `message` is one line per item, decisions first, at most 10 lines,
  then `and N more`.
- `priority` is 5 if the message holds any stuck item, else 4.
- `click` is built on the dashboard's tailnet URL from `server.json`. If exactly one question is
  due in this pass, it is `<url>/#/q/<id>`. Otherwise, a message with one item opens that item (a
  question as above, a park `<url>/#/c/<cid>`), and any other message opens `<url>/`, where the
  inbox lists all of them. Without a tailnet listener the message has no `click`.
- A 2xx answer marks the items sent. Anything else, an unreachable server included, records
  `last_error`, is logged without the key and is retried after `RETRY_S`.

### Page route

`#/q/<ESC-id>` shows the home page and, after the first snapshot is drawn, opens that question's
preview with `home.open("esc:<id>", true)`. It then drops the fragment, so a reload does not reopen
it. Today `open` draws nothing for a question that is already closed (`fill` in `static/home.js`
says "No longer applicable" only for a preview that was already filled, or when a flash names the
id), so `home.js` changes: a preview opened from the address for a question that is not in the
snapshot says "No longer applicable". No layout changes.

### Test command and status

- `nw dashboard ntfy test` sends one message (title `nightwright: test`, priority 4, `click` the
  dashboard home) and prints the HTTP status. It exits 1 if not enrolled or the send fails.
- `nw dashboard status [--json]` gains `ntfy`: enrolled or not, server URL and topic, what the key
  is bound to, whether `/v1/health` answers, last successful send and last error. Each of these is
  a problem (exit 1) with its own words and fix: the server does not answer, it refuses the key,
  the key cannot be decrypted here, the server accepts messages without a login. No key appears.

### Map changes

- `_records.yaml`: add record `Phone channel`, where `dashboard folder`, fields `server address`,
  `locked key for sending`.

## Alternatives considered

- **Web Push (SPEC-0836)**: the human chose ntfy.
- **The server on nw's own computer**: the human wants it on another one.
- **A password, or a key in a 0600 file**: the human refused secrets in plain text.
- **The key in a password manager**: it would have to be unlocked while nobody is there.
- **Exchanging the `nw` password for a key during enrollment**: the person would have to choose
  and type a password that nothing needs afterwards.
- **A client certificate for the phone**: needs a proxy and more setup for a read-only login; the
  human accepted the password in the app (ESC-0122).

## Acceptance criteria

- [x] Without an enrollment, the watcher sends nothing to any ntfy server and `nw dashboard
      status` says the channel is not enrolled.
- [x] `enroll` refuses, without changing anything: an address outside the tailnet or a host name,
      a computer where `systemd-creds` does not work, a server that accepts a message or a read
      without a login, a value that is not a `tk_` key, and a key that can read the topic.
- [x] No key or password is ever on disk in plain text, in command output, logs, process
      arguments, the environment of a child process, `status`, `channel.json` or `last.json`. The
      server script alone shows a new key, once, on the terminal of the server.
- [x] A copied `key.cred` that cannot be decrypted makes `status` report it with the fix, and
      nothing is sent.
- [x] The generated server config listens only on the tailnet address, denies anonymous access and
      has no `upstream-base-url`; a re-run of the script keeps the key and the phone's password;
      `--new-key` makes the old key stop working.
- [x] With a real ntfy server: anonymous publish and read are refused, `nw`'s key can publish and
      cannot read, `phone` can read and cannot publish.
- [x] The watcher sends a due decision or stuck item to ntfy with SPEC-0836's hold, repeat and
      grouping, also while Web Push is off. A failed send is retried and not marked sent.
- [x] A decision message has priority 4 and a message with stuck work has priority 5.
- [x] `click` follows the rule in *Watcher and message*, and `#/q/<id>` opens that question's
      preview, or says it is no longer applicable.
- [x] `test`, `phone`, `remove` and `status` behave as described.
- [x] The guide exists with every section listed above, is linked as described, and a test checks
      that each command and option it names exists and that every problem `status` can report is in
      it.

## Test plan

- **Automated tests:**
  - `tests/test_dashboard_ntfy.py` (`pytestmark = pytest.mark.fast`): the watcher channel against
    a stub HTTP server on loopback, with the injected clock (off without `channel.json`, hold,
    repeat, grouping, Web Push off, retry, priority, `click` cases, message cap); `enroll`,
    `phone`, `remove`, `test` and `status` through `CliRunner` with a fake `systemd-creds` and an
    injected address check (each refusal, replacement, a failed step keeping the old enrollment);
    no secret in any output, argv, child environment or file. No test touches the real user's
    systemd or enrollment.
  - `tests/test_dashboard_ntfy_docs.py` (`pytestmark = pytest.mark.fast`): the guide's commands,
    options, sections and `status` problems.
  - `tests/test_dashboard_ntfy_page.py` (`pytestmark = pytest.mark.fast`): the `#/q/<id>` route
    in the page's JS under node, for an open and a gone question.
  - `tests/test_dashboard_ntfy_e2e.py` (`pytestmark = pytest.mark.integration`): a real
    `ntfy serve` on loopback with the script's config, users and key; the permission cases; one
    watcher pass whose message is read back as `phone` (`/nw-alerts/json?poll=1`) with its title,
    priority and `click`. The binary is `NW_TEST_NTFY`, else `ntfy` on `PATH`; the module skips
    only without one.
  - The server script runs in a test with stand-ins for `ntfy`, `tailscale`, `systemctl` and
    `firewall-cmd`: first run, re-run, `--new-key`, `--new-phone-password`, a server on a wildcard
    address, and one that accepts anonymous messages. `bash -n` passes.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** the implementer fetches the ntfy release into a temporary directory,
  compares it with the release's published checksum, runs the end-to-end file with `NW_TEST_NTFY`
  set to it, runs one real `systemd-creds --user` encrypt and decrypt with a dummy value, and
  records versions and results under `### Test record`. A skipped end-to-end run does not satisfy
  this. No agent uses the human's real server, key or passwords.
- **Regression guard:** `tests/test_dashboard_notify.py` and `tests/test_dashboard_push.py`, and
  the project's gates pass.

### Test record (2026-12-28)

`tests/test_dashboard_ntfy.py`, `_docs.py`, `_page.py`, `_script.py` and `_e2e.py`, and
`tests/test_dashboard_notify.py` and `tests/test_dashboard_push.py`, passed.
`python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0. The affected tests
were left to gating. `test_dashboard_ntfy_script.py` is `integration` (it runs over 20 s).

Manual verification: ntfy 2.40.0 `linux_amd64` fetched into a temporary directory and checked
against the release's `checksums.txt` (SHA-256
`bd35242484a6603988a1cde2a456275b7d28dabdf1ae2d87ef95e9bdc9555879`); the end-to-end file passed
with `NW_TEST_NTFY` set to it, nothing skipped. On systemd 262 `systemd-creds --user` encrypted
and decrypted a dummy value with `host+tpm2` and with `host`, and decrypted one inside a
transient user service. No agent used the human's server, key or passwords. Not exercised: a
real server's systemd unit, firewalld and Tailscale, and a phone.

The amendment replaced the local install: run 004's `ntfy_setup.py` and its setup tests are gone.

After the first gate, these also passed: `test_completion.py`, the `tree_guard` modules,
`test_system_map.py`, the dashboard page, service, lifecycle, CLI and packaging tests, the docs
tests (mkdocs build included) and, on a worker, `test_dashboard_layout.py`. The whole affected set
was not run here; it is the gate's. Changes to existing tests, none weaker:
`test_system_map.py` and `test_dashboard_layout.py` count the new record `Phone channel` (*Map
changes*); `test_rich_output_guard.py` lists `ntfy server-script`, whose output is redirected into
a shell file and must be byte for byte. `dashboard ntfy enroll:topic` is exempt from completion:
a topic is a free name on the human's server.

- AC1: `test_dashboard_ntfy.py::test_without_an_enrollment_nothing_is_sent_and_status_says_so`,
  `::test_status_shows_the_channel`
- AC2: `::test_an_address_outside_the_tailnet_is_refused`,
  `::test_a_bad_topic_or_no_systemd_creds_exits_2`, `::test_a_failed_check_exits_1_and_changes_nothing`
- AC3: `::test_enroll_stores_the_encrypted_key_and_prints_the_phone_steps`,
  `::test_a_failed_check_exits_1_and_changes_nothing`, `::test_status_shows_the_channel`,
  `test_dashboard_ntfy_script.py::test_first_run_then_reruns`,
  `::test_the_key_goes_to_the_terminal_only`, `::test_the_databases_are_closed_to_other_users`
- AC4: `test_dashboard_ntfy.py::test_a_key_that_cannot_be_decrypted_sends_nothing`,
  `::test_status_reports_each_problem_with_its_fix`
- AC5: `test_dashboard_ntfy_script.py::test_first_run_then_reruns`,
  `::test_an_exposed_or_open_server_is_stopped`,
  `test_dashboard_ntfy_e2e.py::test_script_enrollment_permissions_and_a_watcher_pass`
- AC6: `test_dashboard_ntfy_e2e.py::test_script_enrollment_permissions_and_a_watcher_pass`
- AC7: `test_dashboard_ntfy.py::test_hold_grouping_priority_repeat_and_click_with_web_push_off`,
  `::test_a_failed_send_is_not_marked_sent_and_is_retried`,
  `::test_an_unreachable_server_is_an_error_and_is_retried`
- AC8: `::test_hold_grouping_priority_repeat_and_click_with_web_push_off`,
  `::test_stuck_alone_has_the_stuck_title_and_priority_5`
- AC9: `::test_click_and_message_cap`, `::test_no_click_without_a_listening_tailnet_listener`,
  all of `test_dashboard_ntfy_page.py`
- AC10: `test_dashboard_ntfy.py::test_the_test_command`,
  `::test_phone_prints_the_address_and_topic_and_no_password`, `::test_remove`,
  `::test_status_shows_the_channel`, `::test_status_reports_each_problem_with_its_fix`
- AC11: all of `test_dashboard_ntfy_docs.py`

### As shipped

- **The server keeps the key in plain text.** ntfy stores every access key that way in its user
  database (seen with 2.40.0); passwords are hashed. "No key or password on disk in plain text"
  holds for what nw and its script write. The guide says who can read the database.
- The script lets ntfy ask for the phone's password, so the script never holds it. `nw`'s random
  password goes to ntfy on standard input.
- The script keeps the `auth-file` and `cache-file` of the `server.yml` it replaces, so users
  survive. `--new-key` removes and re-creates the user `nw`, which keeps keys out of arguments.
  `NW_NTFY_ROOT` and `NW_NTFY_PORT` exist for tests.
- Because of that, the script closes ntfy's databases to other users of the server: the drop-in
  sets `UMask=0077`, existing database files lose world access, and a directory the script
  creates for them is 0750.
- A request without a login is probed with an impossible priority: ntfy refuses it or rejects it,
  and delivers nothing. `status` asks `<topic>/auth` whether the key is still known.
- A message is cut at 4000 bytes and sent as unescaped JSON (ntfy refuses a longer one).
- `click` uses the `tailnet` item of `server.json`; a single undecided-park stuck item also opens
  its campaign.
- `#/q/<id>`: a restored or held snapshot that lacks the question waits for the next one. A
  preview with nothing on the page to stand by is centered in the window.
- The picture below adds the server script, and shows that enrollment reaches the server through
  the message sender.

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: Your own notification server can tell your phone what waits
    inside: Dashboard
    parts:
      - {name: Waiting watcher, mark: changed, says: "Also tells ntfy, once a server is enrolled", file: watch.py}
      - {name: Message sender, mark: new, says: "Writes the message and its link", file: ntfy.py}
      - {name: Enrollment command, mark: new, says: "Checks the server and locks away the key", file: ntfy_enroll.py}
      - {name: Server script, mark: new, says: "You run it on the server; nw never does", file: ntfy_server_setup.sh}
      - {name: Dashboard page, mark: changed, says: "A link can open one question", file: static/app.js}
      - {name: Notification server, says: "Your ntfy, on another computer"}
      - {name: Your phone}
    links:
      - [Waiting watcher, Message sender, asks to send]
      - [Enrollment command, Message sender, checks through]
      - [Message sender, Notification server, publishes]
      - [Server script, Notification server, sets up]
      - [Your phone, Notification server, listens to]
      - [Your phone, Dashboard page, tap opens]
```

## Rollout / migration

1. Nothing changes until the human enrolls. No data migration.
2. The dashboard restarts itself on the new code.
3. The human re-runs the new script on their server (it replaces the `nw` password and shows a
   key), then `nw dashboard ntfy enroll`. `nw dashboard ntfy test` shows whether delivery works,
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
