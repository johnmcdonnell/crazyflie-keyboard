#!/bin/zsh
cd -- "${0:A:h}" || exit 1
.venv/bin/python flow_bench.py || read '?Press Enter to close.'
