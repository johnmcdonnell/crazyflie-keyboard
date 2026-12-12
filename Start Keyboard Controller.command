#!/bin/zsh
cd -- "${0:A:h}" || exit 1
PYTHON=".venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
  print 'The local Python environment is missing.'
  read '?Press Enter to close.'
  exit 1
fi
print 'Crazyflie keyboard controller'
print '  P: Practice controls (no radio)'
print '  L: Live radio (motors disabled until Enter, then held Space)'
read 'MODE?Choose P or L [P]: '
if [[ "$MODE" == [Ll] ]]; then
  "$PYTHON" controller.py --live
else
  "$PYTHON" controller.py
fi
