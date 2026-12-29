"""Acceso a YouTube Music con ytmusicapi.

Las búsquedas van sin sesión; tu cuenta solo se usa para leer y escribir tus playlists.
"""
from __future__ import annotations

import json
import re
import threading
import time
from functools import lru_cache
from typing import Any, Callable

from ytmusicapi import YTMusic
from ytmusicapi.exceptions import YTMusicError

from . import config
from .errors import AppError

_lock = threading.RLock()
_public: YTMusic | None = None
_private: YTMusic | None = None
_account: dict[str, Any] | None = None


# --------------------------------------------------------------------------- autenticación
def parse_headers(raw: str) -> dict[str, str]:
    """Acepta browser.json, cabeceras copiadas del navegador o «Copy as fetch»."""
    raw = raw.strip()
    data: dict[str, Any] = {}
    if raw.startswith("fetch("):
        found = re.search(r"\{.*\}", raw, re.S)
        try:
            data = json.loads(found.group(0))["headers"] if found else {}
        except (ValueError, KeyError) as exc:
            raise AppError("No se pudo leer el texto «Copy as fetch». Copia la petición completa.") from exc
    elif raw.startswith("{"):
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise AppError("El archivo no es un JSON válido.") from exc
        data = data.get("headers", data)
    else:
        # Formato «clave: valor», o el de Chrome con clave y valor en líneas alternas.
        pending = ""
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith(":"):
                pending = ""
                continue
            m = re.match(r"^([A-Za-z][A-Za-z0-9-]*):\s+(.+)$", line)
            if m and not pending:
                data[m[1]] = m[2]
            elif pending:
                data[pending] = line
                pending = ""
            elif re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*:?", line):
                pending = line.rstrip(":")

    low = {str(k).lower(): str(v) for k, v in data.items() if v}
    cookie = low.get("cookie", "")
    if not cookie and raw.startswith("fetch("):
        raise AppError("Ese texto no trae tu sesión. Elige «Copy as fetch (Node.js)», no «Copy as fetch».")
    if not cookie:
        raise AppError("Falta la cabecera «cookie». Copia una petición «browse» con la sesión iniciada.")
    if "__Secure-3PAPISID" not in cookie:
        raise AppError("La cookie no contiene una sesión iniciada. Entra en music.youtube.com y copia de nuevo.")
    return {
        "accept": "*/*",
        "content-type": "application/json",
        "user-agent": low.get("user-agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"),
        # ytmusicapi recalcula esta firma en cada petición; solo necesita reconocer el tipo.
        "authorization": low["authorization"] if "SAPISIDHASH" in low.get("authorization", "") else "SAPISIDHASH 0_0",
        "x-goog-authuser": low.get("x-goog-authuser", "0"),
        "x-origin": "https://music.youtube.com",
        "origin": "https://music.youtube.com",
        "cookie": cookie,
    }


def connect(raw: str) -> dict[str, Any]:
    global _private, _account
    headers = parse_headers(raw)
    try:
        client = YTMusic(headers)
        info = client.get_account_info()
    except (YTMusicError, KeyError, TypeError, IndexError) as exc:
        raise AppError("YouTube Music no aceptó esa sesión. Copia las cabeceras de nuevo sin cerrar sesión.") from exc
    with _lock:
        config.write_json(config.YTM_AUTH, headers)
        _private, _account = client, {"name": info.get("accountName"), "cover": info.get("accountPhotoUrl")}
    return _account


def disconnect() -> None:
    global _private, _account
    with _lock:
        config.YTM_AUTH.unlink(missing_ok=True)
        _private = _account = None


def connected() -> bool:
    return config.YTM_AUTH.exists()


def account() -> dict[str, Any]:
    return _account or check_session()


def check_session() -> dict[str, Any]:
    """Pregunta de verdad si la sesión sigue viva. Sin ella YouTube no da error: contesta vacío, como a un invitado."""
    global _account
    try:
        info = _me().get_account_info()
    except (YTMusicError, KeyError, TypeError, IndexError) as exc:
        if isinstance(exc, YTMusicError) and not re.search(r"HTTP 40[13]", str(exc)):
            raise  # falla de YouTube, no de la sesión
        _account = None
        raise AppError("Tu sesión de YouTube Music caducó. Vuelve a conectarla en Conexiones.", 401) from exc
    _account = {"name": info.get("accountName"), "cover": info.get("accountPhotoUrl")}
    return _account


def _mine(call: Callable[[YTMusic], Any]) -> Any:
    """Pide algo con tu cuenta. Si falla, distingue una sesión caducada de un tropiezo de YouTube."""
    try:
        return call(_me())
    except (YTMusicError, KeyError, TypeError, IndexError):
        check_session()
        raise


def _library() -> list[dict[str, Any]]:
    rows = _mine(lambda yt: yt.get_library_playlists(limit=None))
    if not rows:
        check_session()  # vacía de verdad, o la ve como invitado
    return rows


def _me() -> YTMusic:
    global _private
    with _lock:
        if _private is None:
            if not connected():
                raise AppError("Conecta tu cuenta de YouTube Music en Conexiones.", 401)
            _private = YTMusic(str(config.YTM_AUTH))
        return _private


def _anon() -> YTMusic:
    global _public
    with _lock:
        if _public is None:
            _public = YTMusic()
            _ = _public.base_headers  # se resuelve aquí para que los hilos no compitan
        return _public


def _reader() -> YTMusic:
    return _me() if connected() else _anon()


# --------------------------------------------------------------------------- lectura
def seconds(text: str | int | None) -> int:
    if isinstance(text, int):
        return text
    total = 0
    for part in (text or "").split(":"):
        total = total * 60 + int(part) if part.isdigit() else 0
    return total


def _thumb(thumbs: list[dict] | None, size: int = 300) -> str | None:
    if not thumbs:
        return None
    url = thumbs[-1]["url"]
    return re.sub(r"=w\d+-h\d+", f"=w{size}-h{size}", url)


def parse_track(t: dict[str, Any]) -> dict[str, Any] | None:
    if not t.get("title"):
        return None
    al = t.get("album") or {}
    if isinstance(al, str):
        al = {"name": al}
    return {
        "title": t["title"],
        "artists": [a["name"].removesuffix(" - Topic") for a in t.get("artists") or [] if a.get("name")],  # canal automático
        "album": al.get("name") or "",
        "album_id": al.get("id"),
        "album_artist": "",
        "year": str(t.get("year") or ""),
        "track_number": None,
        "disc_number": None,
        "duration": t.get("duration_seconds") or seconds(t.get("duration") or t.get("length")),
        "isrc": None,
        "cover": _thumb(t.get("thumbnails") or t.get("thumbnail"), 1000),
        "spotify_id": None,
        "video_id": t.get("videoId") if t.get("isAvailable", True) else None,
    }


def playlists() -> list[dict[str, Any]]:
    out = [{"ref": "ytm:LM", "name": "Música que te gusta", "count": None, "cover": None, "owner": "Tú", "liked": True}]
    for p in _library():
        if p.get("playlistId") in (None, "LM", "SE"):  # SE = episodios guardados
            continue
        digits = re.sub(r"\D", "", str(p.get("count") or ""))
        author = p.get("author")
        if isinstance(author, list):
            author = ", ".join(a.get("name", "") for a in author)
        out.append({"ref": f"ytm:{p['playlistId']}", "name": p.get("title") or "Sin nombre",
                    "count": int(digits) if digits else None, "cover": _thumb(p.get("thumbnails")),
                    "owner": author or "", "liked": False})
    return out


def playlist(pid: str) -> dict[str, Any]:
    if pid.startswith("MPRE"):  # página de álbum -> su lista de audio
        pid = _anon().get_album(pid).get("audioPlaylistId") or pid
    try:
        p = _reader().get_playlist(pid, limit=None)
    except (KeyError, TypeError, IndexError) as exc:
        if connected():
            check_session()
        raise AppError("YouTube Music no encontró esa lista, o es privada.", 404) from exc
    return {"name": "Música que te gusta" if pid == "LM" else p.get("title") or "Sin nombre",
            "description": p.get("description") or "", "cover": _thumb(p.get("thumbnails")),
            "tracks": [t for r in p.get("tracks") or [] if (t := parse_track(r))]}


def track(video_id: str) -> dict[str, Any]:
    rows = _anon().get_watch_playlist(video_id, limit=1).get("tracks") or []
    t = parse_track(rows[0]) if rows else None
    if not t:
        raise AppError("YouTube Music no encontró esa canción.", 404)
    t["video_id"] = video_id
    return {"name": t["title"], "description": "", "cover": _thumb(rows[0].get("thumbnail")), "tracks": [t]}


@lru_cache(maxsize=512)
def _album(browse_id: str) -> dict[str, Any]:
    return _anon().get_album(browse_id)


def enrich(t: dict[str, Any]) -> dict[str, Any]:
    """Completa año, número de pista y artista del álbum de una canción de YouTube Music."""
    if not t.get("album_id"):
        return t
    try:
        al = _album(t["album_id"])
    except Exception:  # los metadatos extra son opcionales
        return t
    t = {**t, "year": t.get("year") or str(al.get("year") or ""),
         "album_artist": ", ".join(a["name"] for a in al.get("artists") or [] if a.get("name"))}
    for i, row in enumerate(al.get("tracks") or [], 1):
        if row.get("videoId") == t["video_id"] or row.get("title") == t["title"]:
            t["track_number"] = row.get("trackNumber") or i
            break
    return t


def lyrics(video_id: str) -> str | None:
    try:
        browse = _anon().get_watch_playlist(video_id, limit=1).get("lyrics")
        found = _anon().get_lyrics(browse) if browse else None
        return (found or {}).get("lyrics") or None
    except Exception:  # muchas canciones no tienen letra
        return None


# --------------------------------------------------------------------------- búsqueda y escritura
def search(query: str, kind: str = "songs") -> list[dict[str, Any]]:
    out = []
    for _ in range(3):  # a veces YouTube contesta sin artistas ni álbumes; al volver a preguntar ya vienen
        rows = _anon().search(query, filter=kind, limit=10)
        if not rows or any(r.get("artists") for r in rows):
            break
    for r in rows:
        if r.get("videoId") and r.get("isAvailable", True):
            t = parse_track(r)
            if t:
                out.append({"id": t["video_id"], "title": t["title"], "artists": t["artists"], "album": t["album"],
                            "duration": t["duration"], "cover": _thumb(r.get("thumbnails"), 120),
                            "url": f"https://music.youtube.com/watch?v={t['video_id']}"})
    return out


def candidates(t: dict[str, Any], kind: str = "songs") -> list[dict[str, Any]]:
    return search(f"{' '.join((t.get('artists') or [])[:2])} {t['title']}".strip(), kind)


def safe_name(name: str) -> str:
    return name.replace("<", "‹").replace(">", "›")[:150]  # YouTube no admite < ni >


def find_playlist(name: str, skip: set[str] = frozenset()) -> str | None:
    for p in _library():
        if p.get("playlistId") in skip:
            continue
        if p.get("title") == safe_name(name) and p.get("owned", True) and p.get("playlistId") not in ("LM", "SE"):
            return p["playlistId"]
    return None


def existing_ids(pid: str) -> list[str]:
    return [t["videoId"] for t in _mine(lambda yt: yt.get_playlist(pid, limit=None)).get("tracks") or [] if t.get("videoId")]


def ids_if_exists(pid: str) -> list[str] | None:
    """Lo que contiene, o None si la borraste. Un tropiezo de YouTube no cuenta como borrada: crearía un clon."""
    try:
        return existing_ids(pid)
    except (YTMusicError, KeyError, TypeError, IndexError):
        if any(p.get("playlistId") == pid for p in _library()):
            raise
        return None


def create_playlist(name: str, description: str) -> str:
    pid = _mine(lambda yt: yt.create_playlist(safe_name(name), (description or "")[:1000], "PRIVATE"))
    if not isinstance(pid, str):
        raise AppError("YouTube Music no pudo crear la playlist. Puede que alcanzaras el límite diario.")
    return pid


def add_items(pid: str, ids: list[str]) -> None:
    error: Exception | None = None
    for attempt in range(4):  # una lista recién creada tarda un instante en aceptar canciones
        try:
            res = _mine(lambda yt: yt.add_playlist_items(pid, ids, duplicates=True))
            if isinstance(res, dict) and "SUCCEEDED" in str(res.get("status")):
                return
            error = AppError("YouTube Music rechazó estas canciones.")
        except YTMusicError as exc:
            error = exc
        time.sleep(1.5 * (attempt + 1))
    raise error or AppError("YouTube Music rechazó estas canciones.")


def playlist_url(pid: str) -> str:
    return f"https://music.youtube.com/playlist?list={pid}"
