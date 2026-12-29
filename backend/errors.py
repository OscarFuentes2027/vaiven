"""Errores con mensajes que una persona puede entender y resolver."""
from __future__ import annotations

import requests
from spotipy.exceptions import SpotifyException, SpotifyOauthError
from ytmusicapi.exceptions import YTMusicError


class AppError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def friendly(exc: BaseException) -> str:
    """Traduce cualquier excepción a un mensaje en español."""
    if isinstance(exc, AppError):
        return str(exc)
    if isinstance(exc, SpotifyOauthError):
        return "La sesión de Spotify caducó o las llaves no son válidas. Vuelve a conectar en Conexiones."
    if isinstance(exc, SpotifyException):
        return {
            401: "La sesión de Spotify caducó. Vuelve a conectar en Conexiones.",
            403: "Spotify denegó el acceso. Comprueba que el dueño de la app tenga Premium y que tu "
                 "cuenta esté en User Management del panel de desarrollador.",
            404: "Spotify no encontró ese elemento: puede ser privado, borrado o una lista generada por Spotify.",
            429: "Spotify limitó las peticiones. Espera un rato y pulsa Reintentar.",
        }.get(exc.http_status, f"Spotify respondió con un error ({exc.http_status}).")
    if isinstance(exc, YTMusicError):
        text = str(exc)
        if "401" in text or "403" in text or "sign in" in text.lower():
            return "YouTube Music rechazó la sesión. Vuelve a pegar las cabeceras en Conexiones."
        return f"YouTube Music: {text.strip()[:220]}"
    if isinstance(exc, requests.RequestException):
        return "No hay conexión con el servicio. Revisa tu red y reintenta."
    if isinstance(exc, (KeyError, IndexError, TypeError, AttributeError)):  # respuesta con otra forma: el detalle queda en la terminal
        return "El servicio contestó algo inesperado. Espera un momento y vuelve a intentarlo."
    text = str(exc)
    if "not a bot" in text:
        return "YouTube pide verificar que no eres un bot. Espera un rato antes de seguir descargando."
    if "Video unavailable" in text or "not available" in text:
        return "YouTube ya no ofrece esta canción en tu país. Busca otra versión."
    if isinstance(exc, PermissionError):
        return "No hay permiso para escribir en esa carpeta."
    return text.replace("\x1b[0;31mERROR:\x1b[0m ", "").strip()[:260] or type(exc).__name__
