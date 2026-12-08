#!/usr/bin/env bash
# End-to-end test of linux/splitnet: real sing-box, real TUN, real routes. Each "network" is a
# network namespace holding the same address (203.0.113.10) with a web server that answers with the
# network's name, so a request shows which link it left by.
#
#   tests/linux/run-e2e.sh            (builds the image and runs this inside a privileged container)
set -uo pipefail
SRC=${SRC:-/src}
export SPLITNET_SINGBOX=/opt/sing-box/sing-box SPLITNET_PHONE_CHECK_EVERY=2 SPLITNET_PROBE_HOSTS=203.0.113.10:81
export SPLITNET_ETC=/etc/splitnet SPLITNET_STATE=/var/lib/splitnet SPLITNET_RUN=/run/splitnet
SN="python3 $SRC/linux/splitnet"
FAILS=0
pass() { echo "  ok    $*"; }
fail() { echo "  FAIL  $*"; FAILS=$((FAILS + 1)); }

net() {  # net <ns> <host-if> <peer-if> <host-ip/len> <peer-ip>
  ip netns add "$1"
  ip link add "$2" type veth peer name "$3"
  ip link set "$3" netns "$1"
  ip addr add "$4" dev "$2"; ip link set "$2" up
  ip -n "$1" addr add "$5/${4#*/}" dev "$3"; ip -n "$1" link set "$3" up; ip -n "$1" link set lo up
  ip -n "$1" addr add 203.0.113.10/32 dev lo
  mkdir -p "/srv/$1"; echo "$1" > "/srv/$1/index.html"
  ip netns exec "$1" python3 -m http.server 80 --bind 203.0.113.10 --directory "/srv/$1" >/dev/null 2>&1 &
}
net wifi-up wlan0 wifi-peer 192.168.50.2/24 192.168.50.1
net phone-up usb0 phone-peer 172.20.10.2/28 172.20.10.1
ip route add default via 192.168.50.1 dev wlan0 metric 600
ip route add default via 172.20.10.1 dev usb0 metric 700
# The phone's "mobile data" check connects to port 81 there: up while this listener runs.
ip netns exec phone-up python3 -m http.server 81 --bind 203.0.113.10 >/dev/null 2>&1 &
DATA_PID=$!

proton_up() {
  net proton-up proton0 proton-peer 10.2.0.2/30 10.2.0.1
  ip route add default via 10.2.0.1 dev proton0 metric 50
}
proton_down() { ip link del proton0 2>/dev/null; ip netns del proton-up 2>/dev/null; }

# veth adapters look virtual to the auto-detection, so pick them the way the tray's menu does.
mkdir -p /etc/splitnet
echo '{"wifi_iface": "wlan0", "phone_iface": "usb0", "extra_domain_suffixes": ["my-game.test"]}' > /etc/splitnet/settings.json
sleep 1

ask() {  # ask <host> [curl args...]: which network answers for this site
  local host=$1; shift
  curl -s -m 4 --resolve "$host:80:203.0.113.10" "$@" "http://$host/" 2>/dev/null || echo "none"
}
expect() {  # expect <want> <what> <host> [curl args...]
  local want=$1 what=$2; shift 2
  local got; got=$(ask "$@")
  [[ "$got" == "$want" ]] && pass "$what -> $got" || fail "$what -> $got (wanted $want)"
}
settle() { sleep "${1:-8}"; }

echo "== daemon starts"
$SN run > /tmp/daemon.log 2>&1 &
DAEMON=$!
for _ in $(seq 1 40); do
  sleep 0.5
  python3 -c 'import json,sys; sys.exit(0 if json.load(open("/run/splitnet/state.json")).get("running") else 1)' 2>/dev/null && break
done
ip link show splitnet0 >/dev/null 2>&1 && pass "TUN adapter splitnet0 exists" || fail "no TUN adapter"
settle 3

echo "== phone plugged in, no Proton"
expect phone-up "Steam store" store.steampowered.com
expect phone-up "Steam CDN" cdn.steamcontent.com
expect phone-up "a game store (Epic)" store.epicgames.com
expect phone-up "the user's own extra domain" my-game.test
expect phone-up "blocked site (gambling)" www.bet365.com
expect phone-up "game engine (Unity)" unity.com
expect wifi-up "everyday site" example.com
expect wifi-up "GitHub (app updates)" github.com
cp "$(command -v curl)" /tmp/steam
got=$(/tmp/steam -s -m 4 --resolve example.com:80:203.0.113.10 http://example.com/ || echo none)
[[ "$got" == "phone-up" ]] && pass "a process named steam, to an everyday site -> $got" || fail "process steam -> $got (wanted phone-up)"

echo "== Proton connects"
proton_up; settle
expect proton-up "blocked site" www.bet365.com
expect proton-up "game engine" unity.com
expect phone-up "Steam stays on the phone" store.steampowered.com
expect wifi-up "everyday site" example.com

echo "== quick pick: everyday traffic through Proton, then the phone, then back to Wi-Fi"
$SN set general proton >/dev/null; settle
expect proton-up "everyday site" example.com
expect phone-up "Steam" store.steampowered.com
$SN set general phone >/dev/null; settle
expect phone-up "everyday site" example.com
$SN set general wifi >/dev/null; settle
expect wifi-up "everyday site" example.com

echo "== quick pick: Proton off"
$SN set proton off >/dev/null; settle
expect phone-up "blocked site" www.bet365.com
$SN set proton auto >/dev/null; settle
expect proton-up "blocked site" www.bet365.com
proton_down; settle

echo "== the phone's mobile data stops (phone still plugged in)"
kill $DATA_PID; settle 10
st=$(python3 -c 'import json; print(json.load(open("/run/splitnet/state.json"))["phone_data"])')
[[ "$st" == "no-data" ]] && pass "status says no data" || fail "phone_data=$st"
expect wifi-up "blocked site leaves the phone" www.bet365.com
expect phone-up "Steam waits on the phone, never the Wi-Fi" store.steampowered.com
ip netns exec phone-up python3 -m http.server 81 --bind 203.0.113.10 >/dev/null 2>&1 &
DATA_PID=$!; settle 10
expect phone-up "data back: blocked site on the phone again" www.bet365.com

echo "== phone unplugged"
ip link set usb0 down; settle
expect none "Steam is offline, not on the Wi-Fi" store.steampowered.com
expect none "game store is offline" store.epicgames.com
expect wifi-up "blocked site falls back to Wi-Fi" www.bet365.com
expect wifi-up "everyday site" example.com
grep -q '"running": true' /run/splitnet/state.json && pass "still running (no restart needed)" || fail "not running"

echo "== the Wi-Fi is the phone's hotspot"
$SN set hotspot yes >/dev/null; settle
expect wifi-up "Steam uses the hotspot Wi-Fi" store.steampowered.com
$SN set hotspot auto >/dev/null; settle
expect none "Steam offline again" store.steampowered.com

echo "== phone plugged back in"
ip link set usb0 up; ip route add default via 172.20.10.1 dev usb0 metric 700 2>/dev/null; settle
expect phone-up "Steam back on the phone" store.steampowered.com

echo "== status and links"
$SN status | sed 's/^/    /'
$SN links | sed 's/^/    /'

echo "== stop"
kill -TERM $DAEMON; wait $DAEMON
ip link show splitnet0 >/dev/null 2>&1 && fail "TUN still there after stop" || pass "TUN removed"
[[ $(ip rule show | grep -c "lookup 2022") -eq 0 ]] && pass "sing-box's routing rules removed" || fail "routing rules left behind"
[[ "$(python3 -c 'import json; print(json.load(open("/run/splitnet/state.json"))["running"])')" == "False" ]] \
  && pass "state says stopped" || fail "state still says running"
grep -c "Starting sing-box" /var/lib/splitnet/events.log | xargs -I{} echo "  sing-box starts during the test: {}"

echo
if [[ $FAILS -eq 0 ]]; then echo "ALL PASSED"; else echo "$FAILS FAILED"; echo "--- daemon log"; tail -40 /tmp/daemon.log; echo "--- sing-box log"; tail -30 /var/lib/splitnet/sing-box.log; fi
exit $FAILS
