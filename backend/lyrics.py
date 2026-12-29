"""Letra con tiempos de lrclib.net, que es abierta. Solo se le envían el título y el artista."""
from __future__ import annotations

import hashlib
import re
from typing import Any

import requests

from . import config
from .matching import clean_title, plain

FOLDER = config.DATA / "letras"
_missing: set[str] = set()  # no se vuelve a preguntar hasta reabrir la app


def _first(artist: str) -> str:
    return re.split(r"\s*(?:,|&|/| feat\.? | ft\.? )\s*", artist, maxsplit=1, flags=re.I)[0].removesuffix(" - Topic")


def _search(title: str, artist: str) -> list[dict[str, Any]]:
    res = requests.get("https://lrclib.net/api/search", params={"track_name": title, "artist_name": artist},
                       headers={"User-Agent": "Vaiven"}, timeout=8)
    res.raise_for_status()
    return res.json()


def synced(title: str, artist: str, duration: int) -> str | None:
    """Texto LRC, o None. Solo se acepta si coinciden título, artista y duración."""
    title = re.sub(r"\s*[(\[][^)\]]*(oficial|official|video|audio|lyric|letra|remaster)[^)\]]*[)\]]", "", title, flags=re.I)
    if " - " in title:  # los videos suelen llamarse «Artista - Canción»
        head, tail = title.split(" - ", 1)
        if plain(head) in plain(artist) or plain(artist) in plain(head) or "vevo" in artist.lower():
            artist, title = head, tail
    artist = _first(artist)
    if not title or not artist:
        return None
    key = hashlib.sha1(f"{plain(title)}|{plain(artist)}|{duration}".encode()).hexdigest()[:20]
    file = FOLDER / f"{key}.lrc"
    if file.is_file():
        return file.read_text(encoding="utf-8")
    if key in _missing:
        return None
    try:
        rows = _search(title, artist)
    except (requests.RequestException, ValueError):
        return None  # sin conexión: la próxima vez se intenta otra vez
    off = lambda r: abs((r.get("duration") or 0) - duration) if duration else 0
    good = [r for r in rows if r.get("syncedLyrics") and off(r) <= 3
            and clean_title(r.get("trackName") or "") == clean_title(title) and plain(artist) in plain(r.get("artistName") or "")]
    if not good:
        _missing.add(key)
        return None
    text = min(good, key=off)["syncedLyrics"]
    FOLDER.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    return text
