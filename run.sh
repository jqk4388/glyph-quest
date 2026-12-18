#!/usr/bin/env sh
# Glyph Quest 启动器：可用 GLQ_PYTHON 指定 Python 解释器路径
PY="${GLQ_PYTHON:-python}"
exec "$PY" server.py "$@"