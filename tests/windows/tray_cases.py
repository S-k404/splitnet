"""Prints states and what linux/splitnet-tray shows for each, as JSON. tests/windows/tray-model
checks that the Windows tray (windows/tray/Model.cs) shows the same: make test-windows."""
import importlib.machinery
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
loader = importlib.machinery.SourceFileLoader("splitnet_tray", str(ROOT / "linux" / "splitnet-tray"))
spec = importlib.util.spec_from_loader("splitnet_tray", loader)
tray = importlib.util.module_from_spec(spec)
loader.exec_module(tray)

WIFI = {"name": "Wi-Fi", "label": "Wi-Fi", "ipv4": "192.168.1.20"}
PHONE = {"name": "Ethernet 2", "label": "iPhone (USB)", "ipv4": "172.20.10.2"}
PROTON = {"name": "ProtonVPN", "label": "Proton VPN", "ipv4": "10.2.0.2"}
ADAPTERS = [dict(WIFI, kind="wifi"), dict(PHONE, kind="phone"), dict(PROTON, kind="proton"),
            {"name": "vEthernet (WSL)", "kind": "virtual", "label": "Virtual", "ipv4": None},
            {"name": "Ethernet", "kind": "ethernet", "label": "Ethernet", "ipv4": None}]
ON = {"running": True, "message": "", "phone_data": "ok",
      "links": {"wifi": WIFI, "phone": PHONE, "proton": PROTON, "wifi_is_phone": False},
      "routes": {"steam": "phone", "engines": "Proton VPN", "blocked": "Proton VPN", "general": "Wi-Fi"},
      "settings": {"general": "proton", "proton": "auto", "phone_iface": "Ethernet 2", "wifi_iface": "auto", "wifi_is_phone": "no"},
      "adapters": ADAPTERS}
RATES = {"Ethernet 2": [2_340_000.0, 51_200.0], "Wi-Fi": [812.0, 96.0]}

cases = {
    "on": (ON, RATES),
    "waiting for the phone": (dict(ON, links={"wifi": WIFI, "phone": None, "proton": None, "wifi_is_phone": False},
                                   routes={"steam": "offline (waiting for the phone)", "blocked": "Wi-Fi", "general": "Wi-Fi"}), {}),
    "hotspot": (dict(ON, links={"wifi": WIFI, "phone": None, "proton": None, "wifi_is_phone": True},
                     routes={"steam": "phone (hotspot Wi-Fi)", "blocked": "phone (hotspot Wi-Fi)", "general": "phone (hotspot Wi-Fi)"}), {}),
    "no data": (dict(ON, phone_data="no-data"), {}),
    "message": (dict(ON, message="sing-box didn't start; see sing-box.err"), {}),
    "off": ({"running": False, "message": "stopped", "routes": {}, "links": {}}, {}),
    "off with a problem": ({"running": False, "message": "No Wi-Fi or Ethernet connected"}, {}),
    "empty": ({}, {}),
}
out = []
for name, (st, rates) in cases.items():
    m = tray.menu_model(st, {k: tuple(v) for k, v in rates.items()})
    out.append({"name": name, "state": st, "rates": rates,
                "expect": {"icon": m["icon"], "summary": m["summary"], "lines": m["lines"], "general": m["general"],
                           "proton": m["proton"], "phone_iface": m["phone_iface"], "wifi_iface": m["wifi_iface"],
                           "hotspot": m["hotspot"], "adapters": [list(a) for a in m["adapters"]]}})
print(json.dumps(out, indent=1, ensure_ascii=False))
