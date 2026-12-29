"""SPEC-0975: a headless Chromium driven over `--remote-debugging-pipe` (the DevTools protocol on
file descriptors 3 and 4, NUL-ended JSON), with the standard library only. It adds an init script,
evaluates expressions and sends trusted input. Not a test module."""
import json
import os
import select
import subprocess
import sys
import time

from waits import WAIT_S, until

# puts the two pipe ends on 3 and 4, where Chromium looks for them, and becomes Chromium
_LAUNCH = ("import fcntl, os, sys\n"
           "r, w = (fcntl.fcntl(int(n), fcntl.F_DUPFD, 10) for n in sys.argv[1:3])\n"
           "os.dup2(r, 3); os.dup2(w, 4)\n"
           "os.execv(sys.argv[3], sys.argv[3:])\n")


class Browser:
    """One page of one Chromium; use it as a context manager."""

    def __init__(self, binary, profile, url, init="", size=(1440, 900)):
        to_child, self._write = os.pipe()
        self._read, from_child = os.pipe()
        self._process = subprocess.Popen(
            [sys.executable, "-c", _LAUNCH, str(to_child), str(from_child), binary, "--headless",
             "--no-sandbox", "--disable-gpu", "--hide-scrollbars", "--remote-debugging-pipe",
             f"--user-data-dir={profile}"],
            pass_fds=(to_child, from_child), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(to_child)
        os.close(from_child)
        self._buffer, self._last, self._session = b"", 0, None
        try:
            target = self.send("Target.createTarget", {"url": "about:blank"})["targetId"]
            self._session = self.send("Target.attachToTarget",
                                      {"targetId": target, "flatten": True})["sessionId"]
            self.send("Page.enable")
            self.send("Emulation.setDeviceMetricsOverride",
                      {"width": size[0], "height": size[1], "deviceScaleFactor": 1, "mobile": False})
            self.send("Emulation.setTouchEmulationEnabled", {"enabled": True})
            self.send("Page.addScriptToEvaluateOnNewDocument", {"source": init})
            self.send("Page.navigate", {"url": url})
            self.wait("location.href !== 'about:blank' && document.readyState === 'complete'")
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._process.kill()
        self._process.wait(timeout=WAIT_S)
        for fd in (self._write, self._read):
            os.close(fd)

    def send(self, method, params=None):
        """The result of one protocol command; events read meanwhile are dropped."""
        self._last += 1
        message = {"id": self._last, "method": method, "params": params or {}}
        if self._session:
            message["sessionId"] = self._session
        os.write(self._write, json.dumps(message).encode() + b"\0")
        end = time.monotonic() + WAIT_S
        while True:
            answer = self._receive(end)
            if answer.get("id") == self._last:
                assert "error" not in answer, (method, answer["error"])
                return answer["result"]

    def _receive(self, end):
        while b"\0" not in self._buffer:
            ready = select.select([self._read], [], [], max(0, end - time.monotonic()))[0]
            assert ready, "Chromium did not answer"
            chunk = os.read(self._read, 65536)
            assert chunk, "Chromium closed the pipe"
            self._buffer += chunk
        head, self._buffer = self._buffer.split(b"\0", 1)
        return json.loads(head)

    def evaluate(self, expression):
        got = self.send("Runtime.evaluate",
                        {"expression": expression, "awaitPromise": True, "returnByValue": True})
        assert "exceptionDetails" not in got, got["exceptionDetails"]
        return got["result"].get("value")

    def wait(self, expression):
        assert until(lambda: self.evaluate(expression)), expression

    # ---- trusted input --------------------------------------------------------------------------

    def click(self, x, y):
        for kind in ("mousePressed", "mouseReleased"):
            self.send("Input.dispatchMouseEvent",
                      {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})

    def wheel(self, x, y):
        self.send("Input.dispatchMouseEvent",
                  {"type": "mouseWheel", "x": x, "y": y, "deltaX": 0, "deltaY": 40})

    def key(self):
        for kind in ("rawKeyDown", "keyUp"):
            self.send("Input.dispatchKeyEvent",
                      {"type": kind, "key": "Shift", "code": "ShiftLeft", "windowsVirtualKeyCode": 16})

    def touch(self, x, y):
        self.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        self.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
