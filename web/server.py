#!/usr/bin/env python3
"""
Drita Jule SMP - Lettvekts webserver (kun Python stdlib)
- Serverer nettsiden fra web/static/
- Eksponerer automatisk nyeste .mrpack-fil fra dist/ (MODPACKS_DIR)
- Henter live serverstatus direkte fra Minecraft-serveren (SLP) med caching
"""

from __future__ import annotations

import json
import mimetypes
import os
import posixpath
import socket
import struct
import sys
import threading
import time
import zipfile
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DEFAULT_DIST_DIR = BASE_DIR.parent / "dist"
DEFAULT_SERVER_ICON = BASE_DIR.parent / "server" / "server-icon.png"

PORT = int(os.environ.get("PORT", "8080"))
HOST = os.environ.get("HOST", "0.0.0.0")
SERVER_ADDRESS = os.environ.get("SERVER_ADDRESS", "mc.drita.no").strip() or "mc.drita.no"
SITE_URL = os.environ.get("SITE_URL", "").strip().rstrip("/")
MC_HOST = os.environ.get("MC_HOST", "mc").strip()
MC_PORT = int(os.environ.get("MC_PORT", "25565"))
MODPACKS_DIR = Path(os.environ.get("MODPACKS_DIR", str(DEFAULT_DIST_DIR)))
STATUS_CACHE_TTL = float(os.environ.get("STATUS_CACHE_TTL", "15"))

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("image/png", ".png")
mimetypes.add_type("application/x-modrinth-modpack+zip", ".mrpack")


def format_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


# ---------------------------------------------------------------------------
# Modpack-metadata (leser automatisk siste *.mrpack fra MODPACKS_DIR)
# ---------------------------------------------------------------------------
_modpack_lock = threading.Lock()
_modpack_cache: dict = {"key": None, "data": None}


def find_latest_mrpack() -> Path | None:
    if not MODPACKS_DIR.exists():
        return None
    candidates = [p for p in MODPACKS_DIR.glob("*.mrpack") if p.is_file()]
    if not candidates:
        return None
    candidates.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return candidates[0]


def get_modpack_info() -> dict | None:
    mrpack_path = find_latest_mrpack()
    if mrpack_path is None:
        return None

    stat = mrpack_path.stat()
    cache_key = (str(mrpack_path), stat.st_mtime_ns, stat.st_size)

    with _modpack_lock:
        if _modpack_cache["key"] == cache_key and _modpack_cache["data"] is not None:
            return _modpack_cache["data"]

    info = {
        "filename": mrpack_path.name,
        "name": "Drita Jule SMP",
        "version": "1.0.0",
        "summary": "Koselig Jule-SMP med evig vinter, juledekor og QoL",
        "mcVersion": "26.3",
        "fabricVersion": "0.20.1",
        "sizeBytes": stat.st_size,
        "sizeFormatted": format_bytes(stat.st_size),
        "modCount": 0,
        "resourcePackCount": 0,
        "shaderPackCount": 0,
        "downloadUrl": "/download/latest.mrpack",
        "updatedAt": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
    }

    try:
        with zipfile.ZipFile(mrpack_path, "r") as zf:
            if "modrinth.index.json" in zf.namelist():
                idx = json.loads(zf.read("modrinth.index.json").decode("utf-8"))
                info["name"] = idx.get("name") or info["name"]
                info["version"] = idx.get("versionId") or info["version"]
                info["summary"] = idx.get("summary") or info["summary"]
                deps = idx.get("dependencies", {})
                if deps.get("minecraft"):
                    info["mcVersion"] = deps["minecraft"]
                if deps.get("fabric-loader"):
                    info["fabricVersion"] = deps["fabric-loader"]

                files = idx.get("files", [])
                mod_count = sum(1 for f in files if str(f.get("path", "")).startswith("mods/"))
                rp_count = sum(1 for f in files if str(f.get("path", "")).startswith("resourcepacks/"))
                sp_count = sum(1 for f in files if str(f.get("path", "")).startswith("shaderpacks/"))

                # Tell også eventuelle egne .jar-mods i overrides/mods/ (f.eks. drita-jule-winter)
                override_mods = sum(
                    1
                    for name in zf.namelist()
                    if name.startswith("overrides/mods/") and name.endswith(".jar")
                )
                info["modCount"] = mod_count + override_mods
                info["resourcePackCount"] = rp_count
                info["shaderPackCount"] = sp_count
    except Exception as exc:
        print(f"[warn] Klarte ikke å lese metadata fra {mrpack_path.name}: {exc}")

    with _modpack_lock:
        _modpack_cache["key"] = cache_key
        _modpack_cache["data"] = info

    return info


# ---------------------------------------------------------------------------
# Minecraft Server List Ping (SLP) med 15s cache
# ---------------------------------------------------------------------------
_status_lock = threading.Lock()
_status_cache: dict = {"expires": 0.0, "data": None}


def _pack_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        byte = val & 0x7F
        val >>= 7
        if val != 0:
            byte |= 0x80
        out.append(byte)
        if val == 0:
            break
    return bytes(out)


def _read_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Unexpected EOF from Minecraft server")
        buf.extend(chunk)
    return bytes(buf)


def _read_varint(sock: socket.socket) -> int:
    num_read = 0
    result = 0
    while True:
        byte = _read_exact(sock, 1)[0]
        result |= (byte & 0x7F) << (7 * num_read)
        num_read += 1
        if num_read > 5:
            raise ValueError("VarInt too big")
        if (byte & 0x80) == 0:
            break
    return result


def ping_minecraft(host: str, port: int, timeout: float = 2.5) -> dict:
    checked_at = datetime.now(timezone.utc).isoformat()
    if not host:
        return {
            "online": False,
            "playersOnline": 0,
            "playersMax": 12,
            "latencyMs": None,
            "checkedAt": checked_at,
        }

    start = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)

            # Handshake packet (ID 0x00, protocol -1 / 767, host, port, next state 1=status)
            host_bytes = host.encode("utf-8")
            handshake_body = (
                b"\x00"
                + _pack_varint(767)
                + _pack_varint(len(host_bytes))
                + host_bytes
                + struct.pack(">H", port)
                + _pack_varint(1)
            )
            sock.sendall(_pack_varint(len(handshake_body)) + handshake_body)

            # Status request packet (length 1, packet ID 0x00)
            sock.sendall(b"\x01\x00")

            # Response packet
            _packet_len = _read_varint(sock)
            packet_id = _read_varint(sock)
            if packet_id != 0x00:
                raise ValueError(f"Unexpected packet id {packet_id}")
            json_len = _read_varint(sock)
            raw_json = _read_exact(sock, json_len).decode("utf-8")
            latency_ms = int((time.monotonic() - start) * 1000)

            payload = json.loads(raw_json)
            players = payload.get("players", {})
            return {
                "online": True,
                "playersOnline": int(players.get("online", 0)),
                "playersMax": int(players.get("max", 12)),
                "latencyMs": latency_ms,
                "checkedAt": checked_at,
            }
    except Exception:
        return {
            "online": False,
            "playersOnline": 0,
            "playersMax": 12,
            "latencyMs": None,
            "checkedAt": checked_at,
        }


def get_server_status() -> dict:
    now = time.monotonic()
    with _status_lock:
        if _status_cache["data"] is not None and now < _status_cache["expires"]:
            return _status_cache["data"]

    data = ping_minecraft(MC_HOST, MC_PORT)
    with _status_lock:
        _status_cache["data"] = data
        _status_cache["expires"] = time.monotonic() + STATUS_CACHE_TTL
    return data


# ---------------------------------------------------------------------------
# HTTP Request Handler
# ---------------------------------------------------------------------------
class DritaWebHandler(BaseHTTPRequestHandler):
    server_version = "DritaJuleWeb/1.0"

    def log_message(self, format: str, *args) -> None:
        # Enkel, ryddig logg til stdout for docker logs
        print(f"[{self.log_date_time_string()}] {self.address_string()} - {format % args}", flush=True)

    def _send_json(self, payload: dict, status: HTTPStatus = HTTPStatus.OK, cache_control: str = "no-store") -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_file(
        self,
        file_path: Path,
        content_type: str | None = None,
        download_name: str | None = None,
        cache_control: str = "public, max-age=300",
    ) -> None:
        if not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Fant ikke filen")
            return

        stat = file_path.stat()
        ctype = content_type or mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype = f"{ctype}; charset=utf-8"

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(stat.st_size))
        self.send_header("Cache-Control", cache_control)
        if download_name:
            self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
        self.end_headers()

        if self.command == "HEAD":
            return

        try:
            with file_path.open("rb") as fh:
                while True:
                    chunk = fh.read(64 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _serve_index(self) -> None:
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "index.html mangler")
            return

        html = index_path.read_text(encoding="utf-8")
        # Dynamisk base-URL for OpenGraph (så Discord-forhåndsvisning viser bildet riktig)
        if SITE_URL:
            base_url = SITE_URL
        else:
            proto = self.headers.get("X-Forwarded-Proto", "https" if SERVER_ADDRESS != "localhost" else "http")
            host_header = self.headers.get("Host") or SERVER_ADDRESS
            base_url = f"{proto}://{host_header}"

        modpack = get_modpack_info()
        version_label = modpack["version"] if modpack else "1.0.0"
        mc_version = modpack["mcVersion"] if modpack else "26.3"

        html = (
            html.replace("__SERVER_ADDRESS__", SERVER_ADDRESS)
            .replace("__BASE_URL__", base_url)
            .replace("__PACK_VERSION__", version_label)
            .replace("__MC_VERSION__", mc_version)
        )
        body = html.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _handle_request(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        if path in ("/", "/index.html"):
            self._serve_index()
            return

        if path == "/health":
            self._send_json({"ok": True})
            return

        if path == "/api/info":
            self._send_json(
                {
                    "serverAddress": SERVER_ADDRESS,
                    "modpack": get_modpack_info(),
                    "status": get_server_status(),
                },
                cache_control="no-store",
            )
            return

        if path == "/download/latest.mrpack":
            mrpack = find_latest_mrpack()
            if mrpack is None:
                self.send_error(HTTPStatus.NOT_FOUND, "Ingen .mrpack-fil funnet i dist/")
                return
            self._send_file(
                mrpack,
                content_type="application/x-modrinth-modpack+zip",
                download_name=mrpack.name,
                cache_control="no-cache",
            )
            return

        if path.startswith("/download/"):
            requested_name = Path(path).name
            if requested_name.endswith(".mrpack"):
                candidate = (MODPACKS_DIR / requested_name).resolve()
                if candidate.parent == MODPACKS_DIR.resolve() and candidate.is_file():
                    self._send_file(
                        candidate,
                        content_type="application/x-modrinth-modpack+zip",
                        download_name=candidate.name,
                        cache_control="no-cache",
                    )
                    return
            self.send_error(HTTPStatus.NOT_FOUND, "Modpack-filen ble ikke funnet")
            return

        if path in ("/assets/icon.png", "/favicon.ico"):
            icon_path = MODPACKS_DIR / "icon.png"
            if not icon_path.is_file():
                icon_path = DEFAULT_SERVER_ICON
            self._send_file(icon_path, content_type="image/png", cache_control="public, max-age=3600")
            return

        if path.startswith("/assets/"):
            rel = posixpath.normpath(path[len("/assets/"):]).lstrip("/")
            if ".." in rel.split("/"):
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            target = (STATIC_DIR / rel).resolve()
            if STATIC_DIR.resolve() in target.parents and target.is_file():
                self._send_file(target, cache_control="public, max-age=300")
                return

        self.send_error(HTTPStatus.NOT_FOUND, "Siden finnes ikke")

    def do_GET(self) -> None:
        self._handle_request()

    def do_HEAD(self) -> None:
        self._handle_request()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    server = ThreadingHTTPServer((HOST, PORT), DritaWebHandler)
    print(f"[Drita Jule Web] Nettside kjorer pa http://{HOST}:{PORT}", flush=True)
    print(f"[Drita Jule Web] Serveradresse: {SERVER_ADDRESS} | MC-status: {MC_HOST}:{MC_PORT}", flush=True)
    print(f"[Drita Jule Web] Modpack-mappe: {MODPACKS_DIR.resolve()}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopper webserver...")
        server.server_close()


if __name__ == "__main__":
    main()
