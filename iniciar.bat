@echo off
rem Vaiven: prepara todo la primera vez y arranca la aplicacion.
setlocal
title Vaiven
cd /d "%~dp0"
if not exist "run.py" (
  echo.
  echo   Primero hay que extraer la carpeta:
  echo   clic derecho en el archivo ZIP, "Extraer todo", y abre iniciar.bat desde ahi.
  echo.
  pause
  exit /b 1
)
if exist ".venv\listo" goto arranca

call :busca_python
if defined PY goto prepara
echo.
echo   Vaiven necesita Python, un programa gratuito de python.org.
echo.
choice /c SN /n /m "  Lo instalo ahora? Pulsa S para si, N para no: "
if errorlevel 2 exit /b 1
winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements
call :busca_python
if defined PY goto prepara
echo.
echo   No se pudo instalar solo. Se abrira la pagina de Python: descargalo, instalalo
echo   y vuelve a abrir iniciar.bat.
start "" https://www.python.org/downloads/windows/
pause
exit /b 1

:prepara
echo.
echo   Preparando Vaiven por primera vez. Tarda unos minutos, no cierres esta ventana...
%PY% -m venv .venv || (echo   No se pudo preparar. Mueve la carpeta a un lugar mas corto, como Documentos. & pause & exit /b 1)
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || (echo   Fallo la instalacion. Revisa tu internet y vuelve a abrir iniciar.bat. & pause & exit /b 1)
echo ok> ".venv\listo"

:arranca
".venv\Scripts\python.exe" run.py %*
if errorlevel 1 pause
exit /b

:busca_python
set "PY="
for %%P in (python "py -3" "%LocalAppData%\Programs\Python\Python312\python.exe") do if not defined PY call :prueba %%P
exit /b

:prueba
set "C=%~1"
if exist "%C%" set "C="%C%""
%C% -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul && set "PY=%C%"
exit /b
