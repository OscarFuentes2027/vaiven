"""Rutas y ajustes de la aplicación.

Todo lo privado (llaves, sesiones, copias importadas) vive en la carpeta `data/`,
que está excluida de git. Nada sale de tu equipo salvo las llamadas a Spotify y YouTube,
y el título y artista con que se busca la letra en lrclib.net.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
DATA = Path(os.environ.get("VAIVEN_DATA", ROOT / "data"))

HOST = "127.0.0.1"  # solo accesible desde este equipo
PORT = int(os.environ.get("VAIVEN_PORT", "8765"))
DEFAULT_REDIRECT = f"http://{HOST}:{PORT}/callback"

CONFIG_FILE = DATA / "config.json"
SPOTIFY_TOKEN = DATA / "spotify_token.json"
YTM_AUTH = DATA / "browser.json"
BACKUPS = DATA / "backups"
JOBS = DATA / "jobs"
MATCHES = DATA / "matches.json"

for folder in (DATA, BACKUPS, JOBS):
    folder.mkdir(parents=True, exist_ok=True)

_lock = threading.RLock()


def write_json(path: Path, value: Any) -> None:
    """Escritura atómica: si se corta la luz no queda un archivo a medias."""
    tmp = path.with_name(path.name + f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    if os.name == "posix":
        tmp.chmod(0o600)
    os.replace(tmp, path)


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _defaults() -> dict[str, Any]:
    music = str(Path.home() / "Music" / "Vaiven")
    return {
        "spotify_client_id": "",
        "spotify_client_secret": "",
        "spotify_redirect_uri": DEFAULT_REDIRECT,
        "music_dir": music,       # último destino elegido
        "library_dirs": [music],  # carpetas que muestra la Biblioteca
    }


def load() -> dict[str, Any]:
    with _lock:
        return {**_defaults(), **read_json(CONFIG_FILE, {})}


def save(**changes: Any) -> dict[str, Any]:
    with _lock:
        cfg = {**load(), **changes}
        write_json(CONFIG_FILE, cfg)
        return cfg
