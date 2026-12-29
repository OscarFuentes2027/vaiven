"""Tareas en segundo plano (migrar y descargar) y su emisión en vivo por SSE.

Cada tarea corre en un hilo. Los cambios se marcan como «sucios» y un único bucle
los envía a los navegadores cada 200 ms, así miles de canciones no saturan la interfaz.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from . import config
from .errors import AppError, friendly

KEEP = 30  # tareas terminadas que se conservan


class Cancelled(Exception):
    pass


class Job:
    """Progreso de una tarea. `entries` tiene una fila por canción."""

    def __init__(self, kind: str, title: str, params: dict[str, Any], jid: str | None = None):
        self.id = jid or uuid.uuid4().hex[:12]
        self.kind, self.title, self.params = kind, title, params
        self.status = "queued"  # queued | running | done | cancelled | error
        self.phase = "En cola"
        self.error: str | None = None
        self.created = time.time()
        self.playlists: list[dict[str, Any]] = []
        self.entries: list[dict[str, Any]] = []
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self._changed: set[int] = set()

    # -- edición desde los hilos de trabajo
    def add(self, playlist: int, track: dict[str, Any], **extra: Any) -> dict[str, Any]:
        with self.lock:
            entry = {"i": len(self.entries), "playlist": playlist, "track": track, "status": "pending",
                     "pct": 0, "match": None, "candidates": [], "error": None, "file": None, **extra}
            self.entries.append(entry)
            self._changed.add(entry["i"])
        manager.touch(self)
        return entry

    def update(self, entry: dict[str, Any], **changes: Any) -> None:
        with self.lock:
            entry.update(changes)
            self._changed.add(entry["i"])
        manager.touch(self)

    def set(self, **changes: Any) -> None:
        with self.lock:
            for k, v in changes.items():
                setattr(self, k, v)
        manager.touch(self)

    def check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled

    # -- vistas
    def summary(self) -> dict[str, Any]:
        with self.lock:
            counts = dict.fromkeys(("pending", "working", "ok", "skipped", "missing", "error"), 0)
            partial = 0.0
            for e in self.entries:
                counts[e["status"]] += 1
                if e["status"] == "working":
                    partial += e["pct"] / 100
            total = len(self.entries)
            finished = total - counts["pending"] - counts["working"]
            return {"id": self.id, "kind": self.kind, "title": self.title, "status": self.status,
                    "phase": self.phase, "error": self.error, "created": self.created, "total": total,
                    "finished": finished, "counts": counts,
                    "progress": self._progress(total, finished + partial, counts["skipped"]),
                    "playlists": [dict(p) for p in self.playlists],
                    "params": {k: v for k, v in self.params.items() if k in ("source", "target", "folder", "format", "quality")}}

    def _progress(self, total: int, ready: float, skipped: int) -> float:
        if self.kind == "migrate":  # lo que ya estaba no cuenta como avance
            if total and total == skipped:
                return 100
            total, ready = total - skipped, ready - skipped
        return round(100 * ready / total, 1) if total else 0

    def detail(self) -> dict[str, Any]:
        with self.lock:
            return {**self.summary(), "entries": [dict(e) for e in self.entries]}

    def drain(self) -> dict[str, Any]:
        """Resumen más las filas que cambiaron desde el último envío."""
        with self.lock:
            rows = [dict(self.entries[i]) for i in sorted(self._changed)]
            self._changed.clear()
            return {**self.summary(), "changed": rows}

    def dump(self) -> dict[str, Any]:
        with self.lock:
            return {k: getattr(self, k) for k in
                    ("id", "kind", "title", "params", "status", "phase", "error", "created", "playlists", "entries")}


class Manager:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self._lock = threading.RLock()
        self._dirty: set[str] = set()
        self._clients: set[asyncio.Queue[str]] = set()
        # Una migración y una descarga a la vez; el resto espera su turno.
        self._pools = {k: ThreadPoolExecutor(1, thread_name_prefix=k) for k in ("migrate", "download")}
        self._load()

    def _load(self) -> None:
        for path in sorted(config.JOBS.glob("*.json"), key=lambda p: p.stat().st_mtime):
            data = config.read_json(path, None)
            if not isinstance(data, dict) or "entries" not in data:
                continue
            job = Job(data["kind"], data["title"], data["params"], data["id"])
            for k in ("status", "phase", "error", "created", "playlists", "entries"):
                setattr(job, k, data[k])
            self.jobs[job.id] = job

    def touch(self, job: Job) -> None:
        with self._lock:
            self._dirty.add(job.id)

    def get(self, jid: str) -> Job:
        with self._lock:
            if jid not in self.jobs:
                raise AppError("Esa tarea ya no existe.", 404)
            return self.jobs[jid]

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = list(self.jobs.values())
        return [j.summary() for j in sorted(jobs, key=lambda j: -j.created)]

    def submit(self, job: Job, work: Callable[[Job], None]) -> Job:
        """Pone en cola una tarea nueva, o vuelve a lanzar una terminada (reintentar)."""
        with self._lock:
            if job.id in self.jobs and job.status in ("queued", "running"):
                raise AppError("La tarea todavía está en marcha.", 409)
            self.jobs[job.id] = job
            job.cancel.clear()
            job.set(status="queued", phase="En cola", error=None)
        self._pools[job.kind].submit(self._run, job, work)
        return job

    def _run(self, job: Job, work: Callable[[Job], None]) -> None:
        try:
            job.check()
            job.set(status="running", phase="Preparando")
            work(job)
            job.check()
            job.set(status="done", phase="Terminado")
        except Cancelled:
            job.set(status="cancelled", phase="Cancelado")
        except Exception as exc:  # una tarea nunca debe tumbar la aplicación
            job.set(status="error", phase="Error", error=friendly(exc))
        with job.lock:
            for e in job.entries:  # lo que quedó a medias se puede reintentar
                if e["status"] in ("working", "pending"):
                    job.update(e, status="error", pct=0, error="No se llegó a procesar.")
        self.save(job)

    def save(self, job: Job) -> None:
        with job.lock:
            config.write_json(config.JOBS / f"{job.id}.json", job.dump())
        with self._lock:
            old = sorted((j for j in self.jobs.values() if j.status not in ("queued", "running")),
                         key=lambda j: -j.created)[KEEP:]
        for j in old:
            self.delete(j.id)

    def delete(self, jid: str) -> None:
        job = self.get(jid)
        if job.status in ("queued", "running"):
            raise AppError("Cancela la tarea antes de quitarla.", 409)
        with self._lock:
            self.jobs.pop(jid, None)
        (config.JOBS / f"{jid}.json").unlink(missing_ok=True)
        self._send("removed", {"id": jid})

    # -- SSE (todo esto corre en el bucle asyncio, salvo _send que se programa en él)
    def _send(self, event: str, data: Any) -> None:
        text = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        def push() -> None:
            for q in list(self._clients):
                q.put_nowait(text)

        loop = getattr(self, "_loop", None)
        if loop and not loop.is_closed():
            loop.call_soon_threadsafe(push)

    async def broadcast_forever(self) -> None:
        self._loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(0.2)
            with self._lock:
                dirty, self._dirty = self._dirty, set()
                jobs = [self.jobs[i] for i in dirty if i in self.jobs]
            for job in jobs:
                self._send("job", job.drain())

    async def stream(self):
        q: asyncio.Queue[str] = asyncio.Queue()
        self._clients.add(q)
        try:
            yield "event: hello\ndata: {}\n\n"  # el navegador recarga la lista al (re)conectar
            while True:
                try:
                    yield await asyncio.wait_for(q.get(), 15)
                except asyncio.TimeoutError:
                    yield ": sigo aquí\n\n"
        finally:
            self._clients.discard(q)

    def shutdown(self) -> None:
        for j in self.jobs.values():
            j.cancel.set()
        for pool in self._pools.values():
            pool.shutdown(wait=False, cancel_futures=True)


manager = Manager()
