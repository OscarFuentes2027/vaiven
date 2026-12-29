# Vaivén

App local (Windows) para copiar playlists entre Spotify y YouTube Music, descargar música y reproducirla. Backend FastAPI, interfaz en un solo HTML. La estructura y el arranque están en `README.md`.

- Habla y escribe la interfaz en español.
- Probar: `python -m pytest -q` (no usa red ni cuentas reales; aislado con `VAIVEN_DATA`).
- `data/` guarda llaves y sesiones del usuario: no leerla, no subirla, no borrarla.
- La interfaz no depende de ningún CDN: todo va en `frontend/assets/`.
- No usar `spotdl`: fija versiones de uvicorn incompatibles. Se usa `ytmusicapi` + `yt-dlp`.
- Spotify (2026): playlists en `/items`, búsqueda con máximo 10 resultados, redirect solo con `127.0.0.1`.

## Diseño (aplicado en `frontend/index.html`)

Frutiger Metro en calma, igual en escritorio y celular: superficies planas, franjas paralelas con flecha, aros concéntricos, enredadera y flor con moderación. Solo verdes y dorado, con modo claro y oscuro. El usuario pidió expresamente **sin personas ni siluetas** y ya no quiere más rondas de opciones.

- **Dos estilos** (vista `#ajustes`): Frutiger es el principal y el de fábrica; «Minimalista» es `[data-style=mini]`, un `<style>` aparte y sin capas que solo cambia colores, fuente (Onest) y adornos. Mismo HTML y mismos lugares: todo cambio se prueba en ambos, en claro y oscuro. Se guardan en `localStorage` (`estilo`: metro/mini; `theme`: light/dark/auto) y los pone `aplicarTema()` antes de pintar; `redibujar()` los cambia sin recargar.
- En `mini`, la franja la dibuja `Escena.montarMini` (una línea que se llena con el avance) y las portadas sin imagen son la inicial (`arte`).
- En celular, Ajustes se abre con el botón de arriba (`#ir-ajustes`): no va en la barra de abajo.
- Colores en `@theme` (y `[data-theme=dark]`). Texto blanco solo sobre `--color-g1`; dorado con texto oscuro.
- `Escena`: franja superior. Cada disco que viaja es una canción resuelta de verdad (`paso` en `mergeJob`); al migrar cuenta cuando se encuentra, porque se guardan de 12 en 12.
- En Biblioteca, Migrar y Descargar la franja se queda arriba al bajar (`Escena.fijar`): versión de 88 px y un margen que repone la altura, para que nada brinque.
- **Una cosa a la vez**: Migrar y Descargar muestran o el selector (`#…-nuevo`) o una sola tarea (`S.foco[kind]`, dibujada por `drawJob`): copiando, resultado o fallo. Las demás tareas son renglones (`renglon`) que se abren al tocarlos.
- **Un solo scroll**: nada de listas con barra propia dentro de la página (solo los diálogos, y dentro de `#now` la letra y lo que sigue). Las listas largas usan «Ver más». `#main` debe seguir `relative`, o los `sr-only` crean una segunda barra.
- Una acción dorada por pantalla; lo secundario va en «Más» o como texto. Las dudosas se revisan de una en una (`openMatch` con `cola`).
- El usuario quiere Frutiger Metro como inspiración, no todo retro: controles modernos y redondeados. Skills que pide usar: impeccable, emil-design-eng, ui-ux-pro-max.
- **Textos cortos**: nada de subtítulos que repitan el título ni explicaciones que ya dice el botón. El usuario pidió pasar la skill unslop; revisar así cada texto nuevo.
- Descargar: el mismo campo busca por nombre (`/api/search`) o descarga un enlace (`esEnlace`). Los resultados se bajan desde su renglón (`hallazgo`), sin ocupar el foco, para no perder la lista.
- Tocar un resultado lo reproduce sin descargarlo: `backend/preview.py` baja una copia temporal (guarda las últimas 15, fuera de la Biblioteca). En `P.queue` son pistas con `vid`; las de la Biblioteca no lo tienen. Al terminar una así no salta a la siguiente.
- Copias que se retoman: `backend/links.py` (`data/copias.json`) recuerda a qué playlist fue cada una y qué canciones llegaron; se guarda en cada tanda. `_prepare` las salta sin buscarlas (manda la memoria, no comparar ID: YouTube cambia algunos y eso repetía canciones) y `ids_if_exists` distingue una playlist borrada de un tropiezo de YouTube, para no crear clones. El selector lo muestra con `/api/copied` (`faltan`, `estadoPl`).
- Guías de Conexiones (`GUIAS`, `Guia`, `Dib`): `#dlg-guia` muestra un paso a la vez con un navegador dibujado en SVG y un `guion` (`clic`, `escribe`, `ver`…). Son para quien no sabe de computadoras: sin jerga y con los nombres de botones tal como los pone cada página. Con movimiento reducido se queda quieto donde hay que tocar. El secreto nunca va a `localStorage`.
- Sesión de YouTube Music: caduca sin error HTTP (contesta vacío, como a un invitado). Todo lo que use la cuenta pasa por `_mine`/`_library` en `ytmusic_service.py`, que lo detectan y dan un 401; en la interfaz lo atiende `sinSesion`.
- El texto de la franja nunca llega a la línea ni a los círculos: en `mini` su ancho sale de `--margen`. Probar también en ventanas de 1920 px o más.
- Letra: `backend/lyrics.py` busca la que trae tiempos en lrclib.net (solo manda título y artista) y la guarda en `data/letras`; un `.lrc` junto a la canción gana. `Letra` la hace avanzar en `#now`.
- `Bocina`: mide el sonido real con `AnalyserNode`; `Escena.vibra` mueve los aros y `--b` mueve el disco de `#now`. No corre con movimiento reducido ni en pausa.
- Orden del menú, pedido por el usuario: Biblioteca (inicio), Descargar, Migrar, Conexiones, Ajustes. La Biblioteca se ve por canciones, álbumes o artistas (`S.libVer`, `S.libGrupo`).
- Biblioteca: el lápiz abre `#dlg-tags` (`library.edit`), que cambia las etiquetas dentro del archivo sin tocar audio ni nombre. `v` en las direcciones de portada y audio evita que quede la versión vieja.
- `Son`: sonidos con Web Audio, sin archivos. Callan si suena música o si se silencian.
- Adornos en `frontend/assets/metro.svg` (CC0, ver `diseno/CREDITOS.md`). Letra: Istok Web.
- `diseno/index-anterior.html` es la interfaz de antes (comparte las fuentes Onest con el estilo minimalista: no borrarlas). Las maquetas de `diseno/` son solo historial.
- El servidor solo atiende a `127.0.0.1`: la vista de celular existe, pero aún no se puede abrir desde un teléfono.
