"""Arranca Vaivén y abre el navegador.  Uso: python run.py [--no-browser]"""
import sys
import threading
import urllib.request
import webbrowser

import uvicorn

from backend import config


def abierta(url: str) -> bool:
    """Si Vaivén ya está corriendo, basta con mostrarlo."""
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return "Vaivén" in r.read(4000).decode("utf-8", "ignore")
    except OSError:
        return False


if __name__ == "__main__":
    url = f"http://{config.HOST}:{config.PORT}"
    if abierta(url):
        print(f"\n  Vaivén ya estaba abierto en {url}\n")
        if "--no-browser" not in sys.argv:
            webbrowser.open(url)
        sys.exit()
    print(f"\n  Vaivén está en {url}   (cierra esta ventana para apagarlo)\n")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.2, webbrowser.open, [url]).start()
    uvicorn.run("backend.main:app", host=config.HOST, port=config.PORT, log_level="warning",
                timeout_graceful_shutdown=2)
