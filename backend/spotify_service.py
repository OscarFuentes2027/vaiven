"""Acceso a Spotify con spotipy.

Usa los endpoints vigentes desde 2026 (`/playlists/{id}/items`, `/me/playlists`)
y respeta el máximo de 10 resultados por búsqueda del nivel Personal.
"""
from __future__ import annotations

import secrets
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse

import requests
import spotipy
from requests.adapters import HTTPAdapter
from spotipy.cache_handler import CacheFileHandler, MemoryCacheHandler
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyClientCredentials, SpotifyOAuth
from urllib3.util.retry import Retry

from . import config
from .errors import AppError

SCOPES = ("playlist-read-private playlist-read-collaborative user-library-read "
          "playlist-modify-private playlist-modify-public")
LIKED_NAME = "Canciones que te gustan"
MAX_WAIT = 60  # segundos que aceptamos esperar si Spotify pide pausa

_lock = threading.RLock()
_pending_state: str | None = None
_app_token = MemoryCacheHandler()
_me: dict[str, Any] | None = None


def _session() -> requests.Session:
    s = requests.Session()
    # Los 429 se tratan en _call: urllib3 dormiría en silencio lo que pida Spotify (a veces horas).
    retry = Retry(total=3, connect=2, read=1, status=2, backoff_factor=0.5, raise_on_status=False,
                  allowed_methods=frozenset(["GET"]), status_forcelist=(500, 502, 503, 504),
                  respect_retry_after_header=False)
    s.mount("https://", HTTPAdapter(max_retries=retry, pool_maxsize=8))
    return s


# Un único cliente: spotipy cierra la sesión HTTP al destruirse, así que no se crean por petición.
_client = spotipy.Spotify(auth="-", requests_session=_session(), requests_timeout=20)


# --------------------------------------------------------------------------- autenticación
def check_redirect(uri: str) -> None:
    """Spotify solo admite http en 127.0.0.1, y debe apuntar a esta misma app."""
    u = urlparse(uri)
    if u.hostname == "localhost":
        raise AppError("Spotify ya no acepta «localhost». Usa " + config.DEFAULT_REDIRECT)
    if (u.scheme, u.hostname, u.port, u.path) != ("http", config.HOST, config.PORT, "/callback"):
        raise AppError("El Redirect URI debe ser " + config.DEFAULT_REDIRECT)


def _oauth() -> SpotifyOAuth:
    cfg = config.load()
    if not cfg["spotify_client_id"] or not cfg["spotify_client_secret"]:
        raise AppError("Faltan el Client ID y el Client Secret de Spotify. Añádelos en Conexiones.")
    return SpotifyOAuth(
        client_id=cfg["spotify_client_id"], client_secret=cfg["spotify_client_secret"],
        redirect_uri=cfg["spotify_redirect_uri"], scope=SCOPES, open_browser=False,
        cache_handler=CacheFileHandler(cache_path=str(config.SPOTIFY_TOKEN)), requests_timeout=20)


def login_url() -> str:
    global _pending_state
    oauth = _oauth()
    check_redirect(config.load()["spotify_redirect_uri"])
    _pending_state = secrets.token_urlsafe(24)  # evita que otra web complete el inicio de sesión
    return oauth.get_authorize_url(state=_pending_state)


def finish_login(code: str, state: str) -> None:
    global _pending_state, _me
    if not _pending_state or not secrets.compare_digest(_pending_state, state or ""):
        raise AppError("El inicio de sesión caducó. Pulsa Conectar otra vez.")
    _pending_state = None
    config.SPOTIFY_TOKEN.unlink(missing_ok=True)
    _oauth().get_access_token(code, as_dict=False, check_cache=False)
    _me = None


def logout() -> None:
    global _me
    config.SPOTIFY_TOKEN.unlink(missing_ok=True)
    _me = None


def connected() -> bool:
    return config.SPOTIFY_TOKEN.exists()


def _token(user: bool) -> str:
    with _lock:  # un solo hilo renueva el token
        if connected():
            oauth = _oauth()
            info = oauth.validate_token(oauth.cache_handler.get_cached_token())
            if info:
                return info["access_token"]
        if user:
            raise AppError("Conecta tu cuenta de Spotify en Conexiones.", 401)
        # Para enlaces públicos bastan las llaves de la app, sin iniciar sesión.
        cfg = config.load()
        if not cfg["spotify_client_id"] or not cfg["spotify_client_secret"]:
            raise AppError("Para leer enlaces de Spotify, añade tus llaves en Conexiones.")
        return SpotifyClientCredentials(cfg["spotify_client_id"], cfg["spotify_client_secret"],
                                        cache_handler=_app_token).get_access_token(as_dict=False)


def _call(fn: Callable[[spotipy.Spotify], Any], user: bool = True) -> Any:
    """Ejecuta una petición; si Spotify pide esperar poco, espera y repite."""
    for attempt in range(4):
        _client.set_auth(_token(user))
        try:
            return fn(_client)
        except SpotifyException as exc:
            wait = int((exc.headers or {}).get("Retry-After", 2 ** attempt) or 1)
            if exc.http_status != 429 or attempt == 3:
                raise
            if exc.reason == "QUOTA_EXCEEDED" or wait > MAX_WAIT:
                raise AppError(f"Spotify agotó la cuota de tu app. Reintenta en {max(1, wait // 60)} min.", 429) from exc
            time.sleep(wait + 0.5)


# --------------------------------------------------------------------------- lectura
def _cover(images: list[dict] | None) -> str | None:
    return max(images, key=lambda i: i.get("width") or 0)["url"] if images else None


def _thumb(images: list[dict] | None) -> str | None:
    return min(images, key=lambda i: abs((i.get("width") or 300) - 300))["url"] if images else None


def parse_track(t: dict | None, album: dict | None = None) -> dict[str, Any] | None:
    if not t or t.get("type", "track") != "track" or not t.get("name"):
        return None  # pódcast o canción retirada
    al = t.get("album") or album or {}
    return {
        "title": t["name"],
        "artists": [a["name"] for a in t.get("artists") or [] if a.get("name")],
        "album": al.get("name") or "",
        "album_artist": ", ".join(a["name"] for a in al.get("artists") or [] if a.get("name")),
        "year": (al.get("release_date") or "")[:4],
        "track_number": t.get("track_number"),
        "disc_number": t.get("disc_number"),
        "duration": round((t.get("duration_ms") or 0) / 1000),
        "isrc": (t.get("external_ids") or {}).get("isrc"),
        "cover": _cover(al.get("images")),
        "spotify_id": t.get("id"),
        "video_id": None,
    }


def me() -> dict[str, Any]:
    global _me
    if _me is None:
        _me = _call(lambda sp: sp.current_user())
    return _me


def _pages(fetch: Callable[[spotipy.Spotify, int], dict], user: bool = True, size: int = 50):
    offset = 0
    while True:
        page = _call(lambda sp: fetch(sp, offset), user) or {}
        items = page.get("items") or []
        yield from items
        offset += size
        if not items or not page.get("next"):
            return


def playlists() -> list[dict[str, Any]]:
    liked = _call(lambda sp: sp.current_user_saved_tracks(limit=1))
    out = [{"ref": "spotify:liked", "name": LIKED_NAME, "count": liked.get("total", 0), "cover": None,
            "owner": "Tú", "liked": True}]
    for p in _pages(lambda sp, o: sp.current_user_playlists(limit=50, offset=o)):
        if not p:
            continue
        info = p.get("items") or p.get("tracks") or {}
        out.append({"ref": f"spotify:{p['id']}", "name": p.get("name") or "Sin nombre",
                    "count": info.get("total") if isinstance(info, dict) else None,
                    "cover": _thumb(p.get("images")),
                    "owner": (p.get("owner") or {}).get("display_name") or "", "liked": False})
    return out


def _playlist_tracks(pid: str, user: bool = True) -> list[dict[str, Any]]:
    rows = _pages(lambda sp, o: sp.playlist_items(pid, limit=50, offset=o, additional_types=("track",)), user)
    return [t for r in rows if r and (t := parse_track(r.get("item") or r.get("track")))]


def playlist(pid: str, user: bool = True) -> dict[str, Any]:
    if pid == "liked":
        rows = _pages(lambda sp, o: sp.current_user_saved_tracks(limit=50, offset=o))
        return {"name": LIKED_NAME, "description": "", "cover": None,
                "tracks": [t for r in rows if (t := parse_track(r.get("track") or r.get("item")))]}
    head = _call(lambda sp: sp.playlist(pid, fields="name,description,images"), user)
    return {"name": head["name"], "description": head.get("description") or "",
            "cover": _thumb(head.get("images")), "tracks": _playlist_tracks(pid, user)}


def album(aid: str) -> dict[str, Any]:
    al = _call(lambda sp: sp.album(aid), user=False)
    rows = _pages(lambda sp, o: sp.album_tracks(aid, limit=50, offset=o), user=False)
    return {"name": al["name"], "description": "", "cover": _thumb(al.get("images")),
            "tracks": [t for r in rows if (t := parse_track(r, al))]}


def track(tid: str) -> dict[str, Any]:
    t = parse_track(_call(lambda sp: sp.track(tid), user=False))
    if not t:
        raise AppError("Spotify no devolvió esa canción.", 404)
    return {"name": t["title"], "description": "", "cover": t["cover"], "tracks": [t]}


# --------------------------------------------------------------------------- búsqueda y escritura
def search(query: str) -> list[dict[str, Any]]:
    res = _call(lambda sp: sp.search(q=query[:240], limit=10, type="track"))
    out = []
    for raw in (res.get("tracks") or {}).get("items") or []:
        t = parse_track(raw)
        if t:
            out.append({"id": t["spotify_id"], "title": t["title"], "artists": t["artists"], "album": t["album"],
                        "duration": t["duration"], "isrc": t["isrc"], "cover": _thumb((raw.get("album") or {}).get("images")),
                        "url": f"https://open.spotify.com/track/{t['spotify_id']}"})
    return out


def candidates(t: dict[str, Any]) -> list[dict[str, Any]]:
    artist = (t.get("artists") or [""])[0]
    if t.get("isrc") and (hit := search(f"isrc:{t['isrc']}")):
        return hit
    found = search(f'track:"{t["title"]}" artist:"{artist}"') if artist else []
    return found or search(f"{t['title']} {artist}")


def find_playlist(name: str, skip: set[str] = frozenset()) -> str | None:
    """ID de una playlist tuya con ese nombre exacto, si existe."""
    mine = me().get("id")
    for p in _pages(lambda sp, o: sp.current_user_playlists(limit=50, offset=o)):
        if p and p["id"] not in skip and p.get("name") == name and (p.get("owner") or {}).get("id") == mine:
            return p["id"]
    return None


def existing_ids(pid: str) -> list[str]:
    return [t["spotify_id"] for t in _playlist_tracks(pid) if t["spotify_id"]]


def ids_if_exists(pid: str) -> list[str] | None:
    """Lo que contiene, o None si la quitaste. Spotify deja leer las borradas, así que se busca entre las tuyas."""
    if any(p and p["id"] == pid for p in _pages(lambda sp, o: sp.current_user_playlists(limit=50, offset=o))):
        return existing_ids(pid)
    return None


def check_session() -> None:
    me()


def create_playlist(name: str, description: str) -> str:
    text = " ".join((description or "").split())[:300]
    return _call(lambda sp: sp.current_user_playlist_create(name[:100], public=False, description=text))["id"]


def add_items(pid: str, ids: list[str]) -> None:
    for i in range(0, len(ids), 100):
        chunk = [f"spotify:track:{x}" for x in ids[i:i + 100]]
        _call(lambda sp: sp.playlist_add_items(pid, chunk))


def playlist_url(pid: str) -> str:
    return f"https://open.spotify.com/playlist/{pid}"
