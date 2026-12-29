@echo off
rem Actualiza yt-dlp, el que baja el audio. YouTube cambia seguido y a veces deja de funcionar.
setlocal
title Actualizar Vaiven
cd /d "%~dp0"
if not exist ".venv\listo" (echo   Abre primero iniciar.bat. & pause & exit /b 1)
echo   Actualizando las descargas...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -U "yt-dlp[default,deno]" || (echo   No se pudo. Cierra Vaiven, revisa tu internet y prueba otra vez. & pause & exit /b 1)
echo   Listo. Ya puedes abrir iniciar.bat.
pause
