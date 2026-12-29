# Vaivén

Aplicación local para copiar playlists entre Spotify y YouTube Music, descargar música y reproducirla, todo en una sola página. Se ejecuta en tu equipo y no envía tus datos a ningún servidor propio.

## Instalar en Windows

No hace falta saber de computadoras. Son unos minutos y solo se hace una vez.

1. **[Descarga Vaivén](https://github.com/OscarFuentes2027/vaiven/archive/refs/heads/main.zip)**. Es un archivo ZIP.
2. Ve a tus Descargas, haz **clic derecho** en el ZIP y elige **Extraer todo**.
3. Entra en la carpeta que se creó hasta ver **`iniciar.bat`** y ábrelo con doble clic.
   - Si Windows dice «Windows protegió su PC», pulsa **Más información** y luego **Ejecutar de todas formas**. Sale con programas descargados que no están firmados.
   - Si pregunta por Python, pulsa **S**. Es gratis y Vaivén lo necesita.
4. Espera a que se abra en tu navegador. Deja abierta la ventana negra mientras lo usas; al cerrarla, Vaivén se apaga.

La próxima vez solo abre `iniciar.bat`.

### Primeros pasos

- **Descargar música:** no necesitas conectar nada. En **Descargar**, escribe una canción y pulsa el botón de bajar.
- **Bajar tus playlists de Spotify:** en **Conexiones**, pulsa **Conectar paso a paso**. Una guía animada te enseña dónde dar clic. Spotify pide que la cuenta sea Premium.
- **Pasarla a un reproductor MP3:** conéctalo por USB. En **Descargar**, elige **MP3** y, en la carpeta, pulsa **Cambiar** y busca tu reproductor. También puedes copiar los archivos después, como cualquier otro.

### macOS y Linux

Necesitas **Python 3.11 o superior**. Ejecuta `bash iniciar.sh` y abre <http://127.0.0.1:8765>.

### Instalación manual (Windows, PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python run.py
```

### ffmpeg

No es obligatorio instalarlo: `requirements.txt` ya trae una copia (`imageio-ffmpeg`). Si prefieres la del sistema, la app la usará al encontrarla:

```text
Windows   winget install Gyan.FFmpeg
macOS     brew install ffmpeg
Debian    sudo apt install ffmpeg
```

## Conectar Spotify

Vaivén trae estos pasos con dibujos animados en **Conexiones**. Aquí van por escrito.

1. Entra en <https://developer.spotify.com/dashboard> y pulsa **Create app**. La cuenta dueña de la app necesita **Premium**.
2. En **Redirect URIs** pega exactamente `http://127.0.0.1:8765/callback`. Spotify no acepta `localhost`.
3. Acepta las condiciones (y marca **Web API** si aparece) y pulsa **Save**. En la página de tu app copia el **Client ID** y, con **View client secret**, el **Client Secret**.
4. En la app, ve a **Conexiones**, pega ambos y pulsa **Guardar y conectar**.
5. Para usar otra cuenta distinta de la dueña, añádela antes en **User Management** (hasta cinco).

## Conectar YouTube Music

1. Abre una ventana de incógnito, entra en <https://music.youtube.com>, inicia sesión y pulsa **F12**.
2. En la pestaña **Red** (Network), filtra por `/browse` y haz clic en **Biblioteca**.
3. Elige una petición `browse` con método POST y estado 200:
   - **Firefox:** clic derecho, Copiar valor, Copiar cabeceras de la petición.
   - **Chrome o Edge:** clic derecho, Copy, **Copy as fetch (Node.js)**.
4. Pega el texto en **Conexiones** y pulsa **Conectar**. También puedes cargar un `browser.json`.
5. Cierra la ventana de incógnito **sin cerrar sesión**.

Google renueva la llave mientras esa sesión siga abierta en el navegador, y entonces la copiada deja de servir; por eso la ventana de incógnito. Si caduca, Vaivén avisa: conecta de nuevo y reintenta desde la misma tarea. Esas cabeceras dan acceso a tu cuenta de Google: no las compartas.

## Qué conviene saber

- **Calidad:** el audio sale de YouTube, que lo sirve comprimido (unos 130 kbps en las pruebas). **M4A** lo guarda tal cual. En **MP3** eliges 128, 192 o 320 kbps: más kbps pierden menos al convertir, pero no mejoran el original. No hay FLAC porque solo pesaría más. La Biblioteca sí reproduce los FLAC que ya tengas.
- **Coincidencias:** cada canción se compara por título, artista, duración y versión. Si no hay certeza, al terminar te la muestra para que elijas tú.
- **Retomar una copia:** en Migrar, cada playlist dice «Ya copiada» o cuántas faltan; la flecha muestra cuáles. Al copiarla otra vez solo se añade lo que falta, en la misma playlist, aunque la copia se haya cortado o le hayas cambiado el nombre.
- **Escuchar sin descargar:** toca un resultado de Descargar y suena en unos segundos. Es una copia temporal; no se guarda en tu Biblioteca.
- **Letra:** se busca en [lrclib.net](https://lrclib.net), que solo recibe el título y el artista. Si trae tiempos, avanza con la canción y puedes tocar un verso para saltar ahí. Un archivo `.lrc` con el mismo nombre que la canción tiene prioridad.
- **Editar datos:** el lápiz de la Biblioteca cambia título, artista, álbum, año, pista y portada dentro del archivo, así que también se ven en otros reproductores. Los WAV no guardan estos datos.
- **Repetir es seguro:** «Añadir solo las que faltan» y «Sincronizar carpeta» no duplican canciones.
- **Límites:** Spotify aplica una cuota por cuenta de desarrollador. Copiar *hacia* Spotify gasta al menos una búsqueda por canción, así que hazlo por partes si tienes miles.
- **Uso legal:** descargar de YouTube va contra sus condiciones de servicio salvo que tengas permiso. Úsalo con música propia, libre o para la que tengas derechos.

## Si algo falla

| Síntoma | Solución |
|---|---|
| Las descargas dejan de funcionar | YouTube cambia a menudo. Cierra Vaivén y abre `actualizar.bat` |
| Spotify: `INVALID_CLIENT` o redirect no válido | El Redirect URI debe ser idéntico en la app y en el panel |
| YouTube pide verificar que no eres un bot | Espera unas horas y descarga menos canciones seguidas |
| El puerto 8765 está ocupado | Define `VAIVEN_PORT` con otro número y actualiza el Redirect URI en ambos lados |

## Estructura

```text
├── iniciar.bat / iniciar.sh   Instala la primera vez y arranca
├── actualizar.bat             Pone al día las descargas
├── run.py                     Lanza el servidor y abre el navegador
├── requirements.txt
├── backend/
│   ├── main.py                Rutas de la API y seguridad local
│   ├── jobs.py                Tareas en segundo plano y progreso en vivo (SSE)
│   ├── sources.py             Lee playlists y enlaces de cualquier origen
│   ├── spotify_service.py     Spotify (spotipy)
│   ├── ytmusic_service.py     YouTube Music (ytmusicapi)
│   ├── matching.py            Decide si dos canciones son la misma
│   ├── migrator.py            Módulo 1: migrar
│   ├── downloader.py          Módulo 2: descargar, convertir y etiquetar
│   ├── library.py             Biblioteca local y selector de carpetas
│   ├── links.py               Qué se copió ya y a dónde
│   ├── preview.py             Escuchar sin descargar
│   ├── lyrics.py              Letra con tiempos
│   ├── backups.py             Copias JSON y CSV
│   ├── config.py, errors.py
├── frontend/
│   ├── index.html             Toda la interfaz
│   └── assets/                Tailwind, tipografía y adornos, servidos en local
├── diseno/                    Maquetas, interfaz anterior y créditos de los dibujos
├── tests/                     python -m pytest -q  (requiere: pip install pytest httpx)
└── data/                      Se crea sola: llaves, sesiones y reportes. No la compartas
```

Licencia MIT.
