"""Módulo 1: copia playlists entre Spotify y YouTube Music."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import links, matching, sources, spotify_service, ytmusic_service
from .errors import AppError, friendly
from .jobs import Job, manager

SERVICES = {"spotify": spotify_service, "ytm": ytmusic_service}
BATCH = 12     # se añade a la playlist cada tantas canciones: cancelar no pierde lo hecho
WORKERS = 4    # búsquedas simultáneas
_resolving = threading.Lock()  # no se usa job.lock: bloquearía el envío en vivo durante la red


def native_id(track: dict[str, Any], target: str) -> str | None:
    """Si la canción ya trae el ID del destino (p. ej. desde una copia), no hace falta buscar."""
    return track.get("video_id") if target == "ytm" else track.get("spotify_id")


def find(track: dict[str, Any], target: str, fresh: bool = False) -> tuple[dict | None, list[dict]]:
    """Devuelve (coincidencia o None, candidatas para elegir a mano)."""
    if ident := native_id(track, target):
        return {"id": ident, "title": track["title"], "artists": track["artists"], "score": 1.0}, []
    if not fresh and (hit := matching.cached(track, target)):
        return hit, []
    service = SERVICES[target]
    ranked = matching.rank(track, service.candidates(track))
    if target == "ytm" and (not ranked or ranked[0]["score"] < matching.THRESHOLD):
        # Hay canciones que solo existen como vídeo.
        ranked = matching.rank(track, ranked + service.candidates(track, "videos"))
    if ranked and ranked[0]["score"] >= matching.THRESHOLD:
        matching.remember(track, target, ranked[0])
        return ranked[0], ranked[1:5]
    return None, ranked[:5]


def _match_entry(job: Job, entry: dict[str, Any], target: str, fresh: bool) -> None:
    if job.cancel.is_set():
        return
    job.update(entry, status="working", pct=30, error=None)
    try:
        match, options = find(entry["track"], target, fresh)
        job.update(entry, match=match, candidates=options, pct=70,
                   status="working" if match else "missing",
                   error=None if match else "Sin coincidencia fiable")
    except AppError as exc:
        job.update(entry, status="error", error=str(exc))
        if exc.status in (401, 429):  # sin sesión o sin cuota no tiene sentido seguir
            job.fatal = exc
            job.cancel.set()
    except Exception as exc:
        job.update(entry, status="error", error=friendly(exc))


def _destination(pl: dict[str, Any], target: str) -> set[str]:
    """Localiza o crea la playlist de destino y devuelve lo que ya contiene."""
    service, ref = SERVICES[target], pl["ref"]

    def use(dest: str) -> None:
        pl.update(dest_id=dest, url=service.playlist_url(dest))
        links.attach(ref, target, dest, pl["url"])

    if pl.get("dest_id"):
        if (ids := service.ids_if_exists(pl["dest_id"])) is None:
            raise AppError("Esa playlist ya no existe en el destino. Cópiala otra vez desde Migrar.", 404)
        return set(ids)
    if pl["mode"] == "update":
        if known := links.dest(ref, target):
            if (ids := service.ids_if_exists(known)) is not None:
                use(known)
                return set(ids)
            links.forget(ref, target)
        if same := service.find_playlist(pl["name"], links.taken(ref, target)):
            ids = service.existing_ids(same)
            use(same)
            return set(ids)
    use(service.create_playlist(pl["name"], pl.get("description") or ""))
    return set()


def _prepare(job: Job, index: int, entries: list[dict[str, Any]], target: str) -> tuple[set[str] | None, list]:
    """Aparta lo que ya llegó en copias anteriores. Devuelve lo que hay en el destino y lo que falta copiar.

    Manda la memoria, no los ID del destino: YouTube guarda algunas canciones con otro ID, y dos
    del original pueden ser la misma allá. Compararlos hacía repetir canciones.
    """
    pl = job.playlists[index]
    if pl["mode"] != "update" or not entries or not links.done(pl["ref"], target):
        return None, entries
    try:
        present = _destination(pl, target)
        if not present:  # la vaciaste, o ya no existía y es nueva
            return present, entries
        done = links.done(pl["ref"], target)
        rest = []
        for e in entries:
            if links.song_key(e["track"], target) in done:
                job.update(e, status="skipped", pct=100)
            else:
                rest.append(e)
        return present, rest
    except Exception as exc:
        for e in entries:
            job.update(e, status="error", error=friendly(exc))
        if isinstance(exc, AppError) and exc.status in (401, 429):
            raise
        return None, []


def _transfer(job: Job, index: int, present: set[str] | None, entries: list[dict[str, Any]], target: str, fresh: bool) -> None:
    pl = job.playlists[index]
    with ThreadPoolExecutor(WORKERS) as pool:
        for start in range(0, len(entries), BATCH):
            job.check()
            batch = entries[start:start + BATCH]
            job.set(phase=f"Copiando «{pl['name']}»")
            list(pool.map(lambda e: _match_entry(job, e, target, fresh), batch))
            ready = [e for e in batch if e["status"] == "working"]
            if not ready:
                continue
            try:
                if present is None:
                    present = _destination(pl, target)
                fresh_rows = []
                for e in ready:
                    if e["match"]["id"] in present and pl["mode"] == "update":
                        job.update(e, status="skipped", pct=100)  # ya estaba en el destino
                    else:
                        present.add(e["match"]["id"])
                        fresh_rows.append(e)
                if fresh_rows:
                    SERVICES[target].add_items(pl["dest_id"], [e["match"]["id"] for e in fresh_rows])
                    for e in fresh_rows:
                        job.update(e, status="ok", pct=100)
                links.mark(pl["ref"], target, [e["track"] for e in ready])
            except Exception as exc:
                for e in ready:
                    if e["status"] == "working":
                        job.update(e, status="error", error=friendly(exc))
                if isinstance(exc, AppError) and exc.status in (401, 429):
                    raise


def _finish(job: Job) -> None:
    matching.persist()
    if exc := getattr(job, "fatal", None):
        job.fatal = None
        raise exc


def run(job: Job) -> None:
    target = job.params["target"]
    if not SERVICES[target].connected():
        raise AppError("Conecta la cuenta de destino en Conexiones.")
    # 1) Leer todo primero, para que la barra de progreso conozca el total.
    for ref in job.params["refs"]:
        job.check()
        job.set(phase=f"Leyendo playlists ({len(job.playlists) + 1} de {len(job.params['refs'])})")
        pl: dict[str, Any] = {"ref": ref, "name": job.params.get("names", {}).get(ref, ref), "mode": job.params["mode"],
                              "dest_id": None, "url": None, "error": None}
        job.playlists.append(pl)
        try:
            data = sources.load(ref)
        except Exception as exc:  # una playlist ilegible no detiene a las demás
            pl["error"] = friendly(exc)
            continue
        pl.update(name=data["name"], description=data["description"], cover=data.get("cover"))
        links.begin(ref, target, data["tracks"], job.params.get("counts", {}).get(ref))
        for t in data["tracks"]:
            job.add(len(job.playlists) - 1, t)
    # 2) Emparejar y copiar, playlist a playlist.
    try:
        job.set(phase="Revisando qué falta")  # de todas, antes de copiar: así el avance cuenta solo lo que falta
        todo = [_prepare(job, i, [e for e in job.entries if e["playlist"] == i], target) for i in range(len(job.playlists))]
        for i, (present, entries) in enumerate(todo):
            _transfer(job, i, present, entries, target, False)
    finally:
        _finish(job)


def retry(job: Job) -> None:
    """Vuelve a intentar solo lo que faltó, sobre las mismas playlists de destino."""
    todo = [e for e in job.entries if e["status"] in ("missing", "error")]
    for e in todo:
        job.update(e, status="pending", pct=0, error=None)
    try:
        for i, pl in enumerate(job.playlists):
            rows = [e for e in todo if e["playlist"] == i]
            if rows:
                pl["mode"] = "update"
                _transfer(job, i, *_prepare(job, i, rows, job.params["target"]), job.params["target"], True)
    finally:
        _finish(job)


def resolve(job: Job, entry: dict[str, Any], choice: dict[str, Any]) -> None:
    """Añade al destino la canción que elegiste a mano y la recuerda para el futuro."""
    target = job.params["target"]
    with _resolving:
        pl = job.playlists[entry["playlist"]]
        if choice["id"] not in _destination(pl, target):
            SERVICES[target].add_items(pl["dest_id"], [choice["id"]])
        matching.remember(entry["track"], target, choice)
        links.mark(pl["ref"], target, [entry["track"]])
        job.update(entry, status="ok", match=choice, pct=100, error=None)
    matching.persist()
    manager.save(job)
