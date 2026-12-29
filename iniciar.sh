#!/usr/bin/env bash
# Vaivén: prepara el entorno la primera vez y arranca la aplicación (macOS y Linux).
set -e
cd "$(dirname "$0")"
if [ ! -f .venv/listo ]; then
  echo "Preparando Vaivén por primera vez. Tarda un par de minutos..."
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "Necesitas Python 3.11 o superior."; exit 1; }
  python3 -m venv .venv
  .venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt
  touch .venv/listo
fi
exec .venv/bin/python run.py "$@"
