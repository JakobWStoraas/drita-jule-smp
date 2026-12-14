#!/usr/bin/env python3
"""
Gjenbygger Modrinth-pakken (dist/Drita-Jule-SMP-1.0.0.mrpack) og oppdaterer index.toml (SHA256)
ut fra alle .pw.toml-filer og konfigurasjoner i modpack/-mappen.
Fungerer rett ut av boksen på både Mac og Windows (krever kun Python 3, ingen ekstra verktøy!).
"""
import hashlib
import json
import re
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODPACK_DIR = ROOT / "modpack"
DIST_DIR = ROOT / "dist"


def parse_simple_toml(text: str) -> dict:
    """Minimal TOML-leser for Packwiz .pw.toml og pack.toml (uten eksterne pakker)."""
    result = {}
    section = result
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            sec_name = line[1:-1].strip()
            section = result
            for part in sec_name.split("."):
                section = section.setdefault(part, {})
            continue
        m_str = re.match(r'^([A-Za-z0-9_-]+)\s*=\s*"(.*)"$', line)
        if m_str:
            k, v = m_str.group(1), m_str.group(2).replace('\\"', '"')
            section[k] = v
            continue
        m_int = re.match(r'^([A-Za-z0-9_-]+)\s*=\s*([0-9]+)$', line)
        if m_int:
            section[m_int.group(1)] = int(m_int.group(2))
    return result


def ensure_modrinth_file_metadata(pw_files: list[Path]) -> None:
    """Henter sha1 og filstørrelse (size) fra Modrinth API hvis det mangler i .pw.toml."""
    missing = {}
    for fpath in pw_files:
        pw = parse_simple_toml(fpath.read_text(encoding="utf-8"))
        dl = pw.get("download", {})
        if "sha1" not in dl or "size" not in dl:
            ver_id = pw.get("update", {}).get("modrinth", {}).get("version")
            if ver_id:
                missing[ver_id] = (fpath, pw)

    if not missing:
        return

    ids_param = urllib.parse.quote(json.dumps(list(missing.keys())))
    url = f"https://api.modrinth.com/v2/versions?ids={ids_param}"
    req = urllib.request.Request(url, headers={"User-Agent": "DritaJuleSMP-Builder/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        versions_data = json.loads(resp.read().decode("utf-8"))

    for v in versions_data:
        vid = v["id"]
        if vid not in missing:
            continue
        fpath, pw = missing[vid]
        fn = pw.get("filename")
        file_obj = next((x for x in v["files"] if x["filename"] == fn), v["files"][0])
        sha1 = file_obj["hashes"]["sha1"]
        sha512 = file_obj["hashes"]["sha512"]
        size = file_obj["size"]

        raw = fpath.read_text(encoding="utf-8")
        target_line = f'hash = "{sha512}"'
        if target_line in raw and "sha1 =" not in raw:
            raw = raw.replace(
                target_line,
                f'{target_line}\nsha1 = "{sha1}"\nsize = {size}',
            )
            fpath.write_text(raw, encoding="utf-8")


def main():
    pack_meta = parse_simple_toml((MODPACK_DIR / "pack.toml").read_text(encoding="utf-8"))
    version = pack_meta.get("version", "1.0.0")
    mc_version = pack_meta.get("versions", {}).get("minecraft", "26.3")
    fabric_version = pack_meta.get("versions", {}).get("fabric", "0.20.1")

    pw_files = sorted(MODPACK_DIR.rglob("*.pw.toml"))
    ensure_modrinth_file_metadata(pw_files)

    # 1. Oppdater index.toml med SHA256 for alle filer i modpack/
    all_tracked = sorted(
        p for p in MODPACK_DIR.rglob("*")
        if p.is_file() and p.name not in ("pack.toml", "index.toml", ".DS_Store")
    )

    index_lines = ['hash-format = "sha256"\n']
    mrpack_files = []

    for fpath in all_tracked:
        rel_str = fpath.relative_to(MODPACK_DIR).as_posix()
        h = hashlib.sha256(fpath.read_bytes()).hexdigest()
        is_pw = fpath.name.endswith(".pw.toml")
        index_lines.append(
            f"\n[[files]]\n"
            f'file = "{rel_str}"\n'
            f'hash = "{h}"\n'
            + ("metafile = true\n" if is_pw else "")
        )

        if is_pw:
            pw = parse_simple_toml(fpath.read_text(encoding="utf-8"))
            sub_folder = fpath.parent.relative_to(MODPACK_DIR).as_posix()
            side = pw.get("side", "both")
            dl = pw.get("download", {})
            c_env = "required" if side in ("both", "client") else "unsupported"
            s_env = "required" if side in ("both", "server") else "unsupported"
            if sub_folder == "shaderpacks":
                c_env, s_env = "optional", "unsupported"
            hashes = {
                dl.get("hash-format", "sha512"): dl.get("hash", ""),
            }
            if "sha1" in dl:
                hashes["sha1"] = dl["sha1"]
            mrpack_files.append({
                "path": f"{sub_folder}/{pw['filename']}",
                "hashes": hashes,
                "env": {
                    "client": c_env,
                    "server": s_env,
                },
                "downloads": [dl.get("url", "")],
                "fileSize": int(dl.get("size", 0)),
            })

    index_content = "".join(index_lines)
    (MODPACK_DIR / "index.toml").write_text(index_content, encoding="utf-8")
    index_hash = hashlib.sha256(index_content.encode("utf-8")).hexdigest()

    # Oppdater hash i pack.toml
    pack_raw = (MODPACK_DIR / "pack.toml").read_text(encoding="utf-8")
    pack_updated = re.sub(r'hash = "[0-9a-f]{64}"', f'hash = "{index_hash}"', pack_raw)
    (MODPACK_DIR / "pack.toml").write_text(pack_updated, encoding="utf-8")

    # 2. Eksponer .mrpack-filen i dist/
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    mrpack_path = DIST_DIR / f"Drita-Jule-SMP-{version}.mrpack"

    mrpack_index = {
        "formatVersion": 1,
        "game": "minecraft",
        "versionId": version,
        "name": pack_meta.get("name", "Drita Jule SMP"),
        "summary": pack_meta.get("description", ""),
        "files": mrpack_files,
        "dependencies": {
            "minecraft": mc_version,
            "fabric-loader": fabric_version,
        },
    }

    with zipfile.ZipFile(mrpack_path, "w", zipfile.ZIP_DEFLATED) as zmr:
        zi = zipfile.ZipInfo("modrinth.index.json", date_time=(2026, 11, 17, 12, 0, 0))
        zi.compress_type = zipfile.ZIP_DEFLATED
        zmr.writestr(zi, json.dumps(mrpack_index, indent=2))
        icon_file = MODPACK_DIR / "icon.png"
        if icon_file.exists():
            izi = zipfile.ZipInfo("icon.png", date_time=(2026, 11, 17, 12, 0, 0))
            izi.compress_type = zipfile.ZIP_DEFLATED
            zmr.writestr(izi, icon_file.read_bytes())
        for fpath in all_tracked:
            if fpath.name.endswith(".pw.toml"):
                continue
            rel_str = fpath.relative_to(MODPACK_DIR).as_posix()
            fzi = zipfile.ZipInfo(f"overrides/{rel_str}", date_time=(2026, 11, 17, 12, 0, 0))
            fzi.compress_type = zipfile.ZIP_DEFLATED
            zmr.writestr(fzi, fpath.read_bytes())

    print(f"[OK] Oppdatert index.toml og bygget: {mrpack_path} ({len(mrpack_files)} filer)")


if __name__ == "__main__":
    main()
