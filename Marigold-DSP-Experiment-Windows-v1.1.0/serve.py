"""Serve the diagnostic UI from a stable loopback origin (Python 3.7+)."""

import argparse
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import subprocess
import sys
from urllib.parse import urlsplit
import webbrowser


ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 8767
ASSETS = {
    "index.html": "text/html; charset=utf-8",
    "styles.css": "text/css; charset=utf-8",
    "ui.mjs": "text/javascript; charset=utf-8",
    "capture.mjs": "text/javascript; charset=utf-8",
    "reader.mjs": "text/javascript; charset=utf-8",
    "profile.mjs": "text/javascript; charset=utf-8",
    "experiment-panel.mjs": "text/javascript; charset=utf-8",
    "experiment.mjs": "text/javascript; charset=utf-8",
    "audition.mjs": "text/javascript; charset=utf-8",
    "backups/original.json": "application/json; charset=utf-8",
    "demo.json": "application/json; charset=utf-8",
}


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class AssetHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.serve_asset(with_body=True)

    def do_HEAD(self):
        self.serve_asset(with_body=False)

    def serve_asset(self, with_body):
        path = urlsplit(self.path).path
        name = "index.html" if path == "/" else path[1:]
        if name not in ASSETS:
            self.send_error(404)
            return
        try:
            data = (ROOT / name).read_bytes()
        except OSError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ASSETS[name])
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        if with_body:
            self.wfile.write(data)


def launch_browser(url):
    if os.name == "nt":
        for browser in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
            for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
                prefix = os.environ.get(key)
                if not prefix:
                    continue
                executable = Path(prefix) / browser
                if executable.is_file():
                    try:
                        subprocess.Popen([str(executable), url])
                        return
                    except OSError:
                        continue
    else:
        try:
            if webbrowser.open(url):
                return
        except webbrowser.Error:
            pass
    print("Open the URL above in Microsoft Edge or Google Chrome.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true", help="Only print the URL.")
    parser.add_argument("--port", type=int, default=PORT, help="Loopback TCP port (default: %(default)s).")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    try:
        server = LocalServer((HOST, args.port), AssetHandler)
    except OSError as exc:
        print("Could not start on {}:{}: {}".format(HOST, args.port, exc), file=sys.stderr)
        print("Close the server already using this port, or pass --port NUMBER.", file=sys.stderr)
        return 1

    with server:
        url = "http://{}:{}/".format(HOST, args.port)
        print("Marigold diagnostics: " + url, flush=True)
        print("Press Ctrl+C in this window to stop.", flush=True)
        if not args.no_browser:
            launch_browser(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
