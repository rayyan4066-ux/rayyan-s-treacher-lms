#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077
export PRODUCTION=1
python -m flask init
exec python -m gunicorn --no-control-socket --bind "127.0.0.1:${PORT:-5000}" --workers 2 --timeout 45 app:app
