@echo off
rem Glyph Quest launcher. Use GLQ_PYTHON to set the python interpreter.
set "PY=python"
if defined GLQ_PYTHON set "PY=%GLQ_PYTHON%"
"%PY%" server.py %*
pause