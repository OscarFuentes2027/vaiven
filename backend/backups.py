"""Copias de playlists en JSON y CSV. También lee los CSV de Exportify."""
from __future__ import annotations

import csv
import io
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

from . import config
from .errors import AppError

COLUMNS = ["playlist", "position", "title", "artists", "album", "album_artist", "year", "track_number",
           "duration", "isrc", "spotify_id", "video_id", "cover"]

# Nombres alternativos de columnas (Exportify y hojas hechas a mano).
ALIASES = {
    "title": ("title", "track name", "titulo", "título", "cancion", "canción", "name"),
    "artists": ("artists", "artist name(s)", "artist", "artista", "artistas"),
    "album": ("album", "album name", "álbum"),
    "album_artist": ("album_artist", "album artist name(s)"),
    "year": ("year", "album release date", "release date", "año"),
    "duration": ("duration", "duración", "duracion"),
    "duration_ms": ("track duration (ms)", "duration (ms)", "duration_ms"),
    "isrc": ("isrc",),
    "spotify_id": ("spotify_id", "track uri", "spotify id", "track id"),
    "video_id": ("video_id", "youtube_id"),
    "cover": ("cover", "album image url"),
    "playlist": ("playlist", "playlist name"),
    "track_number": ("track_number", "track number"),
}


def export_json(playlists: list[dict[str, Any]]) -> bytes:
    data = {"app": "vaiven", "version": 1, "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "playlists": [{"name": p["name"], "description": p.get("description", ""), "tracks": p["tracks"]}
                          for p in playlists]}
    return json.dumps(data, ensure_ascii=False, indent=2).encode()


def export_csv(playlists: list[dict[str, Any]]) -> bytes:
    out = io.StringIO()
    w = csv.DictWriter(out, COLUMNS, extrasaction="ignore")
    w.writeheader()
    for p in playlists:
        for i, t in enumerate(p["tracks"], 1):
            w.writerow({**t, "playlist": p["name"], "position": i, "artists": "; ".join(t.get("artists") or [])})
    return out.getvalue().encode("utf-8-sig")  # con BOM para que Excel muestre bien los acentos


def _int(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def _track(t: dict[str, Any]) -> dict[str, Any] | None:
    """Normaliza una canción importada: nada del archivo pasa sin convertir su tipo."""
    title = str(t.get("title") or "").strip()
    if not title:
        return None
    artists = t.get("artists") or []
    if isinstance(artists, str):
        artists = re.split(r"\s*;\s*" if ";" in artists else r"\s*,\s*", artists)
    sid = str(t.get("spotify_id") or "").rsplit(":", 1)[-1]
    vid, cover = str(t.get("video_id") or ""), str(t.get("cover") or "")
    return {
        "title": title, "artists": [str(a).strip() for a in artists if str(a).strip()],
        "album": str(t.get("album") or ""), "album_artist": str(t.get("album_artist") or ""),
        "year": str(t.get("year") or "")[:4], "track_number": _int(t.get("track_number")) or None,
        "disc_number": _int(t.get("disc_number")) or None, "duration": _int(t.get("duration")),
        "isrc": str(t.get("isrc") or "") or None,
        "cover": cover if cover.startswith("https://") else None,
        "spotify_id": sid if re.fullmatch(r"[0-9A-Za-z]{22}", sid) else None,
        "video_id": vid if re.fullmatch(r"[\w-]{11}", vid) else None,
    }


def _from_csv(text: str, fallback: str) -> list[dict[str, Any]]:
    head = text.split("\n", 1)[0]
    rows = csv.DictReader(io.StringIO(text), delimiter=";" if head.count(";") > head.count(",") else ",")
    names = {(f or "").strip().lower(): f for f in rows.fieldnames or []}
    col = {key: next((names[a] for a in al if a in names), None) for key, al in ALIASES.items()}
    if not col["title"]:
        raise AppError("El CSV necesita al menos una columna «title» o «Track Name».")
    lists: dict[str, list] = {}
    for row in rows:
        raw = {k: row.get(c) for k, c in col.items() if c}
        if raw.get("duration_ms"):
            raw["duration"] = _int(raw["duration_ms"]) // 1000
        if t := _track(raw):
            lists.setdefault(str(raw.get("playlist") or fallback), []).append(t)
    return [{"name": n, "description": "", "tracks": t} for n, t in lists.items()]


def import_file(filename: str, content: bytes) -> int:
    """Guarda la copia y devuelve cuántas playlists contiene."""
    fallback = re.sub(r"[_-]+", " ", Path(filename).stem).strip() or "Importada"
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252", errors="replace")  # CSV guardado por Excel antiguo
    if text.lstrip()[:1] in "{[" and text.strip():
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise AppError("El JSON está dañado o incompleto.") from exc
        raw = data.get("playlists") if isinstance(data, dict) else [{"name": fallback, "tracks": data}]
        if not isinstance(raw, list):
            raise AppError("El JSON no contiene una lista «playlists».")
        found = [{"name": str(p.get("name") or fallback)[:200], "description": str(p.get("description") or ""),
                  "tracks": [x for t in p.get("tracks") or [] if isinstance(t, dict) and (x := _track(t))]}
                 for p in raw if isinstance(p, dict)]
    else:
        found = _from_csv(text, fallback)
    found = [p for p in found if p["tracks"]]
    if not found:
        raise AppError("No se encontró ninguna canción en ese archivo.")
    config.write_json(config.BACKUPS / f"{uuid.uuid4().hex[:12]}.json",
                      {"file": Path(filename).name, "imported": time.time(), "playlists": found})
    return len(found)


def _read(bid: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{12}", bid):
        raise AppError("Copia no válida.", 404)
    data = config.read_json(config.BACKUPS / f"{bid}.json", None)
    if not data:
        raise AppError("Esa copia ya no existe.", 404)
    return data


def playlists() -> list[dict[str, Any]]:
    out = []
    for path in sorted(config.BACKUPS.glob("*.json"), key=lambda p: -p.stat().st_mtime):
        data = config.read_json(path, {})
        for i, p in enumerate(data.get("playlists", [])):
            out.append({"ref": f"backup:{path.stem}:{i}", "name": p["name"], "count": len(p["tracks"]),
                        "cover": next((t["cover"] for t in p["tracks"] if t.get("cover")), None),
                        "owner": data.get("file", ""), "liked": False, "backup": path.stem})
    return out


def playlist(ident: str) -> dict[str, Any]:
    bid, _, index = ident.partition(":")
    lists = _read(bid)["playlists"]
    if not index.isdigit() or int(index) >= len(lists):
        raise AppError("Esa playlist ya no existe en la copia.", 404)
    p = lists[int(index)]
    return {**p, "cover": next((t["cover"] for t in p["tracks"] if t.get("cover")), None)}


def delete(bid: str) -> None:
    _read(bid)
    (config.BACKUPS / f"{bid}.json").unlink()
