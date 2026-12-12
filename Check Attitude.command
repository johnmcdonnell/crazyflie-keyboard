#!/bin/zsh
cd -- "${0:A:h}" || exit 1
.venv/bin/python controller.py --monitor
if [[ $? -ne 0 ]]; then
  read '?Press Enter to close.'
fi
