#!/usr/bin/env bash
# Remove the Plotmaster service and the engine environment. Your drawings, config and state are kept.
#
#   ./uninstall.sh [--purge]     --purge also deletes ~/.config, ~/.local/state and ~/.cache for plotmaster
set -euo pipefail
case "${1:-}" in ""|--purge) ;; *) sed -n '2,5p' "$0"; exit 2;; esac
if [ -f /etc/systemd/system/plotmaster.service ]; then
  sudo systemctl disable --now plotmaster
  sudo rm /etc/systemd/system/plotmaster.service
  sudo systemctl daemon-reload
fi
rm -rf "${XDG_DATA_HOME:-$HOME/.local/share}/plotmaster"
if [ "${1:-}" = --purge ]; then
  rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/plotmaster" "${XDG_STATE_HOME:-$HOME/.local/state}/plotmaster" "${XDG_CACHE_HOME:-$HOME/.cache}/plotmaster"
fi
echo "Removed. You can now delete this folder."
