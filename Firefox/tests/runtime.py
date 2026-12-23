"""Local-only Marionette harness for privileged Firefox browser chrome tests."""
import json
import os
from pathlib import Path
import secrets
import socket
import stat
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "GrayFox.app"

def verify_peer(process, sock):
    """Match the accepted end of this exact connection to the exec'd browser."""
    peer, local = sock.getpeername(), sock.getsockname()
    expected = f"n{peer[0]}:{peer[1]}->{local[0]}:{local[1]}"
    result = subprocess.run(
        ["/usr/sbin/lsof", "-nP", "-a", "-p", str(process.pid), "-iTCP", "-Fn"],
        capture_output=True, text=True, timeout=5, check=True,
    )
    if expected not in result.stdout.splitlines() or process.poll() is not None:
        raise PermissionError("Marionette peer is not the launched browser")


def read_child(directory, name, limit):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("Unsafe profile file")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Profile file too large")
        return data


def write_child(directory, name, data):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(name, flags, 0o600, dir_fd=directory)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)


class Firefox:
    def __init__(self, profile=None):
        if not profile:
            parent = ROOT / ".build/firefox/test-profiles"
            parent.mkdir(parents=True, exist_ok=True)
            profile = tempfile.mkdtemp(prefix="test-", dir=parent)
        self.profile = Path(profile)
        self.profile.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.directory = os.open(self.profile, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.socket = self.process = None
        self.buffer = b""
        self.index = 0
        self.bootstrap = False
        try:
            self._launch()
        except BaseException:
            self._shutdown()
            raise

    def _launch(self):
        # Gecko binds the ephemeral port itself before publishing it.
        write_child(self.directory, "user.js", (
            b'user_pref("marionette.port", 0);\n'
            b'user_pref("browser.shell.checkDefaultBrowser", false);\n'
            b'user_pref("remote.prefs.recommended", false);\n'
        ))
        self.bootstrap = True
        token = secrets.token_hex(32)
        env = {**os.environ, "MYBRO_FIREFOX_PROFILE": str(self.profile),
               "MOZ_CRASHREPORTER_DISABLE": "1", "MOZ_REMOTE_ALLOW_SYSTEM_ACCESS": "1",
               "MOZ_MARIONETTE_PREF_STATE_ACROSS_RESTARTS": '{"marionette.port":0}',
               "GRAYFOX_LAUNCH_TOKEN": token}
        self.process = subprocess.Popen(
            [str(APP / "Contents/MacOS/mybro-launcher"), "-profile", str(self.profile),
             "--marionette", "--remote-allow-system-access", "-foreground"],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError("Firefox exited before connecting")
            try:
                raw = read_child(self.directory, "MarionetteActivePort", 5)
                if raw.isdigit() and 0 < int(raw) <= 65535:
                    self.port = int(raw)
                    self.socket = socket.create_connection(("127.0.0.1", self.port), timeout=1)
                    break
            except (FileNotFoundError, ConnectionRefusedError, TimeoutError):
                pass
            time.sleep(.15)
        if not self.socket:
            raise RuntimeError("Marionette timeout")
        verify_peer(self.process, self.socket)
        self.socket.settimeout(30)
        self.receive()
        self.command("WebDriver:NewSession", {"capabilities": {"alwaysMatch": {"acceptInsecureCerts": False}}})
        self.command("Marionette:SetContext", {"value": "chrome"})
        proof = self.js('const key="GRAYFOX_LAUNCH_TOKEN", value=Services.env.get(key); Services.env.set(key,""); return value;')
        if not isinstance(proof, str) or not secrets.compare_digest(proof, token):
            raise PermissionError("Firefox launch verification failed")

    def receive(self):
        while b":" not in self.buffer:
            part = self.socket.recv(65536)
            if not part: raise ConnectionError("Firefox closed connection")
            self.buffer += part
        raw_size, rest = self.buffer.split(b":", 1)
        size = int(raw_size)
        while len(rest) < size:
            part = self.socket.recv(65536)
            if not part: raise ConnectionError("Firefox closed connection")
            rest += part
        message, self.buffer = rest[:size], rest[size:]
        return json.loads(message)

    def command(self, name, parameters=None):
        self.index += 1
        payload = json.dumps([0, self.index, name, parameters or {}]).encode()
        self.socket.sendall(str(len(payload)).encode() + b":" + payload)
        while True:
            packet = self.receive()
            if packet[0] == 1 and packet[1] == self.index:
                if packet[2]: raise RuntimeError(json.dumps(packet[2], ensure_ascii=False))
                return packet[3]

    def js(self, script, args=None):
        result = self.command("WebDriver:ExecuteScript", {"script": script, "args": args or [], "newSandbox": False, "sandbox": "system"})
        return result.get("value", result) if isinstance(result, dict) else result

    def async_js(self, script, args=None):
        result = self.command("WebDriver:ExecuteAsyncScript", {"script": script, "args": args or [], "newSandbox": False, "sandbox": "system"})
        return result.get("value", result) if isinstance(result, dict) else result

    def wait(self, expression, seconds=10):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.js("return !!(" + expression + ");"): return
            time.sleep(.1)
        raise AssertionError("Timed out: " + expression)

    def close(self):
        try:
            self.command("Marionette:Quit", {"flags": ["eAttemptQuit"]})
        except (OSError, RuntimeError, ConnectionError):
            pass
        finally:
            self._shutdown()

    def _shutdown(self):
        try:
            if self.socket:
                self.socket.close()
            if self.process:
                try:
                    self.process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    self.process.terminate()
                    self.process.wait(timeout=8)
            if self.bootstrap:
                os.unlink("user.js", dir_fd=self.directory)
                self._clean_prefs()
        finally:
            os.close(self.directory)

    def _clean_prefs(self):
        try:
            prefs = read_child(self.directory, "prefs.js", 16 * 1024 * 1024)
        except FileNotFoundError:
            return
        clean = b"".join(line for line in prefs.splitlines(keepends=True)
                         if not line.startswith(b'user_pref("marionette.'))
        if prefs != clean:
            name = ".prefs-" + secrets.token_hex(16)
            write_child(self.directory, name, clean)
            os.replace(name, "prefs.js", src_dir_fd=self.directory, dst_dir_fd=self.directory)

    def __enter__(self): return self
    def __exit__(self, *_): self.close()

if __name__ == "__main__":
    with Firefox() as browser:
        browser.wait("window.myBro")
        print(browser.js("return {ready: !!window.myBro, name: Services.appinfo.name, version: Services.appinfo.version, tabs: gBrowser.tabs.length, uri: gBrowser.currentURI.spec};"))
