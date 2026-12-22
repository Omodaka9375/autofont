"""Headless Chrome end-to-end test of index.html via CDP (no external deps)."""
from __future__ import annotations

import base64
import http.server
import json
import os
import socket
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request

CHROME = os.environ.get("CHROME_PATH", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
if not os.path.exists(CHROME):
    raise SystemExit(f"Chrome not found at {CHROME!r}; set CHROME_PATH to a Chrome/Edge binary.")


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def start_server():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port


class CDP:
    def __init__(self, ws_url):
        u = urllib.parse.urlparse(ws_url)
        self.sock = socket.create_connection((u.hostname, u.port), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            resp += self.sock.recv(4096)
        self._id = 0

    def _send(self, method, params=None):
        self._id += 1
        cid = self._id
        payload = json.dumps({"id": cid, "method": method, "params": params or {}}).encode()
        hdr = bytearray([0x81])
        n = len(payload)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.extend([0x80 | 126])
            hdr.extend(struct.pack(">H", n))
        else:
            hdr.extend([0x80 | 127])
            hdr.extend(struct.pack(">Q", n))
        mask = os.urandom(4)
        hdr.extend(mask)
        self.sock.sendall(bytes(hdr) + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        while True:
            b1, b2 = self.sock.recv(2)
            ln = b2 & 0x7F
            if ln == 126:
                ln = struct.unpack(">H", self.sock.recv(2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self.sock.recv(8))[0]
            data = b""
            while len(data) < ln:
                data += self.sock.recv(ln - len(data))
            try:
                msg = json.loads(data)
                if msg.get("id") == cid:
                    return msg
            except Exception:
                pass

    def eval(self, js, await_promise=False):
        r = self._send("Runtime.evaluate", {
            "expression": js,
            "returnByValue": True,
            "awaitPromise": await_promise,
        })
        res = r.get("result", {})
        if "exceptionDetails" in res:
            raise RuntimeError(res["exceptionDetails"].get("text") + ": " + js[:120])
        return res.get("result", {}).get("value")

    def close(self):
        self.sock.close()


def open_page(url, dbg_port):
    proc = subprocess.Popen([
        CHROME, "--headless=new", "--no-sandbox", "--disable-gpu",
        f"--remote-debugging-port={dbg_port}", url,
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        time.sleep(0.15)
        try:
            tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{dbg_port}/json").read())
            pages = [t for t in tabs if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
            if pages:
                cdp = CDP(pages[0]["webSocketDebuggerUrl"])
                return proc, cdp
        except Exception:
            pass
    proc.terminate()
    raise RuntimeError("Chrome did not start")


if __name__ == "__main__":
    httpd, port = start_server()
    proc = cdp = None
    try:
        proc, cdp = open_page(f"http://127.0.0.1:{port}/index.html", 9333)
        time.sleep(1.0)
        print("title:", cdp.eval("document.title"))
        print("dict:", cdp.eval("document.getElementById('dict-status').textContent"))
        print("download links:", cdp.eval(
            "[...document.querySelectorAll('.downloads a')].map(a => a.textContent.trim())"))
        print("footer links:", cdp.eval(
            "[...document.querySelectorAll('footer.contact .links a')].map(a => [a.textContent.trim(), a.href])"))
        footer_hrefs = cdp.eval(
            "[...document.querySelectorAll('footer.contact .links a')].map(a => a.href)")
        assert all(h.startswith("https://github.com/Omodaka9375/autofont") for h in footer_hrefs), footer_hrefs
        og = cdp.eval(
            "({image: document.querySelector('meta[property=\"og:image\"]')?.content, "
            "card: document.querySelector('meta[name=\"twitter:card\"]')?.content, "
            "url: document.querySelector('meta[property=\"og:url\"]')?.content})")
        print("og meta:", og)
        assert og["image"].startswith("https://") and og["card"] == "summary_large_image", og
        assert og["url"] == "https://autofont.dev/", og
        canonical = cdp.eval("document.querySelector('link[rel=canonical]')?.href")
        print("canonical:", canonical)
        assert canonical == "https://autofont.dev/", canonical

        # Exhaustive Tab-accept test in EOL mode over all prefixes (lower + Title Case)
        res = cdp.eval(r"""
(() => {
  const P = window.AUTOFONT_PREFIXES;
  const e = document.getElementById('editor');
  const keys = Object.keys(P);
  let ok = 0, bad = [];
  // ensure eol mode
  document.querySelector('[data-mode="eol"]').click();
  for (const k of keys) {
    for (const variant of [k, k[0].toUpperCase() + k.slice(1)]) {
      e.value = variant;
      e.selectionStart = e.selectionEnd = variant.length;
      e.dispatchEvent(new KeyboardEvent('keydown', {key:'Tab', bubbles:true, cancelable:true}));
      const expected = variant + P[k];
      if (e.value === expected) ok++;
      else if (bad.length < 5) bad.push([variant, e.value, expected]);
    }
  }
  return {total: keys.length * 2, ok, bad};
})()
""")
        print("EOL exhaustive tab:", res)
        assert res["ok"] == res["total"], res

        # Non-prefix / complete words must NOT accept
        res2 = cdp.eval(r"""
(() => {
  const e = document.getElementById('editor');
  const words = ['the', 'and', 'work', 'hello', 'world', 'xth ', 'th ', 'xyzabc', 'TH', 'tHe'];
  let bad = [];
  for (const w of words) {
    e.value = w;
    e.selectionStart = e.selectionEnd = w.length;
    e.dispatchEvent(new KeyboardEvent('keydown', {key:'Tab', bubbles:true, cancelable:true}));
    if (e.value !== w) bad.push([w, e.value]);
  }
  return bad;
})()
""")
        print("no-accept words bad:", res2)
        assert res2 == []

        # All-words mode mid-line acceptance
        res3 = cdp.eval(r"""
(() => {
  document.querySelector('[data-mode="all"]').click();
  const e = document.getElementById('editor');
  e.value = 'th and compu ';
  e.selectionStart = e.selectionEnd = 2;
  e.dispatchEvent(new KeyboardEvent('keydown', {key:'Tab', bubbles:true, cancelable:true}));
  const r = e.value;
  document.querySelector('[data-mode="eol"]').click();
  // EOL mode mid-line should NOT accept
  e.value = 'th and compu ';
  e.selectionStart = e.selectionEnd = 2;
  e.dispatchEvent(new KeyboardEvent('keydown', {key:'Tab', bubbles:true, cancelable:true}));
  const r2 = e.value;
  return [r, r2];
})()
""")
        print("mid-line all/eol:", res3)
        assert res3 == ["the and compu ", "th and compu "], res3

        # Focus retention on Tab with no suggestion and after button clicks
        res4 = cdp.eval(r"""
(() => {
  const e = document.getElementById('editor');
  document.querySelector('[data-mode="off"]').click();
  const afterModeClick = document.activeElement === e;
  e.value = 'xyz';
  e.selectionStart = e.selectionEnd = 3;
  e.dispatchEvent(new KeyboardEvent('keydown', {key:'Tab', bubbles:true, cancelable:true}));
  const focusedAfterTab = document.activeElement === e;
  document.querySelector('[data-mode="eol"]').click();
  return {afterModeClick, focusedAfterTab};
})()
""")
        print("focus retention:", res4)
        assert res4 == {"afterModeClick": True, "focusedAfterTab": True}, res4

        # Sample buttons
        samples = cdp.eval("""(() => {
          const out = {};
          for (const key of ['sentence','title','multiline','clear']) {
            document.querySelector(`[data-sample="${key}"]`).click();
            out[key] = document.getElementById('editor').value;
          }
          return out;
        })()""")
        print("samples:", samples)

        # Single cycling palette chip inside the editor: clicking cycles all 6 palettes
        # back to the start, changing editor font-palette + bg/fg WITHOUT changing the page.
        pal = cdp.eval("""(() => {
          const out = [];
          const bgBefore = getComputedStyle(document.body).backgroundColor;
          const chip = document.getElementById('palette-cycle');
          const rect = chip.getBoundingClientRect();
          const edRect = document.getElementById('editor').getBoundingClientRect();
          // Verify chip is inside editor bounds top-right
          const pos = {inside: rect.left >= edRect.left && rect.right <= edRect.right && rect.top >= edRect.top && rect.bottom <= edRect.bottom,
                       topRight: rect.right > edRect.left + edRect.width * 0.7 && rect.top < edRect.top + 60};
          for (let i = 0; i < 6; i++) {
            const cs = getComputedStyle(document.getElementById('editor'));
            out.push([document.getElementById('palette-label').textContent, cs.fontPalette,
                      getComputedStyle(document.body).backgroundColor, cs.backgroundColor, cs.color]);
            chip.click();
          }
          const afterSix = document.getElementById('palette-label').textContent;
          return {out, bgBefore, afterSix, pos};
        })()""")
        print("palettes:", pal["out"])
        print("palette chip pos:", pal["pos"], "after 6 clicks:", pal["afterSix"])
        assert pal["pos"]["inside"] and pal["pos"]["topRight"], pal["pos"]
        assert pal["afterSix"] == "Light", pal["afterSix"]
        assert [r[0] for r in pal["out"]] == ["Light", "Dark", "Ocean", "Emerald", "Amber", "Rose"], pal["out"]
        assert all(row[2] == pal["bgBefore"] for row in pal["out"]), pal
        editor_bgs = {row[3] for row in pal["out"]}
        assert len(editor_bgs) == 6, editor_bgs
        by_name = {row[0]: row for row in pal["out"]}
        assert by_name["Light"][3] == "rgb(255, 255, 255)", by_name["Light"]
        assert by_name["Dark"][3] == "rgb(11, 13, 18)", by_name["Dark"]
        assert by_name["Dark"][4] == "rgb(243, 244, 246)", by_name["Dark"]

        # Test CSS keyword font-palette: light vs dark in a standalone div
        cdp.eval(r"""
(() => {
  const d = document.createElement('div');
  d.id = 'kwtest';
  d.style.cssText = 'position:fixed;left:0;top:0;background:#fff;color:#000;font-family:AutoFont,monospace;font-size:40px;font-feature-settings:"calt" 1;line-height:1;padding:8px;';
  d.innerHTML = '<span id="kwlight" style="font-palette: light">envir</span><br><span id="kwdark" style="font-palette: dark;background:#000;color:#fff">envir</span>';
  document.body.appendChild(d);
})()
""")
        print("keyword font-palette computed:",
              cdp.eval("getComputedStyle(document.getElementById('kwlight')).fontPalette"),
              cdp.eval("getComputedStyle(document.getElementById('kwdark')).fontPalette"))

        # 4 RIBBI style switching must load all faces and keep Tab working
        styles = cdp.eval(r"""
(async () => {
  const e = document.getElementById('editor');
  const out = [];
  for (const b of document.querySelectorAll('#style-toggle button')) {
    b.click();
    void e.offsetWidth;
    const cs = getComputedStyle(e);
    await document.fonts.load(`${cs.fontWeight} ${cs.fontStyle} 20px AutoFont`);
    out.push([b.textContent.trim(), cs.fontWeight, cs.fontStyle,
              document.fonts.check(`${cs.fontWeight} ${cs.fontStyle} 20px AutoFont`)]);
  }
  document.querySelector('#style-toggle button').click();
  return out;
})()
""", await_promise=True)
        print("styles:", styles)
        assert all(r[3] for r in styles), styles
        assert [r[:3] for r in styles] == [
            ["Regular", "400", "normal"],
            ["Bold", "700", "normal"],
            ["Italic", "400", "italic"],
            ["Bold Italic", "700", "italic"],
        ], styles

        # Ghost completion + Tab in Bold Italic
        bi = cdp.eval(r"""
(() => {
  document.querySelectorAll('#style-toggle button')[3].click();
  const e = document.getElementById('editor');
  e.value = 'I am building a compu';
  e.selectionStart = e.selectionEnd = e.value.length;
  e.dispatchEvent(new KeyboardEvent('keydown', {key:'Tab', bubbles:true, cancelable:true}));
  const v = e.value;
  document.querySelector('#style-toggle button').click();
  return v;
})()
""")
        print("bold italic Tab:", repr(bi))
        assert bi == "I am building a computer", bi

        print("ALL DEMO CHECKS PASSED")
    finally:
        if cdp:
            cdp.close()
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
        httpd.shutdown()
        httpd.server_close()
