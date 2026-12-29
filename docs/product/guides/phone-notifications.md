# Phone notifications

Get told on your Android phone when nightwright waits for you, through your own
[ntfy](https://docs.ntfy.sh/) server.

## What you get and what it needs

A notification when a question waits for your answer (priority 4, high) or work is stuck
(priority 5, max). It names what waits: each question's first line, a parked item, or what is
stuck. A tap opens it on the nightwright dashboard. A reminder follows while it keeps waiting.
A safe question with at most three options can also be [answered from the
notification](#answering-with-a-button).

You need:

- **A server computer**: Linux with systemd, sudo, and ntfy installed
  ([install instructions](https://docs.ntfy.sh/install/)). It should be on when you want to be
  told.
- **nw's computer**: where the dashboard service runs (`nw dashboard install`), with systemd 256
  or newer. Only a running dashboard sends.
- **An Android phone**.
- **Tailscale** on all three, in the same tailnet. Nothing is exposed to the internet and no
  message goes through `ntfy.sh`.

nw never holds a password. Its one secret is a **send-only key** (`tk_...`), kept encrypted.

## Step 1: the server

On nw's computer, print the setup script and copy it to the server:

```bash
nw dashboard ntfy server-script > nw-ntfy-server.sh
scp nw-ntfy-server.sh you@your-server:
```

On the server, read it, then run it in a terminal:

```bash
sudo bash nw-ntfy-server.sh
```

It installs and connects Tailscale if needed, keeps your old `server.yml` once as
`server.yml.before-nw`, makes ntfy listen on the server's tailnet address only (port 2586) with
no anonymous access, keeps ntfy's databases closed to other users of that computer, opens that
port in firewalld if it is running, and creates two users: `nw`
(may only send) and `phone` (may only read). It asks you to choose the phone's password. It ends
like this, showing the key once:

```text
The server is ready.
  address  http://100.64.0.1:2586
  topic    nw-alerts
Next, on nw's computer:  nw dashboard ntfy enroll http://100.64.0.1:2586

nw's key, shown this once (type or paste it into enroll, keep it nowhere else):

    tk_xxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

Running it again is safe: it keeps the phone's password and the key.

## Step 2: nw's computer

```bash
nw dashboard ntfy enroll http://100.64.0.1:2586
```

Use the address the script printed (an IP address, not a host name, so that the key can only go
there). Add `--topic NAME` only if your topic is not `nw-alerts`. It checks that the server
answers and refuses requests without a login, asks for the key (hidden), checks that the key
cannot read, sends a test message, and stores the key encrypted for this computer:

```text
The key the server script showed (tk_...):
Enrolled with http://100.64.0.1:2586, topic nw-alerts; the key is encrypted (host+tpm2). A test message was sent.
```

Then clear the server's terminal (`clear`, and its scrollback) so the key does not stay on the
screen.

## Step 3: the phone

`enroll` prints these steps with your address; `nw dashboard ntfy phone` prints them again.

1. Connect Tailscale.
2. Install the ntfy app.
3. In its settings, under "Manage users", add the server's address with user `phone` and the
   password you chose.
4. Subscribe to the topic `nw-alerts` with "use another server" and the same address.
5. In the settings, choose WebSockets as the connection protocol.
6. Allow notifications and unrestricted battery use. Turning on Tailscale's always-on VPN keeps
   the phone reachable.
7. On nw's computer, run:

```bash
nw dashboard ntfy test
```

```text
HTTP 200
```

The notification arrives within seconds. `nw dashboard status` shows the channel: the server,
what the key is bound to, whether the server answers, and the last send.

## The story of your time away

When nobody has visited the dashboard for 8 hours and at least three items have finished since, nw
has the story of that time written while you are still away. It then sends one notification titled
`nightwright: while you were away` (priority 3, below a waiting question). It comes once per time
away. It needs the `ntfy` channel set up below; browser and desktop notifications never carry it.

It has one line per project, `<project>: <sentence>`: the opening sentence of that project's story.
A project with one finished item, or whose story could not be written, shows what its latest item
changed (or its title). When no project has a story, nothing is sent. With more than ten projects
the rest are counted (`and 2 more`). A tap opens the project's story page when there is one line,
else the dashboard's main page. It has no link when the dashboard does not listen on its tailnet
address.

A visit of your browser to the dashboard starts the wait again, and so does answering a question
from the phone: that counts as a visit. When you come back, the dashboard shows the story that was
already written.

Writing the story calls a model and can cost up to the story's daily limit
(`agentic.story.daily_usd`, 2 dollars by default).

Change the wait with `agentic.story.phone_after_hours`; `0` turns
this notification off. A wait shorter than `agentic.story.min_away_hours` (2) counts as that many
hours, and the number of items is `agentic.story.min_items` (3).

## Answering with a button

A question that is safe to answer from the phone comes as a notification of its own, with the
whole question, its options, the recommendation and one button per option. One tap chooses that
option, as your answer. A tap on the notification itself still opens the dashboard. The phone
must be connected to Tailscale.

A question gets buttons only when all of this holds:

- its topic is `recovery`, `judgment`, `scope`, `product` or `manual_ac`. A question about
  `security`, spending, pushing or merging, your checkout or your settings never does, nor does
  one without a topic or a cost question;
- it has one to three options, and none of them waives a finding or attests a criterion;
- the whole question (up to 1500 characters) and every option (up to 300) fit in the message:
  nothing is cut in a message with buttons;
- its campaign has parked (until then the question comes without buttons, and again with them),
  and the dashboard listens on its tailnet address.

At most five such notifications are sent at a time; the others follow. There is nothing to type:
a note, your own words or a waiver need the dashboard page or the CLI. A button also cannot
reverse an answer that was applied automatically.

**It worked:** the ntfy app marks the button as done and removes the notification, and a second
message says `Recorded: ESC-0012, 2. ...`. `nw escalations show ESC-0012` says
`answered from: ntfy` with your login and the phone's name.

**It did not work:** the app marks the button as failed and the notification stays. A message
`Not recorded: ESC-0012 ...` says why: the question was already answered, was withdrawn or
changed, or the button is over 24 hours old. If the app shows a failure and no message follows,
the phone probably could not reach nw's computer: check Tailscale, or tap the notification and
answer on the dashboard. A reminder carries new buttons.

What protects the buttons:

- Each button holds a random code that works once, for one question and one option, for at most
  24 hours. nw keeps only a fingerprint of it. The code can do nothing but pick that option.
- The tap goes from the phone straight to nw over Tailscale and passes the same device check as
  the dashboard. A device of another login, or a tagged node, is refused even with a valid code,
  and so is a web page in a browser.
- Another device logged in as you passes that check. With a code it could answer that one
  question, which it can already do on the dashboard page.
- Someone who stole the phone's ntfy password or the server's database gets codes that are of no
  use without such a device.
- Someone with the send key could show you a false notification, but its buttons hold no code nw
  knows, so nothing is recorded.
- Someone who controls the ntfy computer, while it is logged in to your tailnet as you, could tap
  the codes it stores; it could already use the dashboard page. The same holds for a program
  running as you on nw's computer, which can answer with the CLI.
- Nothing passes through a public server.

Anyone who holds your unlocked phone, or sees the buttons on its lock screen, can press them.
Hide the content of ntfy notifications on the lock screen (Android's notification settings,
"Sensitive content" or "Notifications on lock screen").

**If the phone is lost**, follow [A lost or replaced phone](#a-lost-or-replaced-phone): remove
the device in Tailscale first (it stops its taps within a minute), then change the phone's
password with `--new-phone-password`. To end every button at once, run
`nw dashboard ntfy remove`, which also turns the notifications off.

## A second phone

Connect it to Tailscale and follow step 3 with the same user `phone` and password. Nothing
changes on the server or on nw's computer.

## A lost or replaced phone

1. In the Tailscale admin console, remove the lost device. It can then no longer reach the server,
   and within a minute its buttons no longer answer anything.
2. On the server, change the phone's password:

```bash
sudo bash nw-ntfy-server.sh --new-phone-password
```

3. Enter the new password on the phones you still use (step 3).

## A new key, or a new nw computer

To cancel every key of `nw` and get a new one (the key may have leaked, or you no longer have it),
run on the server:

```bash
sudo bash nw-ntfy-server.sh --new-key
```

Then enroll again with `nw dashboard ntfy enroll http://100.64.0.1:2586`.

The stored key does not work on another computer. When nw's computer is replaced, reinstalled or
its TPM is cleared, make a new key as above and enroll again.

## Updating ntfy

Update ntfy on the server the way you installed it (your package manager), then
`sudo systemctl restart ntfy` and `nw dashboard ntfy test`. To get a newer version of the setup,
print the script again with the newer nw and run it.

## Removing everything

On nw's computer:

```bash
nw dashboard ntfy remove
```

It asks first (`--yes` skips the question) and deletes the stored key. The key stays valid on the
server until you cancel it there:

```bash
sudo ntfy token list nw
sudo ntfy token remove nw tk_the_key_listed
```

To undo the server too: `sudo ntfy user remove nw` and `sudo ntfy user remove phone`, restore
`/etc/ntfy/server.yml.before-nw` as `/etc/ntfy/server.yml`, delete
`/etc/systemd/system/ntfy.service.d/nightwright.conf`, remove the firewalld rich rule for port
2586 if there is one, and `sudo systemctl daemon-reload && sudo systemctl restart ntfy`. On the
phone, remove the subscription and the user.

## What is stored where, and who could read it

| Where | What | Who can read it |
|---|---|---|
| nw's computer, `<data_dir>/agentic/dashboard/ntfy/key.cred` | the key, encrypted by `systemd-creds` | only your user on that computer can decrypt it |
| nw's computer, same folder | the server address, topic, last send and error | your user |
| nw's computer, same folder, `codes.json` | a fingerprint of each button's code, with its question and option | your user |
| the running dashboard | the key, in memory only | your user and root |
| the server, ntfy's user database | password hashes, and the key **in plain text** (ntfy stores every access key that way) | root and the ntfy service |
| the server, ntfy's message cache | sent messages, for 12 hours by default | root and the ntfy service |
| the phone, the ntfy app | the phone's password and received messages | whoever can unlock the phone |

The key is bound to the computer (`host+tpm2`, or `host` without a TPM), so a copy of the file is
useless elsewhere. It does not protect against someone who already runs programs as your user on
nw's computer.

- **With the key** and a device in your tailnet, someone could send notifications to your phone,
  including false ones with a link. They could not read anything.
- **With the phone's password** and a device in your tailnet, someone could read the messages the
  server still holds and new ones. They could not send.

The tailnet encrypts the traffic; ntfy itself runs without TLS.

## When something is wrong

`nw dashboard status` reports these:

| It says | What to do |
|---|---|
| the ntfy server does not answer | Check that the server computer is on, that ntfy runs there (`systemctl status ntfy`) and that Tailscale is connected on both computers. Messages are retried. |
| the ntfy server refuses the key | The key was cancelled or the users changed. Run the script with `--new-key` on the server, then enroll again. |
| the stored key cannot be decrypted on this computer | The file came from another computer, or the computer's TPM or secret changed. Enroll again (make a new key first if you no longer have it). |
| the ntfy server accepts messages without a login | Someone changed the server's access rules. Run the script on the server again; if it still fails, look at `sudo ntfy access`. |

Other problems:

- **`enroll` says `systemd-creds` cannot keep a key encrypted here**: this computer's systemd is
  too old or has no credential service. nw does not store the key unencrypted.
- **`test` prints `HTTP 200` but the phone shows nothing**: check that Tailscale is connected on
  the phone, the subscription uses the same address and topic, notifications are allowed and the
  battery is unrestricted.
- **The tap opens nothing**: the phone must reach the dashboard's tailnet address
  (`nw dashboard status`).
