#!/usr/bin/env python3
"""
Gjenbygger Modrinth-pakken (dist/Drita-Jule-SMP-1.0.0.mrpack) og oppdaterer index.toml (SHA256)
ut fra alle .pw.toml-filer og konfigurasjoner i modpack/-mappen.
Fungerer rett ut av boksen på både Mac og Windows (krever kun Python 3, ingen ekstra verktøy!).
"""
import hashlib
import json
import re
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
        m = re.match(r'^([A-Za-z0-9_-]+)\s*=\s*"(.*)"$', line)
        if m:
            k, v = m.group(1), m.group(2).replace('\\"', '"')
            section[k] = v
    return result


def main():
    pack_meta = parse_simple_toml((MODPACK_DIR / "pack.toml").read_text(encoding="utf-8"))
    version = pack_meta.get("version", "1.0.0")
    mc_version = pack_meta.get("versions", {}).get("minecraft", "26.3")
    fabric_version = pack_meta.get("versions", {}).get("fabric", "0.20.1")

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
            mrpack_files.append({
                "path": f"{sub_folder}/{pw['filename']}",
                "hashes": {
                    dl.get("hash-format", "sha512"): dl.get("hash", "")
                },
                "env": {
                    "client": c_env,
                    "server": s_env
                },
                "downloads": [dl.get("url", "")],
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
        for fpath in all_tracked:
            if fpath.name.endswith(".pw.toml"):
                continue
            rel_str = fpath.relative_to(MODPACK_DIR).as_posix()
            fzi = zipfile.ZipInfo(f"overrides/{rel_str}", date_time=(2026, 11, 17, 12, 0, 0))
            fzi.compress_type = zipfile.ZIP_DEFLATED
            zmr.writestr(fzi, fpath.read_bytes())

    print(f"✅ Oppdatert index.toml og bygget: {mrpack_path}")


if __name__ == "__main__":
    main()
