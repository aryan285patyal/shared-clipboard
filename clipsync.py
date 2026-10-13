#!/usr/bin/env python3
"""Text clipboard sync between this Linux (GNOME/Wayland) machine and a Windows PC.

Works alongside Deskflow, whose clipboard sharing doesn't work under Wayland.
This side listens; the Windows side (clipsync.ps1) connects in.

Wire format: each frame is a 4-byte big-endian length followed by the payload.
  first frame from Windows: b"AUTH " + shared key
  after that, both ways:    b"T" + UTF-8 text (LF line endings)
"""

import argparse
import hmac
import os
import select
import shutil
import socket
import struct
import subprocess
import sys
import time

DEFAULT_PORT = 24802
KEY_FILE = os.path.expanduser("~/clipsync/.key")
MAX_FRAME = 10 * 1024 * 1024  # 10 MB of text is plenty


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# --- clipboard backends -------------------------------------------------------

class XclipBackend:
    """Uses the XWayland clipboard, which GNOME keeps in sync with Wayland apps.
    Cheap to poll and doesn't disturb window focus."""
    name = "xclip"
    interval = 0.5

    def read(self):
        try:
            r = subprocess.run(["xclip", "-selection", "clipboard", "-o", "-t", "UTF8_STRING"],
                               capture_output=True, timeout=2)
        except subprocess.TimeoutExpired:
            return None
        if r.returncode != 0:
            return None  # empty, or not text (e.g. an image)
        return r.stdout.decode("utf-8", errors="replace")

    def write(self, text):
        # xclip forks into the background to keep serving the selection
        subprocess.run(["xclip", "-selection", "clipboard", "-i"], input=text.encode("utf-8"),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)


class WlClipboardBackend:
    """Fallback. GNOME lacks the data-control protocol, so each wl-paste briefly
    grabs focus; poll slowly to keep that rare."""
    name = "wl-clipboard"
    interval = 2.0

    def read(self):
        try:
            r = subprocess.run(["wl-paste", "-n", "-t", "text"], capture_output=True, timeout=2)
        except subprocess.TimeoutExpired:
            return None
        if r.returncode != 0:
            return None
        return r.stdout.decode("utf-8", errors="replace")

    def write(self, text):
        subprocess.run(["wl-copy"], input=text.encode("utf-8"),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)


def pick_backend():
    if shutil.which("xclip") and os.environ.get("DISPLAY"):
        return XclipBackend()
    if shutil.which("wl-paste") and shutil.which("wl-copy"):
        log("xclip not found (sudo apt install xclip); falling back to wl-clipboard, which may flicker focus")
        return WlClipboardBackend()
    sys.exit("no clipboard tool found: install xclip (sudo apt install xclip)")


# --- networking ----------------------------------------------------------------

def send_frame(sock, payload):
    sock.sendall(struct.pack(">I", len(payload)) + payload)


def pop_frames(buf):
    """Split complete frames off the front of buf. Returns (frames, rest)."""
    frames = []
    while len(buf) >= 4:
        (n,) = struct.unpack(">I", buf[:4])
        if n > MAX_FRAME:
            raise ValueError(f"frame too large ({n} bytes)")
        if len(buf) < 4 + n:
            break
        frames.append(bytes(buf[4:4 + n]))
        buf = buf[4 + n:]
    return frames, buf


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--allow", default="192.168.0.222",
                    help="only accept connections from this IP (default: the Deskflow server)")
    args = ap.parse_args()

    with open(KEY_FILE) as f:
        key = f.read().strip().encode()

    clip = pick_backend()
    log(f"clipboard backend: {clip.name}")

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", args.port))
    srv.listen(1)
    log(f"listening on port {args.port}, accepting {args.allow}")

    conn, authed, buf = None, False, b""
    last = clip.read()  # don't push whatever is already on the clipboard at startup

    def drop(reason):
        nonlocal conn, authed, buf
        log(f"disconnected: {reason}")
        conn.close()
        conn, authed, buf = None, False, b""

    while True:
        socks = [srv] + ([conn] if conn else [])
        readable, _, _ = select.select(socks, [], [], clip.interval)

        if srv in readable:
            new, addr = srv.accept()
            if addr[0] != args.allow:
                log(f"rejected connection from {addr[0]}")
                new.close()
            else:
                if conn:
                    drop("replaced by new connection")
                conn = new
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                log(f"connection from {addr[0]}")

        if conn and conn in readable:
            try:
                data = conn.recv(65536)
            except OSError as e:
                data, err = b"", e
            else:
                err = "closed by peer"
            if not data:
                drop(err)
            else:
                buf += data
                try:
                    frames, buf = pop_frames(buf)
                except ValueError as e:
                    drop(e)
                    frames = []
                for fr in frames:
                    if not authed:
                        if fr.startswith(b"AUTH ") and hmac.compare_digest(fr[5:], key):
                            authed = True
                            log("authenticated")
                        else:
                            got = fr[5:] if fr.startswith(b"AUTH ") else fr
                            shown = got[:3] + b"..." + got[-3:] if len(got) > 6 else got
                            drop(f"bad key (got {len(got)} bytes {shown!r}, expected {len(key)})")
                            break
                    elif fr[:1] == b"T":
                        text = fr[1:].decode("utf-8", errors="replace")
                        if text != last:
                            clip.write(text)
                            last = text
                            log(f"received {len(text)} chars from Windows")

        cur = clip.read()
        if cur is not None and cur != last:
            last = cur
            if conn and authed:
                try:
                    send_frame(conn, b"T" + cur.encode("utf-8"))
                    log(f"sent {len(cur)} chars to Windows")
                except OSError as e:
                    drop(e)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
