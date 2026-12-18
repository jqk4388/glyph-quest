#!/usr/bin/env sh
# Glyph Quest launcher. Use GLQ_PYTHON to set the python interpreter.
PY="${GLQ_PYTHON:-python}"
exec "$PY" server.py "$@"