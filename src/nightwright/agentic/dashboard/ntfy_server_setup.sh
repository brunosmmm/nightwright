#!/usr/bin/env bash
# nightwright (SPEC-0848): sets up this computer's ntfy server for phone notifications.
# Read it, then run it on the server computer:  sudo bash nw-ntfy-server.sh
#   --new-key              cancel nw's keys and show a new one
#   --new-phone-password   ask for the phone's password again
# Passwords are never kept, never shown and never passed as arguments or in the environment.
# A key is shown once, on this terminal only.
set -euo pipefail
unset NTFY_PASSWORD NTFY_PASSWORD_HASH NTFY_USERNAME
umask 022

topic=nw-alerts
port="${NW_NTFY_PORT:-2586}"           # NW_NTFY_PORT and NW_NTFY_ROOT are for tests
prefix="${NW_NTFY_ROOT:-}"
conf="$prefix/etc/ntfy/server.yml"
dropin="$prefix/etc/systemd/system/ntfy.service.d/nightwright.conf"

say() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
stop_and_die() { systemctl stop ntfy || true; die "$* (ntfy was stopped)"; }

new_key=0
new_phone_password=0
for arg in "$@"; do
  case "$arg" in
    --new-key) new_key=1 ;;
    --new-phone-password) new_phone_password=1 ;;
    *) printf 'usage: sudo bash %s [--new-key] [--new-phone-password]\n' "$0" >&2; exit 2 ;;
  esac
done

[ "$(id -u)" = 0 ] || die "run this with sudo"
{ : </dev/tty; } 2>/dev/null || die "this needs a terminal (it asks for a password and shows a key)"
command -v systemctl >/dev/null || die "this needs Linux with systemd"
command -v curl >/dev/null || die "install curl first"
command -v ss >/dev/null || die "install iproute2 (the ss command) first"
command -v ntfy >/dev/null || die "ntfy is not installed. Install it, then run this again: https://docs.ntfy.sh/install/"

if ! command -v tailscale >/dev/null; then
  say "Installing Tailscale"
  curl -fsSL https://tailscale.com/install.sh | sh
fi
ip="$(tailscale ip -4 2>/dev/null | head -n 1 || true)"
if [ -z "$ip" ]; then
  say "Connecting Tailscale (follow the link it prints)"
  tailscale up --accept-dns=false
  ip="$(tailscale ip -4 | head -n 1 || true)"
fi
[ -n "$ip" ] || die "Tailscale has no IPv4 address"
url="http://$ip:$port"

# the value of a `key: value` line in the server.yml that is there now (its users stay)
setting() {
  [ -f "$conf" ] || return 0
  sed -n "s/^$1:[[:space:]]*//p" "$conf" | tail -n 1 | sed "s/[[:space:]]*#.*//; s/^[\"']//; s/[\"']\$//"
}
auth_file="$(setting auth-file)"
auth_file="${auth_file:-$prefix/var/lib/ntfy/user.db}"
cache_file="$(setting cache-file)"
cache_file="${cache_file:-$prefix/var/cache/ntfy/cache.db}"

mkdir -p "$(dirname "$conf")" "$(dirname "$dropin")"
if [ -f "$conf" ] && [ ! -f "$conf.before-nw" ]; then
  cp -p "$conf" "$conf.before-nw"
  say "Kept the old config as $conf.before-nw"
fi
for dir in "$(dirname "$auth_file")" "$(dirname "$cache_file")"; do
  if [ ! -d "$dir" ]; then
    mkdir -p "$dir"
    chmod 0750 "$dir"
    if id ntfy >/dev/null 2>&1; then chown ntfy:ntfy "$dir"; fi
  fi
done

cat >"$conf" <<CONF
# Written by nightwright's ntfy server script (SPEC-0848). The file before it: server.yml.before-nw
base-url: "$url"
listen-http: "$ip:$port"
auth-file: "$auth_file"
auth-default-access: "deny-all"
cache-file: "$cache_file"
enable-signup: false
web-root: "disable"
CONF
chmod 0644 "$conf"

# after a boot ntfy keeps trying until Tailscale has given this computer its address;
# what it creates (its databases hold the key and the messages) is for itself only
cat >"$dropin" <<'UNIT'
[Unit]
StartLimitIntervalSec=0

[Service]
Restart=always
RestartSec=10
UMask=0077
UNIT
chmod 0644 "$dropin"

systemctl daemon-reload
systemctl enable ntfy
systemctl restart ntfy

if command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
  firewall-cmd --permanent --add-rich-rule="rule family=\"ipv4\" destination address=\"$ip/32\" port port=\"$port\" protocol=\"tcp\" accept"
  firewall-cmd --reload
fi

healthy=0
for _ in $(seq 30); do
  if curl -fsS --noproxy '*' --max-time 3 "$url/v1/health" >/dev/null 2>&1; then healthy=1; break; fi
  sleep 1
done
[ "$healthy" = 1 ] || stop_and_die "ntfy does not answer on $url; see: journalctl -u ntfy"

# ntfy keeps keys in plain text: databases that were there before are closed to other users
for file in "$auth_file" "$cache_file"; do
  for part in "$file" "$file-wal" "$file-shm" "$file-journal"; do
    [ ! -e "$part" ] || chmod o-rwx "$part" || stop_and_die "cannot close $part to other users"
  done
done

addresses="$(ss -Hltnp | awk '/"ntfy"/ {print $4}')"
[ -n "$addresses" ] || stop_and_die "cannot see where ntfy listens"
for address in $addresses; do
  [ "$address" = "$ip:$port" ] || stop_and_die "ntfy also listens on $address, not only on $ip:$port"
done
# an impossible priority: 401 or 403 means refused before anything is read; nothing is delivered
code="$(curl -s --noproxy '*' --max-time 5 -o /dev/null -w '%{http_code}' -X POST -H 'X-Priority: 9' "$url/$topic" || true)"
case "$code" in
  401 | 403) ;;
  *) stop_and_die "ntfy does not refuse a message without a login (HTTP $code); look at: sudo ntfy access" ;;
esac

# the list is read first: `grep -q` closing a pipe early would fail under pipefail
has_user() {
  local users
  users="$(ntfy user --config "$conf" list 2>&1)"
  grep -q "^user $1 (" <<<"$users"
}

# nw signs in with a key only: its password is random, and nobody ever sees it
set_nw_password() {
  local password said
  password="$(head -c 32 /dev/urandom | base64)"
  # ntfy prints its prompts even for a piped password: show them only if it fails
  said="$(printf '%s\n%s\n' "$password" "$password" | ntfy user --config "$conf" "$1" nw 2>&1)" ||
    die "could not set up the user nw: $said"
}
if [ "$new_key" = 1 ] && has_user nw; then
  ntfy user --config "$conf" remove nw      # its keys go with it
fi
if has_user nw; then set_nw_password change-pass; else set_nw_password add; fi
ntfy access --config "$conf" --reset nw
ntfy access --config "$conf" nw "$topic" write-only

if ! has_user phone; then
  say "Choose the password for the phone (you will type it into the ntfy app):"
  ntfy user --config "$conf" add phone </dev/tty
elif [ "$new_phone_password" = 1 ]; then
  say "Choose a new password for the phone:"
  ntfy user --config "$conf" change-pass phone </dev/tty
fi
ntfy access --config "$conf" --reset phone
ntfy access --config "$conf" phone "$topic" read-only

key=""
listed="$(ntfy token --config "$conf" list nw 2>&1)"
if ! grep -q 'tk_' <<<"$listed"; then
  made="$(ntfy token --config "$conf" add nw 2>&1)"
  key="$(grep -o 'tk_[A-Za-z0-9]*' <<<"$made" | head -n 1 || true)"
  [ -n "$key" ] || die "ntfy made no key"
fi

say ""
say "The server is ready."
say "  address  $url"
say "  topic    $topic"
say "Next, on nw's computer:  nw dashboard ntfy enroll $url"
if [ -n "$key" ]; then
  printf '\nnw'\''s key, shown this once (type or paste it into enroll, keep it nowhere else):\n\n    %s\n\n' "$key" >/dev/tty
else
  say "nw already has a key; it is kept. To cancel it and get a new one: --new-key"
fi
