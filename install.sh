#!/usr/bin/env bash
# Install or upgrade Plotmaster for the current user on the machine the plotter is plugged into.
#
#   ./install.sh --engine ~/Downloads/idraw_api_0.1.0.dev0_customer_online.zip [--service] [--vpype]
#   ./install.sh --service                 # upgrade: the engine is already installed
#
# 1. makes the engine environment (~/.local/share/plotmaster/venv) and installs the maker's engine, which you download
#    yourself (the zip, or the .whl inside it; see README)
# 2. applies the two engine fixes (tools/patch_engine.py)
# 3. makes the drawings folder, and your config files in ~/.config/plotmaster (never overwritten)
# 4. with --service: installs and (re)starts the systemd unit (needs sudo); refuses while a plot is running
# 5. with --vpype: installs vpype in its own environment, for path optimization
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/plotmaster"
SHARE="${XDG_DATA_HOME:-$HOME/.local/share}/plotmaster"
# a value from your environment, else from plotmaster.env, so that an upgrade uses the same folders as the service
setting() {
  if [ -n "${!1:-}" ]; then echo "${!1}"; elif [ -f "$CONFIG/plotmaster.env" ]; then sed -n "s/^$1=//p" "$CONFIG/plotmaster.env" | tail -1; fi
}
ENGINE="$(setting PLOTMASTER_ENGINE)"; ENGINE="${ENGINE:-$SHARE}"
DRAW="$(setting PLOTMASTER_DRAWINGS)"; DRAW="${DRAW:-$HOME/drawings}"
WHEEL=""; SERVICE=0; VPYPE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --engine|--wheel) WHEEL="${2:?$1 needs a path}"; shift 2;;
    --service) SERVICE=1; shift;;
    --vpype) VPYPE=1; shift;;
    -h|--help) sed -n '2,12p' "$0"; exit 0;;
    *) echo "unknown option: $1" >&2; exit 2;;
  esac
done
[ "$(id -u)" != 0 ] || { echo "Run as the user Plotmaster should run as, not as root" >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo "Python 3.9 or newer is needed" >&2; exit 1; }
how_to_get_engine() {
  cat >&2 <<'EOF'
Plotmaster needs the plotter maker's engine, which is not included. Download your own copy:
  1. Open https://idrawpenplotter.com/pages/downloads
  2. In the software update log, find "idrawcli & pyidraw Python API Release" and follow "here".
  3. Download idraw_api_..._customer_online.zip (tested: 0.1.0.dev0).
  4. Copy it to this machine and run:  ./install.sh --engine /path/to/that.zip --service
EOF
}
if [ -n "$WHEEL" ]; then
  [ -f "$WHEEL" ] || { echo "No such file: $WHEEL" >&2; how_to_get_engine; exit 2; }
elif [ ! -x "$ENGINE/venv/bin/idrawcli" ]; then
  how_to_get_engine; exit 2
fi
if [[ "$WHEEL" == *.zip ]]; then
  UNPACKED="$(mktemp -d)"
  trap 'rm -rf "$UNPACKED"' EXIT
  WHEEL="$(python3 - "$WHEEL" "$UNPACKED" <<'EOF'
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
w = [n for n in z.namelist() if n.endswith('.whl') and n.rsplit('/', 1)[-1].startswith('idraw_api-')]
if len(w) != 1:
    sys.exit('Expected one idraw_api .whl in that zip, found %d' % len(w))
print(z.extract(w[0], sys.argv[2]))
EOF
)"
fi

# A restart kills a running plot and forgets the head position. Checked before starting and again before the restart.
check_idle() {
  if [ "$SERVICE" = 1 ] && systemctl is-active --quiet plotmaster 2>/dev/null; then
    PORT=$(setting PLOTMASTER_PORT)
    python3 - "${PORT:-80}" <<'EOF' || { echo "A plot is running or paused (or the status could not be read): not restarting. Run this again when it is done." >&2; exit 1; }
import json, sys, urllib.request
s = json.load(urllib.request.urlopen('http://127.0.0.1:%s/api/status' % sys.argv[1], timeout=10))
sys.exit(1 if s.get('busy') or s.get('paused') else 0)
EOF
  fi
}
check_idle

mkdir -p "$ENGINE" "$DRAW" "$CONFIG"
[ -d "$ENGINE/venv" ] || python3 -m venv "$ENGINE/venv"
"$ENGINE/venv/bin/pip" install --quiet --upgrade pip
"$ENGINE/venv/bin/pip" install --quiet -r "$ROOT/requirements.txt" ${WHEEL:+"$WHEEL"}
if ! "$ENGINE/venv/bin/python" "$ROOT/tools/patch_engine.py" "$ENGINE/venv/bin/python"; then
  cat >&2 <<EOF

INSTALL STOPPED: the engine patches were not applied (reason above).
The engine is installed in $ENGINE/venv but is not safe to plot with, and the service was not installed or restarted.
If a Plotmaster service is already running, it uses this engine: do not plot until this is fixed.
See "The engine patches" in $ROOT/README.md
EOF
  exit 1
fi
id -nG | grep -qw dialout || echo "Note: $USER is not in the 'dialout' group; the serial port will not open. Run: sudo usermod -aG dialout $USER (then log in again)"

for f in idrawcli-settings.py idrawcli-origin-settings.py; do
  [ -f "$CONFIG/$f" ] || cp "$ROOT/config/$f" "$CONFIG/$f"
done
[ -f "$CONFIG/plotmaster.env" ] || sed -e "s|/home/pi|$HOME|g" "$ROOT/deploy/plotmaster.env.example" > "$CONFIG/plotmaster.env"

if [ "$VPYPE" = 1 ]; then
  [ -d "$SHARE/vpype" ] || python3 -m venv "$SHARE/vpype"
  "$SHARE/vpype/bin/pip" install --quiet vpype
fi

if [ "$SERVICE" = 1 ]; then
  sed -e "s|@USER@|$USER|g" -e "s|@HOME@|$HOME|g" -e "s|@ROOT@|$ROOT|g" -e "s|@ENGINE@|$ENGINE|g" -e "s|@CONFIG@|$CONFIG|g" \
    "$ROOT/deploy/plotmaster.service" | sudo tee /etc/systemd/system/plotmaster.service >/dev/null
  sudo systemctl daemon-reload
  sudo systemctl enable plotmaster
  check_idle
  sudo systemctl restart plotmaster
  echo "Plotmaster is running: http://$(hostname)/  (settings: $CONFIG/plotmaster.env)"
else
  echo "Installed. Try it without a service:  PLOTMASTER_PORT=8080 $ENGINE/venv/bin/python $ROOT/server/server.py"
fi
