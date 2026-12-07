#!/usr/bin/env bash
# Installs SplitNet for Linux: the `splitnet` command and its root service, the tray icon, and a
# polkit rule so the tray's Start/Stop never asks for a password.
#   sudo linux/install.sh              install (or update)
#   sudo linux/install.sh --uninstall  remove (settings in /etc/splitnet are kept)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="${PREFIX:-/usr/local}"
SHARE="$PREFIX/share/splitnet"
UNIT_DIR=/etc/systemd/system
POLKIT_DIR=/etc/polkit-1/rules.d
USER_NAME="${SUDO_USER:-}"

if [[ "$(uname)" != "Linux" ]]; then
  echo "This installer is for Linux. On a Mac run ./install.sh; on Windows see windows/README.md." >&2
  exit 1
fi
if [[ $EUID -ne 0 ]]; then
  echo "Run it with sudo: sudo $0 $*" >&2
  exit 1
fi

if [[ "${1:-}" == "--uninstall" ]]; then
  systemctl disable --now splitnet.service 2>/dev/null || true
  rm -f "$UNIT_DIR/splitnet.service" "$POLKIT_DIR/50-splitnet.rules" "$PREFIX/bin/splitnet" "$PREFIX/bin/splitnet-tray" \
        "$PREFIX/share/applications/splitnet-tray.desktop"
  rm -rf "$SHARE" /var/lib/splitnet /run/splitnet
  systemctl daemon-reload 2>/dev/null || true
  if [[ -n "$USER_NAME" ]]; then
    home=$(getent passwd "$USER_NAME" | cut -d: -f6)
    rm -f "$home/.config/autostart/splitnet-tray.desktop"
  fi
  echo "SplitNet removed. Your settings are still in /etc/splitnet (delete it if you won't reinstall)."
  exit 0
fi

command -v python3 >/dev/null || { echo "Missing python3." >&2; exit 1; }
if ! command -v sing-box >/dev/null && [[ ! -x /usr/local/bin/sing-box && ! -x /usr/bin/sing-box ]]; then
  cat >&2 <<'MSG'
Missing sing-box (1.14 or newer). Install it first:
  Debian/Ubuntu:  SagerNet's APT repository, see https://sing-box.sagernet.org/installation/package-manager/
  Arch:           sudo pacman -S sing-box
  Anything else:  the release tarball from https://github.com/SagerNet/sing-box/releases
                  (put the sing-box binary in /usr/local/bin)
MSG
  exit 1
fi

echo "[1/5] Group splitnet (may start/stop SplitNet and change its quick settings)"
getent group splitnet >/dev/null || groupadd --system splitnet
if [[ -n "$USER_NAME" ]] && ! id -nG "$USER_NAME" | tr ' ' '\n' | grep -qx splitnet; then
  usermod -aG splitnet "$USER_NAME"
  NEED_RELOGIN=1
fi

echo "[2/5] Commands -> $PREFIX/bin, lists and icons -> $SHARE"
install -d "$PREFIX/bin" "$SHARE/icons" "$PREFIX/share/applications"
install -m 755 "$ROOT/linux/splitnet" "$PREFIX/bin/splitnet"
install -m 755 "$ROOT/linux/splitnet-tray" "$PREFIX/bin/splitnet-tray"
install -m 644 "$ROOT/shared/config.template.json" "$SHARE/config.template.json"
install -m 644 "$ROOT"/linux/icons/*.svg "$SHARE/icons/"

echo "[3/5] Settings in /etc/splitnet/settings.json"
install -d -m 755 /etc/splitnet
if [[ ! -f /etc/splitnet/settings.json ]]; then
  printf '{\n  "nextdns_id": "",\n  "general": "wifi",\n  "proton": "auto",\n  "phone_iface": "auto",\n  "wifi_iface": "auto",\n  "wifi_is_phone": "auto",\n  "extra_domain_suffixes": [],\n  "extra_process_names": [],\n  "wifi_domain_suffixes": []\n}\n' \
    > /etc/splitnet/settings.json
fi
chown root:splitnet /etc/splitnet/settings.json
chmod 664 /etc/splitnet/settings.json

echo "[4/5] Service and polkit rule"
if command -v systemctl >/dev/null && [[ -d /run/systemd/system ]]; then
  install -m 644 "$ROOT/linux/splitnet.service" "$UNIT_DIR/splitnet.service"
  sed -i "s#/usr/local/bin/splitnet#$PREFIX/bin/splitnet#" "$UNIT_DIR/splitnet.service"
  systemctl daemon-reload
  if [[ -d /etc/polkit-1 ]]; then
    install -d "$POLKIT_DIR"
    install -m 644 "$ROOT/linux/50-splitnet.rules" "$POLKIT_DIR/50-splitnet.rules"
  else
    echo "      polkit isn't installed: Start/Stop will need sudo (sudo systemctl start splitnet)."
  fi
  if systemctl is-active --quiet splitnet.service; then systemctl restart splitnet.service; fi
else
  echo "      No systemd here: run the daemon yourself with  sudo splitnet run"
fi

echo "[5/5] Tray icon"
sed "s#^Exec=.*#Exec=$PREFIX/bin/splitnet-tray#; s#^Icon=.*#Icon=$SHARE/icons/splitnet.svg#" <<DESK > "$PREFIX/share/applications/splitnet-tray.desktop"
[Desktop Entry]
Type=Application
Name=SplitNet
Comment=Wi-Fi + phone split routing
Exec=splitnet-tray
Icon=splitnet
Categories=Network;
X-GNOME-Autostart-enabled=true
DESK
if [[ -n "$USER_NAME" ]]; then
  home=$(getent passwd "$USER_NAME" | cut -d: -f6)
  # As the user, so a missing ~/.config isn't created owned by root.
  if command -v runuser >/dev/null; then as_user=(runuser -u "$USER_NAME" --); else as_user=(sudo -u "$USER_NAME"); fi
  "${as_user[@]}" mkdir -p "$home/.config/autostart"
  "${as_user[@]}" cp "$PREFIX/share/applications/splitnet-tray.desktop" "$home/.config/autostart/splitnet-tray.desktop"
fi
if ! python3 -c 'import gi; gi.require_version("Gtk", "3.0")' 2>/dev/null; then
  echo "      The tray needs PyGObject:  sudo apt install python3-gi gir1.2-ayatanaappindicator3-0.1"
  echo "      (Fedora: python3-gobject libayatana-appindicator-gtk3; Arch: python-gobject libayatana-appindicator)"
fi

echo
echo "Done."
[[ -n "${NEED_RELOGIN:-}" ]] && echo "  Log out and back in once, so $USER_NAME's new splitnet group takes effect."
echo "  Start it:   splitnet start        (or the tray icon: splitnet-tray)"
echo "  Check it:   splitnet status       and   splitnet links"
echo "  On GNOME, the tray icon needs the AppIndicator extension (Ubuntu has it already)."
