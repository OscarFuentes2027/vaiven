"""Escuchar una canción sin descargarla: copia temporal que nunca llega a la Biblioteca."""
from __future__ import annotations

import shutil
import tempfile
import threading
from pathlib import Path

import yt_dlp

from . import downloader

FOLDER = Path(tempfile.gettempdir()) / "vaiven-previas"
KEEP = 15  # se quedan las últimas, por si las quieres volver a oír

_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}


def _fast(video_id: str, folder: str) -> Path:
    """Por segmentos: contesta sin resolver el acertijo de YouTube y empieza en la mitad de tiempo."""
    options = {
        "format": "234/bestaudio[protocol^=m3u8]", "outtmpl": f"{folder}/audio.%(ext)s", "noplaylist": True,
        "extractor_args": {"youtube": {"player_client": ["visionos"]}}, "ffmpeg_location": downloader.ffmpeg_path(),
        # Solo cambia el envase: sin esto el navegador no sabe cuánto dura ni puede adelantar.
        "postprocessors": [{"key": "FFmpegVideoRemuxer", "preferedformat": "m4a"}],
        "quiet": True, "no_warnings": True, "noprogress": True, "logger": downloader._Quiet(),
        "retries": 1, "socket_timeout": 8,
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        ydl.extract_info(f"https://music.youtube.com/watch?v={video_id}", download=True)
    return Path(folder, "audio.m4a")


def audio(video_id: str) -> Path:
    with _guard:
        lock = _locks.setdefault(video_id, threading.Lock())
    with lock:  # el navegador pide el mismo audio varias veces: solo se baja una
        dst = FOLDER / f"{video_id}.m4a"
        if dst.is_file():
            dst.touch()
            return dst
        FOLDER.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="vaiven-") as tmp:
            try:
                src = _fast(video_id, tmp)
                if not src.is_file():
                    raise FileNotFoundError(src)
            except Exception:  # no todas vienen por segmentos; el camino normal tarda más, pero las tiene
                raw = downloader.fetch_audio(video_id, "m4a", tmp, lambda _: None)
                src = Path(tmp, "listo.m4a")
                downloader.convert(raw, src, "m4a")
            part = dst.with_suffix(".part")
            shutil.move(src, part)
            part.replace(dst)
        for old in sorted(FOLDER.glob("*.m4a"), key=lambda p: p.stat().st_mtime, reverse=True)[KEEP:]:
            try:
                old.unlink()
            except OSError:  # Windows no borra un archivo que se está oyendo
                pass
        return dst
