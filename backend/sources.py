"""Punto único para leer una playlist, venga de donde venga.

Una referencia es `spotify:<id>`, `spotify:liked`, `ytm:<id>` o `backup:<copia>:<n>`.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import backups, spotify_service as spotify, ytmusic_service as ytm
from .errors import AppError


def listing(source: str) -> list[dict[str, Any]]:
    services = {"spotify": spotify.playlists, "ytm": ytm.playlists, "backup": backups.playlists}
    if source not in services:
        raise AppError("Origen desconocido.")
    return services[source]()


def load(ref: str) -> dict[str, Any]:
    source, _, ident = ref.partition(":")
    if source == "spotify" and re.fullmatch(r"[0-9A-Za-z]+", ident):
        return spotify.playlist(ident)
    if source == "ytm" and re.fullmatch(r"[\w-]+", ident):
        return ytm.playlist(ident)
    if source == "backup":
        return backups.playlist(ident)
    raise AppError("Referencia de playlist no válida.")


def load_link(link: str) -> dict[str, Any]:
    """Canción, álbum o playlist a partir de un enlace pegado."""
    link = link.strip()
    if m := re.fullmatch(r"spotify:(track|album|playlist):([0-9A-Za-z]+)", link):
        kind, ident = m.groups()
    else:
        u = urlparse(link if "://" in link else f"https://{link}")
        host, query = (u.hostname or "").removeprefix("www."), parse_qs(u.query)
        if host in ("music.youtube.com", "youtube.com", "m.youtube.com", "youtu.be"):
            video = u.path.strip("/") if host == "youtu.be" else query.get("v", [""])[0]
            lst = query.get("list", [""])[0]
            browse = re.fullmatch(r"/browse/(MPRE[\w-]+|VL[\w-]+)", u.path)
            if re.fullmatch(r"[\w-]{11}", video):  # «watch?v=…&list=…» es la canción, no la lista
                return ytm.track(video)
            if browse:
                return ytm.playlist(browse[1].removeprefix("VL"))
            if re.fullmatch(r"[\w-]+", lst):
                return ytm.playlist(lst)
            raise AppError("Ese enlace de YouTube no es una canción, álbum ni playlist.")
        m = re.fullmatch(r"/(?:intl-[a-z-]+/)?(?:embed/)?(track|album|playlist)/([0-9A-Za-z]+)/?", u.path, re.I)
        if host != "open.spotify.com" or not m:
            raise AppError("Pega un enlace de una canción, álbum o playlist de Spotify o YouTube Music.")
        kind, ident = m.groups()
    if kind == "playlist":
        return spotify.playlist(ident, user=False)
    return spotify.album(ident) if kind == "album" else spotify.track(ident)
