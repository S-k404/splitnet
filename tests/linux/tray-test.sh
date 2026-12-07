#!/usr/bin/env bash
# The tray in a virtual display: it starts, renders its menu from a state file, and a quick pick
# reaches the settings file. Then the installer, run as root for a normal user, without systemd.
set -uo pipefail
SRC=${SRC:-/src}
FAILS=0
export SPLITNET_RUN=/tmp/run SPLITNET_ETC=/tmp/etc SPLITNET_STATE=/tmp/state
mkdir -p "$SPLITNET_RUN" "$SPLITNET_ETC" "$SPLITNET_STATE"
echo '{}' > "$SPLITNET_ETC/settings.json"
python3 - <<'PY'
import json, time
json.dump({"version": "t", "running": True, "pid": 1, "updated": time.time() + 3600,
  "links": {"wifi": {"name": "wlp2s0", "label": "Wi-Fi", "ipv4": "192.168.1.20"},
            "phone": {"name": "enx0a1b", "label": "Android phone (USB)", "ipv4": "10.42.0.20"},
            "proton": None, "wifi_is_phone": False},
  "phone_data": "ok",
  "routes": {"steam": "phone", "blocked": "phone", "engines": "phone", "general": "Wi-Fi"},
  "settings": {"general": "wifi", "proton": "auto", "phone_iface": "auto", "wifi_iface": "auto", "wifi_is_phone": "auto"},
  "adapters": [{"name": "wlp2s0", "kind": "wifi", "label": "Wi-Fi", "ipv4": "192.168.1.20"},
               {"name": "enx0a1b", "kind": "phone", "label": "Android phone (USB)", "ipv4": "10.42.0.20"}],
  "message": ""}, open("/tmp/run/state.json", "w"))
PY
for backend in indicator statusicon; do
  echo "== tray with $backend"
  echo '{}' > "$SPLITNET_ETC/settings.json"
  out=$(SPLITNET_TRAY_BACKEND=$backend xvfb-run -a dbus-run-session -- python3 "$SRC/linux/splitnet-tray" --self-test 2>&1)
  code=$?
  echo "$out" | sed 's/^/    /'
  if [[ $code -eq 0 ]] && ! grep -q Traceback <<<"$out"; then echo "  ok    $backend"; else echo "  FAIL  $backend ($code)"; FAILS=$((FAILS+1)); fi
done

echo "== installer (no systemd in this container)"
useradd -m alice
sudo -u alice true
mkdir -p /usr/local/bin && printf '#!/bin/sh\necho sing-box 1.14\n' > /usr/local/bin/sing-box && chmod +x /usr/local/bin/sing-box
mkdir -p /tmp/repo && cp -r "$SRC/linux" "$SRC/shared" /tmp/repo/
out=$(SUDO_USER=alice bash /tmp/repo/linux/install.sh 2>&1); code=$?
echo "$out" | sed 's/^/    /'
check() { if eval "$2"; then echo "  ok    $1"; else echo "  FAIL  $1"; FAILS=$((FAILS+1)); fi; }
check "installer succeeded" "[[ $code -eq 0 ]]"
check "commands installed" "[[ -x /usr/local/bin/splitnet && -x /usr/local/bin/splitnet-tray ]]"
check "template and icons" "[[ -f /usr/local/share/splitnet/config.template.json && -f /usr/local/share/splitnet/icons/splitnet-on.svg ]]"
check "alice is in the splitnet group" "id -nG alice | grep -qw splitnet"
check "settings are group-writable" "[[ \$(stat -c '%U:%G %a' /etc/splitnet/settings.json) == 'root:splitnet 664' ]]"
check "autostart entry owned by alice" "[[ \$(stat -c %U /home/alice/.config/autostart/splitnet-tray.desktop) == alice && \$(stat -c %U /home/alice/.config) == alice ]]"
check "alice can change a quick setting" "sudo -u alice env -u SPLITNET_ETC /usr/local/bin/splitnet set general proton >/dev/null && grep -q '\"general\": \"proton\"' /etc/splitnet/settings.json"
check "a bad value is refused" "! sudo -u alice env -u SPLITNET_ETC /usr/local/bin/splitnet set general everything >/dev/null"
SUDO_USER=alice bash /tmp/repo/linux/install.sh --uninstall >/dev/null 2>&1
check "uninstall removes the commands" "[[ ! -e /usr/local/bin/splitnet && ! -e /home/alice/.config/autostart/splitnet-tray.desktop ]]"
echo
[[ $FAILS -eq 0 ]] && echo "ALL PASSED" || echo "$FAILS FAILED"
exit $FAILS
