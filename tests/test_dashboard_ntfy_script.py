"""SPEC-0848: the server script, run with stand-ins for `ntfy`, `tailscale`, `systemctl`,
`firewall-cmd`, `ss`, `curl` and `id`."""
import json
import shutil
import subprocess

import pytest

from ntfy_support import SCRIPT, run_script, stand_in

pytestmark = pytest.mark.integration

IP = "100.64.0.7"
PW, PW2 = "typed-phone-pw", "second-phone-pw"

NTFY = r"""
import json, termios
state_path = os.environ["STATE"]
s = json.load(open(state_path))
s["calls"].append({"argv": args, "env": dict(os.environ)})
cmd, rest = args[0], args[3:]
if os.environ.get("BREAK") == " ".join([cmd, rest[0]]):
    sys.exit("broken on purpose")
assert args[1] == "--config"
def read():
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    old = termios.tcgetattr(0)
    new = termios.tcgetattr(0)
    new[3] &= ~termios.ECHO
    termios.tcsetattr(0, termios.TCSANOW, new)
    try:
        return sys.stdin.readline().rstrip("\n")
    finally:
        termios.tcsetattr(0, termios.TCSANOW, old)
def password():
    out = []
    for prompt in ("password: ", "confirm: "):
        sys.stderr.write(prompt); sys.stderr.flush()
        out.append(read())
    assert out[0] == out[1] and out[0], out
    return out[0]
if cmd == "user" and rest[0] == "list":
    for u in s["users"]:
        sys.stderr.write(f"user {u} (role: user, tier: none)\n")
elif cmd == "user" and rest[0] in ("add", "change-pass"):
    assert (rest[1] in s["users"]) == (rest[0] == "change-pass"), rest
    s["users"][rest[1]] = password()
elif cmd == "user" and rest[0] == "remove":
    del s["users"][rest[1]]
    if rest[1] == "nw":
        s["tokens"] = []
elif cmd == "access":
    if rest[0] == "--reset":
        s["access"].pop(rest[1], None)
    else:
        s["access"][rest[0]] = [rest[1], rest[2]]
elif cmd == "token" and rest[0] == "list":
    sys.stderr.write("".join(f"- {t}, never expires\n" for t in s["tokens"]))
elif cmd == "token" and rest[0] == "add" and os.environ.get("NO_KEY") != "1":
    s["made"] += 1
    s["tokens"].append(f"tk_madekey{s['made']}abcdefghijklmnop")
    sys.stderr.write(f"token {s['tokens'][-1]} created for user nw, never expires\n")
json.dump(s, open(state_path, "w"))
"""

LOG = 'open(os.environ["LOG"], "a").write(os.path.basename(sys.argv[0]) + " " + " ".join(args) + "\\n")'


class Server:
    def __init__(self, tmp_path):
        self.root = tmp_path / "root"
        self.bin = tmp_path / "bin"
        self.state = tmp_path / "state.json"
        self.log = tmp_path / "log"
        self.state.write_text(json.dumps(
            {"calls": [], "users": {}, "access": {}, "tokens": [], "made": 0}))
        self.log.write_text("")
        stand_in(self.bin, "ntfy", NTFY)
        # ntfy starting: it creates its databases, readable by all as under a plain umask
        stand_in(self.bin, "systemctl", LOG + """
if args == ["restart", "ntfy"]:
    conf = os.environ["NW_NTFY_ROOT"] + "/etc/ntfy/server.yml"
    for line in open(conf):
        if line.startswith(("auth-file:", "cache-file:")):
            path = line.split('"')[1]
            if not os.path.exists(path):
                os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o644))
                os.chmod(path, 0o644)""")
        stand_in(self.bin, "firewall-cmd", LOG)
        stand_in(self.bin, "tailscale", LOG + f"""
up = os.environ["LOG"] + ".up"
if args[:1] == ["up"]: open(up, "w").close()
state = os.environ.get("TS", "connected")
if args == ["ip", "-4"] and (state == "connected" or (state == "off" and os.path.exists(up))):
    print("{IP}")""")
        stand_in(self.bin, "id", """
if args == ["-u"]: print(os.environ.get("UID_SEEN", "0"))
elif not os.environ.get("NTFY_USER"): sys.exit(1)""")
        stand_in(self.bin, "ss", f"""
line = 'LISTEN 0 4096 {{}} 0.0.0.0:* users:(("ntfy",pid=1,fd=3))'
for address in os.environ.get("LISTENS", "{IP}:2586").split():
    print(line.format(address))
print('LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=2,fd=3))')""")
        stand_in(self.bin, "curl", LOG + """
if "-w" in args: print(os.environ.get("ANON", "403"), end="")
elif args[-1].endswith("install.sh"): print("cp " + os.environ["TAILSCALE"] + ".new " + os.environ["TAILSCALE"])
elif os.environ.get("HEALTH") == "down": sys.exit(7)""")
        stand_in(self.bin, "sleep", "pass")
        stand_in(self.bin, "chown", LOG)
        # only these real programs: a stand-in taken away is really missing
        tools = tmp_path / "tools"
        tools.mkdir()
        for name in ("bash", "sh", "sed", "awk", "grep", "head", "base64", "dirname", "cp",
                     "mkdir", "chmod", "seq", "cat", "tail"):
            (tools / name).symlink_to(shutil.which(name))
        self.env = {"TAILSCALE": str(self.bin / "tailscale"), "PATH": f"{self.bin}:{tools}", "STATE": str(self.state),
                    "LOG": str(self.log), "NW_NTFY_ROOT": str(self.root),
                    "NTFY_PASSWORD": "from-the-caller"}

    def run(self, *args, answers=(), **kw):
        env = {**self.env, **{k: v for k, v in kw.items() if k.isupper()}}
        return run_script(env, *args, answers=answers,
                          **{k: v for k, v in kw.items() if not k.isupper()})

    @property
    def s(self):
        return json.loads(self.state.read_text())

    @property
    def commands(self):
        return self.log.read_text().splitlines()

    @property
    def conf(self):
        return self.root / "etc/ntfy/server.yml"


def settings(path):
    return dict(line.split(": ", 1) for line in path.read_text().splitlines()
                if line and not line.startswith("#"))


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path)


def test_the_script_parses():
    assert subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True).returncode == 0


def test_first_run_then_reruns(server):
    old = ('listen-http: ":80"\nupstream-base-url: "https://ntfy.sh"\n'
           f'auth-file: "{server.root}/own/users.db"  # mine\n')
    server.conf.parent.mkdir(parents=True)
    server.conf.write_text(old)
    code, out = server.run(answers=[PW, PW])
    assert code == 0, out
    conf = settings(server.conf)
    assert conf == {
        "base-url": f'"http://{IP}:2586"', "listen-http": f'"{IP}:2586"',
        "auth-file": f'"{server.root}/own/users.db"', "auth-default-access": '"deny-all"',
        "cache-file": f'"{server.root}/var/cache/ntfy/cache.db"', "enable-signup": "false",
        "web-root": '"disable"'}
    backup = server.conf.with_name("server.yml.before-nw")
    assert backup.read_text() == old
    dropin = server.root / "etc/systemd/system/ntfy.service.d/nightwright.conf"
    assert "Restart=always" in dropin.read_text()
    assert "StartLimitIntervalSec=0" in dropin.read_text()
    for cmd in ("systemctl daemon-reload", "systemctl enable ntfy", "systemctl restart ntfy",
                "firewall-cmd --reload"):
        assert cmd in server.commands
    rule, = [c for c in server.commands if "add-rich-rule" in c]
    assert f'destination address="{IP}/32" port port="2586"' in rule
    assert "systemctl stop ntfy" not in server.commands
    assert not any(c.startswith("tailscale up") for c in server.commands)

    s = server.s
    assert s["users"]["phone"] == PW and len(s["users"]["nw"]) >= 32
    assert s["access"] == {"nw": ["nw-alerts", "write-only"],
                           "phone": ["nw-alerts", "read-only"]}
    key, = s["tokens"]
    assert out.count(key) == 1 and f"address  http://{IP}:2586" in out
    assert f"nw dashboard ntfy enroll http://{IP}:2586" in out
    assert PW not in out and s["users"]["nw"] not in out
    for call in s["calls"]:                          # no password in arguments or environment
        for secret in (PW, s["users"]["nw"], "from-the-caller", key):
            assert secret not in " ".join(call["argv"])
            assert not any(secret in v for v in call["env"].values())
    for path in server.root.rglob("*"):
        if path.is_file():
            assert not any(x.encode() in path.read_bytes() for x in (PW, key, s["users"]["nw"]))

    code, out = server.run()                         # keeps the phone's password and the key
    assert code == 0, out
    again = server.s
    assert again["users"]["phone"] == PW and again["tokens"] == [key]
    assert again["users"]["nw"] != s["users"]["nw"]  # nw's password is replaced
    assert "tk_" not in out and "--new-key" in out and "password: " not in out
    assert backup.read_text() == old                 # kept once

    code, out = server.run("--new-key")
    assert code == 0, out
    new, = server.s["tokens"]
    assert new != key and out.count(new) == 1 and server.s["users"]["phone"] == PW
    assert not any(key in " ".join(c["argv"]) for c in server.s["calls"])

    code, out = server.run("--new-phone-password", answers=[PW2, PW2])
    assert code == 0, out
    assert server.s["users"]["phone"] == PW2 and server.s["tokens"] == [new]
    assert PW2 not in out


def test_the_key_goes_to_the_terminal_only(server, tmp_path):
    out_file = tmp_path / "stdout"
    code, terminal = server.run(answers=[PW, PW], stdout=out_file)
    assert code == 0, terminal
    key, = server.s["tokens"]
    assert key in terminal and key not in out_file.read_text()
    assert "The server is ready." in out_file.read_text()


@pytest.mark.parametrize("env,says", [
    ({"LISTENS": f"0.0.0.0:2586"}, "also listens on 0.0.0.0:2586"),
    ({"LISTENS": f"{IP}:2586 [::]:443"}, "also listens on [::]:443"),
    ({"LISTENS": ""}, "cannot see where ntfy listens"),
    ({"ANON": "400"}, "does not refuse a message without a login (HTTP 400)"),
    ({"ANON": "200"}, "does not refuse a message without a login (HTTP 200)")])
def test_an_exposed_or_open_server_is_stopped(server, env, says):
    code, out = server.run(**env)
    assert code == 1 and says in out, out
    assert server.commands[-1] == "systemctl stop ntfy"
    assert server.s["users"] == {} and server.s["tokens"] == []


@pytest.mark.parametrize("args,env,code,says", [
    ((), {"UID_SEEN": "1000"}, 1, "sudo"),
    (("--what",), {}, 2, "usage:")])
def test_refusals_change_nothing(server, args, env, code, says):
    got, out = server.run(*args, **env)
    assert got == code and says in out, out
    assert server.commands == [] and not server.root.exists()


def test_without_a_terminal_it_refuses(server):
    r = subprocess.run(["/bin/bash", str(SCRIPT)], env=server.env, capture_output=True,
                       text=True, stdin=subprocess.DEVNULL, start_new_session=True)
    assert r.returncode == 1 and "needs a terminal" in r.stderr
    assert server.commands == [] and not server.root.exists()


@pytest.mark.parametrize("tool,says", [
    ("ntfy", "https://docs.ntfy.sh/install/"), ("systemctl", "systemd"), ("curl", "curl"),
    ("ss", "iproute2")])
def test_a_missing_program_is_named_and_nothing_changes(server, tool, says):
    (server.bin / tool).unlink()
    code, out = server.run()
    assert code == 1 and says in out, out
    assert not server.root.exists()


def test_tailscale_is_installed_when_missing_and_connected(server):
    (server.bin / "tailscale").rename(server.bin / "tailscale.new")
    code, out = server.run(answers=[PW, PW], TS="off")
    assert code == 0, out
    assert "curl -fsSL https://tailscale.com/install.sh" in server.commands
    assert "tailscale up --accept-dns=false" in server.commands


def test_no_tailnet_address_stops_before_any_change(server):
    code, out = server.run(TS="never")
    assert code == 1 and "no IPv4 address" in out, out
    assert not server.root.exists()


def test_new_directories_are_ntfys_and_firewalld_off_is_left_alone(server):
    stand_in(server.bin, "firewall-cmd", "sys.exit(1)")
    code, out = server.run(answers=[PW, PW], NTFY_USER="1")
    assert code == 0, out
    assert f"chown ntfy:ntfy {server.root}/var/lib/ntfy" in server.commands
    assert f"chown ntfy:ntfy {server.root}/var/cache/ntfy" in server.commands


@pytest.mark.parametrize("env,says", [
    ({"HEALTH": "down"}, "ntfy does not answer"),
    ({"BREAK": "user add"}, "could not set up the user nw: broken on purpose"),
    ({"NO_KEY": "1"}, "ntfy made no key")])
def test_a_failing_step_ends_the_script(server, env, says):
    code, out = server.run(answers=[PW, PW], **env)
    assert code == 1 and says in out, out
    assert "The server is ready." not in out


def mode(path):
    return path.stat().st_mode & 0o777


def test_the_databases_are_closed_to_other_users(server):
    code, out = server.run(answers=[PW, PW])
    assert code == 0, out
    lib, cache = server.root / "var/lib/ntfy", server.root / "var/cache/ntfy"
    assert mode(lib) == 0o750 and mode(cache) == 0o750          # made by the script
    assert mode(lib / "user.db") == 0o640 and mode(cache / "cache.db") == 0o640
    dropin = server.root / "etc/systemd/system/ntfy.service.d/nightwright.conf"
    assert "UMask=0077" in dropin.read_text().split("[Service]")[1].splitlines()

    lib.chmod(0o755)                                            # a package's own directory
    parts = [d / f"{name}{suffix}" for d, name in ((lib, "user.db"), (cache, "cache.db"))
             for suffix in ("", "-wal", "-shm", "-journal")]
    for part in parts:
        part.touch()
        part.chmod(0o666)
    code, out = server.run()
    assert code == 0, out
    assert [mode(p) for p in parts] == [0o660] * len(parts)     # owner and group keep theirs
    assert mode(lib) == 0o755                                   # not the script's to change
