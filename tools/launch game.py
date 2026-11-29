"""Detached Last Z client launcher resolving target binary via client discovery."""

from __future__ import annotations

import argparse
import base64
import importlib.util
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent


def _load_client_discovery() -> Any | None:
    existing = sys.modules.get("heinz_client_discovery_singleton")
    if existing is not None:
        return existing
    cd_path = TOOLS_DIR / "client discovery.py"
    if not cd_path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("heinz_client_discovery_singleton", str(cd_path))
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["heinz_client_discovery_singleton"] = mod
    spec.loader.exec_module(mod)
    return mod


def resolve_game_executable(profile: str | None = None, explicit_exe: str | None = None) -> tuple[Path, Path]:
    """Resolve the Last Z executable and working directory dynamically."""
    if explicit_exe:
        exe_p = Path(explicit_exe.strip().strip('"'))
        return exe_p, exe_p.parent

    cd = _load_client_discovery()
    if cd is not None:
        try:
            clients = cd.discover_clients(save_cache=False) or []
        except Exception:
            clients = []

        if profile:
            want = profile.strip().lower()
            for client in clients:
                if not isinstance(client, dict):
                    continue
                prof = str(client.get("unity_profile") or "").strip().lower()
                lbl = str(client.get("label") or "").strip().lower()
                cid = str(client.get("id") or "").strip().lower()
                if want in (prof, lbl, cid) and client.get("exe_path"):
                    exe_p = Path(str(client["exe_path"]))
                    return exe_p, Path(str(client.get("game_dir") or exe_p.parent))

        try:
            base_info = cd.detect_vanilla_base_install()
        except Exception:
            base_info = {}
        if isinstance(base_info, dict) and base_info.get("found") and base_info.get("game_dir"):
            gdir = Path(str(base_info["game_dir"]))
            exe_p = gdir / "Survival.exe"
            if exe_p.is_file():
                return exe_p, gdir

        for client in clients:
            if isinstance(client, dict) and client.get("exe_path"):
                exe_p = Path(str(client["exe_path"]))
                if exe_p.is_file():
                    return exe_p, Path(str(client.get("game_dir") or exe_p.parent))

    fallback = Path(r"G:\Last Z_AppData\Game\Survival.exe")
    return fallback, fallback.parent


def launch_game(profile: str | None = None, explicit_exe: str | None = None, dry_run: bool = False) -> int:
    exe_path, work_dir = resolve_game_executable(profile=profile, explicit_exe=explicit_exe)
    if not dry_run and not exe_path.is_file():
        print(f"[-] Could not locate Last Z executable: {exe_path}", file=sys.stderr)
        return 1

    now = int(time.time())
    token = base64.b64encode(f"{now}|LZ".encode("utf-8")).decode("utf-8")
    arg = f"--from-launcher={token}"

    if dry_run:
        print(f"[DRY-RUN] Would launch {exe_path} {arg} (cwd={work_dir})")
        return 0

    detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    proc = subprocess.Popen(
        [str(exe_path), arg],
        cwd=str(work_dir),
        creationflags=detached | new_group,
        close_fds=True,
    )
    print(f"Launched {exe_path.name} with PID: {proc.pid}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Launch Last Z client detached.")
    parser.add_argument("--profile", default=None, help="Target Unity profile or label")
    parser.add_argument("--exe", default=None, help="Explicit path to game executable")
    parser.add_argument("--dry-run", action="store_true", help="Print resolved path without launching")
    args = parser.parse_args()
    return launch_game(profile=args.profile, explicit_exe=args.exe, dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())

