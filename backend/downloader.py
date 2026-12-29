"""Módulo 2: descarga de audio con yt-dlp, conversión con ffmpeg y etiquetas con mutagen.

El audio siempre procede de YouTube Music. Para enlaces de Spotify se leen los datos de la
canción (título, álbum, portada…) y se localiza la grabación equivalente.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests
import yt_dlp
from mutagen.id3 import APIC, ID3, TALB, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK, TSRC, USLT
from mutagen.mp4 import MP4, MP4Cover

from . import config, library, matching, migrator, sources, ytmusic_service as ytm
from .errors import AppError, friendly
from .jobs import Cancelled, Job, manager

WORKERS = 3  # descargas simultáneas; subirlo aumenta el riesgo de bloqueo de YouTube
FORMATS = ("mp3", "m4a")  # sin FLAC: YouTube ya entrega el audio comprimido y solo pesaría más
MANIFEST = ".vaiven.json"  # recuerda qué canción es cada archivo, para sincronizar


def ffmpeg_path() -> str | None:
    if found := shutil.which("ffmpeg"):
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def js_runtime() -> str | None:
    """YouTube exige un motor JavaScript. `pip install yt-dlp[deno]` ya trae uno."""
    import sys
    local = Path(sys.executable).parent / ("deno.exe" if os.name == "nt" else "deno")
    if local.exists() or shutil.which("deno"):
        return "deno"
    return "node" if shutil.which("node") else None


# --------------------------------------------------------------------------- archivos
def safe_filename(text: str) -> str:
    """Nombre válido en Windows, macOS y Linux."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text).strip(" .")[:140].strip(" .")
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", text):
        text = "_" + text
    return text or "Sin nombre"


def _ids(track: dict[str, Any]) -> list[str]:
    return [f"{k}:{track[f]}" for k, f in (("sp", "spotify_id"), ("yt", "video_id")) if track.get(f)]


def _name_key(artist: str, title: str) -> str:
    return f"{matching.plain(artist)}|{matching.plain(title)}"


class Folder:
    """Carpeta de destino: sabe qué canciones ya contiene."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        path.mkdir(parents=True, exist_ok=True)
        saved = config.read_json(path / MANIFEST, {}).get("tracks", {})
        # Si borraste un archivo, deja de contar como descargado.
        self.by_id: dict[str, str] = {k: f for k, f in saved.items() if (path / f).is_file()}
        known = set(self.by_id.values())
        # Música que ya estaba ahí sin pasar por la app: se reconoce por sus etiquetas.
        self.by_name: dict[str, str] = {}
        for file in path.iterdir():
            if file.suffix.lower() in library.EXTENSIONS and file.name not in known:
                info = library.read_tags(file)
                self.by_name[_name_key(info["artist"].split(",")[0], info["title"])] = file.name
        self.taken = {f.name.lower() for f in path.iterdir()}

    def has(self, track: dict[str, Any]) -> str | None:
        with self.lock:
            for ident in _ids(track):
                if ident in self.by_id:
                    return self.by_id[ident]
            return self.by_name.get(_name_key((track["artists"] or [""])[0], track["title"]))

    def reserve(self, track: dict[str, Any], ext: str) -> str:
        """Elige un nombre libre. Nunca pisa un archivo que no sea esa misma canción."""
        base = safe_filename(f"{', '.join(track['artists'][:2])} - {track['title']}".strip(" -"))
        with self.lock:
            mine = next((self.by_id[i] for i in _ids(track) if i in self.by_id), None)
            if mine and mine.lower().endswith(f".{ext}"):
                return mine
            name, n = f"{base}.{ext}", 2
            while name.lower() in self.taken:
                name, n = f"{base} ({n}).{ext}", n + 1
            self.taken.add(name.lower())
            return name

    def record(self, track: dict[str, Any], name: str) -> None:
        with self.lock:
            for ident in _ids(track):
                self.by_id[ident] = name
            config.write_json(self.path / MANIFEST, {"tracks": self.by_id})


# --------------------------------------------------------------------------- audio
class _Quiet:
    def debug(self, _: str) -> None: ...
    info = warning = error = debug


def fetch_audio(video_id: str, fmt: str, folder: str, progress) -> Path:
    def hook(d: dict[str, Any]) -> None:
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        progress(100 * (d.get("downloaded_bytes") or 0) / total if total else 0)

    options = {
        # M4A se copia tal cual del original; para MP3 se parte del mejor audio disponible.
        "format": "bestaudio[ext=m4a]/bestaudio/best" if fmt == "m4a" else "bestaudio/best",
        "outtmpl": os.path.join(folder, "audio.%(ext)s"),
        "js_runtimes": {"deno": {}, "node": {}},
        "noplaylist": True, "fixup": "never", "quiet": True, "no_warnings": True, "noprogress": True,
        "logger": _Quiet(), "progress_hooks": [hook], "retries": 5, "socket_timeout": 30,
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(f"https://music.youtube.com/watch?v={video_id}", download=True)
    return Path(info["requested_downloads"][0]["filepath"])


def convert(src: Path, dst: Path, fmt: str, quality: int = 320) -> None:
    exe = ffmpeg_path()
    if not exe:
        raise AppError("Falta ffmpeg. Instálalo con: winget install Gyan.FFmpeg")
    codec = {
        "mp3": ["-c:a", "libmp3lame", "-b:a", f"{quality}k"],
        "m4a": ["-c:a", "copy"] if src.suffix == ".m4a" else ["-c:a", "aac", "-b:a", "256k"],
    }[fmt]
    container = {"mp3": "mp3", "m4a": "ipod"}[fmt]
    run = subprocess.run(
        [exe, "-nostdin", "-y", "-v", "error", "-i", str(src), "-vn", "-map", "0:a:0", "-map_metadata", "-1",
         *codec, "-f", container, str(dst)],
        capture_output=True, text=True, errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if run.returncode:
        raise AppError("ffmpeg no pudo convertir el audio: " + run.stderr.strip()[-160:])


def _download_cover(url: str | None) -> tuple[bytes, str] | None:
    if not url:
        return None
    try:
        data = requests.get(url, timeout=20).content
    except requests.RequestException:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return data, "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return data, "image/png"
    return None


def write_tags(path: Path, fmt: str, t: dict[str, Any], lyrics: str | None, cover: tuple[bytes, str] | None) -> None:
    artist, album_artist = ", ".join(t["artists"]), t.get("album_artist") or ", ".join(t["artists"][:1])
    number, disc = t.get("track_number"), t.get("disc_number")
    if fmt == "mp3":
        tags = ID3()
        for frame, value in ((TIT2, t["title"]), (TPE1, artist), (TALB, t["album"]), (TPE2, album_artist),
                             (TDRC, t.get("year")), (TRCK, number), (TPOS, disc), (TSRC, t.get("isrc"))):
            if value:
                tags.add(frame(encoding=3, text=str(value)))
        if lyrics:
            tags.add(USLT(encoding=3, lang="und", desc="", text=lyrics))
        if cover:
            tags.add(APIC(encoding=0, mime=cover[1], type=3, desc="Cover", data=cover[0]))
        tags.save(path, v2_version=3)  # 2.3 es la que mejor leen Windows y los coches
    else:
        audio = MP4(path)
        for key, value in (("\xa9nam", t["title"]), ("\xa9ART", artist), ("\xa9alb", t["album"]),
                           ("aART", album_artist), ("\xa9day", t.get("year")), ("\xa9lyr", lyrics)):
            if value:
                audio[key] = [str(value)]
        if number:
            audio["trkn"] = [(number, 0)]
        if disc:
            audio["disk"] = [(disc, 0)]
        if cover:
            kind = MP4Cover.FORMAT_PNG if cover[1].endswith("png") else MP4Cover.FORMAT_JPEG
            audio["covr"] = [MP4Cover(cover[0], imageformat=kind)]
        audio.save()


# --------------------------------------------------------------------------- tarea
def _one(job: Job, entry: dict[str, Any], folder: Folder) -> None:
    if job.cancel.is_set():
        return
    p, track = job.params, entry["track"]
    fmt = p["format"] if p["format"] in FORMATS else "m4a"  # tareas viejas en FLAC
    job.update(entry, status="working", pct=2, error=None)
    part: Path | None = None
    try:
        if p["sync"] and (name := folder.has(track)):
            job.update(entry, status="skipped", pct=100, file=str(folder.path / name))
            return
        match = entry["match"]
        if not match:
            match, options = migrator.find(track, "ytm")
            job.update(entry, match=match, candidates=options)
            if not match:
                job.update(entry, status="missing", error="Sin coincidencia fiable")
                return
        video = match["id"]
        if not track.get("spotify_id"):
            track = ytm.enrich(track)

        def progress(pct: float) -> None:
            job.check()  # permite cancelar a mitad de una descarga
            job.update(entry, pct=5 + pct * 0.75)

        with tempfile.TemporaryDirectory(prefix="vaiven-") as tmp:
            raw = fetch_audio(video, fmt, tmp, progress)
            job.check()
            name = folder.reserve({**track, "video_id": video}, fmt)
            part = folder.path / f".{entry['i']}-{job.id}.part"  # el archivo final solo aparece completo
            job.update(entry, pct=82)
            convert(raw, part, fmt, p.get("quality", 320))
        if p["metadata"]:
            job.update(entry, pct=92)
            write_tags(part, fmt, track, ytm.lyrics(video) if p["lyrics"] else None,
                       _download_cover(track.get("cover")))
        os.replace(part, folder.path / name)
        folder.record({**track, "video_id": video}, name)
        job.update(entry, status="ok", pct=100, file=str(folder.path / name))
    except Cancelled:
        job.update(entry, status="error", pct=0, error="Cancelada")
    except Exception as exc:
        job.update(entry, status="error", pct=0, error="Cancelada" if job.cancel.is_set() else friendly(exc))
    finally:
        if part:
            part.unlink(missing_ok=True)


def _process(job: Job, entries: list[dict[str, Any]]) -> None:
    folders: dict[int, Folder] = {}
    for e in entries:
        if e["playlist"] not in folders:
            job.set(phase="Revisando la carpeta")
            folders[e["playlist"]] = Folder(Path(job.playlists[e["playlist"]]["folder"]))
    job.set(phase="Descargando")
    with ThreadPoolExecutor(WORKERS) as pool:
        list(pool.map(lambda e: _one(job, e, folders[e["playlist"]]), entries))
    matching.persist()


def run(job: Job) -> None:
    if not ffmpeg_path():
        raise AppError("Falta ffmpeg. Instálalo con: winget install Gyan.FFmpeg")
    p, root = job.params, Path(job.params["folder"])
    todo = [("link", p["link"])] if p.get("link") else [("ref", r) for r in p["refs"]]
    used: set[str] = set()
    for kind, value in todo:
        job.check()
        job.set(phase=f"Leyendo canciones ({len(job.playlists) + 1} de {len(todo)})")
        pl: dict[str, Any] = {"name": p.get("names", {}).get(value, value), "error": None, "folder": str(root)}
        job.playlists.append(pl)
        try:
            data = sources.load_link(value) if kind == "link" else sources.load(value)
        except Exception as exc:
            if len(todo) == 1:
                raise
            pl["error"] = friendly(exc)
            continue
        pl.update(name=data["name"], cover=data.get("cover"))
        if p["subfolders"] and len(data["tracks"]) > 1:
            base = name = safe_filename(data["name"])
            n = 2
            while name.lower() in used:  # dos playlists con el mismo nombre no se mezclan
                name, n = f"{base} ({n})", n + 1
            used.add(name.lower())
            pl["folder"] = str(root / name)
        if kind == "link":
            job.set(title=data["name"])
        for t in data["tracks"]:
            job.add(len(job.playlists) - 1, t)
    if not job.entries:
        raise AppError("No se pudo leer ninguna canción. " + (job.playlists[0]["error"] or "La lista está vacía."))
    _process(job, list(job.entries))


def retry(job: Job) -> None:
    todo = [e for e in job.entries if e["status"] in ("missing", "error", "pending")]
    for e in todo:
        job.update(e, status="pending", pct=0, error=None)
    _process(job, todo)


def resolve(job: Job, entry: dict[str, Any], choice: dict[str, Any]) -> None:
    """Descarga la versión elegida a mano para una canción no encontrada."""
    if job.status in ("queued", "running"):
        raise AppError("Espera a que termine la descarga para elegir una versión.", 409)
    matching.remember(entry["track"], "ytm", choice)
    matching.persist()
    job.update(entry, match=choice, status="pending", pct=0, error=None)
    manager.submit(job, lambda j: _process(j, [entry]))
