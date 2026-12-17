#!/usr/bin/env python3
"""
Drita Jule SMP - Lokalt Admin Dashboard (kjører kun på 127.0.0.1)
Styrer Minecraft-serveren, backups, Chunky, BlueMap, spark og RCON over din lokale SSH-nøkkel.
Ingen eksterne Python-pakker kreves.
"""
import base64
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
CONFIG_PATH = SCRIPTS_DIR / "admin-config.json"
EXAMPLE_PATH = SCRIPTS_DIR / "admin-config.example.json"
ICON_PATH = ROOT / "dist" / "icon.png"

ALLOWED_CONTAINERS = {
    "drita-jule-smp",
    "drita-jule-backups",
    "drita-jule-web",
    "drita-jule-caddy",
}

ANSI_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text or "")


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        print(f"[FEIL] Fant ikke {CONFIG_PATH}. Kopier {EXAMPLE_PATH.name} til {CONFIG_PATH.name} og fyll inn IP + SSH-nøkkel.")
        sys.exit(1)
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


CFG = load_config()


def run_ssh(remote_cmd: str, timeout: int = 25) -> dict:
    cmd = [
        "ssh",
        "-n",
        "-i", CFG["key_path"],
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=8",
        "-o", "ServerAliveInterval=5",
        "-o", "ServerAliveCountMax=2",
        f"{CFG['user']}@{CFG['host']}",
        remote_cmd,
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        return {
            "ok": proc.returncode == 0,
            "code": proc.returncode,
            "stdout": strip_ansi(proc.stdout).strip(),
            "stderr": strip_ansi(proc.stderr).strip(),
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": -1, "stdout": "", "stderr": f"Tidsavbrudd etter {timeout}s"}
    except Exception as exc:
        return {"ok": False, "code": -1, "stdout": "", "stderr": str(exc)}


def run_rcon(mc_command: str, timeout: int = 20) -> dict:
    cleaned = mc_command.strip().lstrip("/")
    if not cleaned:
        return {"ok": False, "code": 1, "stdout": "", "stderr": "Tom kommando"}
    quoted = shlex.quote(cleaned)

    # Async-kommandoer (spark, bluemap) svarer ofte etter RCON har lukket eller kun til server-konsollen.
    first_word = cleaned.split()[0].lower()
    if first_word in ("spark", "bluemap"):
        # Kjør via mc-send-to-console hvis pipe er aktiv, ellers rcon-cli, og les ferske logglinjer!
        remote = (
            "BEFORE=$(sudo docker logs drita-jule-smp 2>&1 | wc -l); "
            f"(sudo docker exec -u 1000 drita-jule-smp mc-send-to-console {quoted} 2>/dev/null "
            f"|| sudo docker exec drita-jule-smp rcon-cli {quoted}); "
            "sleep 1.2; "
            "AFTER=$(sudo docker logs drita-jule-smp 2>&1 | wc -l); "
            "DIFF=$((AFTER - BEFORE)); "
            "if [ \"$DIFF\" -gt 0 ]; then sudo docker logs --tail \"$DIFF\" drita-jule-smp 2>&1; fi"
        )
        res = run_ssh(remote, timeout=timeout)
        # Filtrer vekk RCON connect/disconnect-støy fra svaret
        if res["stdout"]:
            lines = [
                ln for ln in res["stdout"].splitlines()
                if "Thread RCON Client" not in ln and "RCON Listener" not in ln
            ]
            res["stdout"] = "\n".join(lines).strip()
        return res

    return run_ssh(f"sudo docker exec drita-jule-smp rcon-cli {quoted}", timeout=timeout)


def get_overview() -> dict:
    # Bruker mc-monitor status (ren Minecraft-ping) i stedet for RCON -> NULL RCON-spam i serverloggen!
    script = (
        "echo '===PS===' && "
        "sudo docker ps -a --format '{{.Names}}|{{.Status}}|{{.State}}' && "
        "echo '===STATS===' && "
        "sudo docker stats --no-stream --format '{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.MemPerc}}' && "
        "echo '===DISK===' && "
        "df -h / | tail -n 1 && "
        "echo '===MEM===' && "
        "free -h | awk '/^Mem:/ {print $3 \" / \" $2}' && "
        "echo '===UPTIME===' && "
        "uptime -p && "
        "echo '===STATUS===' && "
        "(sudo docker exec drita-jule-smp mc-monitor status --host localhost --port 25565 --json 2>/dev/null || echo '{}')"
    )
    res = run_ssh(script, timeout=20)
    if not res["ok"] and not res["stdout"]:
        return {"ok": False, "error": res["stderr"] or "Kunne ikke koble til serveren via SSH"}

    sections = {}
    current = None
    for line in res["stdout"].splitlines():
        m = re.match(r"^===([A-Z]+)===$", line.strip())
        if m:
            current = m.group(1)
            sections[current] = []
        elif current is not None:
            sections[current].append(line)

    stats_map = {}
    for line in sections.get("STATS", []):
        parts = line.split("|")
        if len(parts) >= 4:
            stats_map[parts[0]] = {
                "cpu": parts[1],
                "mem": parts[2],
                "mem_perc": parts[3],
            }

    containers = []
    for line in sections.get("PS", []):
        parts = line.split("|")
        if len(parts) >= 3 and parts[0] in ALLOWED_CONTAINERS:
            st = stats_map.get(parts[0], {})
            containers.append({
                "name": parts[0],
                "status": parts[1],
                "state": parts[2],
                "cpu": st.get("cpu", "-"),
                "mem": st.get("mem", "-"),
                "mem_perc": st.get("mem_perc", "-"),
            })

    disk_raw = " ".join(sections.get("DISK", [])).split()
    disk = {
        "size": disk_raw[1] if len(disk_raw) > 4 else "-",
        "used": disk_raw[2] if len(disk_raw) > 4 else "-",
        "avail": disk_raw[3] if len(disk_raw) > 4 else "-",
        "perc": disk_raw[4] if len(disk_raw) > 4 else "-",
    }

    mc_players = {"online": 0, "max": 12, "names": []}
    status_raw = "".join(sections.get("STATUS", [])).strip()
    try:
        st_json = json.loads(status_raw)
        pinfo = st_json.get("server_info", {}).get("players", {})
        mc_players["online"] = int(pinfo.get("online", 0))
        mc_players["max"] = int(pinfo.get("max", 12))
        sample = pinfo.get("Sample") or pinfo.get("sample") or []
        mc_players["names"] = [s.get("name", "") for s in sample if s.get("name")]
    except Exception:
        pass

    return {
        "ok": True,
        "host": CFG["host"],
        "site_url": CFG.get("site_url", f"http://{CFG['host']}"),
        "fallback_url": CFG.get("fallback_url", f"http://{CFG['host']}"),
        "containers": containers,
        "disk": disk,
        "host_mem": " ".join(sections.get("MEM", [])).strip() or "-",
        "uptime": " ".join(sections.get("UPTIME", [])).strip() or "-",
        "players": mc_players,
    }


def get_player_history() -> dict:
    py_remote = """
import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

base = Path('/home/ubuntu/drita-jule-smp/server/data')
uc_path = base / 'usercache.json'
names_by_uuid = {}
if uc_path.exists():
    for entry in json.loads(uc_path.read_text(encoding='utf-8')):
        names_by_uuid[entry['uuid'].lower()] = entry['name']

stats_dir = base / 'world' / 'players' / 'stats'
if not stats_dir.exists():
    stats_dir = base / 'world' / 'stats'

tz = ZoneInfo('Europe/Oslo')
players = []
seen = set()
if stats_dir.exists():
    for sf in stats_dir.glob('*.json'):
        uuid = sf.stem.lower()
        seen.add(uuid)
        name = names_by_uuid.get(uuid, uuid[:8])
        d = json.loads(sf.read_text(encoding='utf-8')).get('stats', {})
        custom = d.get('minecraft:custom', {})
        ticks = custom.get('minecraft:play_time', custom.get('minecraft:play_one_minute', 0))
        mins = int(ticks / 20.0 / 60.0)
        deaths = int(custom.get('minecraft:deaths', 0))
        mob_kills = int(custom.get('minecraft:mob_kills', 0))
        mtime = sf.stat().st_mtime
        last_seen = datetime.fromtimestamp(mtime, tz=timezone.utc).astimezone(tz).strftime('%d.%m.%Y %H:%M')
        players.append({
            'name': name,
            'uuid': uuid,
            'minutes': mins,
            'deaths': deaths,
            'mob_kills': mob_kills,
            'last_seen': last_seen,
            'mtime': mtime,
        })

for uuid, name in names_by_uuid.items():
    if uuid not in seen:
        players.append({
            'name': name,
            'uuid': uuid,
            'minutes': 0,
            'deaths': 0,
            'mob_kills': 0,
            'last_seen': '-',
            'mtime': 0,
        })

players.sort(key=lambda x: (x['minutes'], x['mtime']), reverse=True)
print(json.dumps({'ok': True, 'players': players}))
"""
    b64 = base64.b64encode(py_remote.encode("utf-8")).decode("ascii")
    res = run_ssh(f"echo {b64} | base64 -d | python3", timeout=15)
    if not res["ok"] or not res["stdout"]:
        return {"ok": False, "error": res["stderr"] or "Kunne ikke lese spillerhistorikk", "players": []}
    try:
        return json.loads(res["stdout"])
    except Exception as exc:
        return {"ok": False, "error": str(exc), "players": []}


def build_motd_mcfunction(cfg: dict) -> str:
    if not cfg.get("enabled", True):
        return "# Join-MOTD er deaktivert\n"
    title = str(cfg.get("title", "Velkommen til Drita Jule SMP!")).strip()
    lines = [str(ln).strip() for ln in cfg.get("lines", []) if str(ln).strip()]
    cmds = [
        'tellraw @s ""',
        'tellraw @s [{"text":"❄ ","color":"aqua"},{"text":"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━","color":"dark_aqua","strikethrough":true},{"text":" ❄","color":"aqua"}]',
        'tellraw @s ' + json.dumps([
            {"text": "  🎄 ", "color": "green"},
            {"text": title, "color": "gold", "bold": True},
        ], ensure_ascii=False),
        'tellraw @s ""',
    ]
    for ln in lines:
        cmds.append('tellraw @s ' + json.dumps([
            {"text": "  • ", "color": "aqua"},
            {"text": ln, "color": "white"},
        ], ensure_ascii=False))
    cmds.extend([
        'tellraw @s ""',
        'tellraw @s [{"text":"❄ ","color":"aqua"},{"text":"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━","color":"dark_aqua","strikethrough":true},{"text":" ❄","color":"aqua"}]',
        'tellraw @s ""',
    ])
    return "\n".join(cmds) + "\n"


def get_join_motd() -> dict:
    res = run_ssh("cat ~/drita-jule-smp/server/data/config/drita-motd.json 2>/dev/null || echo '{}'", timeout=12)
    try:
        data = json.loads(res["stdout"] or "{}")
    except Exception:
        data = {}
    return {
        "ok": True,
        "enabled": bool(data.get("enabled", True)),
        "title": data.get("title", "Velkommen til Drita Jule SMP!"),
        "lines": data.get("lines", []),
    }


def save_join_motd(cfg: dict) -> dict:
    clean_cfg = {
        "enabled": bool(cfg.get("enabled", True)),
        "title": str(cfg.get("title", "Velkommen til Drita Jule SMP!")).strip(),
        "lines": [str(ln).strip() for ln in cfg.get("lines", []) if str(ln).strip()],
    }
    show_fn = build_motd_mcfunction(clean_cfg)
    py_remote = (
        "import json\n"
        "from pathlib import Path\n"
        "base = Path('/home/ubuntu/drita-jule-smp/server/data')\n"
        f"(base / 'config' / 'drita-motd.json').write_text({json.dumps(json.dumps(clean_cfg, indent=2, ensure_ascii=False), ensure_ascii=False)}, encoding='utf-8')\n"
        "dp = base / 'world' / 'datapacks' / 'drita_motd'\n"
        "(dp / 'data' / 'minecraft' / 'tags' / 'function').mkdir(parents=True, exist_ok=True)\n"
        "(dp / 'data' / 'drita_motd' / 'function').mkdir(parents=True, exist_ok=True)\n"
        "(dp / 'pack.mcmeta').write_text(json.dumps({'pack': {'description': 'Drita Jule SMP - Velkomstmelding ved innlogging', 'pack_format': 101, 'min_format': [82, 0], 'max_format': [120, 0]}}, indent=2, ensure_ascii=False), encoding='utf-8')\n"
        "(dp / 'data' / 'minecraft' / 'tags' / 'function' / 'load.json').write_text(json.dumps({'values': ['drita_motd:load']}, indent=2), encoding='utf-8')\n"
        "(dp / 'data' / 'minecraft' / 'tags' / 'function' / 'tick.json').write_text(json.dumps({'values': ['drita_motd:tick']}, indent=2), encoding='utf-8')\n"
        "(dp / 'data' / 'drita_motd' / 'function' / 'load.mcfunction').write_text('scoreboard objectives add drita_leave minecraft.custom:minecraft.leave_game\\nscoreboard objectives add drita_motd_delay dummy\\n', encoding='utf-8')\n"
        "(dp / 'data' / 'drita_motd' / 'function' / 'tick.mcfunction').write_text('execute as @a[tag=!drita_motd_seen] run function drita_motd:queue_join\\nexecute as @a[scores={drita_leave=1..}] run function drita_motd:queue_join\\nexecute as @a[scores={drita_motd_delay=1..}] run scoreboard players remove @s drita_motd_delay 1\\nexecute as @a[scores={drita_motd_delay=0}] run function drita_motd:deliver\\n', encoding='utf-8')\n"
        "(dp / 'data' / 'drita_motd' / 'function' / 'queue_join.mcfunction').write_text('tag @s add drita_motd_seen\\nscoreboard players set @s drita_leave 0\\nscoreboard players set @s drita_motd_delay 30\\n', encoding='utf-8')\n"
        "(dp / 'data' / 'drita_motd' / 'function' / 'deliver.mcfunction').write_text('scoreboard players reset @s drita_motd_delay\\nfunction drita_motd:show\\n', encoding='utf-8')\n"
        f"(dp / 'data' / 'drita_motd' / 'function' / 'show.mcfunction').write_text({json.dumps(show_fn, ensure_ascii=False)}, encoding='utf-8')\n"
    )
    b64 = base64.b64encode(py_remote.encode("utf-8")).decode("ascii")
    remote = (
        f"echo {b64} | base64 -d | sudo python3 && "
        "sudo chown -R 1000:1000 ~/drita-jule-smp/server/data/world/datapacks/drita_motd ~/drita-jule-smp/server/data/config/drita-motd.json && "
        "sudo docker exec drita-jule-smp rcon-cli 'reload'"
    )
    res = run_ssh(remote, timeout=25)
    return {"ok": res["ok"], "stdout": res["stdout"] or "Lagret og lastet inn på nytt!", "stderr": res["stderr"]}


def open_local_ssh_terminal() -> dict:
    ssh_cmd = f'ssh -i "{CFG["key_path"]}" {CFG["user"]}@{CFG["host"]}'
    try:
        if os.name == "nt":
            subprocess.Popen(
                ["cmd", "/c", "start", "Drita Jule SMP - SSH", "powershell", "-NoExit", "-Command", ssh_cmd],
                shell=False,
            )
            return {"ok": True, "stdout": "Åpnet nytt PowerShell SSH-vindu!"}
        return {"ok": False, "stderr": "Støttes kun på Windows"}
    except Exception as exc:
        return {"ok": False, "stderr": str(exc)}


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="no">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Drita Jule SMP – Server Dashboard</title>
<link rel="icon" type="image/png" href="/icon.png" />
<style>
  :root {
    --bg: #08101c;
    --bg2: #0f1b2e;
    --card: rgba(18, 31, 52, 0.85);
    --border: rgba(148, 197, 255, 0.16);
    --text: #eef6ff;
    --muted: #93abc9;
    --ice: #5ce1ff;
    --green: #3ddc97;
    --red: #ff5c72;
    --gold: #ffd166;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
    background: radial-gradient(circle at 15% 0%, #162b4d 0%, var(--bg) 55%),
                radial-gradient(circle at 90% 10%, #2a1220 0%, transparent 40%);
    color: var(--text);
    min-height: 100vh;
  }
  .wrap { max-width: 1280px; margin: 0 auto; padding: 20px; }
  header {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 16px; padding: 16px 20px; margin-bottom: 18px;
    background: var(--card); border: 1px solid var(--border); border-radius: 16px;
    backdrop-filter: blur(12px);
  }
  .brand { display: flex; align-items: center; gap: 14px; }
  .brand img { width: 52px; height: 52px; border-radius: 12px; border: 2px solid rgba(255,255,255,0.2); }
  .brand h1 { margin: 0; font-size: 20px; letter-spacing: 0.3px; }
  .brand .sub { font-size: 13px; color: var(--muted); margin-top: 2px; }
  .top-links { display: flex; flex-wrap: wrap; gap: 8px; }
  .btn {
    appearance: none; border: 1px solid var(--border); background: rgba(255,255,255,0.06);
    color: var(--text); padding: 9px 14px; border-radius: 10px; font-size: 13px; font-weight: 600;
    cursor: pointer; text-decoration: none; display: inline-flex; align-items: center; gap: 6px;
    transition: all 0.15s ease;
  }
  .btn:hover { background: rgba(92, 225, 255, 0.16); border-color: rgba(92, 225, 255, 0.45); transform: translateY(-1px); }
  .btn:disabled { opacity: 0.5; cursor: wait; transform: none; }
  .btn-green { background: rgba(61, 220, 151, 0.16); border-color: rgba(61, 220, 151, 0.4); color: #b8ffe0; }
  .btn-green:hover { background: rgba(61, 220, 151, 0.28); }
  .btn-red { background: rgba(255, 92, 114, 0.16); border-color: rgba(255, 92, 114, 0.4); color: #ffd0d7; }
  .btn-red:hover { background: rgba(255, 92, 114, 0.28); }
  .btn-gold { background: rgba(255, 209, 102, 0.16); border-color: rgba(255, 209, 102, 0.4); color: #fff0c2; }
  .btn-gold:hover { background: rgba(255, 209, 102, 0.28); }
  .btn-ice { background: rgba(92, 225, 255, 0.16); border-color: rgba(92, 225, 255, 0.4); color: #d6f7ff; }

  .grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; margin-bottom: 18px; }
  .grid-2 { display: grid; grid-template-columns: 1.1fr 1fr; gap: 16px; margin-bottom: 18px; }
  @media (max-width: 920px) { .grid-2 { grid-template-columns: 1fr; } }

  .card {
    background: var(--card); border: 1px solid var(--border); border-radius: 16px;
    padding: 16px 18px; backdrop-filter: blur(10px);
  }
  .card h2 {
    margin: 0 0 12px 0; font-size: 14px; text-transform: uppercase; letter-spacing: 0.8px;
    color: var(--ice); display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px;
  }
  .stat-val { font-size: 24px; font-weight: 700; margin-bottom: 4px; }
  .stat-sub { font-size: 12px; color: var(--muted); }

  .container-row {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 9px 10px; border-radius: 10px; background: rgba(0,0,0,0.22); margin-bottom: 8px;
    font-size: 13px;
  }
  .container-row:last-child { margin-bottom: 0; }
  .dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; margin-right: 8px; }
  .dot.up { background: var(--green); box-shadow: 0 0 8px var(--green); }
  .dot.down { background: var(--red); box-shadow: 0 0 8px var(--red); }
  .pill { font-size: 11px; padding: 3px 8px; border-radius: 999px; background: rgba(255,255,255,0.08); color: var(--muted); }

  .btn-group { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
  .btn-group:last-child { margin-bottom: 0; }
  .label-sm { font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.7px; margin: 10px 0 6px; }

  .input-row { display: flex; gap: 8px; margin-bottom: 10px; }
  input[type="text"], select {
    flex: 1; background: rgba(0,0,0,0.35); border: 1px solid var(--border); color: var(--text);
    padding: 9px 12px; border-radius: 10px; font-size: 13px; outline: none;
  }
  input[type="text"]:focus, select:focus { border-color: var(--ice); }

  .console-out, .log-box {
    background: #050a12; border: 1px solid rgba(148, 197, 255, 0.14); border-radius: 12px;
    padding: 12px; font-family: 'Cascadia Code', Consolas, monospace; font-size: 12px;
    line-height: 1.45; white-space: pre-wrap; word-break: break-word; overflow-y: auto;
  }
  .console-out { height: 210px; color: #cde8ff; margin-bottom: 10px; }
  .log-box { height: 340px; color: #b9d1ea; }
  .toast {
    position: fixed; bottom: 20px; right: 20px; background: #10243d; border: 1px solid var(--ice);
    color: var(--text); padding: 12px 16px; border-radius: 12px; font-size: 13px; font-weight: 600;
    box-shadow: 0 10px 30px rgba(0,0,0,0.5); opacity: 0; transform: translateY(10px);
    transition: all 0.2s ease; pointer-events: none; z-index: 99;
  }
  .toast.show { opacity: 1; transform: translateY(0); }
  .player-chip {
    display: inline-block; padding: 3px 9px; margin: 2px 4px 2px 0; border-radius: 999px;
    background: rgba(61, 220, 151, 0.18); border: 1px solid rgba(61, 220, 151, 0.35);
    color: #c8ffe7; font-size: 12px; cursor: pointer;
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <img src="/icon.png" alt="Drita" />
      <div>
        <h1>Drita Jule SMP – Admin Dashboard</h1>
        <div class="sub" id="sub-host">Kobler til Oracle Cloud...</div>
      </div>
    </div>
    <div class="top-links">
      <a class="btn btn-ice" id="link-site" href="#" target="_blank">🌐 Nettside</a>
      <a class="btn btn-gold" id="link-map" href="#" target="_blank">🗺️ BlueMap 3D</a>
      <button class="btn" onclick="openSsh()">💻 Åpne SSH</button>
      <button class="btn btn-green" onclick="refreshAll()">🔄 Oppdater nå</button>
    </div>
  </header>

  <div class="grid-4">
    <div class="card">
      <h2>Spillere pålogget</h2>
      <div class="stat-val" id="stat-players">–</div>
      <div class="stat-sub" id="stat-player-list">Laster...</div>
    </div>
    <div class="card">
      <h2>Minecraft RAM & CPU</h2>
      <div class="stat-val" id="stat-mc-mem">–</div>
      <div class="stat-sub" id="stat-mc-cpu">CPU: –</div>
    </div>
    <div class="card">
      <h2>Server RAM & Disk</h2>
      <div class="stat-val" id="stat-disk">–</div>
      <div class="stat-sub" id="stat-host-mem">Vert-RAM: –</div>
    </div>
    <div class="card">
      <h2>Oppetid</h2>
      <div class="stat-val" style="font-size:18px" id="stat-uptime">–</div>
      <div class="stat-sub" id="stat-sync">Auto-oppdatering hvert 20s</div>
    </div>
  </div>

  <div class="grid-2">
    <div class="card">
      <h2>Server-styring & Hurtigknapper</h2>

      <div class="label-sm">Drift & Oppdatering</div>
      <div class="btn-group">
        <button class="btn btn-gold" onclick="doAction('restart', 'Starter Minecraft på nytt...')">🔄 Restart MC</button>
        <button class="btn btn-green" onclick="doAction('start', 'Starter Minecraft...')">▶️ Start MC</button>
        <button class="btn btn-red" onclick="doAction('stop', 'Stopper Minecraft...', true)">⏹️ Stopp MC</button>
        <button class="btn btn-ice" onclick="doAction('deploy', 'Henter siste fra GitHub og oppdaterer containere...', true)">🚀 Git Pull & Oppdater</button>
        <button class="btn" onclick="doAction('backup', 'Kjører manuell backup nå...')">💾 Ta Backup nå</button>
      </div>

      <div class="label-sm">Chunky, BlueMap & Ytelse</div>
      <div class="btn-group">
        <button class="btn" onclick="sendRcon('chunky progress')">🗺️ Chunky Status</button>
        <button class="btn" onclick="sendRcon('chunky pause')">⏸️ Pause Chunky</button>
        <button class="btn" onclick="sendRcon('chunky continue')">▶️ Fortsett Chunky</button>
        <button class="btn" onclick="sendRcon('bluemap')">🌍 BlueMap Status</button>
        <button class="btn" onclick="sendRcon('bluemap reload')">♻️ BlueMap Reload</button>
        <button class="btn" onclick="sendRcon('spark tps')">⚡ Spark TPS</button>
        <button class="btn" onclick="sendRcon('spark health')">🩺 Spark Health</button>
      </div>

      <div class="label-sm">Verden & Whitelist</div>
      <div class="btn-group">
        <button class="btn" onclick="sendRcon('time set day')">☀️ Dag</button>
        <button class="btn" onclick="sendRcon('time set night')">🌙 Natt</button>
        <button class="btn" onclick="sendRcon('weather clear')">🌤️ Klarvær</button>
        <button class="btn" onclick="sendRcon('weather rain')">❄️ Snøvær</button>
        <button class="btn" onclick="sendRcon('save-all')">💾 Save-All</button>
        <button class="btn btn-green" onclick="sendRcon('whitelist off')">🔓 Whitelist AV</button>
        <button class="btn btn-red" onclick="sendRcon('whitelist on')">🔒 Whitelist PÅ</button>
      </div>

      <div class="label-sm">Send melding til alle i Minecraft-chat (/say)</div>
      <div class="input-row">
        <input type="text" id="say-input" placeholder="F.eks: Serveren restartes om 2 minutter!" onkeydown="if(event.key==='Enter') sendSay()" />
        <button class="btn btn-ice" onclick="sendSay()">📢 Send</button>
      </div>

      <div class="label-sm">Spiller-handlinger (klikk på en spiller over eller skriv navn)</div>
      <div class="input-row">
        <input type="text" id="player-input" placeholder="Minecraft-brukernavn..." />
      </div>
      <div class="btn-group">
        <button class="btn btn-gold" onclick="playerCmd('op')">👑 Gi OP</button>
        <button class="btn" onclick="playerCmd('deop')">Fjern OP</button>
        <button class="btn btn-green" onclick="playerCmd('whitelist add')">➕ Whitelist</button>
        <button class="btn btn-red" onclick="playerCmd('kick')">👢 Kick</button>
        <button class="btn btn-red" onclick="playerCmd('ban', true)">🔨 Ban</button>
      </div>
    </div>

    <div class="card">
      <h2>Containere & RCON-konsoll</h2>
      <div id="containers-list" style="margin-bottom:14px;">Laster containere...</div>

      <div class="label-sm">Konsoll (svar på kommandoer)</div>
      <div class="console-out" id="console-out">Klar! Skriv en Minecraft-kommando under (uten /), f.eks. "list", "spark tps" eller "ledger status".</div>
      <div class="input-row" style="margin-bottom:0;">
        <input type="text" id="rcon-input" placeholder="Kommando, f.eks: ledger status" onkeydown="handleRconKey(event)" />
        <button class="btn btn-ice" onclick="submitRconInput()">Kjør</button>
      </div>
    </div>
  </div>

  <div class="card" style="margin-bottom:18px;">
    <h2>
      <span>📢 Velkomstmelding ved innlogging (Join-MOTD)</span>
      <label style="font-size:12px; color:var(--muted); text-transform:none; letter-spacing:0; display:flex; align-items:center; gap:6px; cursor:pointer;">
        <input type="checkbox" id="motd-enabled" checked /> Aktiv ved innlogging
      </label>
    </h2>
    <div class="input-row">
      <input type="text" id="motd-title" placeholder="Overskrift, f.eks: Velkommen til Drita Jule SMP!" />
    </div>
    <textarea id="motd-lines" rows="4" style="width:100%; background:rgba(0,0,0,0.35); border:1px solid var(--border); color:var(--text); padding:10px 12px; border-radius:10px; font-size:13px; font-family:inherit; resize:vertical; margin-bottom:10px;" placeholder="Én melding per linje..."></textarea>
    <div class="btn-group" style="margin-bottom:0;">
      <button class="btn btn-green" onclick="saveMotd()">💾 Lagre &amp; Aktiver (uten restart)</button>
      <button class="btn btn-gold" onclick="sendRcon('execute as @a run function drita_motd:show')">📣 Send til alle pålogget nå</button>
    </div>
  </div>

  <div class="card" style="margin-bottom:18px;">
    <h2>
      <span>Spillere som har spilt (Historikk &amp; Spilletid)</span>
      <button class="btn" style="padding:5px 10px; font-size:12px;" onclick="refreshPlayers()">🔄 Oppdater spillere</button>
    </h2>
    <div id="player-history-box" style="overflow-x:auto;">Laster spillerhistorikk...</div>
  </div>

  <div class="card">
    <h2>
      <span>Live Server-logg</span>
      <span style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
        <select id="log-container" onchange="refreshLogs()" style="padding:5px 10px; font-size:12px;">
          <option value="drita-jule-smp">drita-jule-smp (Minecraft)</option>
          <option value="drita-jule-backups">drita-jule-backups</option>
          <option value="drita-jule-web">drita-jule-web</option>
          <option value="drita-jule-caddy">drita-jule-caddy</option>
        </select>
        <input type="text" id="log-filter" placeholder="Filtrer logg..." oninput="renderLogs()" style="width:150px; padding:5px 10px; font-size:12px;" />
        <label style="font-size:12px; color:var(--muted); text-transform:none; letter-spacing:0; display:flex; align-items:center; gap:5px; cursor:pointer;">
          <input type="checkbox" id="hide-rcon" checked onchange="renderLogs()" /> Skjul RCON-støy
        </label>
        <label style="font-size:12px; color:var(--muted); text-transform:none; letter-spacing:0; display:flex; align-items:center; gap:5px; cursor:pointer;">
          <input type="checkbox" id="auto-log" checked /> Auto (8s)
        </label>
        <button class="btn" style="padding:5px 10px; font-size:12px;" onclick="refreshLogs()">Oppdater</button>
      </span>
    </h2>
    <div class="log-box" id="log-box">Laster logg...</div>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
let rawLogText = "";
let cmdHistory = [];
let histIdx = -1;
let overviewBusy = false;
let logsBusy = false;

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => el.classList.remove("show"), 3200);
}

function appendConsole(cmd, text, isErr) {
  const box = document.getElementById("console-out");
  const ts = new Date().toLocaleTimeString("no-NO");
  const prefix = `[${ts}] > ${cmd}\n`;
  box.textContent += `\n${prefix}${text || (isErr ? "(feil)" : "(OK)")}\n`;
  box.scrollTop = box.scrollHeight;
}

async function apiPost(path, body) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {})
  });
  return res.json();
}

async function refreshOverview() {
  if (overviewBusy) return;
  overviewBusy = true;
  try {
    const d = await (await fetch("/api/overview")).json();
    if (!d.ok) {
      document.getElementById("sub-host").textContent = "SSH-feil: " + (d.error || "ukjent");
      return;
    }
    document.getElementById("sub-host").textContent = `Oracle Cloud (${d.host}) • Tilkoblet via lokal SSH-nøkkel`;
    const baseUrl = d.site_url || d.fallback_url || ("http://" + d.host);
    document.getElementById("link-site").href = baseUrl + "/";
    document.getElementById("link-map").href = baseUrl + "/map/";

    document.getElementById("stat-players").textContent = `${d.players.online} / ${d.players.max}`;
    latestOnlineNames = d.players.names || [];
    const pList = document.getElementById("stat-player-list");
    if (d.players.names.length) {
      pList.innerHTML = d.players.names.map(n => `<span class="player-chip" onclick="selectPlayer('${n.replace(/'/g, '')}')">${n}</span>`).join("");
    } else if (d.players.online > 0) {
      pList.textContent = `${d.players.online} pålogget`;
    } else {
      pList.textContent = "Ingen pålogget akkurat nå";
    }

    const mc = d.containers.find(c => c.name === "drita-jule-smp");
    document.getElementById("stat-mc-mem").textContent = mc ? mc.mem : "OFFLINE";
    document.getElementById("stat-mc-cpu").textContent = mc ? `CPU: ${mc.cpu} • ${mc.status}` : "Ikke kjørende";

    document.getElementById("stat-disk").textContent = `${d.disk.used} / ${d.disk.size} (${d.disk.perc})`;
    document.getElementById("stat-host-mem").textContent = `Total server-RAM: ${d.host_mem}`;
    document.getElementById("stat-uptime").textContent = d.uptime;
    document.getElementById("stat-sync").textContent = "Sist oppdatert " + new Date().toLocaleTimeString("no-NO");

    const listEl = document.getElementById("containers-list");
    listEl.innerHTML = d.containers.map(c => {
      const up = c.state === "running";
      return `<div class="container-row">
        <div><span class="dot ${up ? 'up' : 'down'}"></span><strong>${c.name}</strong></div>
        <div style="display:flex; gap:6px; align-items:center;">
          <span class="pill">${c.cpu}</span>
          <span class="pill">${c.mem}</span>
          <span class="pill">${c.status}</span>
        </div>
      </div>`;
    }).join("");
  } catch (e) {
    document.getElementById("sub-host").textContent = "Kunne ikke nå lokal dashboard-server";
  } finally {
    overviewBusy = false;
  }
}

async function refreshLogs() {
  if (logsBusy) return;
  logsBusy = true;
  const container = document.getElementById("log-container").value;
  try {
    const d = await (await fetch(`/api/logs?container=${encodeURIComponent(container)}&tail=200`)).json();
    rawLogText = d.stdout || d.stderr || "(tom logg)";
    renderLogs();
  } catch (e) {
    document.getElementById("log-box").textContent = "Feil ved henting av logg: " + e;
  } finally {
    logsBusy = false;
  }
}

function renderLogs() {
  const box = document.getElementById("log-box");
  const filter = document.getElementById("log-filter").value.trim().toLowerCase();
  const hideRcon = document.getElementById("hide-rcon").checked;
  const wasAtBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  let lines = rawLogText.split("\n");
  if (hideRcon) {
    lines = lines.filter(l => !l.includes("Thread RCON Client") && !l.includes("RCON Listener"));
  }
  if (filter) {
    lines = lines.filter(l => l.toLowerCase().includes(filter));
  }
  box.textContent = lines.join("\n") || "(ingen logglinjer etter filter)";
  if (wasAtBottom) box.scrollTop = box.scrollHeight;
}

async function sendRcon(cmd) {
  showToast("Kjører: /" + cmd);
  const res = await apiPost("/api/rcon", { command: cmd });
  appendConsole("/" + cmd, res.stdout || res.stderr, !res.ok);
  setTimeout(refreshLogs, 500);
  if (cmd.startsWith("whitelist") || cmd.startsWith("kick") || cmd.startsWith("ban")) {
    setTimeout(refreshOverview, 800);
  }
}

function submitRconInput() {
  const inp = document.getElementById("rcon-input");
  const cmd = inp.value.trim();
  if (!cmd) return;
  cmdHistory.unshift(cmd);
  histIdx = -1;
  inp.value = "";
  sendRcon(cmd);
}

function handleRconKey(e) {
  const inp = document.getElementById("rcon-input");
  if (e.key === "Enter") {
    submitRconInput();
  } else if (e.key === "ArrowUp" && cmdHistory.length) {
    histIdx = Math.min(histIdx + 1, cmdHistory.length - 1);
    inp.value = cmdHistory[histIdx];
    e.preventDefault();
  } else if (e.key === "ArrowDown") {
    histIdx = Math.max(histIdx - 1, -1);
    inp.value = histIdx === -1 ? "" : cmdHistory[histIdx];
    e.preventDefault();
  }
}

function sendSay() {
  const inp = document.getElementById("say-input");
  const msg = inp.value.trim();
  if (!msg) return;
  inp.value = "";
  sendRcon("say " + msg);
}

function selectPlayer(name) {
  document.getElementById("player-input").value = name;
  showToast("Valgte spiller: " + name);
}

function playerCmd(action, askConfirm) {
  const name = document.getElementById("player-input").value.trim();
  if (!name) { showToast("Skriv inn et Minecraft-brukernavn først!"); return; }
  if (askConfirm && !confirm(`Er du sikker på at du vil kjøre "${action} ${name}"?`)) return;
  sendRcon(`${action} ${name}`);
}

async function doAction(action, label, askConfirm) {
  if (askConfirm && !confirm(`Bekreft handling: ${label}`)) return;
  showToast(label);
  appendConsole("ACTION: " + action, "Kjører på serveren...");
  const res = await apiPost("/api/action", { action });
  appendConsole("RESULT: " + action, (res.stdout + "\n" + res.stderr).trim(), !res.ok);
  showToast(res.ok ? "Ferdig: " + action : "Feil under " + action);
  setTimeout(refreshAll, 1500);
}

async function openSsh() {
  const res = await apiPost("/api/ssh-terminal", {});
  showToast(res.stdout || res.stderr || "Åpnet SSH");
}

let latestOnlineNames = [];

async function refreshPlayers() {
  try {
    const d = await (await fetch("/api/players")).json();
    const box = document.getElementById("player-history-box");
    if (!d.ok || !d.players.length) {
      box.innerHTML = `<div class="stat-sub">${d.error || "Ingen spillere registrert ennå."}</div>`;
      return;
    }
    const rows = d.players.map(p => {
      const h = Math.floor(p.minutes / 60);
      const m = p.minutes % 60;
      const timeStr = h > 0 ? `${h}t ${String(m).padStart(2, "0")}m` : `${m}m`;
      const isOnline = latestOnlineNames.includes(p.name);
      const badge = isOnline
        ? `<span class="dot up"></span><span style="color:var(--green);font-weight:700;">Online</span>`
        : `<span class="dot" style="background:#536a87;"></span><span style="color:var(--muted);">Offline</span>`;
      const safeName = p.name.replace(/'/g, "");
      return `<tr style="border-top:1px solid rgba(148,197,255,0.1); cursor:pointer;" onclick="selectPlayer('${safeName}')">
        <td style="padding:8px 10px; font-weight:700;">${p.name}</td>
        <td style="padding:8px 10px;">${badge}</td>
        <td style="padding:8px 10px; color:var(--ice); font-weight:600;">${timeStr}</td>
        <td style="padding:8px 10px;">${p.mob_kills}</td>
        <td style="padding:8px 10px;">${p.deaths}</td>
        <td style="padding:8px 10px; color:var(--muted);">${p.last_seen}</td>
      </tr>`;
    }).join("");
    box.innerHTML = `<table style="width:100%; border-collapse:collapse; font-size:13px; text-align:left;">
      <thead>
        <tr style="color:var(--muted); font-size:11px; text-transform:uppercase; letter-spacing:0.6px;">
          <th style="padding:6px 10px;">Spiller (klikk for å velge)</th>
          <th style="padding:6px 10px;">Status</th>
          <th style="padding:6px 10px;">Spilletid</th>
          <th style="padding:6px 10px;">Mobs drept</th>
          <th style="padding:6px 10px;">Dødsfall</th>
          <th style="padding:6px 10px;">Sist aktiv</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>`;
  } catch (e) {}
}

async function refreshMotd() {
  try {
    const d = await (await fetch("/api/motd")).json();
    if (!d.ok) return;
    document.getElementById("motd-enabled").checked = !!d.enabled;
    document.getElementById("motd-title").value = d.title || "";
    document.getElementById("motd-lines").value = (d.lines || []).join("\n");
  } catch (e) {}
}

async function saveMotd() {
  const enabled = document.getElementById("motd-enabled").checked;
  const title = document.getElementById("motd-title").value.trim();
  const lines = document.getElementById("motd-lines").value.split("\n").map(s => s.trim()).filter(Boolean);
  showToast("Lagrer Join-MOTD og kjører /reload...");
  const res = await apiPost("/api/motd", { enabled, title, lines });
  appendConsole("JOIN-MOTD", (res.stdout || res.stderr || "OK"), !res.ok);
  showToast(res.ok ? "Join-MOTD lagret og aktivert!" : "Feil ved lagring av MOTD");
}

function refreshAll() {
  refreshOverview();
  refreshPlayers();
  refreshMotd();
  refreshLogs();
}

refreshAll();
setInterval(refreshOverview, 20000);
setInterval(() => { if (document.getElementById("auto-log").checked) refreshLogs(); }, 8000);
</script>
</body>
</html>
"""


class AdminHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _send_json(self, obj: dict, status: int = 200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            raw = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif parsed.path == "/icon.png" and ICON_PATH.exists():
            raw = ICON_PATH.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif parsed.path == "/api/overview":
            self._send_json(get_overview())
        elif parsed.path == "/api/players":
            self._send_json(get_player_history())
        elif parsed.path == "/api/motd":
            self._send_json(get_join_motd())
        elif parsed.path == "/api/logs":
            qs = parse_qs(parsed.query)
            container = qs.get("container", ["drita-jule-smp"])[0]
            if container not in ALLOWED_CONTAINERS:
                self._send_json({"ok": False, "stderr": "Ugyldig container"}, 400)
                return
            tail = min(max(int(qs.get("tail", ["200"])[0]), 20), 500)
            res = run_ssh(f"sudo docker logs --tail {tail} {container} 2>&1", timeout=15)
            self._send_json(res)
        else:
            self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        body = self._read_json()

        if parsed.path == "/api/rcon":
            cmd = str(body.get("command", ""))
            self._send_json(run_rcon(cmd))
        elif parsed.path == "/api/motd":
            self._send_json(save_join_motd(body))
        elif parsed.path == "/api/ssh-terminal":
            self._send_json(open_local_ssh_terminal())
        elif parsed.path == "/api/action":
            action = str(body.get("action", ""))
            rdir = CFG.get("remote_dir", "~/drita-jule-smp/server")
            actions = {
                "restart": ("sudo docker restart drita-jule-smp", 45),
                "start": ("sudo docker start drita-jule-smp", 30),
                "stop": ("sudo docker stop drita-jule-smp", 45),
                "backup": ("sudo docker exec drita-jule-backups backup now", 120),
                "deploy": (f"cd {rdir} && git pull && sudo docker compose up -d --force-recreate", 120),
            }
            if action not in actions:
                self._send_json({"ok": False, "stderr": "Ukjent handling"}, 400)
                return
            cmd, timeout = actions[action]
            self._send_json(run_ssh(cmd, timeout=timeout))
        else:
            self.send_error(404)


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def main():
    port = int(CFG.get("port", 8765))
    url = f"http://127.0.0.1:{port}"
    if port_in_use(port):
        print(f"Drita Admin Dashboard kjører allerede! Åpner {url} ...")
        webbrowser.open(url)
        return

    server = ThreadingHTTPServer(("127.0.0.1", port), AdminHandler)
    print("============================================================")
    print("  Drita Jule SMP - Lokalt Admin Dashboard")
    print(f"  URL: {url}")
    print(f"  Server: {CFG['user']}@{CFG['host']}")
    print("  Lukk dette vinduet for å stoppe dashboardet.")
    print("============================================================")
    threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nAvslutter dashboard...")
        server.server_close()


if __name__ == "__main__":
    main()
