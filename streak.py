#!/usr/bin/env python3
"""
TikTok Streak Keeper
Sends one chat per day to your TikTok friends to keep your streaks alive,
so you never have to open TikTok yourself.
Browser: Brave (macOS and Windows).

How Brave is controlled ("driver"):
  macOS   -> AppleScript to your own Brave (your main profile, already logged in to TikTok).
             Setup: Brave > View > Developer > check "Allow JavaScript from Apple Events",
             and allow the macOS prompt "... wants to control Brave Browser".
  Windows -> DevTools Protocol to Brave with a dedicated profile (~/.tiktok-streak/brave-profile).
             Brave does not allow DevTools on the main profile, so log in to TikTok once
             in that dedicated profile with: streak login

Commands:
  streak login               open the TikTok login page in Brave
  streak check               check all requirements (Brave control, TikTok login)
  streak test [--show]       dry run: open each chat and type the message, does NOT send
  streak run [--force]       send today's streaks (this is what the schedule calls)
  streak enable / disable    turn the automatic schedule on / off (launchd / Task Scheduler)
  streak status              status and recent log lines
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import socket
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

IS_MAC = sys.platform == "darwin"
IS_WIN = os.name == "nt"
if IS_WIN:
    import msvcrt
else:
    import fcntl


def _default_home() -> Path:
    if os.environ.get("TIKTOK_STREAK_HOME"):
        return Path(os.environ["TIKTOK_STREAK_HOME"])
    here = Path(__file__).resolve().parent
    if (here / "config.json").exists():  # the installed copy
        return here
    return Path.home() / ".tiktok-streak"


APP_DIR = _default_home()
CONFIG_FILE = APP_DIR / "config.json"
STATE_FILE = APP_DIR / "state.json"
LOG_DIR = APP_DIR / "logs"
LOG_FILE = LOG_DIR / "streak.log"
LOCK_FILE = APP_DIR / ".lock"
PROFILE_DIR = APP_DIR / "brave-profile"   # devtools driver only

LABEL = "com.tiktok-streak.agent"          # macOS launchd
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
TASK_NAME = "TikTokStreak"                 # Windows Task Scheduler
CHECK_INTERVAL_SEC = 30 * 60               # re-check every 30 minutes
RETRY_AFTER_ERROR = dt.timedelta(minutes=55)
RETRY_AFTER_BLOCK = dt.timedelta(hours=3)
RETRY_AFTER_SETUP = dt.timedelta(hours=2)

BRAVE = "Brave Browser"
MESSAGES_URL = "https://www.tiktok.com/messages"
LOGIN_URL = "https://www.tiktok.com/login"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DEFAULT_CONFIG = {
    "targets": [],
    "message": "🔥",
    "earliest_time": "00:01",
    "window": "minimized",   # "minimized" or "normal"
    "driver": "auto",        # "auto", "applescript" (macOS), or "devtools"
    "brave_path": "",        # empty = detect automatically
    "debug_port": 9333,      # DevTools port for the devtools driver
}


class StreakError(Exception):
    pass


class SetupError(StreakError):
    """Setup problem (permissions / Brave setting) -> the user has to act."""


class NotLoggedIn(StreakError):
    pass


class Blocked(StreakError):
    """TikTok answered with Access Denied."""


# ----------------------------------------------------------------- util ---

def log(msg: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    line = f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    try:
        print(line, flush=True)
    except Exception:  # pythonw on Windows has no console
        pass
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_quiet(cmd: list, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW, **kw)


PS_TOAST = r"""
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$t = $x.GetElementsByTagName('text')
[void]$t.Item(0).AppendChild($x.CreateTextNode($env:TS_TITLE))
[void]$t.Item(1).AppendChild($x.CreateTextNode($env:TS_MSG))
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def notify(title: str, message: str) -> None:
    try:
        if IS_MAC:
            subprocess.run(
                ["/usr/bin/osascript",
                 "-e", "on run argv",
                 "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
                 "-e", "end run",
                 title, message],
                check=False, capture_output=True, timeout=10,
            )
        elif IS_WIN:
            run_quiet(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                       "-Command", PS_TOAST],
                      env=dict(os.environ, TS_TITLE=title, TS_MSG=message), timeout=30)
    except Exception:
        pass


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    return cfg


def _clean(v) -> str:
    v = (v or "").strip()
    return "" if v.upper().startswith("REPLACE") else v  # placeholder from config.example.json


def get_targets(cfg: dict) -> list[dict]:
    out = []
    for t in cfg.get("targets", []):
        if isinstance(t, str):
            t = {"name": t}
        name, conv_id = _clean(t.get("name")), _clean(t.get("conv_id"))
        if name or conv_id:
            out.append({"name": name, "conv_id": conv_id, "key": name or conv_id})
    if not out:
        raise StreakError(f"No targets in {CONFIG_FILE} yet (fill in 'targets').")
    if not str(cfg.get("message", "")).strip():
        raise StreakError("'message' in the config is empty.")
    return out


def load_state() -> dict:
    try:
        s = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        s = {}
    s.setdefault("sent", {})
    s.setdefault("conv_ids", {})
    return s


def save_state(s: dict) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_FILE)


@contextmanager
def single_instance():
    APP_DIR.mkdir(parents=True, exist_ok=True)
    fh = open(LOCK_FILE, "a+")
    try:
        if IS_WIN:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise StreakError("Another streak process is running, try again in a moment.")
    try:
        yield
    finally:
        try:
            if IS_WIN:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


def wait_for_network(timeout: int = 180) -> None:
    deadline = time.time() + timeout
    while True:
        try:
            socket.create_connection(("www.tiktok.com", 443), timeout=5).close()
            return
        except OSError:
            if time.time() > deadline:
                raise StreakError("No internet connection.")
            time.sleep(5)


def parse_hhmm(s: str) -> dt.time:
    h, m = str(s).split(":")
    return dt.time(int(h), int(m))


def driver_name(cfg: dict) -> str:
    d = str(cfg.get("driver") or "auto").strip().lower()
    if d == "auto":
        d = "applescript" if IS_MAC else "devtools"
    if d == "applescript" and not IS_MAC:
        raise SetupError("The 'applescript' driver only exists on macOS. Use 'devtools'.")
    if d not in ("applescript", "devtools"):
        raise SetupError(f"Unknown driver: {d!r} (choose 'auto', 'applescript', or 'devtools').")
    return d


def open_window(cfg: dict, url: str, minimized: bool | None = None):
    if minimized is None:
        minimized = cfg.get("window", "minimized") == "minimized"
    if driver_name(cfg) == "applescript":
        return AppleScriptWindow(url, minimized)
    return DevToolsWindow(cfg, url, minimized)


def login_hint(cfg: dict) -> str:
    if driver_name(cfg) == "applescript":
        return "Open tiktok.com in Brave and log in."
    return "Run 'streak login' and log in to TikTok in the Brave window that opens."


# ---------------------------------------------- driver 1: AppleScript (macOS) ---

def osa(script: str, *args, timeout: int = 60) -> str:
    try:
        r = subprocess.run(["/usr/bin/osascript", "-", *map(str, args)], input=script,
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SetupError("AppleScript to Brave timed out. A macOS permission prompt may be "
                         "waiting for an answer.")
    if r.returncode != 0:
        err = r.stderr.strip()
        if "-1743" in err or "Not authorized" in err:
            raise SetupError("macOS has not allowed controlling Brave. Open System Settings > "
                             "Privacy & Security > Automation and allow Brave Browser.")
        if "JavaScript" in err and "Apple" in err:
            raise SetupError("In Brave: View > Developer > check 'Allow JavaScript from Apple Events'.")
        raise StreakError(f"AppleScript error: {err}")
    return r.stdout.rstrip("\n")


def brave_running() -> bool:
    return subprocess.run(["/usr/bin/pgrep", "-x", BRAVE], capture_output=True).returncode == 0


AS_NEW_WINDOW = """
on run argv
  tell application "Brave Browser"
    set w to make new window
    if (item 2 of argv) is "true" then set minimized of w to true
    set URL of active tab of w to (item 1 of argv)
    return id of w
  end tell
end run
"""

AS_EXEC_JS = """
on run argv
  set wid to (item 1 of argv) as integer
  tell application "Brave Browser"
    set r to execute active tab of window id wid javascript (item 2 of argv)
  end tell
  if r is missing value then return ""
  return r as text
end run
"""

AS_CLOSE = """
on run argv
  set wid to (item 1 of argv) as integer
  tell application "Brave Browser"
    if exists window id wid then close window id wid
    if (item 2 of argv) is "true" and (count of windows) is 0 then quit
  end tell
end run
"""


class AppleScriptWindow:
    """One dedicated Brave window (minimized by default), closed again when done."""

    label = "AppleScript"

    def __init__(self, url: str, minimized: bool = True):
        if not Path(f"/Applications/{BRAVE}.app").exists():
            raise SetupError("Brave Browser was not found in /Applications.")
        self.launched = not brave_running()
        if self.launched:  # start Brave in the background without making it the active app
            subprocess.run(["/usr/bin/open", "-g", "-j", "-a", BRAVE], check=False)
            for _ in range(30):
                time.sleep(1)
                try:
                    osa('tell application "Brave Browser" to count windows', timeout=10)
                    break
                except StreakError:
                    pass
        self.wid = int(osa(AS_NEW_WINDOW, url, "true" if minimized else "false"))

    def js(self, body: str) -> dict:
        """Run JS (wrapped with the prelude) and parse its JSON result."""
        raw = osa(AS_EXEC_JS, self.wid, f"(() => {{ {JS_PRELUDE}\n{body} }})()")
        try:
            return json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return {"raw": raw}

    def close(self) -> None:
        try:
            osa(AS_CLOSE, self.wid, "true" if self.launched else "false", timeout=20)
        except StreakError:
            pass


# ------------------------------------- driver 2: DevTools (Windows, also macOS) ---

def find_brave(cfg: dict) -> str:
    custom = _clean(cfg.get("brave_path"))
    cands = [custom] if custom else []
    if IS_WIN:
        for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env)
            if base:
                cands.append(os.path.join(base, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"))
    elif IS_MAC:
        for root in (Path("/Applications"), Path.home() / "Applications"):
            cands.append(str(root / f"{BRAVE}.app" / "Contents" / "MacOS" / BRAVE))
    for c in cands:
        if c and Path(c).exists():
            return c
    raise SetupError("Brave was not found. Install Brave, or set 'brave_path' in config.json.")


def brave_args(cfg: dict, port: int, url: str) -> list[str]:
    args = [find_brave(cfg), f"--user-data-dir={PROFILE_DIR}", f"--remote-debugging-port={port}",
            "--no-first-run", "--no-default-browser-check",
            # keep rendering normally when the window is covered by other windows
            "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
            "--disable-background-timer-throttling"]
    if IS_WIN:
        args.append("--disable-features=CalculateNativeWinOcclusion")
    return args + [url]


def spawn_detached(args: list[str]) -> subprocess.Popen:
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if IS_WIN:
        kw["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(args, **kw)


class WebSocket:
    """Minimal WebSocket client (enough for DevTools on 127.0.0.1, no extra libraries)."""

    def __init__(self, url: str, timeout: float = 30):
        u = urllib.parse.urlparse(url)
        self.sock = socket.create_connection((u.hostname, u.port or 80), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = u.path + (f"?{u.query}" if u.query else "")
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\n"
                           f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise StreakError("DevTools closed the connection.")
            resp += chunk
        head, self.buf = resp.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0] + b" ":
            raise StreakError(f"DevTools handshake failed: {head[:120]!r}")

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise StreakError("DevTools connection lost.")
            self.buf += chunk
        data, self.buf = self.buf[:n], self.buf[n:]
        return data

    def send(self, data, opcode: int = 1) -> None:
        payload = data.encode("utf-8") if isinstance(data, str) else data
        n = len(payload)
        if n < 126:
            hdr = struct.pack("!BB", 0x80 | opcode, 0x80 | n)
        elif n < 65536:
            hdr = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, n)
        else:
            hdr = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, n)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.sock.sendall(hdr + mask + masked)

    def recv(self) -> str:
        parts = []
        while True:
            b1, b2 = self._read(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read(8))[0]
            mask = self._read(4) if b2 & 0x80 else None
            data = self._read(n)
            if mask:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            opcode = b1 & 0x0F
            if opcode == 8:
                raise StreakError("DevTools connection closed.")
            if opcode == 9:
                self.send(data, 10)
                continue
            if opcode == 10:
                continue
            parts.append(data)
            if b1 & 0x80:
                return b"".join(parts).decode("utf-8", "replace")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class CDPError(StreakError):
    """DevTools returned an error for one command (the connection itself is still fine)."""


class CDP:
    def __init__(self, ws_url: str):
        self.ws = WebSocket(ws_url)
        self.next_id = 0

    def call(self, method: str, params: dict | None = None, timeout: float = 60) -> dict:
        self.next_id += 1
        mid = self.next_id
        self.ws.sock.settimeout(timeout)
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while True:
            try:
                msg = json.loads(self.ws.recv())
            except socket.timeout:
                raise StreakError(f"DevTools timeout ({method}).")
            if msg.get("id") == mid:
                if "error" in msg:
                    raise CDPError(f"DevTools {method}: {msg['error'].get('message')}")
                return msg.get("result", {})
            if time.time() > deadline:
                raise StreakError(f"DevTools timeout ({method}).")

    def close(self) -> None:
        self.ws.close()


class DevToolsWindow:
    """Brave with a dedicated profile, controlled through the DevTools Protocol.

    Deliberately never calls Runtime.enable / Page.enable (sites can detect those);
    Runtime.evaluate and Page.navigate are enough.

    The window is NOT minimized: a window minimized (or moved off-screen) through
    DevTools stops rendering (requestAnimationFrame stops) and TikTok stalls with it.
    So the Brave window shows up normally for a short while and then closes again.
    """

    label = "DevTools"

    def __init__(self, cfg: dict, url: str, minimized: bool = False):
        minimized = False  # see docstring
        self.port = int(cfg.get("debug_port") or 9333)
        self.proc = None
        self.launched = False
        self.browser = None
        self.page = None
        if not self._version():
            PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            self.proc = spawn_detached(brave_args(cfg, self.port, "about:blank"))
            self.launched = True
            for _ in range(60):
                time.sleep(0.5)
                if self._version():
                    break
            else:
                raise SetupError("Could not open Brave (dedicated profile) through DevTools.")
        self.browser = CDP(self._version()["webSocketDebuggerUrl"])
        self.target_id = None
        if self.launched:  # reuse the default blank tab
            for _ in range(20):
                pages = [t for t in self.browser.call("Target.getTargets")["targetInfos"]
                         if t.get("type") == "page"]
                if pages:
                    self.target_id = pages[0]["targetId"]
                    break
                time.sleep(0.5)
        if not self.target_id:  # Brave already running (e.g. after 'streak login'): new window
            self.target_id = self.browser.call(
                "Target.createTarget", {"url": "about:blank", "newWindow": True})["targetId"]
        if minimized:
            self._window_state("minimized")
        self.page = CDP(f"ws://127.0.0.1:{self.port}/devtools/page/{self.target_id}")
        if IS_WIN:  # make sure the window is shown (hidden windows are not rendered)
            try:
                self.page.call("Page.bringToFront", timeout=10)
            except StreakError:
                pass
        self.page.call("Page.navigate", {"url": url})

    def _version(self) -> dict | None:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/version", timeout=2) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            return None

    def _window_state(self, state: str) -> None:
        try:
            w = self.browser.call("Browser.getWindowForTarget", {"targetId": self.target_id})
            self.browser.call("Browser.setWindowBounds",
                              {"windowId": w["windowId"], "bounds": {"windowState": state}})
        except StreakError:
            pass

    def js(self, body: str) -> dict:
        expr = f"(() => {{ {JS_PRELUDE}\n{body} }})()"
        try:
            r = self.page.call("Runtime.evaluate",
                               {"expression": expr, "returnByValue": True, "userGesture": True})
        except CDPError:
            return {}  # e.g. the page is navigating
        if "exceptionDetails" in r:
            return {}  # same as AppleScript: a JS error gives an empty result
        raw = r.get("result", {}).get("value")
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return {"raw": raw}

    def close(self) -> None:
        try:
            if self.launched:
                self.browser.call("Browser.close", timeout=10)  # clean shutdown, cookies are saved
            else:
                self.browser.call("Target.closeTarget", {"targetId": self.target_id}, timeout=10)
        except StreakError:
            pass
        for c in (self.page, self.browser):
            if c:
                c.close()
        if self.proc:
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()


# ------------------------------------------------------------- TikTok (JS) ---

JS_PRELUDE = r"""
const Q = s => document.querySelector(s);
const QA = s => [...document.querySelectorAll(s)];
const denied = () => /Access Denied/i.test(document.title) ||
  /errors\.edgesuite\.net/.test(document.body ? document.body.innerText : '');
const items = () => QA('[data-e2e="dm-new-conversation-item"]');
const nick = el => ((el.querySelector('[data-e2e="dm-new-conversation-nickname"]') || {}).textContent || '').trim();
const editor = () => Q('[data-e2e="message-input-area"] [contenteditable="true"]') ||
  Q('.public-DraftEditor-content[contenteditable="true"]');
const scroller = () => {
  let p = items()[0];
  while (p && p !== document.body) {
    const o = getComputedStyle(p).overflowY;
    if ((o === 'auto' || o === 'scroll') && p.scrollHeight > p.clientHeight) return p;
    p = p.parentElement;
  }
  return null;
};
const crashed = () => /Something went wrong/i.test(document.body ? document.body.innerText : '');
const out = o => JSON.stringify(o);
"""

JS_STATUS = """
return out({url: location.href, denied: denied(), login: location.pathname.startsWith('/login'),
            items: items().length, named: items().filter(i => nick(i)).length,
            visibility: document.visibilityState});
"""

JS_SCROLL_TOP = "const sc = scroller(); if (sc) sc.scrollTop = 0; return out({ok: true});"

JS_FIND_AND_CLICK = """
const its = items();
let el = (CONV && its.find(i => i.getAttribute('data-conv-id') === CONV)) ||
         (NAME && its.find(i => nick(i) === NAME));
if (el) {
  el.scrollIntoView({block: 'center'});
  el.click();
  return out({clicked: el.getAttribute('data-conv-id'), nick: nick(el)});
}
const sc = scroller();
if (sc && sc.scrollTop + sc.clientHeight < sc.scrollHeight - 5) {
  sc.scrollTop += 500;
  return out({scrolled: true});
}
return out({end: true, named: its.filter(i => nick(i)).length});
"""

JS_OPENED = """
const sel = Q('[data-e2e="dm-new-conversation-item"][aria-selected="true"]');
return out({input: !!editor(), selected: sel ? sel.getAttribute('data-conv-id') : null,
            header: (Q('[data-e2e="dm-new-chat-nickname"]') || {}).textContent || ''});
"""

# Type through a paste event: Draft.js handles paste itself (safe), whereas
# execCommand('insertText') crashes TikTok's chat panel ("Something went wrong").
JS_TYPE = """
const ed = editor();
if (!ed) return out({err: 'no editor'});
ed.focus();
const dt = new DataTransfer();
dt.setData('text/plain', MSG);
const ev = new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true});
ed.dispatchEvent(ev);
return out({ok: true, handled: ev.defaultPrevented});
"""

JS_TEXT = """
const ed = editor();
const msgs = QA('[data-e2e="dm-new-chat-item"]');
const last = msgs.length ? msgs[msgs.length - 1] : null;
const lastText = last ? ((last.querySelector('[data-e2e="dm-new-message-text"]') || {}).textContent || '').trim() : '';
return out({text: ed ? ed.textContent.trim() : null, send: !!Q('[data-e2e="dm-new-send-btn"]'),
            msgs: msgs.length, last: lastText, crashed: crashed()});
"""

# The Send button (svg role=button) only appears once there is text.
JS_CLICK_SEND = """
const btn = Q('[data-e2e="dm-new-send-btn"]');
if (!btn) return out({err: 'no send button'});
const r = btn.getBoundingClientRect();
btn.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, view: window, button: 0,
                                          clientX: r.x + r.width / 2, clientY: r.y + r.height / 2}));
return out({ok: true});
"""

JS_ENTER = """
const ed = editor();
if (!ed) return out({err: 'no editor'});
ed.focus();
for (const type of ['keydown', 'keypress', 'keyup'])
  ed.dispatchEvent(new KeyboardEvent(type, {key: 'Enter', code: 'Enter', keyCode: 13,
                                            which: 13, bubbles: true, cancelable: true}));
return out({ok: true});
"""

JS_BACKSPACE = """
const ed = editor();
if (!ed) return out({ok: false});
ed.focus();
const o = {key: 'Backspace', code: 'Backspace', keyCode: 8, which: 8, bubbles: true, cancelable: true};
ed.dispatchEvent(new KeyboardEvent('keydown', o));
ed.dispatchEvent(new KeyboardEvent('keyup', o));
return out({ok: true});
"""


def js_with(body: str, **consts) -> str:
    decl = "".join(f"const {k} = {json.dumps(v, ensure_ascii=False)};\n" for k, v in consts.items())
    return decl + body


def poll(win, body: str, done, timeout: float, interval: float = 1.0) -> dict:
    """Repeat the JS until done(result) is True or the timeout hits. Always checks for Access Denied."""
    deadline = time.time() + timeout
    data: dict = {}
    while True:
        try:
            data = win.js(body)
        except SetupError:
            raise
        except StreakError:
            data = {}  # page still loading / navigating
        if data.get("denied"):
            raise Blocked("TikTok answered with Access Denied.")
        if done(data) or time.time() > deadline:
            return data
        time.sleep(interval)


def wait_messages_page(win, cfg: dict) -> dict:
    st = poll(win, JS_STATUS, lambda d: d.get("login") or d.get("items", 0) > 0, timeout=60)
    if st.get("login"):
        raise NotLoggedIn("Brave is not logged in to TikTok.")
    if not st.get("items"):
        raise StreakError(f"The chat list did not appear ({st}).")
    return st


def open_chat(win, target: dict, conv_id: str | None) -> str:
    """Click the target's chat in the list. Returns the conv-id that was opened."""
    conv_id = target.get("conv_id") or conv_id
    name = target["name"]
    # wait for the names to load (when we don't have a conv-id yet)
    if not conv_id:
        poll(win, JS_STATUS, lambda d: d.get("named", 0) > 0, timeout=20)
    win.js(JS_SCROLL_TOP)
    time.sleep(0.5)
    find = js_with(JS_FIND_AND_CLICK, NAME=name, CONV=conv_id or "")
    clicked = None
    for _ in range(40):  # scroll at most ~40 times
        r = win.js(find)
        if r.get("clicked"):
            clicked = r["clicked"]
            break
        if r.get("end"):
            break
        time.sleep(0.8)
    if not clicked:
        raise StreakError(f"Chat '{target['key']}' was not found in the message list.")
    st = poll(win, JS_OPENED, lambda d: d.get("input") and d.get("selected") == clicked, timeout=20)
    if not (st.get("input") and st.get("selected") == clicked):
        raise StreakError(f"Chat '{target['key']}' did not open correctly ({st}).")
    return clicked


def read_box(win) -> dict:
    d = win.js(JS_TEXT)
    if d.get("crashed"):
        raise StreakError("TikTok's chat panel crashed (\"Something went wrong\").")
    return d


def clear_box(win, max_presses: int) -> None:
    """Empty the message box with Backspace (the safe way for Draft.js)."""
    for _ in range(max_presses):
        if not read_box(win).get("text"):
            return
        win.js(JS_BACKSPACE)
        time.sleep(0.25)
    if read_box(win).get("text"):
        raise StreakError("Could not empty the message box.")


def type_and_send(win, message: str, dry_run: bool) -> None:
    clear_box(win, 60)  # leftover draft, if any
    r = win.js(js_with(JS_TYPE, MSG=message))
    if r.get("err"):
        raise StreakError(f"Typing failed: {r['err']}")
    st = poll(win, JS_TEXT, lambda d: d.get("crashed") or (d.get("text") and d.get("send")),
              timeout=5, interval=0.5)
    if st.get("crashed"):
        raise StreakError("TikTok's chat panel crashed after typing.")
    if not st.get("text"):
        raise StreakError("The text did not get into the message box.")
    if not st.get("send"):
        raise StreakError("The text is in, but the Send button did not appear.")
    if dry_run:
        clear_box(win, len(message) + 10)
        return
    before = st.get("msgs", 0)
    sent = lambda d: d.get("crashed") or d.get("text") == ""
    win.js(JS_CLICK_SEND)
    st = poll(win, JS_TEXT, sent, timeout=5, interval=0.5)
    if st.get("text") and not st.get("crashed"):
        log("  Send button did not react, trying Enter")
        win.js(JS_ENTER)
        st = poll(win, JS_TEXT, sent, timeout=10, interval=0.5)
    if st.get("crashed"):
        raise StreakError("TikTok's chat panel crashed while sending.")
    if st.get("text") != "":
        raise StreakError("The message is still in the box (not sent).")
    st = poll(win, JS_TEXT, lambda d: d.get("msgs", 0) > before or d.get("last") == message.strip(),
              timeout=8, interval=0.5)
    if not (st.get("msgs", 0) > before or st.get("last") == message.strip()):
        log("  note: the message box is empty, but the message is not visible in the chat yet")


def process_targets(cfg: dict, targets: list[dict], state: dict, *, dry_run: bool, on_sent=None):
    """Open /messages ONCE, then handle every target. Returns [(target, error|None)]."""
    results = []
    win = open_window(cfg, MESSAGES_URL)
    try:
        wait_messages_page(win, cfg)
        for t in targets:
            try:
                conv = open_chat(win, t, state["conv_ids"].get(t["key"]))
                if state["conv_ids"].get(t["key"]) != conv:
                    state["conv_ids"][t["key"]] = conv
                    save_state(state)
                type_and_send(win, cfg["message"], dry_run)
                if on_sent and not dry_run:
                    on_sent(t)
                results.append((t, None))
            except (SetupError, NotLoggedIn, Blocked):
                raise
            except StreakError as e:
                results.append((t, e))
                # reload the page so the next target starts from a clean state
                try:
                    win.js("location.reload(); return out({ok: true});")
                    time.sleep(3)
                    wait_messages_page(win, cfg)
                except (SetupError, NotLoggedIn, Blocked):
                    raise
                except StreakError:
                    pass
            time.sleep(1.5)
    finally:
        win.close()
    return results


# ------------------------------------------------------------- commands ---

def cmd_run(args) -> int:
    cfg = load_config()
    now = dt.datetime.now()
    today = now.date().isoformat()
    if not args.force and now.time() < parse_hhmm(cfg["earliest_time"]):
        return 0

    state = load_state()

    def fail(kind: str, title: str, msg: str, retry_after: dt.timedelta) -> None:
        log(f"{title}: {msg}")
        state["next_try"] = (dt.datetime.now() + retry_after).isoformat(timespec="minutes")
        if state.get(f"notified_{kind}") != today:
            notify(title, msg)
            state[f"notified_{kind}"] = today
        save_state(state)

    try:
        targets = get_targets(cfg)
    except StreakError as e:
        fail("config", "TikTok Streak: config incomplete", str(e), RETRY_AFTER_SETUP)
        return 1

    pending = [t for t in targets if args.force or state["sent"].get(t["key"]) != today]
    if not pending:
        return 0  # already done today
    if not args.force and state.get("next_try") and now < dt.datetime.fromisoformat(state["next_try"]):
        return 0  # backing off after an error

    try:
        with single_instance():
            log(f"Sending to: {', '.join(t['key'] for t in pending)}")
            wait_for_network()

            def mark_sent(t):
                state["sent"][t["key"]] = today
                save_state(state)

            results = process_targets(cfg, pending, state, dry_run=False, on_sent=mark_sent)
    except SetupError as e:
        fail("setup", "TikTok Streak: setup needed", str(e), RETRY_AFTER_SETUP)
        return 2
    except NotLoggedIn as e:
        fail("login", "TikTok Streak: login needed", f"{e} {login_hint(cfg)}", RETRY_AFTER_SETUP)
        return 2
    except Blocked as e:
        fail("blocked", "TikTok Streak: temporarily blocked", f"{e} Retrying in 3 hours.",
             RETRY_AFTER_BLOCK)
        return 1
    except Exception as e:
        fail("error", "TikTok Streak failed", f"{type(e).__name__}: {e}. Retrying in about 1 hour.",
             RETRY_AFTER_ERROR)
        return 1

    ok = [t["key"] for t, err in results if err is None]
    bad = [(t["key"], err) for t, err in results if err is not None]
    for key in ok:
        log(f"Sent to {key}")
    for key, err in bad:
        log(f"FAILED for {key}: {err}")
    if ok:
        notify("TikTok Streak ✅", f"Streak sent to {', '.join(ok)}")
    if bad:
        fail("error", "TikTok Streak failed",
             f"Failed for {', '.join(k for k, _ in bad)}. Retrying in about 1 hour.", RETRY_AFTER_ERROR)
        return 1
    state.pop("next_try", None)
    save_state(state)
    return 0


def cmd_check(args) -> int:
    cfg = load_config()
    drv = driver_name(cfg)
    with single_instance():
        if drv == "applescript":
            print("Brave running    :", "yes" if brave_running() else "no (will be started in the background)")
        else:
            print("Brave            :", find_brave(cfg))
            print("Dedicated profile:", PROFILE_DIR)
        win = open_window(cfg, MESSAGES_URL)
        try:
            print(f"Brave control    : OK ({win.label})")
            win.js(JS_STATUS)  # AppleScript fails here if Brave's JavaScript setting is off
            print("Brave JavaScript : OK")
            st = poll(win, JS_STATUS, lambda d: d.get("login") or d.get("named", 0) > 0, timeout=40)
            if st.get("denied"):
                print("TikTok           : Access Denied")
                return 1
            if not st:
                print("TikTok           : page did not load")
                return 1
            print("TikTok login     :", f"NO -> {login_hint(cfg)}" if st.get("login") else "OK")
            print(f"Chat list        : {st.get('items', 0)} chats, {st.get('named', 0)} names loaded")
            print("Tab visibility   :", st.get("visibility"))
            if st.get("visibility") == "hidden":
                print("  ! The page is not visible, so Brave stops rendering it and TikTok may stall.")
                print("    Make sure the Brave window that appears is not minimized / on another desktop.")
        finally:
            win.close()
    return 0


def cmd_test(args) -> int:
    cfg = load_config()
    targets = get_targets(cfg)
    if args.show:
        cfg["window"] = "normal"
    with single_instance():
        results = process_targets(cfg, targets, load_state(), dry_run=True)
    rc = 0
    for t, err in results:
        if err is None:
            print(f"OK   {t['key']}: chat opened, message typed and deleted again (not sent)")
        else:
            rc = 1
            print(f"FAIL {t['key']}: {err}")
    return rc


def cmd_login(args) -> int:
    cfg = load_config()
    if driver_name(cfg) == "applescript":
        subprocess.run(["/usr/bin/open", "-a", BRAVE, LOGIN_URL], check=False)
        print("TikTok opened in Brave. Log in there (only once), then run: streak check")
        return 0
    port = int(cfg.get("debug_port") or 9333)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    spawn_detached(brave_args(cfg, port, LOGIN_URL))
    print("Brave opened with the dedicated TikTok Streak profile.")
    print("Log in to TikTok in that window (only once), close Brave, then run: streak check")
    return 0


# ------------------------------------------------ schedule: macOS (launchd) ---

def launchctl(*a) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/launchctl", *a], capture_output=True, text=True)


def enable_mac(at: dt.time) -> int:
    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    plist = {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, str(Path(__file__).resolve()), "run"],
        "RunAtLoad": True,                                                # every login/boot
        "StartCalendarInterval": {"Hour": at.hour, "Minute": at.minute},  # every day at 00:01
        "StartInterval": CHECK_INTERVAL_SEC,                              # retries / after sleep
        "StandardOutPath": str(LOG_DIR / "launchd.out.log"),
        "StandardErrorPath": str(LOG_DIR / "launchd.err.log"),
        "EnvironmentVariables": {
            "TIKTOK_STREAK_HOME": str(APP_DIR),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        },
    }
    import plistlib
    with PLIST_PATH.open("wb") as f:
        plistlib.dump(plist, f)
    uid = os.getuid()
    launchctl("bootout", f"gui/{uid}/{LABEL}")
    time.sleep(1)
    r = launchctl("bootstrap", f"gui/{uid}", str(PLIST_PATH))
    if r.returncode != 0:
        print("Could not enable the schedule:", r.stderr.strip())
        return 1
    return 0


# ---------------------------------------- schedule: Windows (Task Scheduler) ---

def task_xml(at: dt.time) -> str:
    py = Path(sys.executable)
    pyw = py.with_name("pythonw.exe")  # no console window
    exe = pyw if pyw.exists() else py
    script = Path(__file__).resolve()
    start = dt.datetime.combine(dt.date.today(), at).isoformat(timespec="seconds")
    dom, user = os.environ.get("USERDOMAIN", ""), os.environ.get("USERNAME", "")
    uid = xml_escape(f"{dom}\\{user}" if dom else user)
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>TikTok Streak Keeper</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>{uid}</UserId><Delay>PT1M</Delay></LogonTrigger>
    <CalendarTrigger>
      <StartBoundary>{start}</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
      <Repetition><Interval>PT30M</Interval><Duration>P1D</Duration><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><UserId>{uid}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT30M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{xml_escape(str(exe))}</Command>
      <Arguments>"{xml_escape(str(script))}" run</Arguments>
      <WorkingDirectory>{xml_escape(str(APP_DIR))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def enable_win(at: dt.time) -> int:
    xml_path = APP_DIR / "task.xml"
    xml_path.write_text(task_xml(at), encoding="utf-16")
    r = run_quiet(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(xml_path), "/F"])
    if r.returncode != 0:
        print("Could not enable the schedule:", (r.stderr or r.stdout).strip())
        return 1
    run_quiet(["schtasks", "/Run", "/TN", TASK_NAME])  # run once right away
    return 0


def is_enabled() -> bool:
    if IS_MAC:
        return launchctl("print", f"gui/{os.getuid()}/{LABEL}").returncode == 0
    if IS_WIN:
        return run_quiet(["schtasks", "/Query", "/TN", TASK_NAME]).returncode == 0
    return False


def cmd_enable(args) -> int:
    cfg = load_config()
    get_targets(cfg)
    driver_name(cfg)
    at = parse_hhmm(cfg["earliest_time"])
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if IS_MAC:
        rc = enable_mac(at)
    elif IS_WIN:
        rc = enable_win(at)
    else:
        print("The automatic schedule is only available on macOS and Windows.")
        return 1
    if rc == 0:
        print(f"Schedule on: at every login, every day at {at:%H:%M}, and a re-check every 30 minutes.")
        print("(If today's streaks have not been sent yet, it runs right now.)")
    return rc


def cmd_disable(args) -> int:
    if IS_MAC:
        launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
        PLIST_PATH.unlink(missing_ok=True)
    elif IS_WIN:
        run_quiet(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
    print("Automatic schedule turned off.")
    return 0


def cmd_status(args) -> int:
    cfg = load_config()
    state = load_state()
    today = dt.date.today().isoformat()
    print("Folder      :", APP_DIR)
    try:
        print("Driver      :", driver_name(cfg))
    except StreakError as e:
        print("Driver      :", e)
    print("Schedule    :", "ON" if is_enabled() else "off")
    print("Message     :", cfg.get("message"))
    if state.get("next_try"):
        print("Paused until:", state["next_try"])
    try:
        for t in get_targets(cfg):
            last = state["sent"].get(t["key"], "-")
            mark = "✅ today" if last == today else "⏳ not yet today"
            conv = "chat ID saved" if state["conv_ids"].get(t["key"]) else "no chat ID yet"
            print(f"Target      : {t['key']}  (last: {last}) {mark} · {conv}")
    except StreakError as e:
        print("Target      :", e)
    if LOG_FILE.exists():
        print("\n-- recent log --")
        print("\n".join(LOG_FILE.read_text(encoding="utf-8").splitlines()[-15:]))
    return 0


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        if s is not None and hasattr(s, "reconfigure"):
            try:
                s.reconfigure(errors="replace")  # old Windows consoles cannot print emoji
            except Exception:
                pass
    ap = argparse.ArgumentParser(prog="streak", description="TikTok Streak Keeper (Brave)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="open the TikTok login page in Brave")
    sub.add_parser("check", help="check Brave control and TikTok login")
    s = sub.add_parser("test", help="dry run: type the message but do not send it")
    s.add_argument("--show", action="store_true", help="do not minimize the window")
    s = sub.add_parser("run", help="send today's streaks")
    s.add_argument("--force", action="store_true", help="send even if already sent today / backing off")
    sub.add_parser("enable", help="turn on the automatic schedule")
    sub.add_parser("disable", help="turn off the automatic schedule")
    sub.add_parser("status", help="show status")
    args = ap.parse_args()
    handler = {
        "login": cmd_login, "check": cmd_check, "test": cmd_test, "run": cmd_run,
        "enable": cmd_enable, "disable": cmd_disable, "status": cmd_status,
    }[args.cmd]
    try:
        return handler(args)
    except StreakError as e:
        print("Error:", e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
