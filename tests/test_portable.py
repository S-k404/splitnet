"""Tests for the Linux and Windows versions: the shared template, the Linux core's adapter
detection and routes, the Linux tray's menu, and (when tests/windows/run-ps-tests.sh has written
its output to $SPLITNET_PS_OUT) that windows/splitnet.ps1 builds the same routes and config.

Run with:  make test   (the PowerShell half: make test-windows)
"""

import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "shared" / "config.template.json"
SING_BOX = shutil.which("sing-box") or ("/opt/homebrew/bin/sing-box" if Path("/opt/homebrew/bin/sing-box").exists() else None)
PS_OUT = os.environ.get("SPLITNET_PS_OUT")


def load(path: Path, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


cli = load(ROOT / "cli" / "splitnet", "splitnet_cli_portable")
lx = load(ROOT / "linux" / "splitnet", "splitnet_linux")
tray = load(ROOT / "linux" / "splitnet-tray", "splitnet_tray")

TOKENS = sorted(set(re.findall(r"__[A-Z_]+__", TEMPLATE.read_text())))
COMBOS = [(p, w, v, g) for p in (False, True) for w in (False, True) for v in (False, True)
          for g in ("wifi", "proton", "phone")]


def values(**over):
    v = {"__TUN__": "splitnet0", "__WIFI__": "wlp2s0", "__CELL__": "enx0a1b2c3d4e5f", "__PROTON__": "proton0",
         "__WIFI_DNS__": "192.168.1.1", "__DOH_HOST__": "dns.nextdns.io", "__DOH_PATH__": "/abc123",
         "__RULES_DIR__": "/var/lib/splitnet/rules", "__LOG__": "/var/lib/splitnet/sing-box.log",
         "__SECRET__": "0123456789abcdef"}
    v.update(over)
    return v


class Template(unittest.TestCase):
    def test_template_is_current(self):
        self.assertEqual(json.loads(TEMPLATE.read_text()), cli.export_portable_config())

    def test_both_cores_fill_every_token(self):
        ps = (ROOT / "windows" / "splitnet.ps1").read_text()
        linux = (ROOT / "linux" / "splitnet").read_text()
        selector_tokens = {"__" + t.replace("-", "_").upper() + "__" for t in lx.plan(True, False, True)}
        for tok in TOKENS:
            if tok in selector_tokens:
                continue  # built from the plan's tags in both cores
            self.assertIn(tok, ps, f"windows/splitnet.ps1 never fills {tok}")
            self.assertIn(tok, linux, f"linux/splitnet never fills {tok}")
        self.assertEqual(selector_tokens, {t for t in TOKENS if t in selector_tokens})
        self.assertEqual(set(cli.PORTABLE_SELECTORS), set(lx.plan(True, False, True)))

    def test_fill_leaves_nothing_behind(self):
        s = lx.clean_settings({"extra_domain_suffixes": ["my-game.test"], "extra_process_names": ["mygame"]})
        text = lx.fill_template(TEMPLATE.read_text(), values(), lx.plan(True, False, True), s)
        self.assertNotRegex(text, r"__[A-Z_]+__")
        cfg = json.loads(text)
        out = {o["tag"]: o for o in cfg["outbounds"]}
        self.assertEqual(out["cellular-out"]["bind_interface"], "enx0a1b2c3d4e5f")
        self.assertEqual(out["steam-via"]["default"], "cellular-out")
        self.assertEqual(out["blocked-via"]["default"], "proton-out")
        self.assertIn("my-game.test", text)
        self.assertIn('"mygame"', text)

    def test_a_new_token_is_an_error(self):
        with self.assertRaises(ValueError):
            lx.fill_template(TEMPLATE.read_text() + '"__SOMETHING_NEW__"', values(), lx.plan(True, False, True),
                             lx.clean_settings({}))

    def test_values_are_json_escaped(self):
        text = lx.fill_template(TEMPLATE.read_text(), values(__LOG__='C:\\ProgramData\\Split"Net\\log'),
                                lx.plan(False, False, False), lx.clean_settings({}))
        self.assertEqual(json.loads(text)["log"]["output"], 'C:\\ProgramData\\Split"Net\\log')

    def test_steam_has_no_route_off_the_phone(self):
        # Every Steam rule points at steam-via, and steam-via can only reach the phone (or the
        # Wi-Fi, which the core picks only when the Wi-Fi is the phone's hotspot).
        cfg = json.loads(lx.fill_template(TEMPLATE.read_text(), values(), lx.plan(True, False, True),
                                          lx.clean_settings({})))
        steam_rules = [r for r in cfg["route"]["rules"] if "steam" in json.dumps(r).lower() and "outbound" in r]
        self.assertTrue(steam_rules)
        self.assertEqual({r["outbound"] for r in steam_rules}, {"steam-via"})
        sel = next(o for o in cfg["outbounds"] if o["tag"] == "steam-via")
        self.assertNotIn("proton-out", sel["outbounds"])

    @unittest.skipUnless(SING_BOX, "sing-box not installed")
    def test_sing_box_accepts_every_combination(self):
        with tempfile.TemporaryDirectory() as d:
            rules = Path(d) / "rules"
            rules.mkdir()
            empty = Path(d) / "empty.json"
            empty.write_text('{"version": 3, "rules": []}')
            for tag in lx.rule_set_urls(TEMPLATE.read_text()):
                subprocess.run([SING_BOX, "rule-set", "compile", "-o", str(rules / f"{tag}.srs"), str(empty)], check=True)
            s = lx.clean_settings({"extra_domain_suffixes": ["my-game.test"], "wifi_domain_suffixes": ["intranet.example"]})
            for p, w, v, g in COMBOS:
                text = lx.fill_template(TEMPLATE.read_text(), values(__RULES_DIR__=str(rules), __LOG__=str(Path(d) / "log")),
                                        lx.plan(p, w, v, g), s)
                path = Path(d) / "cfg.json"
                path.write_text(text)
                res = subprocess.run([SING_BOX, "check", "-c", str(path)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f"{(p, w, v, g)}: {res.stderr}")


class Routes(unittest.TestCase):
    def test_steam_uses_the_phone_only(self):
        for p, w, v, g in COMBOS:
            sel = lx.plan(p, w, v, g)
            if p:
                self.assertEqual(sel["steam-via"], "cellular-out")
            elif w:
                self.assertEqual(sel["steam-via"], "wifi-out")  # the Wi-Fi *is* the phone
            else:
                self.assertEqual(sel["steam-via"], "cellular-out")  # bound to a missing adapter: offline
            self.assertNotEqual(sel["steam-via"], "proton-out")

    def test_blocked_sites_proton_then_phone_then_wifi(self):
        self.assertEqual(lx.plan(True, False, True)["blocked-via"], "proton-out")
        self.assertEqual(lx.plan(True, False, False)["blocked-via"], "cellular-out")
        self.assertEqual(lx.plan(False, False, False)["blocked-via"], "wifi-out")
        self.assertEqual(lx.plan(False, True, False)["blocked-via"], "wifi-out")

    def test_everyday_pick_falls_back_to_wifi(self):
        self.assertEqual(lx.plan(True, False, True, "proton")["general-via"], "proton-out")
        self.assertEqual(lx.plan(True, False, False, "proton")["general-via"], "wifi-out")
        self.assertEqual(lx.plan(True, False, False, "phone")["general-via"], "cellular-out")
        self.assertEqual(lx.plan(False, False, False, "phone")["general-via"], "wifi-out")

    def test_lookups_follow_proton_but_stay_off_the_phone(self):
        sel = lx.plan(True, False, True)
        self.assertEqual((sel["blocked-dns-via"], sel["steam-dns-via"], sel["dns-via"]),
                         ("proton-out", "wifi-out", "wifi-out"))

    def test_labels(self):
        self.assertEqual(lx.route_labels(lx.plan(False, False, True), False, False)["steam"],
                         "offline (waiting for the phone)")
        self.assertEqual(lx.route_labels(lx.plan(False, True, False), False, True)["steam"], "phone (hotspot Wi-Fi)")


class FakeSysfs(unittest.TestCase):
    """Adapters as Linux shows them in /sys/class/net."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.net = self.tmp / "net"
        self.net.mkdir()
        patcher = mock.patch.object(lx, "SYS_NET", self.net)
        patcher.start()
        self.addCleanup(patcher.stop)

    def adapter(self, name, driver=None, wireless=False, vendor=None, product=""):
        d = self.net / name
        d.mkdir()
        (d / "flags").write_text("0x1003\n")
        if wireless:
            (d / "wireless").mkdir()
        if driver:
            usb = self.tmp / "devices" / name
            (usb / "iface").mkdir(parents=True)
            drv = self.tmp / "drivers" / driver
            drv.mkdir(parents=True, exist_ok=True)
            os.symlink(drv, usb / "iface" / "driver")
            os.symlink(usb / "iface", d / "device")
            if vendor:
                (usb / "idVendor").write_text(vendor + "\n")
                (usb / "product").write_text(product + "\n")
                (usb / "manufacturer").write_text("\n")

    def test_kinds(self):
        self.adapter("wlp2s0", driver="iwlwifi", wireless=True)
        self.adapter("eth0", driver="iwlwifi")
        self.adapter("eth1", driver="ipheth")
        self.adapter("usb0", driver="rndis_host")
        self.adapter("enx1", driver="cdc_ncm", vendor="18d1", product="Pixel 8")
        self.adapter("enx2", driver="cdc_ncm", vendor="0bda", product="USB 10/100/1000 LAN")
        self.adapter("enx3", driver="cdc_ether", vendor="abcd", product="Galaxy S24")
        self.adapter("bnep0")
        self.adapter("proton0")
        self.adapter("docker0")
        got = {n: lx.classify(n) for n in sorted(os.listdir(self.net))}
        self.assertEqual(got, {
            "wlp2s0": ("wifi", "Wi-Fi"), "eth0": ("ethernet", "Ethernet"), "eth1": ("phone", "iPhone (USB)"),
            "usb0": ("phone", "Android (USB)"), "enx1": ("phone", "Google phone (USB)"),
            "enx2": ("ethernet", "Ethernet"), "enx3": ("phone", "Android phone (USB)"),
            "bnep0": ("phone", "Phone (Bluetooth)"), "proton0": ("proton", "Proton VPN"),
            "docker0": ("virtual", "Virtual"),
        })

    def test_list_skips_files_and_the_tunnel(self):
        self.adapter("wlp2s0", wireless=True)
        self.adapter("splitnet0")
        (self.net / "bonding_masters").write_text("")
        with mock.patch.object(lx, "ipv4_of", return_value="192.168.1.20"):
            self.assertEqual([a["name"] for a in lx.list_adapters()], ["wlp2s0"])

    def test_wireguard_by_address_is_proton(self):
        self.adapter("wg0")
        with mock.patch.object(lx, "ipv4_of", return_value="10.2.0.2"):
            self.assertEqual(lx.list_adapters()[0]["kind"], "proton")


def ad(name: str, kind: str, ip: "str | None" = "10.0.0.2", label: "str | None" = None) -> dict:
    return {"name": name, "kind": kind, "label": label or kind, "ipv4": ip}


class PickLinks(unittest.TestCase):
    def pick(self, adapters, gateways=None, **settings):
        with mock.patch.object(lx, "nm_metered", return_value=settings.pop("metered", False)):
            return lx.pick_links(lx.clean_settings(settings), adapters, gateways or {})

    def test_wifi_phone_and_proton(self):
        l = self.pick([ad("wlp2s0", "wifi"), ad("eth1", "phone"), ad("proton0", "proton")], {"wlp2s0": "192.168.1.1"})
        self.assertEqual((l["wifi"]["name"], l["phone"]["name"], l["proton"]["name"], l["wifi_phone"]),
                         ("wlp2s0", "eth1", "proton0", False))

    def test_ethernet_when_no_wifi(self):
        self.assertEqual(self.pick([ad("eno1", "ethernet"), ad("usb0", "phone")])["wifi"]["name"], "eno1")

    def test_usb_before_bluetooth(self):
        self.assertEqual(self.pick([ad("wlan0", "wifi"), ad("bnep0", "phone"), ad("usb0", "phone")])["phone"]["name"], "usb0")

    def test_phone_without_address_is_not_used(self):
        self.assertIsNone(self.pick([ad("wlan0", "wifi"), ad("usb0", "phone", ip=None)])["phone"])

    def test_iphone_hotspot_and_metered_wifi(self):
        self.assertTrue(self.pick([ad("wlan0", "wifi")], {"wlan0": "172.20.10.1"})["wifi_phone"])
        self.assertTrue(self.pick([ad("wlan0", "wifi")], metered=True)["wifi_phone"])
        self.assertFalse(self.pick([ad("wlan0", "wifi")], {"wlan0": "172.20.10.1"}, wifi_is_phone="no")["wifi_phone"])
        self.assertTrue(self.pick([ad("wlan0", "wifi")], wifi_is_phone="yes")["wifi_phone"])

    def test_picked_adapters_play_their_part(self):
        l = self.pick([ad("wlan0", "wifi"), ad("tun5", "virtual")], phone_iface="tun5")
        self.assertEqual((l["phone"]["name"], l["phone"]["label"]), ("tun5", "Phone (picked)"))
        self.assertIsNone(self.pick([ad("wlan0", "wifi")], phone_iface="usb9")["phone"])

    def test_proton_off(self):
        self.assertIsNone(self.pick([ad("wlan0", "wifi"), ad("proton0", "proton")], proton="off")["proton"])


class Settings(unittest.TestCase):
    def test_bad_values_fall_back(self):
        s = lx.clean_settings({"general": "everything", "proton": "off", "phone_iface": "bad name!",
                               "nextdns_id": "/abc123", "extra_domain_suffixes": [".My-Game.test", "bad domain", 5],
                               "extra_process_names": ["ok.exe", "../evil"]})
        self.assertEqual((s["general"], s["proton"], s["phone_iface"], s["nextdns_id"]), ("wifi", "off", "auto", "abc123"))
        self.assertEqual(s["extra_domain_suffixes"], ["my-game.test"])
        self.assertEqual(s["extra_process_names"], ["ok.exe"])

    def test_not_a_dict(self):
        self.assertEqual(lx.clean_settings(["x"]), lx.DEFAULT_SETTINGS)


class PhoneData(unittest.TestCase):
    def test_two_failures_then_two_successes(self):
        pd = lx.PhoneData()
        results = iter([False, False, True, True])
        with mock.patch.object(lx, "iface_bytes", return_value=0):
            seen = [pd.update("usb0", t * 100, check=lambda *a, **k: next(results)) for t in range(1, 5)]
        self.assertEqual(seen, [True, False, False, True])

    def test_a_busy_phone_is_excused(self):
        pd = lx.PhoneData()
        moved = iter([0, 5_000_000, 10_000_000, 15_000_000])
        with mock.patch.object(lx, "iface_bytes", side_effect=lambda n: next(moved)):
            seen = [pd.update("usb0", t * 100, check=lambda *a, **k: False) for t in range(1, 4)]
        self.assertEqual(seen, [True, True, True])


class TrayMenu(unittest.TestCase):
    STATE = {"running": True, "routes": {"steam": "phone", "blocked": "Proton VPN", "general": "Wi-Fi"},
             "links": {"wifi": {"name": "wlp2s0", "label": "Wi-Fi"}, "phone": {"name": "usb0", "label": "Android (USB)"},
                       "proton": None, "wifi_is_phone": False},
             "phone_data": "ok", "settings": {"general": "phone", "proton": "off"},
             "adapters": [ad("wlp2s0", "wifi"), ad("usb0", "phone"), ad("docker0", "virtual", ip=None)]}

    def test_running(self):
        m = tray.menu_model(self.STATE, {"usb0": (2_500_000, 1000)})
        self.assertEqual(m["icon"], "splitnet-on")
        self.assertEqual(m["lines"][:4], ["SplitNet: on", "Steam & games: phone", "Blocked sites: Proton VPN",
                                          "Everyday traffic: Wi-Fi"])
        self.assertTrue(any(l.startswith("Phone: usb0 (Android (USB))  ↓") for l in m["lines"]))
        self.assertEqual((m["general"], m["proton"]), ("phone", "off"))
        self.assertEqual([a[0] for a in m["adapters"]], ["wlp2s0", "usb0"])

    def test_waiting_for_the_phone(self):
        st = dict(self.STATE, links={"wifi": {"name": "wlp2s0", "label": "Wi-Fi"}, "phone": None})
        m = tray.menu_model(st, {})
        self.assertEqual(m["icon"], "splitnet-wait")
        self.assertIn("Phone: not connected", m["lines"])

    def test_phone_without_data_warns(self):
        self.assertEqual(tray.icon_for(dict(self.STATE, phone_data="no-data"))[0], "splitnet-warn")

    def test_off(self):
        self.assertEqual(tray.icon_for({"running": False, "message": "stopped"})[0], "splitnet-off")
        self.assertEqual(tray.icon_for({"running": False, "message": "sing-box rejected the config"})[0], "splitnet-warn")
        self.assertEqual(tray.menu_model({}, {})["lines"][0], "SplitNet: off")

    def test_icons_exist(self):
        for name in ("splitnet", "splitnet-on", "splitnet-off", "splitnet-warn", "splitnet-wait"):
            self.assertTrue((ROOT / "linux" / "icons" / f"{name}.svg").exists(), name)


@unittest.skipUnless(PS_OUT, "set SPLITNET_PS_OUT (make test-windows) to compare with windows/splitnet.ps1")
class WindowsMatchesLinux(unittest.TestCase):
    def test_same_plan_for_every_combination(self):
        rows = json.loads((Path(PS_OUT) / "plan.json").read_text())
        self.assertEqual(len(rows), len(COMBOS))
        for r in rows:
            self.assertEqual(r["plan"], lx.plan(r["phone_ok"], r["wifi_phone"], r["proton_up"], r["general"]), r)

    def test_same_config(self):
        win = json.loads((Path(PS_OUT) / "filled-windows.json").read_text())
        s = lx.clean_settings({"extra_domain_suffixes": ["my-game.test"], "extra_process_names": ["MyGame.exe"],
                               "wifi_domain_suffixes": ["intranet.example"]})
        v = {"__TUN__": "SplitNet", "__WIFI__": "Wi-Fi", "__CELL__": "Ethernet 2", "__PROTON__": "ProtonVPN",
             "__WIFI_DNS__": "192.168.1.1", "__DOH_HOST__": "dns.nextdns.io", "__DOH_PATH__": "/abc123",
             "__RULES_DIR__": "C:\\ProgramData\\SplitNet\\rules", "__LOG__": "C:\\ProgramData\\SplitNet\\sing-box.log",
             "__SECRET__": "0123456789abcdef"}
        linux = json.loads(lx.fill_template(TEMPLATE.read_text(), v, lx.plan(True, False, True, "proton"), s))
        self.assertEqual(win, linux)
        empty = json.loads((Path(PS_OUT) / "filled-empty.json").read_text())
        self.assertEqual(empty, json.loads(lx.fill_template(TEMPLATE.read_text(), v, lx.plan(False, False, False),
                                                            lx.clean_settings({}))))


if __name__ == "__main__":
    unittest.main()
