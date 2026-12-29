"""Memoria de lo ya copiado: a qué playlist fue cada una y qué canciones llegaron.

Se guarda mientras se copia, así un corte a la mitad no la pierde. Con ella una copia
se retoma donde se quedó en vez de crear otra playlist o repetir canciones.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Iterable

from . import config, matching

FILE = config.DATA / "copias.json"
_lock = threading.RLock()
# "ytm|spotify:abc" -> {dest, url, count, at, songs: {clave: ya está}}
_links: dict[str, dict[str, Any]] = config.read_json(FILE, {})

song_key = matching.cache_key


def _rec(ref: str, target: str) -> dict[str, Any]:
    return _links.setdefault(f"{target}|{ref}", {"dest": None, "url": None, "count": None, "at": 0, "songs": {}})


def _save() -> None:
    config.write_json(FILE, _links)


def begin(ref: str, target: str, tracks: Iterable[dict[str, Any]], count: int | None) -> None:
    """Pone al día la lista de canciones del original sin olvidar las que ya llegaron."""
    with _lock:
        r = _rec(ref, target)
        r["songs"] = {k: r["songs"].get(k, False) for k in (song_key(t, target) for t in tracks)}
        r["count"] = count
        _save()


def attach(ref: str, target: str, dest: str, url: str) -> None:
    with _lock:
        r = _rec(ref, target)
        if r["dest"] != dest:  # otra playlist de destino: empieza vacía
            r["songs"] = dict.fromkeys(r["songs"], False)
        r.update(dest=dest, url=url, at=time.time())
        _save()


def forget(ref: str, target: str) -> None:
    """La playlist de destino ya no existe."""
    attach(ref, target, None, None)


def mark(ref: str, target: str, tracks: Iterable[dict[str, Any]]) -> None:
    with _lock:
        r = _rec(ref, target)
        r["songs"].update((song_key(t, target), True) for t in tracks)
        r["at"] = time.time()
        _save()


def dest(ref: str, target: str) -> str | None:
    with _lock:
        return _links.get(f"{target}|{ref}", {}).get("dest")


def done(ref: str, target: str) -> set[str]:
    with _lock:
        r = _links.get(f"{target}|{ref}")
        return {k for k, ok in r["songs"].items() if ok} if r and r["dest"] else set()


def taken(ref: str, target: str) -> set[str]:
    """Destinos de otras playlists del mismo origen: dos que se llaman igual no se mezclan."""
    source = ref.split(":")[0]
    with _lock:
        return {r["dest"] for k, r in _links.items()
                if r["dest"] and k.startswith(f"{target}|{source}:") and k != f"{target}|{ref}"}


def summary(source: str, target: str) -> dict[str, dict[str, Any]]:
    with _lock:
        return {k.split("|", 1)[1]: {"dest": r["dest"], "url": r["url"], "count": r["count"], "at": r["at"],
                                     "total": len(r["songs"]), "done": sum(r["songs"].values())}
                for k, r in _links.items() if r["dest"] and k.startswith(f"{target}|{source}:")}


def seed(jobs: Iterable[Any]) -> None:
    """La primera vez se llena con las copias que ya habías hecho."""
    if FILE.exists():
        return
    with _lock:
        for job in sorted((j for j in jobs if j.kind == "migrate"), key=lambda j: j.created):
            target = job.params.get("target")
            for i, pl in enumerate(job.playlists):
                if not target or not pl.get("dest_id"):
                    continue
                r = _rec(pl["ref"], target)
                if r["dest"] != pl["dest_id"]:
                    r["songs"] = {}
                r.update(dest=pl["dest_id"], url=pl.get("url"), at=job.created)
                for e in job.entries:
                    if e["playlist"] == i:
                        k = song_key(e["track"], target)
                        r["songs"][k] = r["songs"].get(k, False) or e["status"] in ("ok", "skipped")
        _save()
