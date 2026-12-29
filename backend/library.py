"""Módulo 4: explora y sirve la música de las carpetas locales."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from mutagen import File, MutagenError
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3
from mutagen.mp4 import MP4, MP4Cover

from . import config
from .errors import AppError

EXTENSIONS = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".flac": "audio/flac",
              ".ogg": "audio/ogg", ".opus": "audio/ogg", ".wav": "audio/wav"}

_lock = threading.Lock()
_index: dict[str, Path] = {}  # id -> archivo. Solo se sirve lo que está aquí.
_cache: dict[str, tuple[float, int, dict[str, Any]]] = {}


def read_tags(path: Path) -> dict[str, Any]:
    info = {"title": path.stem, "artist": "", "album": "", "year": "", "track": 0, "duration": 0}
    try:
        audio = File(path, easy=True)
        if audio is None:
            return info
        get = lambda k: str((audio.get(k) or [""])[0])
        number = get("tracknumber").split("/")[0]
        info.update(title=get("title") or path.stem, artist=get("artist"), album=get("album"), year=get("date")[:4],
                    track=int(number) if number.isdigit() else 0, duration=round(audio.info.length))
    except Exception:  # un archivo dañado se lista igualmente por su nombre
        pass
    return info


def _created(st: os.stat_result) -> float:
    """Cuándo llegó el archivo. No usa la fecha de cambio: editar sus datos no lo vuelve «reciente»."""
    return getattr(st, "st_birthtime", None) or (st.st_ctime if os.name == "nt" else st.st_mtime)


def scan() -> dict[str, Any]:
    tracks, index = [], {}
    roots = []
    for root in dict.fromkeys(config.load()["library_dirs"]):
        base = Path(root)
        roots.append({"path": root, "exists": base.is_dir()})
        for folder, _, files in os.walk(base):
            for name in files:
                path = Path(folder, name)
                if path.suffix.lower() not in EXTENSIONS or name.startswith("."):
                    continue
                try:
                    st = path.stat()
                except OSError:
                    continue
                tid = hashlib.sha1(str(path).encode("utf-8", "surrogatepass")).hexdigest()[:16]
                if tid in index:  # carpetas anidadas
                    continue
                hit = _cache.get(tid)
                if not hit or hit[:2] != (st.st_mtime, st.st_size):
                    hit = (st.st_mtime, st.st_size, read_tags(path))
                    _cache[tid] = hit
                index[tid] = path
                rel = Path(folder).relative_to(base)
                tracks.append({**hit[2], "id": tid, "format": path.suffix[1:].lower(), "size": st.st_size,
                               "added": _created(st), "v": st.st_mtime_ns // 1_000_000, "folder": base.name if rel == Path(".") else str(rel)})
    with _lock:
        global _index
        _index = index
    return {"folders": roots, "tracks": tracks}


def path_of(tid: str) -> Path:
    with _lock:
        path = _index.get(tid)
    if path is None:
        scan()
        with _lock:
            path = _index.get(tid)
    if path is None or not path.is_file():
        raise AppError("Ese archivo ya no está en la carpeta.", 404)
    return path


def cover(tid: str) -> tuple[bytes, str] | None:
    path = path_of(tid)
    try:
        if path.suffix.lower() == ".mp3":
            pics = ID3(path).getall("APIC")
            data = pics[0].data if pics else None
        elif path.suffix.lower() == ".m4a":
            data = bytes(((MP4(path).tags or {}).get("covr") or [b""])[0])
        elif path.suffix.lower() == ".flac":
            pics = FLAC(path).pictures
            data = pics[0].data if pics else None
        else:
            data = None
    except Exception:
        return None
    if not data:
        return None
    return data, "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"


def image_type(data: bytes) -> str | None:
    return "image/jpeg" if data[:3] == b"\xff\xd8\xff" else "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else None


def _put_cover(path: Path, data: bytes, mime: str) -> None:
    ext = path.suffix.lower()
    if ext == ".mp3":
        tags = ID3(path)
        tags.delall("APIC")
        tags.add(APIC(encoding=0, mime=mime, type=3, desc="Cover", data=data))
        tags.save(path, v2_version=3)
    elif ext == ".m4a":
        audio = MP4(path)
        audio["covr"] = [MP4Cover(data, imageformat=MP4Cover.FORMAT_PNG if mime == "image/png" else MP4Cover.FORMAT_JPEG)]
        audio.save()
    else:
        audio = FLAC(path)
        audio.clear_pictures()
        pic = Picture()
        pic.type, pic.mime, pic.data = 3, mime, data
        audio.add_picture(pic)
        audio.save()


def edit(tid: str, new: dict[str, str], picture: bytes | None = None) -> dict[str, Any]:
    """Cambia los datos guardados en el archivo. No toca el audio, el nombre ni el resto de etiquetas."""
    path = path_of(tid)
    ext = path.suffix.lower()
    if ext == ".wav":
        raise AppError("Los archivos WAV no guardan estos datos.")
    mime = image_type(picture) if picture else None
    if picture and not mime:
        raise AppError("La portada debe ser una imagen JPG o PNG.")
    if picture and ext not in (".mp3", ".m4a", ".flac"):
        raise AppError("En este formato no se puede cambiar la portada.")
    try:
        audio = File(path, easy=True)
        if audio is None:
            raise AppError("No se pueden leer los datos de este archivo.")
        if audio.tags is None:
            audio.add_tags()
        old = lambda k: str((audio.get(k) or [""])[0])
        # Muchos reproductores agrupan por artista del álbum: si era el mismo, cambia con él.
        if old("albumartist") and old("albumartist") == old("artist"):
            new = {**new, "albumartist": new["artist"]}
        if "/" in old("tracknumber") and old("tracknumber").split("/")[0] == new["tracknumber"]:
            new = {**new, "tracknumber": old("tracknumber")}  # conserva «3/12»
        if old("date")[:4] == new["date"]:
            new = {**new, "date": old("date")}  # conserva la fecha completa
        for key, value in new.items():
            if value:
                audio[key] = value
            elif key in audio:
                del audio[key]
        audio.save(**({"v2_version": 3} if ext == ".mp3" else {}))  # 2.3 es la que mejor leen Windows y los coches
        if picture:
            _put_cover(path, picture, mime)
    except PermissionError as exc:
        raise AppError("No se pudo guardar: otro programa tiene abierto el archivo o es de solo lectura.") from exc
    except MutagenError as exc:
        raise AppError("No se pudieron guardar los datos en este archivo.") from exc
    return {**read_tags(path), "id": tid, "v": path.stat().st_mtime_ns // 1_000_000}


def lyrics(tid: str) -> str | None:
    path = path_of(tid)
    try:
        if path.suffix.lower() == ".mp3":
            found = ID3(path).getall("USLT")
            return found[0].text if found else None
        if path.suffix.lower() == ".m4a":
            return ((MP4(path).tags or {}).get("\xa9lyr") or [None])[0]
        if path.suffix.lower() == ".flac":
            return (FLAC(path).get("lyrics") or [None])[0]
    except Exception:
        pass
    return None


def sidecar(tid: str) -> str | None:
    """Letra con tiempos guardada junto a la canción (.lrc)."""
    try:
        text = path_of(tid).with_suffix(".lrc").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    return text if "[0" in text or "[1" in text else None


def reveal(tid: str) -> None:
    """Muestra el archivo en el explorador del sistema."""
    path = path_of(tid)
    if os.name == "nt":
        subprocess.Popen(f'explorer /select,"{path}"')  # explorer necesita estas comillas exactas
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])


# --------------------------------------------------------------------------- selector de carpetas
def browse(path: str | None) -> dict[str, Any]:
    """Subcarpetas de una ruta. La página no puede abrir el selector nativo con rutas reales."""
    here = Path(path).expanduser() if path else Path.home()
    while not here.is_dir() and here != here.parent:  # si aún no existe, sube hasta una que sí
        here = here.parent
    if not here.is_dir():
        here = Path.home()
    here = here.resolve()
    children = []
    try:
        for entry in os.scandir(here):
            try:
                if entry.is_dir() and not entry.name.startswith((".", "$")):
                    children.append(entry.name)
            except OSError:
                continue
    except PermissionError as exc:
        raise AppError("No hay permiso para abrir esa carpeta.") from exc
    drives = [f"{d}:\\" for d in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{d}:\\")] if os.name == "nt" else ["/"]
    return {"path": str(here), "parent": str(here.parent) if here != here.parent else None,
            "children": sorted(children, key=str.lower), "home": str(Path.home()), "drives": drives,
            "sep": os.sep}
