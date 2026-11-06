"""Minimal Chrome DevTools Protocol driver (uses the already-installed `websockets` package; nothing is installed).
Synchronous API on top of a private asyncio loop. Used only by the opt-in browser tests."""
from __future__ import annotations

import asyncio
import json
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional

import websockets

CHROME_CANDIDATES = [Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
                     Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
                     Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"),
                     Path("C:/Program Files/Microsoft/Edge/Application/msedge.exe")]


def find_browser() -> Optional[Path]:
    return next((p for p in CHROME_CANDIDATES if p.is_file()), None)


class Browser:
    def __init__(self, exe: Path, profile: Path, port: int):
        self.exe, self.profile, self.port = exe, profile, port
        self.proc: Optional[subprocess.Popen] = None
        self.loop = asyncio.new_event_loop()
        self.ws = None
        self._id = 0
        self.dialogs: list[str] = []          # JavaScript alert/confirm/prompt dialogs that opened (should stay empty)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> "Browser":
        self.proc = subprocess.Popen(
            [str(self.exe), "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
             f"--remote-debugging-port={self.port}", f"--user-data-dir={self.profile}",
             "--window-size=1400,1000", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 30
        target = None
        while time.time() < deadline and target is None:
            try:
                targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json", timeout=2))
                target = next((t for t in targets if t.get("type") == "page"), None)
            except OSError:
                time.sleep(0.5)
        if target is None:
            raise RuntimeError("browser did not expose a debugging target")
        self.ws = self.loop.run_until_complete(websockets.connect(target["webSocketDebuggerUrl"], max_size=50_000_000))
        for domain in ("Page", "Runtime"):
            self.send(f"{domain}.enable")
        return self

    def stop(self) -> None:
        try:
            if self.ws is not None:
                self.loop.run_until_complete(self.ws.close())
        finally:
            if self.proc is not None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            self.loop.close()

    # ---------------------------------------------------------------------- protocol
    async def _send(self, method: str, params: dict) -> dict:
        self._id += 1
        mid = self._id
        await self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            msg = json.loads(await asyncio.wait_for(self.ws.recv(), timeout=60))
            if msg.get("method") == "Page.javascriptDialogOpening":
                self.dialogs.append(str(msg["params"].get("message", "")))
                await self.ws.send(json.dumps({"id": self._id + 1000000, "method": "Page.handleJavaScriptDialog",
                                               "params": {"accept": False}}))
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    def send(self, method: str, **params: Any) -> dict:
        return self.loop.run_until_complete(self._send(method, params))

    # --------------------------------------------------------------------- helpers
    def goto(self, url: str) -> None:
        self.send("Page.navigate", url=url)

    def js(self, expression: str) -> Any:
        r = self.send("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            raise RuntimeError(f"JS error: {r['exceptionDetails'].get('text')} in {expression[:80]}")
        return r["result"].get("value")

    def wait_for(self, expression: str, timeout: float = 40.0, what: str = "") -> Any:
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                last = self.js(expression)
            except RuntimeError:
                last = None
            if last:
                return last
            time.sleep(0.4)
        raise TimeoutError(f"timed out waiting for {what or expression[:80]}; page text: {self.text()[-1500:]!r}")

    def text(self) -> str:
        return self.js("document.body ? document.body.innerText : ''") or ""

    def type_into(self, selector: str, text: str) -> None:
        """Real keyboard input into an element (so React/Streamlit see genuine input events)."""
        self.wait_for(f"!!document.querySelector({json.dumps(selector)})", what=selector)
        self.js(f"(()=>{{const e=document.querySelector({json.dumps(selector)}); e.focus(); e.select && e.select(); return true}})()")
        self.send("Input.insertText", text=text)

    def click_text(self, tag: str, text: str, contains: bool = False) -> None:
        test = "e.innerText.includes(T)" if contains else "e.innerText.trim()===T"
        ok = self.wait_for(
            f"""(()=>{{const T={json.dumps(text)}; const els=[...document.querySelectorAll({json.dumps(tag)})].filter(e=>e.innerText&&{test});
            if(!els.length) return false; els[0].click(); return true}})()""", what=f"{tag} '{text}'")
        assert ok

    def press_enter(self) -> None:
        for kind in ("keyDown", "keyUp"):
            self.send("Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter", windowsVirtualKeyCode=13, text="\r")
