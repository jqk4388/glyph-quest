@echo off
rem Glyph Quest 启动器：可用 GLQ_PYTHON 指定 Python 解释器路径
set "PY=python"
if defined GLQ_PYTHON set "PY=%GLQ_PYTHON%"
"%PY%" server.py %*
pause