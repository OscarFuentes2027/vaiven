"""Servidor web: API JSON, eventos en vivo y la interfaz (un solo HTML)."""
from __future__ import annotations

import asyncio
import csv
import io
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote, urlparse

from fastapi import FastAPI, File, Form, Path as PathParam, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import (backups, config, downloader, library, links, lyrics, migrator, preview, sources, spotify_service as spotify,
               ytmusic_service as ytm)
from .errors import AppError, friendly
from .jobs import Job, manager


@asynccontextmanager
async def lifespan(_: FastAPI):
    links.seed(manager.jobs.values())
    task = asyncio.create_task(manager.broadcast_forever())
    yield
    task.cancel()
    manager.shutdown()


app = FastAPI(title="Vaivén", lifespan=lifespan, docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")
MAX_COVER = 10 * 1024 * 1024
ALLOWED_HOSTS = {f"{h}:{config.PORT}" for h in ("127.0.0.1", "localhost")}


@app.middleware("http")
async def local_only(request: Request, call_next):
    """Impide que otras webs abiertas en tu navegador usen esta API (DNS rebinding y CSRF)."""
    if request.headers.get("host") not in ALLOWED_HOSTS:
        return JSONResponse({"error": "Host no permitido."}, 403)
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin and urlparse(origin).netloc not in ALLOWED_HOSTS:
        return JSONResponse({"error": "Origen no permitido."}, 403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.exception_handler(Exception)
async def on_error(_: Request, exc: Exception):
    return JSONResponse({"error": friendly(exc)}, 500)


@app.exception_handler(AppError)
async def on_app_error(_: Request, exc: AppError):
    return JSONResponse({"error": str(exc)}, exc.status)


# ------------------------------------------------------------------ conexiones
@app.get("/api/status")
def status():
    cfg = config.load()
    out = {
        "spotify": {"client_id": cfg["spotify_client_id"], "has_secret": bool(cfg["spotify_client_secret"]),
                    "redirect_uri": cfg["spotify_redirect_uri"], "connected": spotify.connected(), "user": None, "error": None},
        "ytm": {"connected": ytm.connected(), "user": None, "error": None},
        "tools": {"ffmpeg": bool(downloader.ffmpeg_path()), "js": downloader.js_runtime()},
        "music_dir": cfg["music_dir"], "library_dirs": cfg["library_dirs"],
    }
    for key, fetch in (("spotify", lambda: spotify.me().get("display_name")), ("ytm", lambda: ytm.account()["name"])):
        if out[key]["connected"]:
            try:
                out[key]["user"] = fetch()
            except Exception as exc:
                out[key]["error"] = friendly(exc)
    return out


class SpotifyConfig(BaseModel):
    client_id: str = Field(max_length=100)
    client_secret: str = Field(default="", max_length=100)
    redirect_uri: str = Field(max_length=200)


@app.post("/api/spotify/config")
def spotify_config(body: SpotifyConfig):
    spotify.check_redirect(body.redirect_uri.strip())
    cfg = config.load()
    client_id, secret = body.client_id.strip(), body.client_secret.strip()
    if not client_id or not (secret or cfg["spotify_client_secret"]):
        raise AppError("Escribe el Client ID y el Client Secret.")
    if client_id != cfg["spotify_client_id"]:
        spotify.logout()  # la sesión pertenece a la app anterior
    config.save(spotify_client_id=client_id, spotify_redirect_uri=body.redirect_uri.strip(),
                spotify_client_secret=secret or cfg["spotify_client_secret"])
    return {"ok": True}


@app.get("/api/spotify/login")
def spotify_login():
    try:
        return RedirectResponse(spotify.login_url())
    except AppError as exc:
        return RedirectResponse(f"/?aviso={quote(str(exc))}#conexiones")


@app.get("/callback")
def spotify_callback(code: str = "", state: str = "", error: str = ""):
    if error or not code:
        return RedirectResponse(f"/?aviso={quote('Spotify canceló la conexión.')}#conexiones")
    try:
        spotify.finish_login(code, state)
    except Exception as exc:
        return RedirectResponse(f"/?aviso={quote(friendly(exc))}#conexiones")
    return RedirectResponse("/#migrar")


@app.delete("/api/spotify")
def spotify_logout():
    spotify.logout()
    return {"ok": True}


class YtmAuth(BaseModel):
    raw: str = Field(min_length=1, max_length=200_000)


@app.post("/api/ytm")
def ytm_connect(body: YtmAuth):
    return ytm.connect(body.raw)


@app.delete("/api/ytm")
def ytm_logout():
    ytm.disconnect()
    return {"ok": True}


# ------------------------------------------------------------------ playlists y copias
@app.get("/api/playlists")
def playlists(source: Literal["spotify", "ytm", "backup"]):
    return sources.listing(source)


@app.get("/api/tracks")
def playlist_tracks(ref: str, target: Literal["", "spotify", "ytm"] = ""):
    data = sources.load(ref)
    if target and links.dest(ref, target):
        done = links.done(ref, target)
        data = {**data, "tracks": [{**t, "copied": links.song_key(t, target) in done} for t in data["tracks"]]}
    return data


@app.get("/api/copied")
def copied(source: Literal["spotify", "ytm"], target: Literal["spotify", "ytm"]):
    """Qué playlists ya pasaste. Se confirma con el destino, por si borraste alguna allá."""
    out = {"copies": links.summary(source, target), "names": [], "error": None}
    service = migrator.SERVICES[target]
    if not service.connected():
        return out
    try:
        there = service.playlists()
    except Exception as exc:
        out["error"] = friendly(exc)
        return out
    ids = {p["ref"].split(":", 1)[1] for p in there}
    recent = time.time() - 600  # una recién creada tarda en aparecer
    out["copies"] = {k: c for k, c in out["copies"].items() if c["dest"] in ids or c["at"] > recent}
    out["names"] = [p["name"] for p in there]
    return out


class Export(BaseModel):
    refs: list[str] = Field(min_length=1, max_length=500)
    format: Literal["json", "csv"]


@app.post("/api/backup/export")
def backup_export(body: Export):
    data = [sources.load(r) for r in body.refs]
    content = backups.export_json(data) if body.format == "json" else backups.export_csv(data)
    return Response(content, media_type="application/json" if body.format == "json" else "text/csv; charset=utf-8")


@app.post("/api/backup/import")
async def backup_import(file: UploadFile = File(...)):
    content = await file.read(50_000_001)
    if len(content) > 50_000_000:
        raise AppError("El archivo supera los 50 MB.")
    return {"playlists": await run_in_threadpool(backups.import_file, file.filename or "copia", content)}


@app.delete("/api/backup/{bid}")
def backup_delete(bid: str):
    backups.delete(bid)
    return {"ok": True}


# ------------------------------------------------------------------ tareas
class Migrate(BaseModel):
    refs: list[str] = Field(min_length=1, max_length=500)
    names: dict[str, str] = {}
    counts: dict[str, int | None] = {}  # canciones que dice tener el origen
    target: Literal["spotify", "ytm"]
    mode: Literal["update", "new"] = "update"


@app.post("/api/migrate")
def migrate(body: Migrate):
    if any(r.startswith(body.target + ":") for r in body.refs):
        raise AppError("El origen y el destino son el mismo servicio.")
    if not migrator.SERVICES[body.target].connected():
        raise AppError("Conecta la cuenta de destino en Conexiones.")
    migrator.SERVICES[body.target].check_session()  # mejor saberlo antes de empezar que a la mitad
    n = len(body.refs)
    title = body.names.get(body.refs[0], "Playlist") if n == 1 else f"{n} playlists"
    params = {**body.model_dump(), "source": body.refs[0].split(":")[0]}
    return manager.submit(Job("migrate", title, params), migrator.run).summary()


class Download(BaseModel):
    link: str = Field(default="", max_length=500)
    refs: list[str] = Field(default=[], max_length=500)
    names: dict[str, str] = {}
    folder: str = Field(min_length=1, max_length=500)
    format: Literal["mp3", "m4a"] = "mp3"
    quality: Literal[128, 192, 320] = 320  # kbps, solo para MP3
    metadata: bool = True
    lyrics: bool = True
    sync: bool = True
    subfolders: bool = True


@app.post("/api/download")
def download(body: Download):
    if bool(body.link.strip()) == bool(body.refs):
        raise AppError("Pega un enlace o elige playlists.")
    folder = Path(body.folder.strip()).expanduser()
    if not folder.is_absolute():
        raise AppError("Escribe la ruta completa de la carpeta de destino.")
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise AppError("No se puede crear esa carpeta. Elige otra.") from exc
    dirs = config.load()["library_dirs"]
    if not any(folder == Path(d) or Path(d) in folder.parents for d in dirs):
        dirs = [*dirs, str(folder)]  # así lo descargado aparece en la Biblioteca
    config.save(music_dir=str(folder), library_dirs=dirs)
    n = len(body.refs)
    link = body.link.strip()
    title = body.names.get(link, link) if link else body.names.get(body.refs[0], "Playlist") if n == 1 else f"{n} playlists"
    return manager.submit(Job("download", title, {**body.model_dump(), "folder": str(folder)}), downloader.run).summary()


@app.get("/api/jobs")
def jobs():
    return manager.list()


@app.get("/api/jobs/{jid}")
def job_detail(jid: str):
    return manager.get(jid).detail()


@app.delete("/api/jobs/{jid}")
def job_delete(jid: str):
    manager.delete(jid)
    return {"ok": True}


@app.post("/api/jobs/{jid}/cancel")
def job_cancel(jid: str):
    job = manager.get(jid)
    if job.status in ("queued", "running"):
        job.cancel.set()
        job.set(phase="Cancelando")
    return {"ok": True}


@app.post("/api/jobs/{jid}/retry")
def job_retry(jid: str):
    job = manager.get(jid)
    module = migrator if job.kind == "migrate" else downloader
    if module is migrator:
        migrator.SERVICES[job.params["target"]].check_session()
    if not job.entries:  # falló antes de leer las canciones: se empieza de cero
        job.playlists.clear()
        return manager.submit(job, module.run).summary()
    return manager.submit(job, module.retry).summary()


class Choice(BaseModel):
    entry: int = Field(ge=0)
    id: str = Field(pattern=r"^[\w-]{11,22}$")
    title: str = Field(default="", max_length=500)
    artists: list[str] = []


@app.post("/api/jobs/{jid}/resolve")
def job_resolve(jid: str, body: Choice):
    job = manager.get(jid)
    if body.entry >= len(job.entries):
        raise AppError("Esa canción no pertenece a la tarea.", 404)
    choice = {"id": body.id, "title": body.title, "artists": body.artists, "score": 1.0, "manual": True}
    module = migrator if job.kind == "migrate" else downloader
    module.resolve(job, job.entries[body.entry], choice)
    return {"ok": True}


@app.get("/api/jobs/{jid}/report.csv")
def job_report(jid: str):
    names = {"ok": "Transferida", "skipped": "Ya estaba", "missing": "No encontrada", "error": "Error"}
    detail, out = manager.get(jid).detail(), io.StringIO()
    w = csv.writer(out)
    w.writerow(["Playlist", "Canción", "Artistas", "Álbum", "Estado", "Coincidencia", "Detalle"])
    for e in detail["entries"]:
        t, m = e["track"], e["match"] or {}
        w.writerow([detail["playlists"][e["playlist"]]["name"], t["title"], ", ".join(t["artists"]), t.get("album"),
                    names.get(e["status"], e["status"]), m.get("title", ""), e["error"] or ""])
    return Response(out.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="vaiven-reporte-{jid}.csv"'})


@app.get("/api/search")
def search(target: Literal["spotify", "ytm"], q: str):
    q = q.strip()
    if not q:
        return []
    if target == "spotify":
        return spotify.search(q)
    return (ytm.search(q) + ytm.search(q, "videos")[:4])[:14]


@app.get("/api/events")
async def events():
    return StreamingResponse(manager.stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------ carpetas y biblioteca
@app.get("/api/folders")
def folders(path: str = ""):
    return library.browse(path)


class LibraryDirs(BaseModel):
    dirs: list[str] = Field(max_length=50)


@app.put("/api/library/folders")
def library_folders(body: LibraryDirs):
    for d in body.dirs:
        if not Path(d).is_absolute():
            raise AppError("Usa rutas completas.")
    config.save(library_dirs=list(dict.fromkeys(body.dirs)))
    return {"ok": True}


@app.get("/api/library")
def library_list():
    return library.scan()


@app.get("/api/library/{tid}/audio")
def library_audio(tid: str):
    path = library.path_of(tid)
    return FileResponse(path, media_type=library.EXTENSIONS[path.suffix.lower()])  # admite Range: permite saltar


@app.get("/api/library/{tid}/cover")
def library_cover(tid: str):
    found = library.cover(tid)
    if not found:
        return Response(status_code=404)
    return Response(found[0], media_type=found[1], headers={"Cache-Control": "private, max-age=3600"})


@app.put("/api/library/{tid}/tags")
def library_tags(tid: str, title: str = Form("", max_length=300), artist: str = Form("", max_length=300),
                 album: str = Form("", max_length=300), year: str = Form("", max_length=4),
                 track: str = Form("", max_length=3), cover: UploadFile | None = File(None)):
    title, year, track = title.strip(), year.strip(), track.strip()
    if not title:
        raise AppError("Escribe el título.")
    if year and not (year.isascii() and year.isdigit() and len(year) == 4):
        raise AppError("El año debe tener cuatro números.")
    if track and not (track.isascii() and track.isdigit()):
        raise AppError("El número de pista solo lleva números.")
    picture = cover.file.read(MAX_COVER + 1) if cover else None
    if picture and len(picture) > MAX_COVER:
        raise AppError("La portada pesa más de 10 MB.")
    track = str(int(track)) if track and int(track) else ""
    return library.edit(tid, {"title": title, "artist": artist.strip(), "album": album.strip(), "date": year,
                              "tracknumber": track}, picture)


@app.get("/api/library/{tid}/lyrics")
def library_lyrics(tid: str):
    t = library.read_tags(library.path_of(tid))
    return {"lyrics": library.lyrics(tid), "synced": library.sidecar(tid) or lyrics.synced(t["title"], t["artist"], t["duration"])}


# ------------------------------------------------------------------ escuchar sin descargar
VideoId = Annotated[str, PathParam(pattern=r"^[\w-]{11}$")]


@app.get("/api/preview/{vid}/audio")
def preview_audio(vid: VideoId, request: Request):
    if request.headers.get("sec-fetch-site") == "cross-site":  # otra web no puede ponerte a bajar canciones
        return JSONResponse({"error": "Origen no permitido."}, 403)
    return FileResponse(preview.audio(vid), media_type="audio/mp4")


@app.get("/api/preview/{vid}/lyrics")
def preview_lyrics(vid: VideoId, title: str = "", artist: str = "", duration: int = 0):
    timed = lyrics.synced(title, artist, duration)
    return {"lyrics": None if timed else ytm.lyrics(vid), "synced": timed}


@app.post("/api/library/{tid}/reveal")
def library_reveal(tid: str):
    library.reveal(tid)
    return {"ok": True}


# ------------------------------------------------------------------ interfaz
@app.get("/")
def index():
    return FileResponse(config.FRONTEND / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/assets", StaticFiles(directory=config.FRONTEND / "assets"), name="assets")
