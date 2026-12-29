"""Decide si dos canciones de servicios distintos son la misma.

Se comparan título, artistas y duración, y se penalizan versiones diferentes
(en vivo, remix, karaoke...). Si la nota no llega al umbral, la canción va al
reporte de «no encontradas» con sus candidatas en vez de colar una equivocada.
"""
from __future__ import annotations

import re
import threading
import unicodedata
from difflib import SequenceMatcher
from typing import Any

from . import config

THRESHOLD = 0.74

# Palabras que cambian la grabación: si solo aparecen en un lado, es otra versión.
_VERSIONS = {
    "live": r"\blive\b|\ben vivo\b|\ben directo\b|\bao vivo\b",
    "remix": r"\bremix\b|\brmx\b",
    "karaoke": r"\bkaraoke\b",
    "instrumental": r"\binstrumental\b",
    "acoustic": r"\bacoustic\b|\bacustic[oa]\b",
    "cover": r"\bcover\b|\btribute\b|\btributo\b",
    "speed": r"\bsped up\b|\bspeed up\b|\bslowed\b|\bnightcore\b",
    "demo": r"\bdemo\b",
}
_NOISE = re.compile(
    r"\b(remaster(ed|izado)?|version|mono|stereo|official|oficial|video|audio|lyrics?|letra|"
    r"deluxe|edition|single|album|explicit|hd|4k|\d{4})\b"
)


def plain(text: str) -> str:
    """Minúsculas, sin acentos ni signos. Conserva alfabetos no latinos."""
    text = unicodedata.normalize("NFKD", text or "").casefold()
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"['’`´]", "", text)
    return re.sub(r"[\W_]+", " ", text).strip()


def clean_title(title: str) -> str:
    """Quita colaboraciones y coletillas de edición: «Song (feat. X) - Remastered 2011» -> «song»."""
    title = re.sub(r"[\(\[]\s*(feat|ft|featuring|con|with)\b[^\)\]]*[\)\]]", " ", title or "", flags=re.I)
    title = re.sub(r"\s(feat|ft|featuring)\.?\s.*$", " ", title, flags=re.I)
    head, *rest = re.split(r"\s[-–]\s|[\(\[]", title, maxsplit=1)
    tail = plain(rest[0]) if rest else ""
    kept = _NOISE.sub(" ", tail)  # «- Remastered 2011» desaparece, «(Parte 2)» se conserva
    return re.sub(r"\s+", " ", f"{plain(head)} {kept}").strip() or plain(title)


def _versions(title: str) -> set[str]:
    text = plain(title)
    return {name for name, rx in _VERSIONS.items() if re.search(rx, text)}


def _ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return 1.0 if a == b else SequenceMatcher(None, a, b).ratio()


def score(track: dict[str, Any], cand: dict[str, Any]) -> float:
    """Nota de 0 a 1."""
    t1, t2 = clean_title(track["title"]), clean_title(cand["title"])
    title = _ratio(t1, t2)

    wanted = [plain(a) for a in track.get("artists") or [] if a]
    found = [plain(a) for a in cand.get("artists") or [] if a]
    joined = " ".join(found)
    # En vídeos el artista suele ir en el título: «Artista - Canción».
    full = plain(cand["title"])
    if wanted and re.search(rf"\b{re.escape(wanted[0])}\b", full):
        joined += " " + full
        title = max(title, _ratio(t1, full.replace(wanted[0], "").strip()))
    best = 0.0
    for i, w in enumerate(wanted):
        r = 1.0 if w and re.search(rf"\b{re.escape(w)}\b", joined) else max((_ratio(w, f) for f in found), default=0)
        best = max(best, r if i == 0 else r * 0.9)  # el artista principal pesa más
    artist = best if wanted else 0.6

    d1, d2 = track.get("duration") or 0, cand.get("duration") or 0
    if d1 and d2:
        gap = abs(d1 - d2)
        duration = 1.0 if gap <= 3 else max(0.0, 1 - (gap - 3) / 27)
    else:
        duration = 0.6

    total = 0.5 * title + 0.35 * artist + 0.15 * duration
    if _versions(track["title"]) != _versions(cand["title"]):
        total -= 0.25
    if set(re.findall(r"\d+", t1)) != set(re.findall(r"\d+", t2)):
        total -= 0.2  # «Parte 1» no es «Parte 2»
    if title < 0.55 or artist < 0.4:  # sin título o sin artista no hay coincidencia posible
        total = min(total, 0.6)
    return round(max(total, 0.0), 3)


def rank(track: dict[str, Any], candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ordena candidatas de mejor a peor, sin repetidas. Un ISRC idéntico gana siempre."""
    seen: dict[str, dict[str, Any]] = {}
    for c in candidates:
        if c["id"] in seen:
            continue
        same = track.get("isrc") and track["isrc"] == c.get("isrc")
        seen[c["id"]] = {**c, "score": 1.0 if same else score(track, c)}
    return sorted(seen.values(), key=lambda c: -c["score"])


# --- Memoria de emparejamientos: acelera reintentos y respeta tus elecciones manuales ---
_lock = threading.Lock()
_cache: dict[str, dict[str, Any]] = config.read_json(config.MATCHES, {})


def cache_key(track: dict[str, Any], target: str) -> str:
    ident = track.get("spotify_id") or track.get("video_id")
    if not ident:
        ident = plain(" ".join([*(track.get("artists") or [])[:1], track["title"]])) + f":{round((track.get('duration') or 0) / 5)}"
    return f"{target}|{ident}"


def cached(track: dict[str, Any], target: str) -> dict[str, Any] | None:
    with _lock:
        return _cache.get(cache_key(track, target))


def remember(track: dict[str, Any], target: str, match: dict[str, Any]) -> None:
    with _lock:
        _cache[cache_key(track, target)] = match


def persist() -> None:
    with _lock:
        config.write_json(config.MATCHES, _cache)
