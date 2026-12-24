#!/usr/bin/env bash
# Install Plotmaster on the machine the plotter is plugged into (tested design: Raspberry Pi OS / Debian, Python 3.11+).
#
#   ./install.sh --wheel /path/to/idraw_api-0.1.0.dev0-py3-none-any.whl [--service] [--vpype]
#
# 1. makes the engine environment ($PLOTMASTER_ENGINE/venv, default ~/idraw/venv) and installs the maker's wheel
# 2. applies the two engine fixes (tools/patch_engine.py)
# 3. makes the drawings and data folders
# 4. with --service: installs and starts the systemd unit (needs sudo)
# 5. with --vpype: installs vpype in its own environment (~/vpype/venv), for path optimization
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
ENGINE="${PLOTMASTER_ENGINE:-$HOME/idraw}"
DRAW="${PLOTMASTER_DRAWINGS:-$HOME/drawings}"
DATA="${PLOTMASTER_DATA:-$HOME/.plotmaster}"
WHEEL=""; SERVICE=0; VPYPE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --wheel) WHEEL="$2"; shift 2;;
    --service) SERVICE=1; shift;;
    --vpype) VPYPE=1; shift;;
    -h|--help) sed -n '2,11p' "$0"; exit 0;;
    *) echo "unknown option: $1" >&2; exit 2;;
  esac
done
[ -n "$WHEEL" ] && [ -f "$WHEEL" ] || { echo "Give the maker's engine wheel: --wheel /path/to/idraw_api-*.whl (see README)" >&2; exit 2; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo "Python 3.9 or newer is needed" >&2; exit 1; }

mkdir -p "$ENGINE" "$DRAW" "$DATA"
[ -d "$ENGINE/venv" ] || python3 -m venv "$ENGINE/venv"
"$ENGINE/venv/bin/pip" install --quiet --upgrade pip
"$ENGINE/venv/bin/pip" install --quiet "$WHEEL" lxml svgelements
"$ENGINE/venv/bin/python" "$ROOT/tools/patch_engine.py" "$ENGINE/venv/bin/python"
id -nG | grep -qw dialout || echo "Note: $USER is not in the 'dialout' group; the serial port will not open. Run: sudo usermod -aG dialout $USER (then log in again)"

if [ "$VPYPE" = 1 ]; then
  [ -d "$HOME/vpype/venv" ] || python3 -m venv "$HOME/vpype/venv"
  "$HOME/vpype/venv/bin/pip" install --quiet vpype
fi

if [ "$SERVICE" = 1 ]; then
  sed -e "s|@USER@|$USER|g" -e "s|@ROOT@|$ROOT|g" -e "s|@ENGINE@|$ENGINE|g" -e "s|@DATA@|$DATA|g" "$ROOT/deploy/plotmaster.service" | sudo tee /etc/systemd/system/plotmaster.service >/dev/null
  [ -f /etc/default/plotmaster ] || sed -e "s|/home/pi|$HOME|g" "$ROOT/deploy/plotmaster.env.example" | sudo tee /etc/default/plotmaster >/dev/null
  sudo systemctl daemon-reload
  sudo systemctl enable --now plotmaster
  echo "Plotmaster is running: http://$(hostname)/  (settings: /etc/default/plotmaster)"
else
  echo "Installed. Try it without a service:  PLOTMASTER_PORT=8080 $ENGINE/venv/bin/python $ROOT/server/server.py"
fi
