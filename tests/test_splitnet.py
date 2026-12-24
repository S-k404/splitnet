"""Tests for the SplitNet CLI's routing logic. No network access and no root needed.

Run with:  make test   (or: python3 -m unittest discover -s tests -v)
"""

import atexit
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import shlex
import os
import plistlib
import re
import signal
import sys
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def load_cli():
    loader = importlib.machinery.SourceFileLoader("splitnet_cli", str(ROOT / "cli" / "splitnet"))
    spec = importlib.util.spec_from_loader("splitnet_cli", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


sn = load_cli()


def load_cli_as_root():
    """The CLI as root would load it. Returns (module, the PATH it set); the PATH is put back."""
    saved = os.environ.get("PATH", "")
    try:
        with mock.patch("os.geteuid", return_value=0):
            mod = load_cli()
        return mod, os.environ["PATH"]
    finally:
        os.environ["PATH"] = saved


rsn, ROOT_PATH = load_cli_as_root()

# Whatever a test forgets to patch, it must never reach this Mac's real SplitNet: the user's settings
# folder (~/.config/sing-box), root's runtime folder (/var/db/splitnet), the installed root helper, the
# sudoers rule, the system's NAT plist. Every such path constant of both copies of the CLI points into
# one throwaway folder for the whole run (a test that needs a folder of its own patches it as before),
# so no test can write the live rule sets, restart the live router through the real helper, or create
# files in the user's home. test_nothing_real_is_reachable_by_default checks it.
SAFE_ROOT = Path(tempfile.mkdtemp(prefix="splitnet-tests-")).resolve()
atexit.register(shutil.rmtree, SAFE_ROOT, ignore_errors=True)


def isolate_paths(mod, base):
    """Points the module's path constants into `base`. Returns what they were."""
    real = {}
    roots = {mod.HELPER_STATE_DIR: base / "state", mod.CONFIG_DIR: base / "config"}
    for name, val in list(vars(mod).items()):
        if (not name.isupper() or not isinstance(val, Path) or not val.is_absolute()
                or name in ("USER_HOME", "ROOT_PYTHON", "_SCRIPT_PATH")):
            continue
        real[name] = val
        for root, new_root in roots.items():
            if val == root or root in val.parents:
                setattr(mod, name, new_root / val.relative_to(root))
                break
        else:
            setattr(mod, name, base / "system" / name)
    return real


REAL_SN_PATHS = isolate_paths(sn, SAFE_ROOT / "cli")
REAL_RSN_PATHS = isolate_paths(rsn, SAFE_ROOT / "root-cli")


def with_real_root_paths(test):
    """For the few tests of what the root copy's real locations are (and that only compare strings with
    exec faked)."""
    def wrapper(self):
        with mock.patch.multiple(rsn, **REAL_RSN_PATHS):
            return test(self)
    wrapper.__name__, wrapper.__doc__ = test.__name__, test.__doc__
    return wrapper

# This Mac may run Cloudflare WARP: no test may reach it. Tests of these use the REAL_ copies.
REAL_DETECT_WARP, REAL_WARP_THROUGH, REAL_FIX_WARP_MODE = sn.detect_warp, sn.warp_through, sn.fix_warp_mode
for _m in (sn, rsn):
    _m.detect_warp = lambda settings=None: False
    _m.warp_through = lambda port, timeout=6.0: (False, "no WARP in tests")
    _m.fix_warp_mode = lambda settings: None
REAL_WARP_CONNECT_MS, REAL_ETH_IS_HOTSPOT, REAL_WRITE_SPEED = sn.warp_connect_ms, sn.ethernet_is_hotspot, sn.write_speed
for _m in (sn, rsn):
    _m.warp_connect_ms = lambda port, ip, dport=443, timeout=2.0: None
    _m.ethernet_is_hotspot = lambda dev, wifi_dev, settings: False
    _m.write_speed = lambda data: None
SING_BOX =shutil.which("sing-box") or ("/opt/homebrew/bin/sing-box" if Path("/opt/homebrew/bin/sing-box").exists() else None)


def settings(**over):
    base = {
        "nextdns_id": "abc123",
        "cellular_dns_mode": "auto",
        "wifi_interface": "auto",
        "cellular_interface": "auto",
        "clash_api_port": 9090,
        "extra_process_names": [],
        "extra_process_path_regex": [],
        "extra_domain_suffixes": [],
        "wifi_domain_suffixes": [],
        "categories": {"games": True, "gambling": True, "streaming": True, "torrents": True},
        "learn_blocked": True,
        "proton": "auto",
        "proton_scope": "blocked",
    }
    base.update(over)
    return base


class TestsStayAwayFromTheRealMac(unittest.TestCase):
    def test_every_state_and_system_path_points_into_the_throwaway_folder_by_default(self):
        for mod in (sn, rsn):
            for name in ("CONFIG_DIR", "RUNTIME_DIR", "HELPER_STATE_DIR", "CONFIG_PATH", "SECRET_PATH",
                         "CUSTOM_APPS_PATH", "GAME_DOMAINS_DB", "LEARNED_DB", "HELPER_CTL_PATH",
                         "HELPER_DNS_PATH", "HELPER_SINGBOX_PATH", "NAT_PLIST", "SUDOERS_PATH",
                         "CACHE_BY_SPLITNET", "CACHE_LIMIT_SAVED", "USER_BIN"):
                self.assertIn(SAFE_ROOT, getattr(mod, name).parents, (mod.__name__, name))
            self.assertIn(SAFE_ROOT, mod.rules_dir().parents)
        for name in ("CONFIG_DIR", "HELPER_STATE_DIR", "HELPER_CTL_PATH", "NAT_PLIST"):
            self.assertNotIn(SAFE_ROOT, REAL_SN_PATHS[name].parents)  # (the real ones were noted, not used)
        self.assertFalse(sn.HELPER_CTL_PATH.exists())  # so nothing a test starts can hand over to the real helper


class Sandbox(unittest.TestCase):
    """Points the CLI at a temp dir and fakes everything that would touch the real machine."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.saved = {}
        fakes = {
            "RUNTIME_DIR": self.tmp,
            "LOG_PATH": self.tmp / "splitnet.log",
            "CONFIG_PATH": self.tmp / "config.json",
            "detect_interfaces": lambda s: ("en0", "en7", "iPhone USB"),
            "wifi_is_phone": lambda dev, ipv4=None: False,
            "iface_info": lambda dev: {"exists": True, "active": True, "ipv6": [],
                                       "ipv4": sn.PROTON_WG_ADDR if dev.startswith("utun") else "192.0.2.5"},
            "get_dhcp_dns": lambda dev: ["192.0.2.53"],
            "get_dhcp_domain": lambda dev: "campus.example",
            "get_scoped_dns": lambda dev: ["192.0.2.1"],
            "resolve_nextdns_ips": lambda iface=None: ["192.0.2.10", "192.0.2.11"],
            "get_secret": lambda: "test-secret",
            "append_splitnet_log": lambda m: None,
            "detect_warp": lambda settings=None: False,
            "apple_phone_usb_ports": lambda: [],
            "GAME_APP_DIRS": [self.tmp / "Applications"],
            "GAME_DOMAINS_DB": self.tmp / "game-domains-db.json",
        }
        for k, v in fakes.items():
            self.saved[k] = getattr(sn, k)
            setattr(sn, k, v)

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(sn, k, v)
        shutil.rmtree(self.tmp, ignore_errors=True)


class RoutePlan(unittest.TestCase):
    def test_every_link_combination(self):
        # (phone link up, Proton connected) -> (Steam and games, blocked sites). Steam and games use
        # the phone only: without it they're offline ("none"), never on Proton or the Wi-Fi.
        expect = {
            (True, True): ("cellular", "proton"),
            (True, False): ("cellular", "cellular"),
            (False, True): ("none", "proton"),
            (False, False): ("none", "wifi"),
        }
        for (cell, proton), (steam, blocked) in expect.items():
            r = sn.plan_routes(cell, "utun5" if proton else None)
            self.assertEqual((r["steam"], r["blocked"]), (steam, blocked), (cell, proton))

    def test_game_engines_use_proton_then_warp_then_the_phone_and_never_the_campus_wifi(self):
        # Asked for on 2026-12-07: apps other than Steam use Proton while it's connected, leaving the
        # phone to Steam, and the phone again when Proton stops. On 2026-12-19: engines are game
        # traffic, so without Proton, WARP or the phone they wait instead of taking the campus Wi-Fi.
        expect = {(True, True): "proton", (True, False): "cellular", (False, True): "proton", (False, False): "none"}
        for (cell, proton), engines in expect.items():
            p = "utun5" if proton else None
            self.assertEqual(sn.plan_routes(cell, p)["engines"], engines, (cell, proton))
            sel = sn.plan_selectors(settings(), cell, p, "wifi")
            self.assertNotIn("wifi-out", (sel["engines-via"], sel["engines-udp-via"]), (cell, proton))
        sel = sn.plan_selectors(settings(), False, None, "wifi")
        self.assertEqual((sel["engines-via"], sel["engines-udp-via"]), ("hold-out", "hold-out"))
        # WARP stands in for their TCP; their UDP (WARP carries TCP only) waits, never the Wi-Fi.
        self.assertEqual(sn.plan_routes(False, None, warp=True)["engines"], "warp")
        sel = sn.plan_selectors(settings(), False, None, "wifi", warp=True)
        self.assertEqual((sel["engines-via"], sel["engines-udp-via"]), ("warp-out", "hold-out"))
        # The Mac's Wi-Fi joined to the phone's hotspot is the phone, so engines may use it.
        self.assertEqual(sn.plan_routes(False, None, wifi_phone=True)["engines"], "wifi")


    def test_games_online_use_proton_then_the_phone_and_never_the_campus_wifi(self):
        # 2026-12-08: the campus Wi-Fi resets Xbox Live, so Forza (Bridgeplay) showed "SIGN-IN NEEDED".
        # Online play is light, so Proton comes first; without Proton or the phone the game waits.
        expect = {(True, True): "proton", (True, False): "cellular", (False, True): "proton", (False, False): "none"}
        for (cell, proton), want in expect.items():
            p = "utun5" if proton else None
            self.assertEqual(sn.plan_routes(cell, p)["games_online"], want, (cell, proton))
            self.assertNotEqual(sn.plan_selectors(settings(), cell, p, "wifi")["game-via"], "wifi-out", (cell, proton))
        self.assertEqual(sn.plan_selectors(settings(), False, None, "wifi")["game-via"], "hold-out")
        # The Wi-Fi only when it is the phone's hotspot, and Proton still first.
        self.assertEqual(sn.plan_routes(False, None, wifi_phone=True)["games_online"], "wifi")
        self.assertEqual(sn.plan_routes(False, "utun5", wifi_phone=True)["games_online"], "proton")

    def test_wifi_on_the_phones_hotspot_is_the_phone(self):
        r = sn.plan_routes(False, None, wifi_phone=True)
        self.assertEqual((r["steam"], r["engines"], r["blocked"]), ("wifi", "wifi", "wifi"))
        r = sn.plan_routes(False, "utun5", wifi_phone=True)
        self.assertEqual((r["steam"], r["engines"], r["blocked"]), ("wifi", "proton", "proton"))
        r = sn.plan_routes(True, None, wifi_phone=True)
        self.assertEqual((r["steam"], r["engines"]), ("cellular", "cellular"))
        self.assertEqual(sn.plan_selectors(settings(), False, None, "wifi", True)["steam-via"], "wifi-out")
        self.assertEqual(sn.plan_selectors(settings(), False, None, "wifi", False)["steam-via"], "hold-out")

    def test_steam_never_uses_the_wifi_or_proton(self):
        # 2026-12-07: Steam over the Wi-Fi, or over Proton (which runs over the Wi-Fi), gets the Mac
        # thrown off the campus network. Without the phone it waits on hold-out (cuts dead sockets
        # on disconnect and interrupts again on reconnect), whatever else is connected.
        for proton in ("utun5", None):
            self.assertEqual(sn.plan_routes(False, proton)["steam"], "none")
            self.assertEqual(sn.plan_selectors(settings(), False, proton, "wifi")["steam-via"], "hold-out")
        self.assertEqual(sn.plan_selectors(settings(), True, "utun5", "wifi")["steam-via"], "cellular-out")

    def test_steam_is_held_back_whenever_the_phone_is_unavailable(self):
        held = lambda *a, **k: sn.plan_selectors(settings(), *a, **k)["steam-via"]
        for dns in ("wifi", "alt", "dhcp"):
            for not_5g in (False, True):
                sel = sn.plan_selectors(settings(), False, None, dns, phone_not_5g=not_5g)
                self.assertEqual(sel["steam-via"], "hold-out")
                self.assertNotEqual(sel["steam-dns-via"], "hold-out")  # not one of that selector's outbounds
        self.assertEqual(held(False, "utun5", "wifi", phone_not_5g=True), "hold-out")  # never Proton either
        self.assertEqual(held(False, None, "wifi"), "hold-out")  # unplugged or no data: cuts stuck sockets
        self.assertEqual(held(True, None, "wifi", phone_not_5g=True), "cellular-out")  # on 5G after all
        self.assertEqual(held(False, None, "wifi", True, phone_not_5g=True), "wifi-out")  # the phone's hotspot

    def test_proton_auth_uses_proton_when_healthy_and_cellular_when_disconnected(self):
        # Proton VPN's control plane (ProtonVPN.app) uses Proton's own tunnel whenever Proton is
        # connected and passing traffic (avoiding flaky/congested cellular drops), and falls back to
        # cellular whenever the USB/BT phone link is alive (even on LTE while steam_5g_only holds
        # Steam back) as soon as Proton is disconnected or stalled, then Wi-Fi.
        expect = {
            (True, False, False, None): "cellular",
            (True, True, False, None): "proton",
            (False, False, False, True): "cellular",  # USB phone on LTE: Steam waits, Proton auth still works
            (False, True, False, True): "proton",
            (False, True, False, False): "proton",
            (False, False, False, False): "wifi",
            (False, False, True, False): "wifi",      # Wi-Fi is the phone's hotspot
            (False, True, True, False): "proton",
        }
        for (cell, proton, hotspot, alive), want in expect.items():
            p = "utun5" if proton else None
            r = sn.plan_routes(cell, p, wifi_phone=hotspot, cell_alive=alive)
            self.assertEqual(r["proton_auth"], want, (cell, proton, hotspot, alive))
            sel = sn.plan_selectors(settings(), cell, p, "wifi", wifi_phone=hotspot, cell_alive=alive)
            self.assertEqual(sel["proton-auth-via"], sn.OUT_FOR[want], (cell, proton, hotspot, alive))
            self.assertEqual(sel["proton-auth-dns-via"], sel["dns-via"], (cell, proton, hotspot, alive))
        # On LTE Wi-Fi hotspot with steam_5g_only and Proton disconnected: Steam waits while Proton
        # auth uses the hotspot ("wifi"); with Proton connected, it uses Proton.
        r_hs_lte_off = sn.plan_routes(False, None, wifi_phone=False, cell_alive=False, wifi_phone_alive=True)
        self.assertEqual((r_hs_lte_off["steam"], r_hs_lte_off["proton_auth"]), ("none", "wifi"))
        r_hs_lte_on = sn.plan_routes(False, "utun5", wifi_phone=False, cell_alive=False, wifi_phone_alive=True)
        self.assertEqual((r_hs_lte_on["steam"], r_hs_lte_on["proton_auth"]), ("none", "proton"))

    def test_link_signature_marks_a_phone_without_data(self):
        self.assertEqual(sn.link_sig(None, None, "wifi", phone_no_data=True), "cell=- proton=- dns=wifi phone=nodata")
        self.assertEqual(sn.link_sig("en7", None, "wifi", phone_no_data=True), "cell=en7 proton=- dns=wifi")
        self.assertEqual(
            sn.link_sig(None, None, "wifi", phone_not_5g=True, auth_cell_dev="en7"),
            "cell=- proton=- dns=wifi phone=not5g auth=en7",
        )
        self.assertEqual(
            sn.link_sig("en7", None, "wifi", auth_cell_dev="en7"),
            "cell=en7 proton=- dns=wifi",
        )
        self.assertEqual(
            sn.link_sig(None, None, "wifi", phone_no_data=True, auth_cell_dev="en7"),
            "cell=- proton=- dns=wifi phone=nodata",
        )
        self.assertEqual(
            sn.link_sig("en7", "utun13", "wifi", proton_scope="all"),
            "cell=en7 proton=utun13 dns=wifi scope=all",
        )
        self.assertEqual(
            sn.link_sig("en7", None, "wifi", proton_scope="all", proton_no_data=True),
            "cell=en7 proton=- dns=wifi proton=nodata scope=all",
        )


    def test_steam_via_warp_is_opt_in(self):
        self.assertEqual(sn.plan_routes(False, None, warp=True)["steam"], "none")
        self.assertEqual(sn.plan_routes(True, None, warp=True)["steam"], "cellular")
        for cell in (False, True):
            self.assertEqual(sn.plan_routes(cell, None, warp=True, steam_warp=True)["steam"], "warp")
        # WARP down: back to the phone, never Wi-Fi
        self.assertEqual(sn.plan_routes(True, None, warp=False, steam_warp=True)["steam"], "cellular")
        self.assertEqual(sn.plan_routes(False, None, warp=False, steam_warp=True)["steam"], "none")

    def test_route_through_warp_puts_warp_ahead_of_proton_and_the_phone(self):
        # Menu bar: Route Through > WARP. Sign-in, play and everyday traffic go to WARP, whatever else
        # is up; big downloads keep the phone's 5G (2026-12-17), WARP only while there is no phone.
        for cell in (True, False):
            for proton in (None, "utun5"):
                for scope in ("all", "blocked"):
                    r = sn.plan_routes(cell, proton, proton_scope=scope, warp=True, route_via="warp")
                    self.assertEqual({k: v for k, v in r.items() if k not in ("proton_auth", "steam", "downloads", "general")},
                                     {k: "warp" for k in ("blocked", "engines", "games_online")},
                                     (cell, proton, scope))
                    # Everyday traffic follows WARP only with Everyday set to Proton ("all"); with it
                    # set to Wi-Fi, web traffic stays on the Wi-Fi (2026-12-19: WARP is for games).
                    self.assertEqual(r["general"], "warp" if scope == "all" else "wifi", (cell, proton, scope))
                    self.assertEqual(r["steam"], "cellular" if cell else "none")
                    self.assertEqual(r["downloads"], "cellular" if cell else "none")
                    # Proton's own app keeps its route, so Proton can still connect.
                    self.assertEqual(r["proton_auth"], "proton" if proton else ("cellular" if cell else "wifi"))

    def test_everyday_on_wifi_is_never_moved_onto_warp(self):
        for via in ("auto", "warp"):
            for hold in (False, True):
                r = sn.plan_routes(False, None, proton_scope="blocked", warp=True, route_via=via, proton_hold=hold)
                self.assertEqual(r["general"], "wifi", (via, hold))
                self.assertEqual(r["games_online"], "warp", (via, hold))
        sel = sn.plan_selectors(settings(proton_scope="blocked", route_via="warp"), False, None, "wifi", warp=True)
        self.assertEqual(sel["general-via"], "wifi-out")
        self.assertEqual(sel["game-via"], "warp-out")

    def test_route_through_warp_falls_back_to_the_normal_routes_while_warp_is_down(self):
        for cell in (True, False):
            for proton in (None, "utun5"):
                self.assertEqual(sn.plan_routes(cell, proton, warp=False, route_via="warp"),
                                 sn.plan_routes(cell, proton, warp=False), (cell, proton))

    def test_automatic_and_splitnet_only_leave_the_routes_as_they_were(self):
        for via in ("auto", "splitnet"):
            for proton in (None, "utun5"):
                self.assertEqual(sn.plan_routes(True, proton, warp=True, route_via=via),
                                 sn.plan_routes(True, proton, warp=True), (via, proton))

    def test_route_sig_is_empty_for_the_defaults_and_names_each_choice(self):
        self.assertEqual(sn.route_sig({}), "")
        self.assertEqual(sn.route_sig({"route_via": "auto"}), "")
        self.assertEqual(sn.route_sig({"route_via": "warp"}), " via=warp")
        self.assertEqual(sn.route_sig({"route_via": "splitnet", "steam_via_warp": True}), " via=splitnet steam=warp")
        self.assertEqual(sn.link_sig("en7", None, "wifi", warp=True, prefs=sn.route_sig({"route_via": "warp"})),
                         "cell=en7 proton=- dns=wifi warp=on via=warp")
        # The retired game-udp-wifi setting, still in older settings files, changes nothing.
        self.assertEqual(sn.route_sig({"game_udp_wifi": True}), "")
        self.assertEqual(sn.route_sig({"game_udp_wifi": False}), "")
        # A routing choice must never look like WARP being in use.
        for t in sn.ROUTE_SIG_TOKENS:
            self.assertNotIn("warp=on", t)


class PhoneLink(unittest.TestCase):
    """Picking the phone's link: by name, then any link macOS marks as a phone's, then Bluetooth."""

    PORTS = [("Ethernet Adapter (en3)", "en3"), ("USB 10/100/1G/2.5G LAN", "en8"), ("Thunderbolt Bridge", "bridge0"),
             ("Wi-Fi", "en0"), ("Thunderbolt 1", "en1"), ("iPhone USB", "en7"), ("Bluetooth PAN", "en9")]

    def pick(self, up, metered=(), ports=None):
        """`up`: devices with an address; `metered`: those macOS marks as a phone's."""
        table = {dev: {"active": dev in up, "ipv4": "192.0.2.9" if dev in up else None}
                 for _, dev in (ports or self.PORTS)}
        table["en8"] = {"active": True, "ipv4": None}  # the Raspberry Pi's adapter, shared by Internet Sharing
        if "en8" in up:
            table["en8"]["ipv4"] = "192.0.2.8"
        asked = []

        def is_metered(dev):
            asked.append(dev)
            return dev in metered

        with mock.patch.object(sn, "iface_is_metered", is_metered):
            return sn.pick_phone_link(ports or self.PORTS, "en0", table), asked

    def test_iphone_usb_first(self):
        self.assertEqual(self.pick({"en7", "en9", "en0"})[0], ("en7", "iPhone USB"))

    def test_android_usb_by_its_name(self):
        ports = self.PORTS + [("Pixel 8", "en11")]
        self.assertEqual(self.pick({"en11"}, ports=ports)[0], ("en11", "Pixel 8"))

    def test_a_tether_with_a_generic_name_is_found_by_macos_marking_it(self):
        (dev, label), _ = self.pick({"en8"}, metered={"en8"})
        self.assertEqual((dev, label), ("en8", "USB 10/100/1G/2.5G LAN"))

    def test_other_ethernet_is_never_the_phone(self):
        # A wired network that isn't metered, and the Pi's shared adapter (no address of its own).
        (dev, label), asked = self.pick({"en3", "en0"})
        self.assertEqual((dev, label), ("en7", "iPhone USB"))  # nothing up: stays bound to the iPhone's port
        self.assertNotIn("en8", asked)
        self.assertNotIn("en0", asked)  # the Wi-Fi is handled by wifi_is_phone

    def test_bluetooth_when_nothing_wired_is_up(self):
        self.assertEqual(self.pick({"en9"})[0], ("en9", "Bluetooth PAN"))
        self.assertEqual(self.pick({"en9", "en7"})[0], ("en7", "iPhone USB"))

    def test_no_phone_port_at_all(self):
        self.assertEqual(self.pick(set(), ports=[("Wi-Fi", "en0")])[0], (None, "iPhone USB"))

    def summary(self, text):
        with mock.patch.object(sn, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, text, "")):
            return sn.iface_is_metered("en0")

    def test_metered_links(self):
        self.assertTrue(self.summary("  InterfaceType : Ethernet\n  IsExpensive : TRUE\n"))  # iPhone USB, seen live
        self.assertTrue(self.summary("      Router : 172.20.10.1\n"))  # an iPhone's Personal Hotspot
        self.assertTrue(self.summary("vendor_encapsulated_options (opaque): ANDROID_METERED\n"))
        campus = "router (ip_mult): {10.2.0.1}\n      Router : 10.2.0.1\n  InterfaceType : WiFi\n"
        self.assertFalse(self.summary(campus))
        self.assertFalse(self.summary("  IsExpensive : FALSE\n"))

    def test_a_busy_phone_still_counts_as_online(self):
        # 2026-12-07 17:45-17:50: a Steam download filled the phone; the 4-6 s fetch timed out on
        # every check, so Steam showed offline although connections opened in under a second.
        slow = (False, "curl: (28) Operation timed out after 6001 milliseconds")
        busy_bytes = iter([{"en7": (0, 0)}, {"en7": (500_000, 10_000)}])
        tcp_calls = []

        def fake_tcp(dev, *a, **kw):
            tcp_calls.append(kw)
            return True

        with mock.patch.object(sn, "net_bytes", side_effect=lambda: next(busy_bytes)), \
                mock.patch.object(sn, "curl_check", return_value=slow), \
                mock.patch.object(sn, "tcp_connects", side_effect=fake_tcp):
            ok, detail = sn.phone_internet("en7")
        self.assertTrue(ok)
        self.assertEqual(detail, "busy: a full fetch operation timed out, but it connects")
        self.assertEqual(tcp_calls, [{"http_check": False}])
        busy_bytes2 = iter([{"en7": (0, 0)}, {"en7": (500_000, 10_000)}])
        with mock.patch.object(sn, "net_bytes", side_effect=lambda: next(busy_bytes2)), \
                mock.patch.object(sn, "curl_check", return_value=slow), \
                mock.patch.object(sn, "tcp_connects", return_value=False):
            self.assertEqual(sn.phone_internet("en7"), slow)
        with mock.patch.object(sn, "net_bytes", return_value={"en7": (0, 0)}), \
                mock.patch.object(sn, "curl_check", return_value=(True, "203.0.113.7")), \
                mock.patch.object(sn, "tcp_connects") as connects:
            self.assertEqual(sn.phone_internet("en7"), (True, "203.0.113.7"))
        connects.assert_not_called()

    def test_idle_half_dead_phone_is_never_marked_busy(self):
        # 2026-12-09 12:01: on an idle half-dead 5G link, SYN/SYN-ACK answered while HTTPS and Steam
        # timed out for 12 s. phone_internet must require http_check=True (and HTTPS retry) when idle.
        slow = (False, "curl: (28) Connection timed out after 4001 milliseconds")
        tcp_calls = []

        def syn_only_tcp(dev, *a, **kw):
            tcp_calls.append(kw)
            return not kw.get("http_check")

        with mock.patch.object(sn, "net_bytes", return_value={"en7": (1000, 500)}), \
                mock.patch.object(sn, "curl_check", return_value=slow), \
                mock.patch.object(sn, "tcp_connects", side_effect=syn_only_tcp):
            self.assertEqual(sn.phone_internet("en7", timeout=4), slow)
        self.assertEqual(tcp_calls, [{"http_check": True}])

        # Even if tiny plain HTTP to 1.1.1.1:80 answers on an idle link, HTTPS still timing out
        # on retry must fail instead of claiming "busy" and hanging Steam check.
        with mock.patch.object(sn, "net_bytes", return_value={"en7": (1000, 500)}), \
                mock.patch.object(sn, "curl_check", side_effect=[slow, slow]), \
                mock.patch.object(sn, "tcp_connects", return_value=True):
            self.assertEqual(sn.phone_internet("en7", timeout=4), slow)

        # If the retry succeeds (brief transient drop), return the real IP (not "busy").
        with mock.patch.object(sn, "net_bytes", return_value={"en7": (1000, 500)}), \
                mock.patch.object(sn, "curl_check", side_effect=[slow, (True, "198.51.100.9")]), \
                mock.patch.object(sn, "tcp_connects", return_value=True):
            self.assertEqual(sn.phone_internet("en7", timeout=4), (True, "198.51.100.9"))

        # If Wi-Fi DNS is down ("Could not resolve host") while IP HTTP replies, count as online.
        dns_err = (False, "curl: (6) Could not resolve host: www.cloudflare.com")
        with mock.patch.object(sn, "net_bytes", return_value={"en7": (1000, 500)}), \
                mock.patch.object(sn, "curl_check", return_value=dns_err), \
                mock.patch.object(sn, "tcp_connects", return_value=True):
            ok, detail = sn.phone_internet("en7", timeout=4)
        self.assertTrue(ok)
        self.assertIn("HTTP reachable", detail)


class SiteKey(unittest.TestCase):
    def test_registrable_domain(self):
        self.assertEqual(sn.site_key("www.ign.com"), "ign.com")
        self.assertEqual(sn.site_key("cdn.store.example.co.uk"), "example.co.uk")
        self.assertEqual(sn.site_key("api.game.co.in"), "game.co.in")

    def test_shared_hosting_keeps_full_host(self):
        # Learning "akamaihd.net" would send half the internet over cellular.
        self.assertEqual(sn.site_key("steamcdn-a.akamaihd.net"), "steamcdn-a.akamaihd.net")
        self.assertEqual(sn.site_key("x.blob.core.windows.net"), "x.blob.core.windows.net")


def main_rules(cfg):
    """The route rules without their UDP twins (see sn.udp_twin_rules)."""
    return [r for r in cfg["route"]["rules"] if r.get("outbound") not in sn.UDP_TWINS.values()]


class BuildConfig(Sandbox):
    def build(self, cell_up, proton, **over):
        cfg, meta = sn.build_config(settings(**over), cell_up=cell_up, proton_dev="utun5" if proton else None)
        return cfg, meta

    def outbound_for_rule(self, cfg, key):
        for r in main_rules(cfg):
            if key in r and "outbound" in r:
                return r["outbound"]
        return None

    def selected(self, cfg, tag):
        """Where an outbound tag really goes: a selector resolves to its default."""
        for o in cfg["outbounds"]:
            if o["tag"] == tag and o["type"] == "selector":
                return o["default"]
        return tag

    def test_outbounds_follow_links(self):
        for cell in (True, False):
            for proton in (True, False):
                cfg, meta = self.build(cell, proton)
                outs = {o["tag"]: o for o in cfg["outbounds"]}
                # Every link's outbound always exists, so a link coming or going needs no reload.
                for tag in ("wifi-out", "cellular-out", "proton-out", "steam-via", "blocked-via", "dns-via",
                            "steam-dns-via", "blocked-dns-via"):
                    self.assertIn(tag, outs)
                for o in outs.values():
                    if o["type"] == "selector":
                        self.assertIn(o["default"], o["outbounds"])
                        for t in o["outbounds"]:
                            self.assertIn(t, outs)
                # The phone or hold-out; the Wi-Fi only when it is the phone's hotspot (not here).
                self.assertEqual(outs["steam-via"]["outbounds"], ["cellular-out", "wifi-out", "warp-out", "hold-out"])
                self.assertEqual(self.selected(cfg, "steam-via"), "cellular-out" if cell else "hold-out")
                self.assertEqual(self.selected(cfg, "blocked-via"), sn.OUT_FOR[meta["routes"]["blocked"]])
                dns_tags = {s["tag"] for s in cfg["dns"]["servers"]}
                for r in cfg["route"]["rules"]:
                    if "outbound" in r:
                        self.assertIn(r["outbound"], outs)
                for r in cfg["dns"]["rules"]:
                    if "server" in r:
                        self.assertIn(r["server"], dns_tags)
                self.assertIn(cfg["dns"]["final"], dns_tags)
                for srv in cfg["dns"]["servers"]:
                    if "detour" in srv:
                        self.assertIn(srv["detour"], outs)

    def test_link_changes_switch_live(self):
        # Phone and Proton coming and going only move selectors; the reload-needing shape stays.
        shapes = set()
        for cell in (True, False):
            for proton in (True, False):
                _, meta = sn.build_config(settings(), cell_up=cell, proton_dev="utun5" if proton else None,
                                          proton_iface=sn.PROTON_WG_ADDR)  # what the last config bound
                shapes.add(meta["shape"])
        self.assertEqual(len(shapes), 1)
        _, a = sn.build_config(settings(), cell_up=True, proton_dev=None, dns_path="wifi")
        _, b = sn.build_config(settings(), cell_up=True, proton_dev=None, dns_path="cellular")
        self.assertEqual(a["shape"], b["shape"])
        # Proton is bound by its WireGuard address, so a new utun number needs no reload either
        # (2026-12-07 17:31: Proton came up on utun7 and sing-box died reloading for it).
        _, c = sn.build_config(settings(), cell_up=True, proton_dev="utun7", proton_iface=sn.PROTON_WG_ADDR)
        self.assertEqual(a["shape"], c["shape"])
        # The Wi-Fi turning out to be the phone's hotspot is a selector switch too.
        _, d = sn.build_config(settings(), cell_up=False, proton_dev=None, wifi_phone=True)
        self.assertEqual(a["shape"], d["shape"])

    def test_proton_is_bound_by_its_address(self):
        cfg, meta = self.build(True, True)
        proton = next(o for o in cfg["outbounds"] if o["tag"] == "proton-out")
        self.assertEqual(proton, {"type": "direct", "tag": "proton-out",
                                  "inet4_bind_address": "10.2.0.2", "udp_fragment": True})
        cfg, _ = self.build(True, False)
        self.assertEqual(next(o for o in cfg["outbounds"] if o["tag"] == "proton-out")["inet4_bind_address"],
                         "10.2.0.2")  # never connected yet: fails at once, and isn't selected
        # Another protocol's address: bound by name, and kept bound by name while Proton is off.
        with mock.patch.object(sn, "iface_info", lambda dev: {"ipv4": "10.96.0.5"}):
            _, other = sn.build_config(settings(), cell_up=True, proton_dev="utun9")
        self.assertEqual(other["proton_bind"], "utun9")
        self.assertEqual(sn.proton_binding(None, "utun9"), ({"bind_interface": "utun9"}, "utun9"))
        self.assertEqual(sn.proton_binding(None, "10.2.0.2")[1], "10.2.0.2")
        self.assertEqual(sn.proton_binding(None, sn.PROTON_PLACEHOLDER)[1], "10.2.0.2")

    def test_app_updates_from_github_use_everyday_traffic(self):
        # Bridgeplay matches the game launchers (phone only) by its app path, and its Sparkle update
        # check timed out behind a Steam download on the phone (2026-12-07 17:43).
        for scope, selected_want in (("blocked", "wifi-out"), ("all", "proton-out")):
            cfg, _ = self.build(True, True, proton_scope=scope)
            rules = main_rules(cfg)
            gh = next(i for i, r in enumerate(rules) if "github.com" in r.get("domain_suffix", []))
            self.assertEqual(rules[gh]["outbound"], "general-via")
            self.assertEqual(self.selected(cfg, rules[gh]["outbound"]), selected_want)
            self.assertIn("githubusercontent.com", rules[gh]["domain_suffix"])
            later = [r.get("outbound") for r in rules[gh + 1:]]
            self.assertIn("steam-via", later)  # ahead of every Steam and launcher rule
            self.assertNotIn("steam-via", [r.get("outbound") for r in rules[:gh]])

    def test_hotspot_wifi_carries_steam(self):
        cfg, meta = sn.build_config(settings(), cell_up=False, proton_dev=None, wifi_phone=True)
        self.assertEqual(self.selected(cfg, "steam-via"), "wifi-out")
        self.assertEqual(self.selected(cfg, "engines-via"), "wifi-out")
        self.assertEqual(meta["routes"]["steam"], "wifi")
        self.assertTrue(meta["wifi_phone"])
        cfg, _ = sn.build_config(settings(), cell_up=True, proton_dev=None, wifi_phone=True)
        self.assertEqual(self.selected(cfg, "steam-via"), "cellular-out")  # a plugged-in phone first

    def test_a_phone_without_data_holds_steam_back(self):
        cfg, meta = sn.build_config(settings(), cell_up=False, proton_dev=None, wifi_phone=False, phone_no_data=True)
        self.assertEqual(self.selected(cfg, "steam-via"), "hold-out")
        self.assertEqual(self.selected(cfg, "blocked-via"), "wifi-out")
        self.assertEqual(sn.steam_route_label(meta), "nothing (waiting for the phone's mobile data)")
        self.assertTrue(sn.state_record(meta, "sig")["phone_no_data"])
        # Same shape as with the phone working, so the watcher switches it live (interrupting stuck sockets).
        _, with_phone = sn.build_config(settings(), cell_up=True, proton_dev=None, wifi_phone=False)
        self.assertEqual(meta["shape"], with_phone["shape"])
        # A phone with data wins, whatever the caller said.
        cfg, meta = sn.build_config(settings(), cell_up=True, proton_dev=None, wifi_phone=False, phone_no_data=True)
        self.assertEqual((self.selected(cfg, "steam-via"), meta["phone_no_data"]), ("cellular-out", False))

    def test_a_phone_off_5g_is_shown_as_such(self):
        cfg, meta = sn.build_config(settings(), cell_up=False, proton_dev=None, wifi_phone=False, phone_not_5g=True)
        # Not "cellular-out": the phone works on LTE, and until 2026-12-08 Steam went on using it there.
        self.assertEqual(self.selected(cfg, "steam-via"), "hold-out")
        hold = next(o for o in cfg["outbounds"] if o["tag"] == "hold-out")
        self.assertEqual(hold["bind_interface"], "lo0")
        self.assertNotEqual(self.selected(cfg, "steam-dns-via"), "hold-out")
        self.assertEqual(sn.steam_route_label(meta), "nothing (the phone isn't on 5G; Steam only on 5G is on)")
        self.assertTrue(sn.state_record(meta, "sig")["phone_not_5g"])
        _, with_phone = sn.build_config(settings(), cell_up=True, proton_dev=None, wifi_phone=False)
        self.assertEqual(meta["shape"], with_phone["shape"])  # switched live
        _, meta = sn.build_config(settings(), cell_up=True, proton_dev=None, wifi_phone=False, phone_not_5g=True)
        self.assertFalse(meta["phone_not_5g"])
        self.assertEqual(sn.link_sig(None, None, "wifi", phone_not_5g=True), "cell=- proton=- dns=wifi phone=not5g")

    def test_proton_auth_routes_app_and_domains_without_touching_tunnel_extension(self):
        cfg, meta = sn.build_config(
            settings(wifi_domain_suffixes=["keep.example"]),
            cell_up=False, proton_dev=None, wifi_phone=False, phone_not_5g=True, cell_alive=True,
        )
        # On LTE with steam_5g_only: Steam waits on hold-out, Proton auth still uses cellular-out.
        self.assertEqual(self.selected(cfg, "steam-via"), "hold-out")
        self.assertEqual(self.selected(cfg, "proton-auth-via"), "cellular-out")
        self.assertEqual(meta["routes"]["proton_auth"], "cellular")
        self.assertTrue(sn.state_record(meta, "sig")["cell_alive"])
        self.assertEqual(sn.state_record(meta, "sig")["proton_auth"], "cellular")
        # Live selector switch: same shape as 5G / no-phone configs.
        _, five_g = sn.build_config(settings(wifi_domain_suffixes=["keep.example"]), cell_up=True, proton_dev=None)
        self.assertEqual(meta["shape"], five_g["shape"])

        outs = {o["tag"]: o for o in cfg["outbounds"] if o["type"] == "selector"}
        self.assertEqual(outs["proton-auth-via"]["outbounds"], ["cellular-out", "proton-out", "wifi-out"])
        self.assertTrue(outs["proton-auth-via"]["interrupt_exist_connections"])
        self.assertEqual(outs["proton-auth-dns-via"]["outbounds"], ["wifi-out", "cellular-out", "proton-out"])
        self.assertFalse(outs["proton-auth-dns-via"]["interrupt_exist_connections"])

        # Rule ordering: Proton LocalAgent (10.2.0.1) & tunnel extension come ahead of ip_is_private;
        # private IPs & keep-on-wifi come before Proton auth; Proton auth comes before blocked-via.
        rules = cfg["route"]["rules"]
        la_idx = next(i for i, r in enumerate(rules)
                      if r.get("process_path_regex") == sn.PROTON_AUTH_APP_PATHS and r.get("ip_cidr") == ["10.2.0.1/32"])
        tun_idx = next(i for i, r in enumerate(rules) if r.get("process_path_regex") == sn.PROTON_TUNNEL_APP_PATHS)
        priv_idx = next(i for i, r in enumerate(rules) if r.get("ip_is_private"))
        cap_idx = next(i for i, r in enumerate(rules) if r.get("domain") == sn.CAPTIVE_DOMAINS)
        wifi_idx = next(i for i, r in enumerate(rules) if r.get("domain_suffix") == ["keep.example"])
        app_idx = next(i for i, r in enumerate(rules)
                       if r.get("process_path_regex") == sn.PROTON_AUTH_APP_PATHS and r.get("outbound") == "proton-auth-via")
        dom_idx = next(i for i, r in enumerate(rules) if r.get("domain_suffix") == sn.PROTON_AUTH_DOMAINS)
        blk_idx = next(i for i, r in enumerate(rules) if "curated" in r.get("rule_set", []))
        self.assertLess(la_idx, priv_idx)
        self.assertEqual(rules[la_idx]["outbound"], "proton-out")
        self.assertEqual(rules[tun_idx]["outbound"], "wifi-out")
        self.assertLess(tun_idx, app_idx)
        self.assertLess(priv_idx, cap_idx)
        self.assertEqual(rules[cap_idx]["outbound"], "wifi-out")
        self.assertLess(priv_idx, app_idx)
        self.assertLess(wifi_idx, app_idx)
        self.assertLess(app_idx, blk_idx)
        self.assertLess(dom_idx, blk_idx)
        self.assertEqual(rules[app_idx]["outbound"], "proton-auth-via")
        self.assertEqual(rules[dom_idx]["outbound"], "proton-auth-via")

        # Tunnel extension regex matches Proton's WireGuard/OpenVPN system extensions, NEVER ProtonVPN.app.
        tun_pats = [re.compile(p) for p in sn.PROTON_TUNNEL_APP_PATHS]
        self.assertTrue(any(p.search(
            "/Library/SystemExtensions/14887637-C017-4BB3-9362-5C52CF2F67F2/"
            "ch.protonvpn.mac.WireGuard-Extension.systemextension/Contents/MacOS/ch.protonvpn.mac.WireGuard-Extension"
        ) for p in tun_pats))
        self.assertFalse(any(p.search("/Applications/ProtonVPN.app/Contents/MacOS/ProtonVPN") for p in tun_pats))

        # Regex matches ProtonVPN.app (both /Applications and ~/Applications), NEVER the WireGuard
        # system extension (which stays directly on Wi-Fi) or Steam's Bridgeplay Proton runners.
        pats = [re.compile(p) for p in sn.PROTON_AUTH_APP_PATHS]
        self.assertTrue(any(p.search("/Applications/ProtonVPN.app/Contents/MacOS/ProtonVPN") for p in pats))
        self.assertTrue(any(p.search("/Users/alice/Applications/ProtonVPN.app/Contents/MacOS/ProtonVPN") for p in pats))
        self.assertFalse(any(p.search(
            "/Library/SystemExtensions/14887637-C017-4BB3-9362-5C52CF2F67F2/"
            "ch.protonvpn.mac.WireGuard-Extension.systemextension/Contents/MacOS/ch.protonvpn.mac.WireGuard-Extension"
        ) for p in pats))
        self.assertFalse(any(p.search(
            "/Users/alice/Library/Application Support/Steam/compatibilitytools.d/bridgeplay-proton-winecx/run"
        ) for p in pats))
        for dom in ("vpn-api.proton.me", "account.proton.me", "protonvpn.com", "protonstatus.com", "status.proton.me"):
            self.assertIn(dom, sn.PROTON_AUTH_DOMAINS)
        self.assertNotIn("proton.me", sn.PROTON_AUTH_DOMAINS)  # leaves mail/drive.proton.me on blocked-via (Proton)

        # Dead mobile data overrides cell_alive so auth never hangs on a dead phone link.
        cfg_dead, _ = sn.build_config(
            settings(), cell_up=False, proton_dev=None, wifi_phone=False, phone_no_data=True, cell_alive=True
        )
        self.assertEqual(self.selected(cfg_dead, "proton-auth-via"), "wifi-out")
        cfg_dead_vpn, _ = sn.build_config(
            settings(), cell_up=False, proton_dev="utun5", wifi_phone=False, phone_no_data=True, cell_alive=True
        )
        self.assertEqual(self.selected(cfg_dead_vpn, "proton-auth-via"), "proton-out")

        # DNS: shares warm "nextdns" normally (even when Proton is up so auth DNS never races a
        # disconnecting tunnel); uses nextdns-proton-auth on alt/dhcp when auth has a non-Wi-Fi link,
        # and falls back to general_dns (fallback-doh / wifi-dhcp) when only Wi-Fi is available.
        auth_dns_rule = next(r for r in cfg["dns"]["rules"] if r.get("domain_suffix") == sn.PROTON_AUTH_DOMAINS)
        self.assertEqual(auth_dns_rule["server"], "nextdns")
        cfg_vpn_only, _ = sn.build_config(settings(), cell_up=False, proton_dev="utun5", cell_alive=False)
        self.assertEqual(self.selected(cfg_vpn_only, "proton-auth-via"), "proton-out")
        self.assertEqual(self.selected(cfg_vpn_only, "proton-auth-dns-via"), "wifi-out")
        cfg_dhcp, meta_dhcp_lte = sn.build_config(
            settings(), cell_up=False, proton_dev=None, dns_path="dhcp", phone_not_5g=True, cell_alive=True
        )
        auth_dns_dhcp = next(r for r in cfg_dhcp["dns"]["rules"] if r.get("domain_suffix") == sn.PROTON_AUTH_DOMAINS)
        self.assertEqual(auth_dns_dhcp["server"], "nextdns-proton-auth")
        self.assertEqual(self.selected(cfg_dhcp, "proton-auth-dns-via"), "cellular-out")
        cfg_alt_wifi, meta_alt_wifi = sn.build_config(
            settings(), cell_up=False, proton_dev=None, dns_path="alt", cell_alive=False
        )
        auth_dns_alt = next(r for r in cfg_alt_wifi["dns"]["rules"] if r.get("domain_suffix") == sn.PROTON_AUTH_DOMAINS)
        self.assertEqual(auth_dns_alt["server"], "fallback-doh")
        cfg_dhcp_wifi, meta_dhcp_wifi = sn.build_config(
            settings(), cell_up=False, proton_dev=None, dns_path="dhcp", cell_alive=False
        )
        auth_dns_dhcp_wifi = next(r for r in cfg_dhcp_wifi["dns"]["rules"] if r.get("domain_suffix") == sn.PROTON_AUTH_DOMAINS)
        self.assertEqual(auth_dns_dhcp_wifi["server"], "wifi-dhcp")
        self.assertNotEqual(meta_dhcp_lte["shape"], meta_dhcp_wifi["shape"])

        # Wi-Fi hotspot on LTE: Steam stays on hold-out while Proton auth uses Proton when connected
        # and the hotspot ("wifi-out") when Proton is disconnected.
        cfg_hs, meta_hs = sn.build_config(
            settings(), cell_up=False, proton_dev=None, wifi_phone=False,
            phone_not_5g=True, cell_alive=False, wifi_phone_alive=True,
        )
        self.assertEqual(self.selected(cfg_hs, "steam-via"), "hold-out")
        self.assertEqual(self.selected(cfg_hs, "proton-auth-via"), "wifi-out")
        self.assertTrue(sn.state_record(meta_hs, "sig")["wifi_phone_alive"])
        cfg_hs_vpn, _ = sn.build_config(
            settings(), cell_up=False, proton_dev="utun5", wifi_phone=False,
            phone_not_5g=True, cell_alive=False, wifi_phone_alive=True,
        )
        self.assertEqual(self.selected(cfg_hs_vpn, "proton-auth-via"), "proton-out")

    def test_anthropic_and_local_continuity_stay_out_of_the_tunnel(self):
        # With proton_scope="blocked", Anthropic stays pinned on Wi-Fi; with proton_scope="all"
        # (default), Anthropic goes through Proton unless explicitly listed in wifi_pinned_cidrs.
        cfg_blk, _ = self.build(True, False, proton_scope="blocked")
        excl_blk = cfg_blk["inbounds"][0]["route_exclude_address"]
        self.assertIn("160.79.104.0/23", excl_blk)
        for cidr in ("169.254.0.0/16", "224.0.0.0/4", "255.255.255.255/32", "fe80::/10", "ff00::/8"):
            self.assertIn(cidr, excl_blk)
        cfg_all, _ = self.build(True, True, proton_scope="all")
        excl_all = cfg_all["inbounds"][0]["route_exclude_address"]
        self.assertNotIn("160.79.104.0/23", excl_all)
        for cidr in ("169.254.0.0/16", "224.0.0.0/4", "255.255.255.255/32", "fe80::/10", "ff00::/8"):
            self.assertIn(cidr, excl_all)
        # Explicit user pin still works under proton_scope="all".
        cfg_pin, _ = self.build(True, True, proton_scope="all", wifi_pinned_cidrs=["1.1.1.0/24"])
        self.assertIn("1.1.1.0/24", cfg_pin["inbounds"][0]["route_exclude_address"])
        self.assertNotIn("160.79.104.0/23", cfg_pin["inbounds"][0]["route_exclude_address"])

    def test_ipv6_public_traffic_is_captured_and_rejected_to_prevent_leaks(self):
        # Browsers with built-in DoH (Chrome/Zen) resolve AAAA records directly; capturing global
        # IPv6 in utun19 and rejecting public IPv6 ahead of sniff lets sing-box PreMatch send TCP
        # RST / ICMP unreachable immediately (before gVisor SYN-ACK), so Happy Eyeballs falls back
        # to IPv4 instead of failing with ERR_CONNECTION_CLOSED, while link-local/multicast
        # (fe80::/10, ff00::/8) and private LAN IPv6 remain untouched.
        cfg, _ = self.build(True, True, proton_scope="all")
        tun = cfg["inbounds"][0]
        self.assertIn("172.19.0.1/30", tun["address"])
        self.assertIn("fdfe:dcba:9876::1/126", tun["address"])
        self.assertIn("fe80::/10", tun["route_exclude_address"])
        self.assertIn("ff00::/8", tun["route_exclude_address"])
        rules = cfg["route"]["rules"]
        v6_idx = next(i for i, r in enumerate(rules) if r.get("ip_version") == 6)
        sniff_idx = next(i for i, r in enumerate(rules) if r.get("action") == "sniff")
        dns_idx = next(i for i, r in enumerate(rules) if r.get("action") == "hijack-dns")
        priv_idx = next(i for i, r in enumerate(rules) if r.get("ip_is_private") is True)
        self.assertEqual(rules[v6_idx], {"ip_version": 6, "ip_is_private": False, "action": "reject"})
        self.assertLess(v6_idx, sniff_idx)
        self.assertLess(sniff_idx, dns_idx)
        self.assertLess(v6_idx, priv_idx)

    def test_wpad_dns_queries_return_nxdomain_ahead_of_campus_dhcp(self):
        # Campus DHCP DNS stalls ~6 s on wpad.<domain> right after utun19 comes up; answering
        # WPAD immediately with NXDOMAIN prevents startup mDNSResponder retry storms and flaps.
        cfg, _ = self.build(True, True)
        dns_rules = cfg["dns"]["rules"]
        wpad_idx = next(
            i for i, r in enumerate(dns_rules)
            if any("wpad" in rx for rx in r.get("domain_regex", []))
        )
        local_idx = next(
            i for i, r in enumerate(dns_rules)
            if "local" in r.get("domain_suffix", [])
        )
        self.assertEqual(dns_rules[wpad_idx]["action"], "predefined")
        self.assertEqual(dns_rules[wpad_idx]["rcode"], "NXDOMAIN")
        self.assertLess(wpad_idx, local_idx)
        rx = re.compile(dns_rules[wpad_idx]["domain_regex"][0])
        self.assertTrue(rx.search("wpad"))
        self.assertTrue(rx.search("wpad.ALLiANCEBLR.COM"))
        self.assertTrue(rx.search("WPAD.local"))
        self.assertFalse(rx.search("mywpad.example.com"))

    def test_steam_stays_on_cellular_with_proton(self):
        cfg, _ = self.build(True, True)
        dl_rule = next(r for r in cfg["route"]["rules"] if "steamcontent.com" in r.get("domain_suffix", []))
        self.assertEqual(self.selected(cfg, dl_rule["outbound"]), "cellular-out")
        # Non-download Steam client & game services prioritize Proton when connected.
        self.assertEqual(self.selected(cfg, self.outbound_for_rule(cfg, "process_name")), "proton-out")
        rs = next(r for r in cfg["route"]["rules"] if "curated" in r.get("rule_set", []))
        self.assertEqual(self.selected(cfg, rs["outbound"]), "proton-out")
        self.assertEqual(cfg["route"]["final"], "general-via")
        self.assertEqual(self.selected(cfg, cfg["route"]["final"]), "wifi-out")

    def game_rule(self, cfg, key):
        return next(r for r in main_rules(cfg)
                    if key in r and (r[key] == ["curated-games"] or "curated-games" in r[key] or "Epic" in str(r[key])))

    def test_steam_and_games_never_leave_the_phone(self):
        # Only bulk Steam game downloads (and explicit custom cellular overrides) stay strictly on
        # the phone (steam-via); all other game-related services (Steam client/CM/store/community/cloud,
        # Bridgeplay/Xbox Live, Epic/GOG/itch/Roblox/Minecraft/game sites) use game-via (Proton
        # priority #1, fallback to cellular, never campus Wi-Fi).
        for cell in (True, False):
            for proton in (True, False):
                cfg, _ = self.build(cell, proton)
                rules = main_rules(cfg)
                self.assertEqual(self.outbound_for_rule(cfg, "process_name"), "game-via")
                steam_app = next(r for r in rules
                                 if r"^/Applications/Steam\.app/.*" in r.get("process_path_regex", []))
                self.assertEqual(steam_app["outbound"], "game-via")
                dl_idx = next(i for i, r in enumerate(rules) if "steamcontent.com" in r.get("domain_suffix", []))
                web_idx = next(i for i, r in enumerate(rules) if "steamcommunity.com" in r.get("domain_suffix", []))
                cloud_idx = next(i for i, r in enumerate(rules) if sn.STEAM_CLOUD_REGEX == r.get("domain_regex"))
                proc_idx = next(i for i, r in enumerate(rules) if "process_name" in r)
                self.assertEqual(rules[dl_idx]["outbound"], "steam-via")
                self.assertEqual(rules[web_idx]["outbound"], "game-via")
                self.assertEqual(rules[cloud_idx]["outbound"], "game-via")
                self.assertLess(dl_idx, web_idx)
                self.assertLess(dl_idx, proc_idx)
                self.assertLess(web_idx, proc_idx)
                self.assertLess(cloud_idx, proc_idx)
                self.assertEqual(self.game_rule(cfg, "rule_set")["outbound"], "game-via")
                self.assertEqual(self.game_rule(cfg, "process_path_regex")["outbound"], "game-via")
                sel = next(o for o in cfg["outbounds"] if o["tag"] == "steam-via")
                self.assertEqual((sel["outbounds"], sel["default"]),
                                 (["cellular-out", "wifi-out", "warp-out", "hold-out"], "cellular-out" if cell else "hold-out"))
                game_sel = next(o for o in cfg["outbounds"] if o["tag"] == "game-via")
                self.assertEqual(
                    game_sel["default"],
                    "proton-out" if proton else ("cellular-out" if cell else "hold-out"),
                )
                # Gambling, streaming and torrents (and learned sites) still go the blocked-sites way.
                rs = next(r for r in rules if "curated" in r.get("rule_set", []))
                self.assertEqual(rs["outbound"], "blocked-via")
                self.assertIn("learned", rs["rule_set"])
                self.assertNotIn("curated-games", rs["rule_set"])
                apps = next(r for r in rules if "Stremio" in str(r.get("process_path_regex")))
                self.assertEqual(apps["outbound"], "blocked-via")
                self.assertNotIn("Epic", str(apps["process_path_regex"]))
                self.assertEqual(self.selected(cfg, "blocked-via"), "proton-out" if proton else
                                 ("cellular-out" if cell else "wifi-out"))
        # Custom user cellular overrides (splitnet add-app / add-domain) still use steam-via.
        cfg_extra, _ = self.build(True, True, extra_process_names=["MyApp"], extra_domain_suffixes=["bulk.example"])
        rules_extra = main_rules(cfg_extra)
        ep = next(r for r in rules_extra if r.get("process_name") == ["MyApp"])
        ed = next(r for r in rules_extra if r.get("domain_suffix") == ["bulk.example"])
        self.assertEqual(ep["outbound"], "steam-via")
        self.assertEqual(ed["outbound"], "steam-via")

    def test_game_lists_are_split_from_the_blocked_sites(self):
        for tag in ("geo-games", "geo-game-downloads", "geo-twitch", "geo-trackers"):
            (self.tmp / "rules").mkdir(exist_ok=True)
            (self.tmp / "rules" / f"{tag}.srs").write_bytes(b"x" * 32)
        cfg, meta = self.build(True, True)
        self.assertEqual(meta["game_rule_sets"], ["curated-games", "geo-games", "geo-game-downloads"])
        self.assertEqual(set(meta["rule_sets"]), {"curated", "learned", "geo-twitch", "geo-trackers"})
        games = json.loads((self.tmp / "rules" / "curated-games.json").read_text())["rules"][0]["domain_suffix"]
        others = json.loads((self.tmp / "rules" / "curated.json").read_text())["rules"][0]["domain_suffix"]
        self.assertIn("epicgames.com", games)
        self.assertNotIn("bet365.com", games)
        self.assertIn("bet365.com", others)
        self.assertNotIn("epicgames.com", others)
        rules = cfg["route"]["rules"]
        idx_games = rules.index(self.game_rule(cfg, "rule_set"))
        idx_blocked = next(i for i, r in enumerate(rules) if "curated" in r.get("rule_set", []))
        self.assertLess(idx_games, idx_blocked)  # a game site that is also learned still uses the phone

    def test_games_switched_off_leave_no_game_rules(self):
        cfg, meta = self.build(True, True, categories={"games": False, "gambling": True, "streaming": True,
                                                       "torrents": True})
        self.assertEqual(meta["game_rule_sets"], [])
        self.assertNotIn("curated-games", [r["tag"] for r in cfg["route"]["rule_set"]])
        self.assertFalse([r for r in cfg["route"]["rules"] if "Epic" in str(r.get("process_path_regex"))])
        self.assertFalse([r for r in cfg["route"]["rules"] if r.get("outbound") == "engines-via"])
        self.assertFalse([r for r in cfg["route"]["rules"] if "xboxlive.com" in r.get("domain_suffix", [])])
        self.assertFalse([r for r in cfg["route"]["rules"] if r.get("process_path_regex") == sn.GAME_ONLINE_APP_PATHS])
        self.assertFalse([r for r in cfg["route"]["rules"] if r.get("domain") == sn.NOT_GAME_HOSTS])

    def make_app(self, name, ios_genre=None, category=None, inner=None, leading_space=False):
        app = self.tmp / "Applications" / name
        if ios_genre is not None:
            (app / "Wrapper" / inner).mkdir(parents=True)
            (app / "Wrapper" / "iTunesMetadata.plist").write_bytes(plistlib.dumps(
                {"genreId": ios_genre, "itemName": name[:-4]}))
        else:
            (app / "Contents").mkdir(parents=True)
            data = plistlib.dumps({"LSApplicationCategoryType": category} if category else {})
            (app / "Contents" / "Info.plist").write_bytes(b"\t" + data if leading_space else data)

    def test_game_apps_are_found_from_their_own_metadata(self):
        self.make_app("AFKJourney.app", ios_genre=6014, inner="AFKJourney.app")
        self.make_app("Reverse: 1999.app", ios_genre=6014, inner="Reverse1999.app")
        self.make_app("Finamp.app", ios_genre=6011, inner="Finamp.app")  # Music: not a game
        self.make_app("Balatro.app", category="public.app-category.games")
        self.make_app("Taiko Pop Tap.app", category="public.app-category.music-games")
        self.make_app("Forza Horizon 5.app", category="public.app-category.games", leading_space=True)
        self.make_app("Safari.app", category="public.app-category.productivity")
        games = sn.find_game_apps()
        self.assertEqual(sorted(games), ["AFKJourney", "Balatro", "Forza Horizon 5", "Reverse: 1999", "Taiko Pop Tap"])
        regexes = list(games.values())
        # iPhone apps run from a temporary copy, never from /Applications.
        for path, hit in [
            ("/private/var/folders/_0/ab/X/FE35236D/d/Wrapper/AFKJourney.app/AFKJourney", True),
            ("/private/var/folders/_0/ab/X/1479DF5A/d/Wrapper/Reverse1999.app/Reverse1999", True),
            ("/Applications/Taiko Pop Tap.app/Contents/MacOS/Taiko Pop Tap", True),
            ("/private/var/folders/_0/ab/X/0000/d/Wrapper/Finamp.app/Finamp", False),
            ("/Applications/Safari.app/Contents/MacOS/Safari", False),
        ]:
            self.assertEqual(any(re.match(r, path) for r in regexes), hit, path)

    def test_game_apps_go_the_games_way_and_new_ones_join_live(self):
        self.make_app("AFKJourney.app", ios_genre=6014, inner="AFKJourney.app")
        cfg, _ = self.build(False, True)
        rules = main_rules(cfg)
        i = rules.index({"rule_set": ["game-apps"], "outbound": "game-via"})
        self.assertLess(i, next(i for i, r in enumerate(rules) if r.get("rule_set") and "learned" in r["rule_set"]))
        tags = {r["tag"]: r for r in cfg["route"]["rule_set"]}
        path = Path(tags["game-apps"]["path"])
        self.assertNotIn("game-apps", next(r for r in cfg["dns"]["rules"] if r.get("rule_set") and "learned" in r["rule_set"])["rule_set"])
        self.assertEqual(json.loads(path.read_text())["rules"],
                         [{"process_path_regex": [r"^.*/Wrapper/AFKJourney\.app/.*"]}])
        # A game installed later: the file changes (sing-box reloads it by itself), only once.
        self.make_app("Reverse: 1999.app", ios_genre=6014, inner="Reverse1999.app")
        self.assertTrue(sn.write_game_apps_ruleset(path, sn.find_game_apps()))
        self.assertFalse(sn.write_game_apps_ruleset(path, sn.find_game_apps()))
        self.assertIn("Reverse1999", path.read_text())

    def test_steam_downloads_take_the_phone_and_only_sign_in_takes_warp(self):
        # 2026-12-19: "Do not let Steam download anything through Warp. Only let Steam authenticate
        # via Warp on Wi-Fi. All downloads go through the cell phone."
        cfg, meta = self.build(True, False, route_via="warp")
        rules = main_rules(cfg)

        def first(host):
            for r in rules:
                if any(host == d or host.endswith("." + d) for d in r.get("domain_suffix", [])):
                    return r["outbound"]
            return None

        for host in ("cache1-bom2.steamcontent.com", "steampipe.akamaized.net", "ugc.steampowered.com",
                     "cloud-3.steamusercontent.com", "steamusercontent-a.akamaihd.net",
                     "client-update.akamai.steamstatic.com", "client-update.steamstatic.com"):
            self.assertEqual(first(host), "steam-via", host)
        for host in ("login.steampowered.com", "store.steampowered.com", "steamcommunity.com",
                     "ext1-bom2.steamserver.net", "api.steampowered.com", "community.steamstatic.com"):
            self.assertEqual(first(host), "game-via", host)
        for cell in (True, False):
            for via in ("auto", "warp"):
                sel = sn.plan_selectors(settings(route_via=via), cell, None, "wifi", warp=True)
                self.assertEqual(sel["game-via"], "warp-out", (cell, via))
                self.assertEqual(sel["steam-via"], "cellular-out" if cell else "hold-out", (cell, via))
                self.assertEqual(sel["downloads-via"], "cellular-out" if cell else "hold-out", (cell, via))

    def test_nikke_signs_in_on_the_wifi_until_blocked_and_downloads_on_the_phone_only(self):
        # Kept on Wi-Fi by an older setting: the game rules still win.
        cfg, _ = self.build(False, False, wifi_domain_suffixes=["nikke-kr.com", "intlgame.com"])

        def first(host):
            return next(r["outbound"] for r in main_rules(cfg) if any(
                host == d or host.endswith("." + d) for d in r.get("domain_suffix", [])))
        self.assertEqual(first("cloud.nikke-kr.com"), "game-patch-via")
        for host in ("aws-na.intlgame.com", "li-sg.intlgame.com", "pass.levelinfinite.com",
                     "global-lobby.nikke-kr.com"):
            self.assertEqual(first(host), "game-auth-via", host)
        for blocked, cell, warp, auth in ((False, False, True, "wifi-out"), (False, True, True, "wifi-out"),
                                          (True, False, True, "warp-out"), (True, True, False, "cellular-out"),
                                          (True, False, False, "wifi-out")):
            with mock.patch.object(sn, "game_auth_blocked", return_value=blocked):
                sel = sn.plan_selectors(settings(proton_scope="blocked"), cell, None, "wifi", warp=warp)
                self.assertEqual(" gameauth=blocked" in sn.route_sig(settings()), blocked)
            self.assertEqual(sel["game-auth-via"], auth, (blocked, cell, warp))
            self.assertEqual(sel["downloads-via"], "cellular-out" if cell else "hold-out")
            self.assertEqual(sel["game-patch-via"], "cellular-out" if cell else auth)
            with mock.patch.object(sn, "game_patch_bulk", return_value=True):
                sel = sn.plan_selectors(settings(proton_scope="blocked"), cell, None, "wifi", warp=warp)
                self.assertIn(" gamepatch=bulk", sn.route_sig(settings()))
            self.assertEqual(sel["game-patch-via"], "cellular-out" if cell else "hold-out")

    def test_big_game_downloads_use_only_the_phone_never_warp_or_the_wifi(self):
        self.make_app("AFKJourney.app", ios_genre=6014, inner="AFKJourney.app")
        cfg, meta = self.build(True, False, route_via="warp")
        rules = main_rules(cfg)
        dl = next(i for i, r in enumerate(rules) if r.get("type") == "logical"
                  and any("domain_regex" in x for x in r["rules"]))
        self.assertEqual(rules[dl]["outbound"], "downloads-via")
        self.assertEqual(rules[dl + 1]["rules"][0], {"rule_set": ["game-domains"]})
        self.assertEqual(rules[dl + 1]["outbound"], "downloads-via")
        self.assertEqual(rules[dl + 2], {"rule_set": ["game-apps"], "outbound": "game-via"})
        # Version checks go the game-services way, ahead of the download rules: they must work
        # without the phone.
        self.assertEqual(rules[dl - 1], {"domain": sn.GAME_VERSION_HOSTS, "outbound": "game-via"})
        self.assertIn("hotupdate-hw.sl916.com", sn.GAME_VERSION_HOSTS)
        self.assertNotIn("upres-hw.sl916.com", sn.GAME_VERSION_HOSTS)
        sel = sn.plan_selectors(settings(), False, None, "wifi", warp=True)
        self.assertEqual((sel["game-via"], sel["downloads-via"]), ("warp-out", "hold-out"))
        hosts = rules[dl]["rules"][1]["domain_regex"]
        for host, big in [("igame-cdn-first.farlightgames.com", True), ("oss-resource.farlightgames.com", True),
                          ("hotupdate-hw.sl916.com", True), ("upres-hw.sl916.com", True),
                          ("igame-prod-global-gate-first.farlightgames.com", False),
                          ("confapiv2-global.farlightgames.com", False), ("gamesdk-en.sl916.com", False),
                          ("psp-api.farlightgames.com", False), ("app.farlightgames.com", False)]:
            self.assertEqual(any(re.search(x, host) for x in hosts), big, host)
        store = next(r for r in rules if "osxapps.itunes.apple.com" in r.get("domain_suffix", []))
        self.assertEqual(store["outbound"], "downloads-via")
        outs = {o["tag"]: o for o in cfg["outbounds"]}
        self.assertNotIn("warp-out", outs["downloads-udp-via"]["outbounds"])
        for cell, warp, want in ((True, True, "cellular-out"), (False, True, "hold-out"), (False, False, "hold-out")):
            sel = sn.plan_selectors(settings(route_via="warp"), cell, None, "wifi", warp=warp)
            self.assertEqual(sel["downloads-via"], want, (cell, warp))
            self.assertNotEqual(sel["downloads-udp-via"], "wifi-out")

    def test_game_downloads_fetched_by_macos_downloader_follow_the_game(self):
        # Reverse: 1999 hands its downloads to nsurlsessiond: the game's own domains are learned
        # from its connections, and their download hosts go the downloads' way for any process.
        game = "/private/var/folders/x/X/UUID/d/Wrapper/Reverse1999.app/Reverse1999"
        games = {"Reverse: 1999": r"^.*/Wrapper/Reverse1999\.app/.*"}
        conns = [
            {"id": "a", "metadata": {"processPath": game, "host": "hotupdate-hw.sl916.com"}},
            {"id": "b", "metadata": {"processPath": game, "host": "bluepoch.aihelp.net.in"}},
            {"id": "c", "metadata": {"processPath": game, "host": "graph.facebook.com"}},
            {"id": "d", "metadata": {"processPath": game, "host": "203.0.113.9"}},
            {"id": "e", "metadata": {"processPath": "/usr/libexec/nsurlsessiond", "host": "evil-cdn.example.com"}},
        ]
        db = {}
        self.assertEqual(sorted(sn.learn_game_domains(conns, games, db, 1000.0)), ["aihelp.net.in", "sl916.com"])
        self.assertEqual(sn.learn_game_domains(conns, games, db, 1001.0), [])
        self.assertTrue(sn.is_game_download("upres-hw.sl916.com", db))
        self.assertFalse(sn.is_game_download("hotupdate-hw.sl916.com", db))
        self.assertFalse(sn.is_game_download("account-en.sl916.com", db))
        self.assertFalse(sn.is_game_download("cdn.example.com", db))
        # A shared cloud (AFK Journey's Alibaba storage) is learned as the exact host only.
        oss = [{"id": "f", "metadata": {"processPath": game, "host": "afk-res.oss-accelerate.aliyuncs.com"}}]
        self.assertEqual(sn.learn_game_domains(oss, games, db, 1002.0), ["afk-res.oss-accelerate.aliyuncs.com"])
        self.assertIsNone(sn.game_domain_key("aliyuncs.com"))
        sn._save_json(sn.GAME_DOMAINS_DB, {"aliyuncs.com": {"game": "AFK Journey", "learned": 1}, **db})
        self.assertNotIn("aliyuncs.com", sn.load_game_domains())
        self.assertIn("sl916.com", sn.load_game_domains())
        del db["afk-res.oss-accelerate.aliyuncs.com"]
        # Downloads that started before the domain was learned are restarted once; later ones and
        # ones already on the downloads' way are left alone.
        nsurl = {"processPath": "/usr/libexec/nsurlsessiond", "host": "upres-hw.sl916.com"}
        live = [
            {"id": "old", "start": "1970-01-01T00:16:30+00:00", "chains": ["warp-out", "general-via"], "metadata": nsurl},
            {"id": "new", "start": "1970-01-01T00:17:30+00:00", "chains": ["warp-out", "general-via"], "metadata": nsurl},
            {"id": "ok", "start": "1970-01-01T00:16:30+00:00", "chains": ["cellular-out", "downloads-via"], "metadata": nsurl},
            {"id": "api", "start": "1970-01-01T00:16:30+00:00", "chains": ["warp-out", "general-via"],
             "metadata": {"processPath": "/usr/libexec/nsurlsessiond", "host": "account-en.sl916.com"}},
        ]
        self.assertEqual(sn.misrouted_game_downloads(live, db), ["old"])
        # The learned domains reach sing-box as a rule set, kept out of the DNS game rule.
        sn._save_json(sn.GAME_DOMAINS_DB, db)
        self.make_app("Reverse: 1999.app", ios_genre=6014, inner="Reverse1999.app")
        cfg, _ = self.build(True, False, route_via="warp")
        path = Path(next(r for r in cfg["route"]["rule_set"] if r["tag"] == "game-domains")["path"])
        self.assertEqual(json.loads(path.read_text())["rules"], [{"domain_suffix": ["aihelp.net.in", "sl916.com"]}])
        for r in cfg["dns"]["rules"]:
            self.assertNotIn("game-domains", r.get("rule_set", []))

    def test_no_game_apps_writes_a_rule_that_matches_nothing(self):
        cfg, _ = self.build(False, True)
        path = Path(next(r for r in cfg["route"]["rule_set"] if r["tag"] == "game-apps")["path"])
        self.assertEqual(json.loads(path.read_text())["rules"], [{"domain": ["splitnet-empty.invalid"]}])
        cfg, _ = self.build(False, True, categories={"games": False, "gambling": True, "streaming": True, "torrents": True})
        self.assertNotIn("game-apps", [r["tag"] for r in cfg["route"]["rule_set"]])

    def test_bridgeplay_games_go_online_ahead_of_wifi_exceptions_and_steam(self):
        # Bridgeplay's runners match ahead of wifi_forced so a domain kept on Wi-Fi (login.live.com)
        # never pulls a game onto campus Wi-Fi, while STEAM_DOWNLOAD_DOMAINS comes even earlier so
        # Windows Steam downloads inside Bridgeplay still stay strictly on cellular (steam-via).
        cfg, _ = self.build(False, True, wifi_domain_suffixes=["login.live.com"])
        rules = main_rules(cfg)
        runner = "/Users/x/Library/Application Support/bridgeplay/runners/crossover-winecx-11.17/CrossOver/bin/wineserver"
        launcher = "/Users/x/Library/Application Support/bridgeplay/launchers/4158870/Japanese Rural Life Adventure.app/Contents/MacOS/wine"
        game = next(i for i, r in enumerate(rules) if r.get("process_path_regex") == sn.GAME_ONLINE_APP_PATHS)
        self.assertEqual(rules[game]["outbound"], "game-via")
        self.assertTrue(any(re.match(x, runner) for x in rules[game]["process_path_regex"]))
        self.assertTrue(any(re.match(x, launcher) for x in rules[game]["process_path_regex"]))
        xbox = next(i for i, r in enumerate(rules) if "xboxlive.com" in r.get("domain_suffix", []))
        self.assertEqual(rules[xbox]["outbound"], "game-via")
        wifi = next(i for i, r in enumerate(rules) if "login.live.com" in r.get("domain_suffix", []))
        dl = next(i for i, r in enumerate(rules) if "steamcontent.com" in r.get("domain_suffix", []))
        self.assertLess(dl, game)
        self.assertLess(max(game, xbox), wifi)
        self.assertEqual(self.selected(cfg, "game-via"), "proton-out")
        self.assertEqual(self.selected(self.build(False, False)[0], "game-via"), "hold-out")

    def engine_rules(self, cfg):
        rules = main_rules(cfg)
        doms = next(i for i, r in enumerate(rules) if "unity.com" in r.get("domain_suffix", []))
        apps = next(i for i, r in enumerate(rules) if "Unity Hub" in str(r.get("process_path_regex")))
        return rules, doms, apps

    def test_game_engines_stay_online_without_the_phone(self):
        # Unity and Godot were briefly phone-only with the game stores, which took their docs, Unity
        # Hub's sign-in and Unity's license check offline whenever the phone was unplugged.
        for tag in ("geo-games", "geo-game-downloads"):
            (self.tmp / "rules").mkdir(exist_ok=True)
            (self.tmp / "rules" / f"{tag}.srs").write_bytes(b"x" * 32)
        # Without Proton or the phone they wait (hold-out): never the campus Wi-Fi (2026-12-19).
        for (cell, proton), want in {(True, True): "proton-out", (True, False): "cellular-out",
                                     (False, True): "proton-out", (False, False): "hold-out"}.items():
            cfg, _ = self.build(cell, proton)
            rules, doms, apps = self.engine_rules(cfg)
            for i in (doms, apps):
                self.assertEqual(rules[i]["outbound"], "engines-via")
            self.assertEqual(self.selected(cfg, "engines-via"), want, (cell, proton))
            # Ahead of the game stores and the blocked sites, so a learned Unity site still matches.
            first_games = next(i for i, r in enumerate(rules) if "curated-games" in r.get("rule_set", []))
            first_blocked = next(i for i, r in enumerate(rules) if "curated" in r.get("rule_set", []))
            self.assertLess(max(doms, apps), min(first_games, first_blocked))
        games = json.loads((self.tmp / "rules" / "curated-games.json").read_text())["rules"][0]["domain_suffix"]
        for d in ("unity.com", "unity3d.com", "godotengine.org"):
            self.assertNotIn(d, games)
        game_apps = str(self.game_rule(cfg, "process_path_regex")["process_path_regex"])
        self.assertNotIn("Unity", game_apps)
        self.assertNotIn("Godot", game_apps)

    def test_engine_app_paths(self):
        rx = [re.compile(r) for r in sn.ENGINE_APP_PATHS]
        games = [re.compile(r) for r in sn.CATEGORY_APP_PATHS["games"]]
        for path in ("/Applications/Unity Hub.app/Contents/MacOS/Unity Hub",
                     "/Applications/Unity/Hub/Editor/6000.0.32f1/Unity.app/Contents/MacOS/Unity",
                     "/Users/me/Applications/Godot.app/Contents/MacOS/Godot",
                     "/Applications/Godot_mono.app/Contents/MacOS/Godot"):
            self.assertTrue(any(r.match(path) for r in rx), path)
            self.assertFalse(any(r.match(path) for r in games), path)
        for path in ("/Applications/Safari.app/Contents/MacOS/Safari",
                     "/Applications/Epic Games Launcher.app/Contents/MacOS/EpicGamesLauncher"):
            self.assertFalse(any(r.match(path) for r in rx), path)

    def test_microsoft_download_servers_follow_everyday_traffic(self):
        # The game-downloads list names two Microsoft servers that also update Edge, Office and
        # Windows: they must not go offline with the games when the phone is unplugged.
        for tag in ("geo-games", "geo-game-downloads"):
            (self.tmp / "rules").mkdir(exist_ok=True)
            (self.tmp / "rules" / f"{tag}.srs").write_bytes(b"x" * 32)
        for scope, expected_out in (("blocked", "wifi-out"), ("all", "wifi-out")):
            for cell in (True, False):
                cfg, _ = self.build(cell, False, proton_scope=scope)
                rules = main_rules(cfg)
                i = next(i for i, r in enumerate(rules) if r.get("domain") == sn.NOT_GAME_HOSTS)
                self.assertEqual(rules[i]["outbound"], "general-via")
                self.assertEqual(cfg["route"]["final"], "general-via")
                self.assertEqual(self.selected(cfg, cfg["route"]["final"]), expected_out)
                self.assertLess(i, next(i for i, r in enumerate(rules) if "geo-game-downloads" in r.get("rule_set", [])))
                dns = cfg["dns"]["rules"]
                j = next(j for j, r in enumerate(dns) if r.get("domain") == sn.NOT_GAME_HOSTS)
                self.assertEqual(dns[j]["server"], cfg["dns"]["final"])
                self.assertLess(j, next(j for j, r in enumerate(dns) if "geo-game-downloads" in r.get("rule_set", [])))

    def test_proton_scope_all(self):
        cfg_all, meta_all = self.build(True, True, proton_scope="all")
        cfg_blk, meta_blk = self.build(True, True, proton_scope="blocked")
        self.assertEqual(cfg_all["route"]["final"], "general-via")
        self.assertEqual(cfg_blk["route"]["final"], "general-via")
        self.assertEqual(meta_all["shape"], meta_blk["shape"])  # live switch with zero reload
        self.assertEqual(self.selected(cfg_all, cfg_all["route"]["final"]), "proton-out")
        self.assertEqual(self.selected(cfg_blk, cfg_blk["route"]["final"]), "wifi-out")
        cfg_off, _ = self.build(True, False, proton_scope="all")
        self.assertEqual(self.selected(cfg_off, cfg_off["route"]["final"]), "wifi-out")
        # Captive portal & local DHCP domains stay on Wi-Fi even with proton_scope="all".
        rules = cfg_all["route"]["rules"]
        cap = next(r for r in rules if r.get("domain") == sn.CAPTIVE_DOMAINS)
        self.assertEqual(cap["outbound"], "wifi-out")
        loc = next(r for r in rules if "local" in r.get("domain_suffix", []))
        self.assertEqual(loc["outbound"], "wifi-out")

    def dns_link(self, cfg, rule_key):
        """The outbound a DNS rule's lookups leave on."""
        if rule_key == "steam":
            rule = next(r for r in cfg["dns"]["rules"] if "steamcontent.com" in r.get("domain_suffix", []))
        elif rule_key == "games":
            rule = next(r for r in cfg["dns"]["rules"] if "curated-games" in r.get("rule_set", []))
        elif rule_key == "rule_set":  # the blocked sites
            rule = next(r for r in cfg["dns"]["rules"] if "curated" in r.get("rule_set", []))
        else:
            rule = next(r for r in cfg["dns"]["rules"] if rule_key in r and "server" in r)
        srv = next(x for x in cfg["dns"]["servers"] if x["tag"] == rule["server"])
        return self.selected(cfg, srv["detour"])

    def test_lookups_stay_off_the_busy_phone_link(self):
        # (phone link up, Proton connected) -> (Steam downloads, game services & blocked sites).
        # Steam download lookups stay off the busy phone; game services and blocked sites route
        # through Proton, so their lookups go through Proton too to stay private.
        expect = {
            (True, True): ("wifi-out", "proton-out"),
            (True, False): ("wifi-out", "wifi-out"),
            (False, True): ("wifi-out", "proton-out"),
            (False, False): ("wifi-out", "wifi-out"),
        }
        for (cell, proton), (steam, blocked) in expect.items():
            cfg, _ = self.build(cell, proton)
            self.assertEqual(self.dns_link(cfg, "steam"), steam, (cell, proton))
            self.assertEqual(self.dns_link(cfg, "games"), blocked, (cell, proton))
            self.assertEqual(self.dns_link(cfg, "rule_set"), blocked, (cell, proton))
            self.assertEqual(self.selected(cfg, "dns-via"), "wifi-out", (cell, proton))

    def test_lookups_follow_their_traffic_when_nextdns_is_down_on_wifi(self):
        cfg, _ = sn.build_config(settings(), cell_up=True, proton_dev=None, dns_path="dhcp")
        self.assertEqual(self.dns_link(cfg, "steam"), "cellular-out")
        self.assertEqual(self.dns_link(cfg, "rule_set"), "cellular-out")
        cfg, _ = sn.build_config(settings(), cell_up=True, proton_dev=None, dns_path="cellular")
        self.assertEqual(self.dns_link(cfg, "steam"), "cellular-out")

    def test_dns_optimistic_cache_private_reverse_and_warm_steam_pool(self):
        cfg, _ = self.build(True, True)
        self.assertTrue(cfg["dns"]["optimistic"])
        self.assertGreaterEqual(cfg["dns"]["cache_capacity"], 8192)
        rev = next(r for r in cfg["dns"]["rules"] if "10.in-addr.arpa" in r.get("domain_suffix", []))
        self.assertEqual((rev["action"], rev["rcode"]), ("predefined", "NXDOMAIN"))
        self.assertIn("168.192.in-addr.arpa", rev["domain_suffix"])
        self.assertIn("19.172.in-addr.arpa", rev["domain_suffix"])
        self.assertIn("0.0.192.in-addr.arpa", rev["domain_suffix"])
        # Steam download lookups share the warm "nextdns" HTTP/2 pool normally, and switch to
        # "nextdns-steam" only when Wi-Fi NextDNS is down ("alt"/"dhcp").
        steam_dl_rule = next(r for r in cfg["dns"]["rules"] if "steamcontent.com" in r.get("domain_suffix", []))
        self.assertEqual(steam_dl_rule["server"], "nextdns")
        # Game-service lookups (Steam store/web/cloud, game sites) follow Proton via nextdns-blocked.
        steam_web_rule = next(r for r in cfg["dns"]["rules"] if "steampowered.com" in r.get("domain_suffix", []))
        self.assertEqual(steam_web_rule["server"], "nextdns-blocked")
        cfg_dhcp, _ = sn.build_config(settings(), cell_up=True, proton_dev=None, dns_path="dhcp")
        steam_dhcp = next(r for r in cfg_dhcp["dns"]["rules"] if "steamcontent.com" in r.get("domain_suffix", []))
        self.assertEqual(steam_dhcp["server"], "nextdns-steam")

    def test_tun_gvisor_page_mtu_lean_sniff_and_cellular_udp_fragment(self):
        cfg, _ = self.build(True, True)
        tun = cfg["inbounds"][0]
        self.assertEqual(tun["stack"], "gvisor")
        self.assertEqual(tun["mtu"], 4064)
        cell = next(o for o in cfg["outbounds"] if o["tag"] == "cellular-out")
        self.assertTrue(cell["udp_fragment"])
        sniff = next(r for r in cfg["route"]["rules"] if r.get("action") == "sniff")
        self.assertEqual(sniff, {"action": "sniff", "sniffer": ["http", "tls", "dns", "quic"], "timeout": "100ms"})
        self.assertIn("Steam Helper", sn.DEFAULT_STEAM_PROCESSES)
        cloud_dns = next(r for r in cfg["dns"]["rules"] if r.get("domain_regex") == sn.STEAM_CLOUD_REGEX)
        self.assertEqual(cloud_dns["server"], "nextdns-blocked")

    def test_proton_scope_all_moves_everyday_lookups_too(self):
        cfg, _ = self.build(True, True, proton_scope="all")
        self.assertEqual(self.selected(cfg, "dns-via"), "proton-out")
        cfg, _ = self.build(True, False, proton_scope="all")
        self.assertEqual(self.selected(cfg, "dns-via"), "wifi-out")
        cfg, _ = self.build(True, True, proton_scope="all")
        self.assertEqual(self.dns_link(cfg, "steam"), "proton-out")  # off the phone, inside Proton

    def test_switching_dns_links_leaves_lookups_in_flight_alone(self):
        cfg, _ = self.build(True, True)
        sel = {o["tag"]: o for o in cfg["outbounds"] if o["type"] == "selector"}
        for tag in ("dns-via", "steam-dns-via", "blocked-dns-via"):
            self.assertFalse(sel[tag]["interrupt_exist_connections"], tag)
        for tag in ("steam-via", "blocked-via"):
            self.assertTrue(sel[tag]["interrupt_exist_connections"], tag)

    def test_failed_lookup_lines_are_spotted(self):
        fail = b"+0530 2026-12-07 09:30:01 ERROR [123 5s] dns: exchange failed for x.example. IN A: use of closed network connection\n"
        ok = b"+0530 2026-12-07 09:30:01 INFO [123 5ms] dns: exchanged A x.example. 300 IN A 192.0.2.1\n"
        self.assertTrue(sn.DNS_FAIL_RE.search(ok + fail))
        self.assertFalse(sn.DNS_FAIL_RE.search(ok))

    def test_keep_on_wifi_wins(self):
        cfg, _ = self.build(True, False, wifi_domain_suffixes=["itch.io"])
        rules = cfg["route"]["rules"]
        idx_wifi = next(i for i, r in enumerate(rules) if r.get("domain_suffix") == ["itch.io"])
        idx_sets = next(i for i, r in enumerate(rules) if "rule_set" in r)
        self.assertLess(idx_wifi, idx_sets)
        curated = json.loads((self.tmp / "rules" / "curated-games.json").read_text())
        self.assertNotIn("itch.io", curated["rules"][0]["domain_suffix"])

    def test_disabled_category_is_left_out(self):
        self.build(True, False, categories={"games": True, "gambling": False, "streaming": True, "torrents": True})
        curated = json.loads((self.tmp / "rules" / "curated.json").read_text())
        self.assertNotIn("bet365.com", curated["rules"][0]["domain_suffix"])
        games = json.loads((self.tmp / "rules" / "curated-games.json").read_text())
        self.assertIn("itch.io", games["rules"][0]["domain_suffix"])

    def test_dns_fallback_when_wifi_doh_fails(self):
        cfg, _ = sn.build_config(settings(), cell_up=True, proton_dev=None, dns_path="cellular")
        self.assertEqual(cfg["dns"]["final"], "nextdns")
        self.assertEqual(self.selected(cfg, "dns-via"), "cellular-out")
        cfg, _ = sn.build_config(settings(), cell_up=False, proton_dev=None, dns_path="dhcp")
        self.assertEqual(cfg["dns"]["final"], "wifi-dhcp")

    def test_encrypted_fallback_config(self):
        cfg, meta = sn.build_config(settings(), cell_up=False, proton_dev=None, dns_path="alt")
        self.assertEqual(cfg["dns"]["final"], "fallback-doh")
        srv = next(s for s in cfg["dns"]["servers"] if s["tag"] == "fallback-doh")
        self.assertEqual((srv["type"], srv["server"], srv["server_port"], srv["path"]),
                         ("https", "1.1.1.1", 443, "/dns-query"))
        self.assertEqual(self.selected(cfg, srv["detour"]), "wifi-out")
        cfg, _ = sn.build_config(settings(fallback_dns="quad9"), cell_up=False, proton_dev=None, dns_path="alt")
        self.assertEqual(next(s for s in cfg["dns"]["servers"] if s["tag"] == "fallback-doh")["server"], "9.9.9.9")
        # Its own reload-needing shape, and only in that mode.
        _, wifi = sn.build_config(settings(), cell_up=False, proton_dev=None, dns_path="wifi")
        self.assertNotEqual(meta["shape"], wifi["shape"])
        cfg, _ = sn.build_config(settings(), cell_up=False, proton_dev=None, dns_path="wifi")
        self.assertNotIn("fallback-doh", {s["tag"] for s in cfg["dns"]["servers"]})

    def test_encrypted_fallback_switched_off_uses_the_networks_dns(self):
        cfg, meta = sn.build_config(settings(fallback_dns="off"), cell_up=False, proton_dev=None, dns_path="alt")
        self.assertEqual((cfg["dns"]["final"], meta["dns_path"]), ("wifi-dhcp", "dhcp"))

    def test_lookups_follow_their_traffic_on_the_encrypted_fallback(self):
        # NextDNS over Wi-Fi is what's broken, so Steam's and blocked sites' NextDNS lookups take
        # their own link, as on the network's DNS.
        cfg, _ = sn.build_config(settings(), cell_up=False, proton_dev="utun5", dns_path="alt")
        self.assertEqual(self.dns_link(cfg, "rule_set"), "proton-out")

    def test_no_wifi_dns_server_means_no_guessed_plain_dns(self):
        # Was: no DHCP DNS known -> a made-up 45.90.28.0 on port 53, used for every lookup in "dhcp".
        sn.get_dhcp_dns = lambda dev: []
        cfg, meta = sn.build_config(settings(), cell_up=False, proton_dev=None, dns_path="dhcp")
        self.assertEqual(cfg["dns"]["final"], "nextdns")
        self.assertEqual(meta["dns_path"], "wifi")
        self.assertNotIn("udp", [s["type"] for s in cfg["dns"]["servers"]])
        tags = {s["tag"] for s in cfg["dns"]["servers"]}
        for rule in cfg["dns"]["rules"]:
            self.assertIn(rule.get("server", "nextdns"), tags)

    def test_get_dhcp_dns_returns_nothing_rather_than_a_guess(self):
        empty = mock.Mock(stdout="", returncode=0)
        with mock.patch.object(sn, "run", return_value=empty):
            self.assertEqual(self.saved["get_dhcp_dns"]("en0"), [])  # the real one, not the sandbox's

    @unittest.skipUnless(SING_BOX, "sing-box not installed")
    def test_sing_box_accepts_every_combination(self):
        for cell in (True, False):
            for proton in (True, False):
                cfg, _ = self.build(cell, proton)
                path = self.tmp / f"cfg-{cell}-{proton}.json"
                path.write_text(json.dumps(cfg))
                res = subprocess.run([SING_BOX, "check", "-c", str(path)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f"cell={cell} proton={proton}: {res.stderr}")
        for provider in ("cloudflare", "quad9"):
            cfg, _ = sn.build_config(settings(fallback_dns=provider), cell_up=False, proton_dev=None, dns_path="alt")
            path = self.tmp / f"cfg-alt-{provider}.json"
            path.write_text(json.dumps(cfg))
            res = subprocess.run([SING_BOX, "check", "-c", str(path)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"encrypted fallback {provider}: {res.stderr}")
        sn.get_dhcp_dns = lambda dev: []
        cfg, _ = sn.build_config(settings(), cell_up=False, proton_dev=None, dns_path="dhcp")
        path = self.tmp / "cfg-no-dhcp-dns.json"
        path.write_text(json.dumps(cfg))
        res = subprocess.run([SING_BOX, "check", "-c", str(path)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"no DHCP DNS: {res.stderr}")


class PinnedRoutes(unittest.TestCase):
    """Anthropic's range must leave through Wi-Fi even when a VPN grabs the gateway's address."""

    def fake_route(self, state):
        calls = []

        def run(cmd, timeout=None):
            calls.append(cmd)
            out = ""
            if cmd[:4] == ["/sbin/route", "-n", "get", "-ifscope"]:
                out = "gateway: 192.0.2.1\ninterface: en0\n"
            elif cmd[:3] == ["/sbin/route", "-n", "get"]:
                out = state["get"]
            elif cmd[:3] == ["/sbin/route", "-n", "add"]:
                state["get"] = "destination: 160.79.104.0\ngateway: 192.0.2.1\ninterface: en0\n"
            return subprocess.CompletedProcess(cmd, 0, out, "")

        return run, calls

    def pin(self, state, s=None):
        run, calls = self.fake_route(state)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.multiple(sn, run=run, append_splitnet_log=lambda m: None, RUNTIME_DIR=Path(tmp)):
            sn.pin_wifi_routes({"proton_scope": "blocked"} if s is None else s, "en0")
        return [c for c in calls if c[2] in ("add", "delete")]

    def test_repins_when_route_leaves_through_a_tunnel(self):
        state = {"get": "destination: 160.79.104.0\ngateway: 192.0.2.1\ninterface: utun4\n"}
        changes = self.pin(state)
        self.assertEqual(changes[0][2], "delete")
        self.assertIn("-ifp", changes[1])
        self.assertEqual(changes[1][changes[1].index("-ifp") + 1], "en0")

    def test_leaves_a_good_pin_alone(self):
        state = {"get": "destination: 160.79.104.0\ngateway: 192.0.2.1\ninterface: en0\n"}
        self.assertEqual(self.pin(state), [])


class FakeContentCache:
    """Content Caching and Tethered Caching as the commands behind share_wifi_to_phone and
    unshare_wifi_from_phone see them: a dict for the cache's preferences (`defaults export/write/delete`),
    whether the cache and tethering are on, and what `settings` reports, which is what the running cache
    loaded from the preferences when it was activated or told to reload them. With loads_limits=False the
    cache never takes the limits up (what Apple's docs say happens when LocalSubnetsOnly stays true)."""

    def __init__(self, prefs=None, active=False, tethering=False, loads_limits=True, readable=True, tether_text=None,
                 fw_state=None, fw_blocked=False, fw_ignores_block=False, fw_query_fails=False):
        self.prefs = dict({"Activated": active, "AllowTetheredCaching": True} if prefs is None else prefs)
        self.active, self.tethering, self.loads_limits, self.readable = active, tethering, loads_limits, readable
        # The Application Firewall: fw_state is `--getglobalstate`'s State (None: the command fails),
        # fw_blocked whether AssetCache is blocked in it; fw_ignores_block makes --blockapp do nothing and
        # fw_query_fails makes --getappblocked fail.
        self.fw_state, self.fw_blocked = fw_state, fw_blocked
        self.fw_ignores_block, self.fw_query_fails = fw_ignores_block, fw_query_fails
        self.tether_text = tether_text or ("Tetherator status:\n    Active: true\n    Device Roster: (1)\n"
                                           "        iPhone, serial number X1, location 0x1, paired, bridged, "
                                           "checked in (1 attempts, not pending)\n")
        self.ran = []
        self.loaded = self.effective()

    def effective(self):
        return {"LocalSubnetsOnly": self.prefs.get("LocalSubnetsOnly", True),
                "ListenRangesOnly": self.prefs.get("ListenRangesOnly", False)}

    def reload(self):
        if self.loads_limits:
            self.loaded = self.effective()

    def limit_prefs(self):
        return {k: self.prefs.get(k) for k in sn.CACHE_LIMIT_KEYS}

    def run(self, cmd, **kw):
        self.ran.append(list(cmd))
        done = lambda out="", err="", rc=0: subprocess.CompletedProcess(cmd, rc, out, err)
        if cmd[0] == "/usr/bin/defaults":
            op = cmd[1]
            if op == "export":
                return done(plistlib.dumps(self.prefs).decode(), rc=0 if self.readable else 1)
            if op == "delete":
                self.prefs.pop(cmd[3], None)
            elif op == "write" and cmd[4] == "-bool":
                self.prefs[cmd[3]] = cmd[5] == "true"
            elif op == "write" and cmd[4] == "-array":
                self.prefs[cmd[3]] = [dict(re.findall(r'(\w+)="([^"]*)"', lit)) for lit in cmd[5:]]
            return done()
        if cmd[0] == sn.CACHE_UTIL:
            if cmd[1] == "status":  # these print on stderr
                return done(err=f"Content caching status:\n    Activated: {'true' if self.active else 'false'}\n")
            if cmd[1] == "settings":
                out = "".join(f"    {k}: {'true' if v else 'false'}\n" for k, v in sorted(self.loaded.items()))
                return done(err="Content caching settings:\n    AllowTetheredCaching: true\n" + out)
            if cmd[1] == "activate":
                self.active = True
                self.reload()
            elif cmd[1] == "deactivate":
                self.active = False
            elif cmd[1] == "reloadSettings":
                self.reload()
            return done()
        if cmd[0] == sn.TETHER_UTIL:
            if cmd[1] == "status":
                return done(err=self.tether_text if self.tethering else
                            "Tetherator status:\n    Active: false\n    Device Roster: (none)\n")
            self.tethering = cmd[1] == "enable"
            return done()
        if cmd[0] == sn.FW_UTIL:
            if self.fw_state is None:
                return done(rc=1)
            if cmd[1] == "--getglobalstate":
                label = "enabled" if self.fw_state in (1, 2) else "disabled"
                return done(out=f"Firewall is {label}. (State = {self.fw_state})\n")
            if cmd[1] == "--blockapp":
                self.fw_blocked = self.fw_blocked or not self.fw_ignores_block
                return done()
            if cmd[1] == "--unblockapp":
                self.fw_blocked = False
                return done()
            if cmd[1] == "--getappblocked":
                if self.fw_query_fails:
                    return done(err="socketfilterfw: error\n", rc=1)
                state = "blocked" if self.fw_blocked else "permitted"
                return done(out=f"Incoming connection to {cmd[2]} is {state}.\n")
            return done()
        return done()


class TetherSharing(Sandbox):
    def test_phone_in_internet_sharing_is_reported(self):
        plist = self.tmp / "nat.plist"
        with open(plist, "wb") as f:
            plistlib.dump({"NAT": {"Enabled": 1, "SharingDevices": ["en7", "en8", "bridge0"]}}, f)
        saved = (sn.NAT_PLIST, sn.hardware_ports)
        sn.NAT_PLIST = plist
        sn.hardware_ports = lambda: [("Wi-Fi", "en0"), ("iPhone USB", "en7"), ("USB 10/100/1G/2.5G LAN", "en8"), ("Pixel 8", "en9")]
        try:
            self.assertEqual(sn.tether_conflicts(), ["en7"])
        finally:
            sn.NAT_PLIST, sn.hardware_ports = saved

    TETHER_STATUS = ("Tetherator status:\n    Active: true\n    Standalone: false\n    Device Roster: (2)\n"
                     "        Test iPhone, serial number TESTSERIAL1, location 0x2100000, paired, bridged, checked in "
                     "(4 attempts, not pending)\n"
                     "        iPad, serial number X1, location 0x1100000, paired, not bridged, not checked in "
                     "(0 attempts, not pending)\n"
                     "    Primary Interface: Wi-Fi (en0), 192.0.2.99, 516 Mbps, wireless\n")

    def test_tether_status_reads_stderr(self):
        # AssetCacheTetheratorUtil prints its status on stderr (2026-12-19); stdout is empty.
        res = subprocess.CompletedProcess([], 0, "", self.TETHER_STATUS)
        with mock.patch.object(sn, "run", return_value=res):
            self.assertEqual(sn.tether_status(), {"active": True, "devices": [("Test iPhone", True), ("iPad", False)]})
        off = subprocess.CompletedProcess([], 0, "", "Tetherator status:\n    Active: false\n    Device Roster: (none)\n")
        with mock.patch.object(sn, "run", return_value=off):
            self.assertEqual(sn.tether_status(), {"active": False, "devices": []})

    def test_iphone_cable_ports_come_from_the_io_registry(self):
        # With Personal Hotspot off the phone's NCM port (en10) is hidden from networksetup, but
        # Internet Sharing still offers it; it has to count as a phone port.
        out = ('+-o iPhone@02100000\n  | "kUSBSerialNumberString" = "\xc8\xff"\n'
               '  |   "BSD Name" = "en10"\n  |   "BSD Name" = "anri0"\n').encode("latin-1")
        def fake(cmd, **k):
            return subprocess.CompletedProcess(cmd, 0, out if "iPhone" in cmd else b"", b"")
        with mock.patch.object(sn.subprocess, "run", side_effect=fake), \
                mock.patch.object(sn, "apple_phone_usb_ports", self.saved_apple_ports):
            self.assertEqual(sn.apple_phone_usb_ports(), ["en10"])

    def setUp(self):
        self.saved_apple_ports = sn.apple_phone_usb_ports
        super().setUp()

    OWNER_PREFS = {"Activated": True, "AllowTetheredCaching": True, "LocalSubnetsOnly": True,
                   "PeerLocalSubnetsOnly": True}  # a Content Caching the Mac's owner already runs
    TETHER_RANGES = [{"first": "192.168.234.1", "last": "192.168.234.254", "type": "IPv4"}]

    @contextlib.contextmanager
    def as_root(self, cache, nat=None):
        """share/unshare as root, with the system's files and commands faked. Yields the NAT plist."""
        plist = self.tmp / "nat.plist"
        with open(plist, "wb") as f:
            plistlib.dump({"NAT": nat or {}}, f)
        for left_over in ("content-cache-by-splitnet", "content-cache-limits.json", "content-cache-firewall-by-splitnet"):
            (self.tmp / left_over).unlink(missing_ok=True)
        with mock.patch.multiple(sn, NAT_PLIST=plist, run=cache.run,
                                 CACHE_BY_SPLITNET=self.tmp / "content-cache-by-splitnet",
                                 CACHE_LIMIT_SAVED=self.tmp / "content-cache-limits.json",
                                 CACHE_FW_BY_SPLITNET=self.tmp / "content-cache-firewall-by-splitnet",
                                 hardware_ports=lambda: [("Wi-Fi", "en0"), ("iPhone USB", "en7")],
                                 apple_phone_usb_ports=lambda: ["en10"]), \
                mock.patch.object(sn.os, "geteuid", return_value=0), mock.patch.object(sn.os, "chown"), \
                mock.patch.object(sn.time, "sleep"):
            yield plist

    def share(self, cache, nat):
        with self.as_root(cache, nat) as plist:
            on = sn.share_wifi_to_phone("en0")
            marker = sn.CACHE_BY_SPLITNET.exists()
        with open(plist, "rb") as f:
            return on, plistlib.load(f)["NAT"], marker

    def test_stopped_splitnet_tethers_the_phone_and_takes_it_out_of_internet_sharing(self):
        # 2026-12-19: Internet Sharing can't give the phone the Wi-Fi ("ineligible interface (Hotspot)");
        # Tethered Caching can, but only once Internet Sharing no longer lists the phone's ports.
        cache = FakeContentCache()
        on, nat, marker = self.share(cache, {"Enabled": 1, "SharingDevices": ["en4", "en7", "en10"]})
        self.assertTrue(on)
        self.assertEqual((nat["Enabled"], nat["SharingDevices"]), (1, ["en4"]))  # other ports stay shared
        self.assertIn([sn.CACHE_UTIL, "activate"], cache.ran)
        self.assertIn([sn.TETHER_UTIL, "enable"], cache.ran)
        self.assertTrue(marker)  # SplitNet turned the cache on, so it may turn it off again
        cache = FakeContentCache(self.OWNER_PREFS, active=True)
        on, nat, marker = self.share(cache, {"Enabled": 1, "SharingDevices": ["en10"]})
        self.assertTrue(on)
        self.assertEqual((nat["Enabled"], nat["SharingDevices"]), (0, []))
        self.assertNotIn([sn.CACHE_UTIL, "activate"], cache.ran)
        self.assertIn([sn.CACHE_UTIL, "reloadSettings"], cache.ran)
        self.assertFalse(marker)  # the user's own cache is left on

    def test_content_caching_is_limited_to_the_tethered_subnet_before_tethering_starts(self):
        # Apple: "If LocalSubnetsOnly is true, the system ignores ListenRanges". The default is true, so
        # ListenRangesOnly alone left the cache serving the whole campus Wi-Fi (checked 2026-12-20 against
        # AssetCacheManagerUtil settings: LocalSubnetsOnly true, ListenRangesOnly false). All three are set.
        cache = FakeContentCache(self.OWNER_PREFS, active=True)
        on, _, _ = self.share(cache, {})
        self.assertTrue(on)
        self.assertEqual(cache.limit_prefs(), {"LocalSubnetsOnly": False, "ListenRangesOnly": True,
                                               "ListenRanges": self.TETHER_RANGES})
        self.assertEqual(cache.loaded, {"LocalSubnetsOnly": False, "ListenRangesOnly": True})
        first_write = next(i for i, c in enumerate(cache.ran) if c[:2] == ["/usr/bin/defaults", "write"])
        reload_at = cache.ran.index([sn.CACHE_UTIL, "reloadSettings"])
        enable_at = cache.ran.index([sn.TETHER_UTIL, "enable"])
        self.assertLess(first_write, reload_at)
        self.assertLess(reload_at, enable_at)  # nobody is served before the limit is in force

    def test_an_ignored_limit_keeps_tethering_off_and_leaves_the_cache_as_it_was(self):
        # If the cache doesn't confirm the limit, nothing is tethered: fail closed, and undo everything.
        for prefs, active in ((self.OWNER_PREFS, True), ({"AllowTetheredCaching": True}, False)):
            cache = FakeContentCache(prefs, active=active, loads_limits=False)
            before = cache.limit_prefs()
            on, _, marker = self.share(cache, {})
            self.assertFalse(on)
            self.assertNotIn([sn.TETHER_UTIL, "enable"], cache.ran)
            self.assertEqual(cache.limit_prefs(), before)
            self.assertEqual((cache.active, marker, (self.tmp / "content-cache-limits.json").exists()),
                             (active, False, False))

    def test_unreadable_content_caching_settings_keep_tethering_off(self):
        cache = FakeContentCache(self.OWNER_PREFS, active=True, readable=False)
        on, _, _ = self.share(cache, {})
        self.assertFalse(on)
        self.assertFalse([c for c in cache.ran if c[:2] in (["/usr/bin/defaults", "write"], [sn.TETHER_UTIL, "enable"])])

    def test_start_puts_content_caching_back_as_it_was(self):
        for prefs in (self.OWNER_PREFS,
                      {**self.OWNER_PREFS, "LocalSubnetsOnly": False, "ListenRangesOnly": True,
                       "ListenRanges": [{"first": "192.0.2.1", "last": "192.0.2.9", "type": "IPv4"}]}):
            cache = FakeContentCache(prefs, active=True)
            before = cache.limit_prefs()
            with self.as_root(cache):
                self.assertTrue(sn.share_wifi_to_phone("en0"))
                self.assertNotEqual(cache.limit_prefs(), before)
                self.assertTrue(sn.CACHE_LIMIT_SAVED.exists())
                self.assertTrue(sn.unshare_wifi_from_phone())
            self.assertEqual(cache.limit_prefs(), before)
            self.assertFalse((self.tmp / "content-cache-limits.json").exists())
            self.assertFalse(cache.tethering)
            self.assertTrue(cache.active)  # it was the owner's
            self.assertEqual(cache.loaded, cache.effective())  # the running cache reloaded them
            self.assertNotIn([sn.CACHE_UTIL, "deactivate"], cache.ran)

    def test_a_cache_splitnet_turned_on_is_turned_off_with_its_limits_gone(self):
        cache = FakeContentCache(active=False)
        with self.as_root(cache):
            self.assertTrue(sn.share_wifi_to_phone("en0"))
            self.assertTrue(sn.unshare_wifi_from_phone())
            self.assertFalse(sn.unshare_wifi_from_phone())  # nothing left to undo
        self.assertEqual((cache.active, cache.tethering), (False, False))
        self.assertEqual(cache.limit_prefs(), {k: None for k in sn.CACHE_LIMIT_KEYS})

    def test_sharing_twice_keeps_the_settings_the_owner_had(self):
        # SplitNet crashed or was stopped again before `start`: the second share must not take its own
        # limits for the owner's settings.
        cache = FakeContentCache(self.OWNER_PREFS, active=True)
        with self.as_root(cache):
            sn.share_wifi_to_phone("en0")
            sn.share_wifi_to_phone("en0")
            sn.unshare_wifi_from_phone()
        self.assertEqual(cache.limit_prefs(), {"LocalSubnetsOnly": True, "ListenRangesOnly": None, "ListenRanges": None})

    def test_saved_settings_are_checked_before_root_writes_them_back(self):
        cache = FakeContentCache(self.OWNER_PREFS, active=True)
        hostile = {"LocalSubnetsOnly": True, "ListenRangesOnly": "yes",
                   "ListenRanges": [{"first": '1.1.1.1";x="', "last": "2.2.2.2"}]}
        with self.as_root(cache):
            sn.CACHE_LIMIT_SAVED.write_text(json.dumps(hostile))
            self.assertTrue(sn.restore_content_cache_limits())
            writes = [c for c in cache.ran if c[:2] == ["/usr/bin/defaults", "write"]]
            self.assertEqual(writes, [["/usr/bin/defaults", "write", sn.CACHE_PREFS, "LocalSubnetsOnly", "-bool", "true"]])
            self.assertFalse(sn.CACHE_LIMIT_SAVED.exists())
            cache.ran.clear()
            sn.CACHE_LIMIT_SAVED.write_text("not json")
            self.assertFalse(sn.restore_content_cache_limits())
            self.assertFalse(sn.CACHE_LIMIT_SAVED.exists())  # unreadable: dropped, not retried at every start
            self.assertFalse([c for c in cache.ran if c[:2] == ["/usr/bin/defaults", "write"]])

    def test_only_root_tethers(self):
        with mock.patch.object(sn.os, "geteuid", return_value=501), \
                mock.patch.object(sn, "run", side_effect=AssertionError):
            self.assertFalse(sn.share_wifi_to_phone("en0"))
            self.assertFalse(sn.unshare_wifi_from_phone())
            self.assertFalse(sn.limit_content_cache())
            self.assertFalse(sn.restore_content_cache_limits())
            self.assertFalse(sn.block_content_cache_firewall())
            self.assertFalse(sn.restore_content_cache_firewall())

    def test_reverted_limit_falls_back_to_blocking_assetcache_in_firewall(self):
        # macOS 27.3 reverts LocalSubnetsOnly/ListenRanges on reloadSettings/activate; blocking AssetCache
        # in the enabled Application Firewall keeps campus Wi-Fi off it so Tethered Caching can run.
        cache = FakeContentCache(self.OWNER_PREFS, active=True, loads_limits=False, fw_state=1, fw_blocked=False)
        on, _, _ = self.share(cache, {})
        self.assertTrue(on)
        self.assertTrue(cache.fw_blocked)
        self.assertEqual(cache.limit_prefs(), {"LocalSubnetsOnly": True, "ListenRangesOnly": None, "ListenRanges": None})
        block_at = cache.ran.index([sn.FW_UTIL, "--blockapp", sn.ASSET_CACHE_BIN])
        enable_at = cache.ran.index([sn.TETHER_UTIL, "enable"])
        self.assertLess(block_at, enable_at)

    def test_reverted_limit_with_firewall_off_still_fails_closed(self):
        cache = FakeContentCache({"AllowTetheredCaching": True}, active=False, loads_limits=False, fw_state=0)
        on, _, marker = self.share(cache, {})
        self.assertFalse(on)
        self.assertNotIn([sn.TETHER_UTIL, "enable"], cache.ran)
        self.assertFalse(cache.active)
        self.assertFalse(marker)

    def test_honored_limit_does_not_touch_firewall(self):
        cache = FakeContentCache(self.OWNER_PREFS, active=True, loads_limits=True, fw_state=1)
        with self.as_root(cache):
            self.assertTrue(sn.share_wifi_to_phone("en0"))
            self.assertTrue(sn.unshare_wifi_from_phone())
        self.assertFalse([c for c in cache.ran if c[0] == sn.FW_UTIL])

    FW_ON = "Firewall is enabled. (State = 1)\n"  # as `socketfilterfw --getglobalstate` prints it (macOS 27.3)
    FW_BLOCKED = "Incoming connection to /usr/libexec/AssetCache/AssetCache is blocked.\n"  # --getappblocked

    def firewall_says(self, state_out, app_out, state_rc=0, app_rc=0):
        def fake(cmd, **kw):
            if cmd[1] == "--getglobalstate":
                return subprocess.CompletedProcess(cmd, state_rc, state_out, "")
            return subprocess.CompletedProcess(cmd, app_rc, app_out, "")
        return mock.patch.object(sn, "run", side_effect=fake)

    def test_firewall_regexes_read_the_real_socketfilterfw_output(self):
        permitted = "Incoming connection to /usr/libexec/AssetCache/AssetCache is permitted.\n"
        for state, app, enabled, blocked in (
                (self.FW_ON, self.FW_BLOCKED, True, True),
                ("Firewall is set to block all incoming connections. (State = 2)\n", self.FW_BLOCKED, True, True),
                (self.FW_ON, permitted, True, False),
                (self.FW_ON, permitted.replace("permitted", "not blocked"), True, False),
                (self.FW_ON, "", True, False),
                ("Firewall is disabled. (State = 0)\n", self.FW_BLOCKED, False, False),
                ("", self.FW_BLOCKED, False, False)):
            with self.firewall_says(state, app):
                self.assertEqual((sn.firewall_enabled(), sn.content_cache_firewall_blocked()), (enabled, blocked),
                                 (state, app))

    def test_failing_firewall_commands_count_as_not_blocked(self):
        with self.firewall_says(self.FW_ON, self.FW_BLOCKED, state_rc=1):
            self.assertEqual((sn.firewall_enabled(), sn.content_cache_firewall_blocked()), (False, False))
        with self.firewall_says(self.FW_ON, self.FW_BLOCKED, app_rc=1):
            self.assertEqual((sn.firewall_enabled(), sn.content_cache_firewall_blocked()), (True, False))

    def test_reverted_limit_with_firewall_off_blocks_nothing_and_cleans_up(self):
        cache = FakeContentCache(self.OWNER_PREFS, active=False, loads_limits=False, fw_state=0)
        on, _, marker = self.share(cache, {})
        self.assertFalse(on)
        self.assertEqual((cache.active, marker), (False, False))  # SplitNet's own activation is undone
        self.assertEqual(cache.limit_prefs(), {"LocalSubnetsOnly": True, "ListenRangesOnly": None, "ListenRanges": None})
        self.assertFalse([c for c in cache.ran if c[:1] == [sn.FW_UTIL] and c[1] != "--getglobalstate"])
        self.assertFalse((self.tmp / "content-cache-firewall-by-splitnet").exists())

    def test_reverted_limit_with_a_block_that_does_not_take_keeps_tethering_off(self):
        for cache in (FakeContentCache(self.OWNER_PREFS, active=False, loads_limits=False, fw_state=1,
                                       fw_ignores_block=True),
                      FakeContentCache(self.OWNER_PREFS, active=False, loads_limits=False, fw_state=1,
                                       fw_query_fails=True)):
            on, _, marker = self.share(cache, {})
            self.assertFalse(on)
            self.assertNotIn([sn.TETHER_UTIL, "enable"], cache.ran)
            self.assertEqual((cache.active, marker, cache.fw_blocked), (False, False, False))
            self.assertIn([sn.FW_UTIL, "--unblockapp", sn.ASSET_CACHE_BIN], cache.ran)  # what it tried is undone
            self.assertFalse((self.tmp / "content-cache-firewall-by-splitnet").exists())

    def test_reverted_limit_with_an_unreadable_firewall_keeps_tethering_off(self):
        cache = FakeContentCache(self.OWNER_PREFS, active=True, loads_limits=False, fw_state=None)
        on, _, _ = self.share(cache, {})
        self.assertFalse(on)
        self.assertNotIn([sn.TETHER_UTIL, "enable"], cache.ran)
        self.assertFalse([c for c in cache.ran if c[:2] in ([sn.FW_UTIL, "--blockapp"], [sn.FW_UTIL, "--add"])])

    def test_firewall_block_needs_root(self):
        cache = FakeContentCache(self.OWNER_PREFS, active=True, loads_limits=False, fw_state=1)
        with mock.patch.object(sn, "run", side_effect=cache.run), mock.patch.object(sn.os, "geteuid", return_value=501):
            self.assertFalse(sn.block_content_cache_firewall())
            self.assertFalse(sn.restore_content_cache_firewall())
        self.assertEqual(cache.ran, [])

    def test_start_lets_assetcache_through_the_firewall_again_when_splitnet_blocked_it(self):
        cache = FakeContentCache(self.OWNER_PREFS, active=False, loads_limits=False, fw_state=1)
        with self.as_root(cache):
            self.assertTrue(sn.share_wifi_to_phone("en0"))
            self.assertTrue(cache.fw_blocked and sn.CACHE_FW_BY_SPLITNET.exists())
            self.assertTrue(sn.unshare_wifi_from_phone())
            self.assertFalse(sn.unshare_wifi_from_phone())  # nothing left to undo
            self.assertFalse(sn.CACHE_FW_BY_SPLITNET.exists())
        self.assertEqual((cache.fw_blocked, cache.tethering, cache.active), (False, False, False))
        self.assertEqual(cache.limit_prefs(), {"LocalSubnetsOnly": True, "ListenRangesOnly": None, "ListenRanges": None})

    def test_a_firewall_block_the_owner_made_is_left_alone(self):
        cache = FakeContentCache(self.OWNER_PREFS, active=True, loads_limits=False, fw_state=1, fw_blocked=True)
        with self.as_root(cache):
            self.assertTrue(sn.share_wifi_to_phone("en0"))
            self.assertFalse(sn.CACHE_FW_BY_SPLITNET.exists())
            self.assertTrue(sn.unshare_wifi_from_phone())
        self.assertTrue(cache.fw_blocked)
        self.assertFalse([c for c in cache.ran if c[:1] == [sn.FW_UTIL] and c[1] in ("--add", "--blockapp", "--unblockapp")])

    def test_start_turns_tethering_off_and_the_cache_only_if_splitnet_turned_it_on(self):
        for by_splitnet in (True, False):
            marker = self.tmp / "content-cache-by-splitnet"
            if by_splitnet:
                marker.touch()
            ran = []
            with mock.patch.multiple(sn, CACHE_BY_SPLITNET=marker, CACHE_LIMIT_SAVED=self.tmp / "none.json",
                                     tether_status=lambda: {"active": True, "devices": []},
                                     run=lambda cmd, **k: ran.append(cmd)), \
                    mock.patch.object(sn.os, "geteuid", return_value=0):
                self.assertTrue(sn.unshare_wifi_from_phone())
            self.assertEqual(ran[0], [sn.TETHER_UTIL, "disable"])
            self.assertEqual([sn.CACHE_UTIL, "deactivate"] in ran, by_splitnet)
            self.assertFalse(marker.exists())
        with mock.patch.multiple(sn, tether_status=lambda: {"active": False, "devices": []},
                                 CACHE_LIMIT_SAVED=self.tmp / "none.json",
                                 run=mock.Mock(side_effect=AssertionError)), \
                mock.patch.object(sn.os, "geteuid", return_value=0):
            self.assertFalse(sn.unshare_wifi_from_phone())

    def stop(self, share_on):
        share = mock.Mock(return_value=True)
        out = io.StringIO()
        with mock.patch.multiple(sn, singbox_pid=lambda: 4242, require_sudo=lambda a: None, AS_ROOT=True,
                                 _stop_internal=lambda: True, curl_check=lambda *a, **k: (True, "203.0.113.9"),
                                 load_settings=lambda: settings(share_to_phone_when_stopped=share_on),
                                 share_wifi_to_phone=share, phone_tethered=lambda: True), \
                mock.patch.object(sn.time, "sleep"), contextlib.redirect_stdout(out):
            self.assertEqual(sn.cmd_stop(mock.Mock()), 0)
        return share, out.getvalue()

    def test_stop_shares_the_wifi_to_the_phone_only_when_asked(self):
        share, out = self.stop(True)
        share.assert_called_once_with("en0")
        self.assertIn("phone now gets the Mac's Wi-Fi over the cable", out)
        share, out = self.stop(False)
        share.assert_not_called()
        self.assertNotIn("phone", out)

    def test_stop_when_already_stopped_still_gives_the_phone_the_wifi(self):
        # 2026-12-19 19:18: SplitNet was stopped by the version before this, so `stop` said "already
        # stopped" and the phone never got the Wi-Fi. Now it shares it then, unless it already is.
        def run(already_sharing, share_on=True):
            after = mock.Mock()
            out = io.StringIO()
            with mock.patch.multiple(sn, singbox_pid=lambda: None, active_restore_paths=lambda: [],
                                     watcher_pid=lambda: None, _stop_internal=mock.Mock(side_effect=AssertionError),
                                     AS_ROOT=True, require_sudo=mock.Mock(side_effect=AssertionError),
                                     load_settings=lambda: settings(share_to_phone_when_stopped=share_on),
                                     tether_status=lambda: {"active": already_sharing, "devices": []},
                                     share_after_stop=after), contextlib.redirect_stdout(out):
                self.assertEqual(sn.cmd_stop(mock.Mock()), 0)
            self.assertIn("already stopped", out.getvalue())
            return after.call_count
        self.assertEqual(run(already_sharing=False), 1)
        self.assertEqual(run(already_sharing=True), 0)
        self.assertEqual(run(already_sharing=False, share_on=False), 0)

    def test_stop_ends_a_watcher_that_is_about_to_start_singbox(self):
        # In the gap of a swap (or after a crash) there is no sing-box, but its watcher brings one back.
        for root in (False, True):
            stopped, sudo = mock.Mock(return_value=True), mock.Mock()
            with mock.patch.multiple(sn, singbox_pid=lambda: None, active_restore_paths=lambda: [],
                                     watcher_pid=lambda: 4242, _stop_internal=stopped, AS_ROOT=root, require_sudo=sudo,
                                     append_splitnet_log=lambda m: None, curl_check=lambda *a, **k: (True, "203.0.113.9"),
                                     load_settings=lambda: settings(share_to_phone_when_stopped=False)), \
                    mock.patch.object(sn.time, "sleep"), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(sn.cmd_stop(mock.Mock()), 0)
            stopped.assert_called_once()
            self.assertEqual(sudo.call_count, 0 if root else 1)
            self.assertNotIn("already stopped", out.getvalue())

    def test_start_takes_the_phone_back_and_reawakens_its_link(self):
        # Starting SplitNet pulls the phone out of Internet Sharing (fix_tether_sharing) and turns its
        # service off and on, so the Mac asks the phone's hotspot for an address again.
        class Stop(Exception):
            pass

        def rulesets():
            raise Stop

        bounce = mock.Mock(return_value="iPhone USB")
        unshare = mock.Mock(return_value=True)
        singbox = self.tmp / "sing-box"
        singbox.write_text("")
        meta = {"wifi_dev": "en0", "cell_dev": "en7", "cell_label": "iPhone USB"}
        fakes = {
            "load_settings": lambda: settings(),
            "fix_warp_mode": lambda s: None,
            "wait_for_warp": lambda s: False,
            "write_and_check_config": lambda s, **k: (True, "", meta),
            "iface_info": lambda dev: {"exists": True, "active": dev == "en0",
                                       "ipv4": "192.0.2.5" if dev == "en0" else None, "ipv6": []},
            "has_ifscope_default": lambda dev: False,
            "curl_check": lambda *a, **k: (True, "203.0.113.9"),
            "singbox_pid": lambda: None,
            "dns_capturing_proxies": lambda: [],
            "require_sudo": lambda a: None,
            "HELPER_SINGBOX_PATH": singbox,
            "HELPER_STATE_DIR": self.tmp / "state",
            "secure_state_dir": lambda: None,
            "fix_tether_sharing": lambda: ["en7"],
            "unshare_wifi_from_phone": unshare,
            "bounce_phone_service": bounce,
            "refresh_rulesets": rulesets,
        }
        with mock.patch.multiple(sn, **fakes), mock.patch.object(sn.time, "sleep"), \
                mock.patch.object(sn.os, "geteuid", return_value=0), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(Stop):
                sn.cmd_start(mock.Mock())
        bounce.assert_called_once_with("en7")
        unshare.assert_called_once_with()  # Tethered Caching off, so the phone's hotspot serves the Mac

    def test_phone_port_names(self):
        for name in ("iPhone USB", "SAMSUNG_Android", "Pixel 8", "Bluetooth PAN", "OnePlus 12"):
            self.assertTrue(sn.PHONE_PORT_RE.search(name), name)
        for name in ("Wi-Fi", "USB 10/100/1G/2.5G LAN", "Thunderbolt Bridge"):
            self.assertFalse(sn.PHONE_PORT_RE.search(name), name)


class SharedRules(unittest.TestCase):
    def test_shared_rules_file_is_current(self):
        self.assertEqual(json.loads((ROOT / "shared" / "rules.json").read_text()), sn.export_rules())

    # The Windows and Linux template is tested in tests/test_portable.py.


class SlowCommands(unittest.TestCase):
    def test_timeout_is_a_failed_command(self):
        res = sn.run(["/bin/sleep", "5"], timeout=0.1)
        self.assertEqual((res.returncode, res.stdout), (124, ""))

    def test_slow_nextdns_lookup_uses_the_fallback_addresses(self):
        timeout = subprocess.TimeoutExpired("dig", 3.0)
        sn._nextdns_ips_cache.clear()
        with mock.patch.object(sn.subprocess, "run", side_effect=timeout), \
                mock.patch.object(sn, "connect_ms", return_value=None):
            self.assertEqual(sn.resolve_nextdns_ips(), ["45.90.28.0", "45.90.30.0"])

    def test_nextdns_servers_are_tried_fastest_first(self):
        times = {"192.0.2.1": [50.0, 48.0], "192.0.2.2": [None, None], "192.0.2.3": [30.0, 25.0],
                 "192.0.2.4": [240.0, None]}
        with mock.patch.object(sn, "connect_ms", side_effect=lambda ip, iface=None: times[ip].pop()):
            self.assertEqual(sn.fastest_first(list(times)),
                             ["192.0.2.3", "192.0.2.1", "192.0.2.4", "192.0.2.2"])

    def nextdns_ips(self, times):
        dig = subprocess.CompletedProcess(["dig"], 0, stdout="198.51.100.25\n", stderr="")
        sn._nextdns_ips_cache.clear()
        with mock.patch.object(sn.subprocess, "run", return_value=dig), \
                mock.patch.object(sn, "connect_ms", side_effect=lambda ip, iface=None: times.get(ip)):
            return sn.resolve_nextdns_ips("utun12")

    def test_nextdns_anycast_leads_even_when_a_unicast_pop_is_quicker(self):
        # A Wi-Fi-picked unicast PoP (Mumbai) is a continent away once lookups go through Proton.
        ips = self.nextdns_ips({"198.51.100.25": 20.0, "45.90.28.0": 30.0, "45.90.30.0": 200.0})
        self.assertEqual(ips, ["45.90.28.0", "198.51.100.25", "45.90.30.0"])
        self.assertIn("utun12", sn._nextdns_ips_cache)

    def test_unreachable_nextdns_anycast_does_not_lead(self):
        ips = self.nextdns_ips({"198.51.100.25": 20.0, "45.90.30.0": 200.0})
        self.assertEqual(ips, ["198.51.100.25", "45.90.30.0", "45.90.28.0"])

    def test_stalled_link_puts_anycast_first_and_is_not_cached(self):
        ips = self.nextdns_ips({})
        self.assertEqual(ips[0], "45.90.28.0")
        self.assertNotIn("utun12", sn._nextdns_ips_cache)


class Retries(unittest.TestCase):
    def attempts(self, results, **kw):
        probe = mock.Mock(side_effect=results)
        with mock.patch.object(sn.time, "sleep"):
            return sn.retry_once(probe, **kw), probe.call_count

    def test_success_is_not_retried(self):
        self.assertEqual(self.attempts([(True, "ip", 50)]), ((True, "ip", 50), 1))

    def test_one_timeout_is_forgiven(self):
        self.assertEqual(self.attempts([{"ok": False}, {"ok": True}]), ({"ok": True}, 2))

    def test_two_failures_are_reported(self):
        results = [(False, "first", 1), (False, "second", 1)]
        self.assertEqual(self.attempts(results), ((False, "second", 1), 2))

    def test_bad_steam_status_is_retried(self):
        results = [(True, "503", 1), (True, "200", 1)]
        self.assertEqual(self.attempts(results, passed=sn.steam_passed), ((True, "200", 1), 2))


class BusyLink(unittest.TestCase):
    TIMEOUT = "curl: (28) Connection timed out after 6006 milliseconds"

    def check(self, detail, busy):
        result = {"ok": False, "detail": detail}
        return sn.excused_as_busy(result, busy), result["detail"]

    def test_timeout_on_a_busy_link_is_not_a_warning(self):
        self.assertEqual(self.check(self.TIMEOUT, True), (True, "Link busy, check timed out"))

    def test_timeout_on_an_idle_link_still_warns(self):
        self.assertEqual(self.check(self.TIMEOUT, False), (False, self.TIMEOUT))

    def test_other_errors_warn_even_when_busy(self):
        self.assertEqual(self.check("HTTP 403", True), (False, "HTTP 403"))

    def test_a_cut_handshake_on_a_busy_link_is_not_a_warning(self):
        # 2026-12-07 22:20: Steam filled the phone and NextDNS's handshake over it was cut; the menu
        # bar warned "NextDNS DoH over Cellular failed" although DNS (over Wi-Fi) was fine.
        cut = "curl: (35) LibreSSL SSL_connect: SSL_ERROR_SYSCALL in connection to dns.nextdns.io:443"
        self.assertEqual(self.check(cut, True), (True, "Link busy, check timed out"))
        self.assertEqual(self.check(cut, False), (False, cut))


class RecentLogIssues(unittest.TestCase):
    LINES = [
        "+0530 2026-12-07 17:00:00 INFO [1 2ms] inbound/tun[tun-in]: inbound connection to 192.0.2.1:443",
        "+0530 2026-12-07 17:00:01 ERROR [2 954ms] connection: connection download closed: "
        "close tcp 172.19.0.1:52550->192.0.2.2:443: endpoint not connected",
        "+0530 2026-12-07 17:00:02 ERROR [3 1s] connection: connection upload closed: broken pipe",
        "+0530 2026-12-07 17:00:03 ERROR [4 0ms] connection: open connection to 192.0.2.3:443 using "
        "outbound/direct[cellular-out]: dial tcp 192.0.2.3:443: route ip+net : no such network interface",
        "+0530 2026-12-09 21:15:30 ERROR [7 0ms] connection: open connection to 18.155.33.72:443 using "
        "outbound/direct[hold-out]: dial tcp 18.155.33.72:443: connect: network is unreachable",
        "+0530 2026-12-09 21:20:09 INFO [8 0ms] router: failed to search process: process not found",
        "+0530 2026-12-07 17:00:04 ERROR [5 5.1s] connection: open connection to 192.0.2.4:443 using "
        "outbound/direct[wifi-out]: dial tcp 192.0.2.4:443: i/o timeout",
        "+0530 2026-12-07 17:00:05 ERROR [6 2m7s] connection: report handshake success: operation timed out",
        "[splitnet] 2026-12-07 17:00:06 sing-box failed to start before Clash API ready",
    ]

    def issues(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "splitnet.log"
            log.write_text("\n".join(self.LINES) + "\n")
            with mock.patch.object(sn, "active_log_path", lambda: log):
                return sn.recent_log_issues(10)

    def test_routine_closes_and_a_missing_phone_are_not_listed(self):
        issues = "\n".join(self.issues())
        self.assertNotIn("download closed", issues)
        self.assertNotIn("upload closed", issues)
        self.assertNotIn("no such network interface", issues)
        self.assertNotIn("failed to search process", issues)
        self.assertNotIn("outbound/direct[hold-out]", issues)

    def test_real_failures_are_still_listed(self):
        issues = self.issues()
        self.assertEqual(len(issues), 3, issues)
        self.assertIn("i/o timeout", issues[0])
        self.assertIn("report handshake success", issues[1])
        self.assertIn("sing-box failed to start", issues[2])


class DefaultResolver(unittest.TestCase):
    # Shaped like `scutil --dns` with a VPN that is the primary service: it is printed first, but
    # SplitNet's resolver has the lower order, so it is the one macOS uses.
    SCUTIL = """DNS configuration

resolver #1
  nameserver[0] : 192.0.2.1
  if_index : 46 (utun12)
  flags    : Supplemental, Request A records
  order    : 104600

resolver #2
  nameserver[0] : 172.19.0.1
  flags    : Supplemental, Request A records
  order    : 1000

resolver #3
  domain   : local
  options  : mdns
  order    : 300000

resolver #4
  domain   : example.test
  nameserver[0] : 192.0.2.9
  order    : 1

DNS configuration (for scoped queries)

resolver #1
  nameserver[0] : 192.0.2.7
  order    : 0
"""

    def test_lowest_order_wins_not_print_position(self):
        self.assertEqual(sn.default_dns_server(self.SCUTIL), "172.19.0.1")

    def test_vpn_first_when_it_outranks(self):
        text = self.SCUTIL.replace("order    : 1000", "order    : 105400")
        self.assertEqual(sn.default_dns_server(text), "192.0.2.1")

    def test_empty(self):
        self.assertEqual(sn.default_dns_server(""), "")


class WifiOutage(unittest.TestCase):
    """Wi-Fi losing its address (it dropped, or the Mac slept), then getting one back."""

    def test_fallback_needs_a_link_that_could_answer(self):
        self.assertEqual(sn.dns_fallback(True, True, None), "cellular")
        self.assertEqual(sn.dns_fallback(False, False, "utun5"), "proton")
        self.assertEqual(sn.dns_fallback(True, False, None), "dhcp")
        self.assertEqual(sn.dns_fallback(False, False, None), "wifi")

    def test_encrypted_fallback_comes_before_the_networks_plain_dns(self):
        self.assertEqual(sn.dns_fallback(True, False, None, alt_ok=True), "alt")
        self.assertEqual(sn.dns_fallback(False, False, None, alt_ok=True), "alt")  # no DHCP DNS needed
        self.assertEqual(sn.dns_fallback(True, True, None, alt_ok=True), "cellular")
        self.assertEqual(sn.dns_fallback(True, False, "utun5", alt_ok=True), "proton")

    def test_address_events(self):
        self.assertIsNone(sn.wifi_address_event("10.2.0.5", "10.2.0.5"))
        self.assertEqual(sn.wifi_address_event("10.2.0.5", None), "lost")
        self.assertEqual(sn.wifi_address_event(None, "10.2.0.5"), "back")
        self.assertEqual(sn.wifi_address_event("10.2.0.5", "10.2.9.9"), "changed")

    def run_watcher(self, ips):
        """Runs the watcher loop once per entry in `ips` (Wi-Fi's address on that pass) with every
        side effect faked, and returns (reload calls, dns_path of every config written)."""
        return self.run_passes([{"ip": ip, "nextdns": ip is not None, "alt": False} for ip in ips])

    def run_passes(self, passes, probes=None, config_changed=None, configs=None, shape="S", selected=None,
                   start_sig="cell=- proton=- dns=wifi", logs=None, five_g_only=False, extra_fakes=None):
        """Like run_watcher, but each pass says Wi-Fi's address and whether NextDNS ("nextdns") and
        the encrypted fallback ("alt") answer over Wi-Fi, and optionally whether the Wi-Fi is the
        phone's hotspot ("hotspot"), whether the phone's link is up ("phone") and whether its data
        gets through ("data", default yes), whether a full fetch does ("fetch", default: as "data")
        and what a good one returns ("detail", default an IP). A key stays set until a later pass
        changes it. "net" is what phone_network reports (default None). Fallback probes are appended to `probes`, each written
        config's arguments to `configs`, log lines to `logs`. config_changed, when given, is what each written config reports
        (default: changed); `shape` is the shape it reports. Returns (restarts, dns_path written)."""

        swaps_dir = tempfile.TemporaryDirectory()
        self.addCleanup(swaps_dir.cleanup)
        dns_swaps = Path(swaps_dir.name)

        class Done(BaseException):
            pass

        script = iter(passes)
        state = dict(next(script))

        real_sleep = sn.time.sleep

        def next_pass(seconds):  # every pass of the loop ends in a sleep
            # Patching time.sleep patches it for the whole process: on Linux, subprocess's own wait
            # for the real commands the watcher runs sleeps too, and must not use up a pass.
            caller = sys._getframe(1)
            while caller and caller.f_globals.get("__name__", "").startswith("unittest.mock"):
                caller = caller.f_back
            if caller and caller.f_globals.get("__name__") == "subprocess":
                return real_sleep(seconds)
            try:
                state.update(next(script))
            except StopIteration:
                raise Done()

        def fallback_doh_ok(s, dev):
            if probes is not None:
                probes.append(dev)
            return state["ip"] is not None and state["alt"]

        def iface_info(dev):
            return {"exists": True, "active": True, "ipv4": state["ip"], "ipv6": []}

        meta = {"shape": shape, "selectors": {}, "routes": {"steam": "wifi", "blocked": "wifi"}, "cell_dev": "en7"}
        if config_changed is not None:
            meta["config_changed"] = config_changed
        written = []

        def write_config(settings_, **kw):
            written.append(kw["dns_path"])
            if configs is not None:
                configs.append(kw)
            return True, "OK", meta

        def apply_selectors(sel, port=9090):
            if selected is not None:
                selected.append(sel)
            return True

        restarts, swaps = mock.Mock(), mock.Mock(return_value=True)
        fakes = {
            "read_mode": lambda: {"sig": start_sig, "shape": "S", "dns": "wifi"},
            "load_settings": lambda: settings(learn_blocked=False, steam_5g_only=five_g_only),
            "detect_interfaces": lambda s: ("en0", "en7", "iPhone USB"),
            "cell_link_up": lambda dev: bool(state.get("phone")),
            "tcp_connects": lambda dev, *a, **k: state.get("data", True),
            "phone_internet": lambda dev, *a, **k: ((True, state.get("detail", "203.0.113.9"))
                                                    if state.get("fetch", state.get("data", True))
                                                    else (False, "curl: (28) Operation timed out")),
            "detect_proton": lambda: None,
            # "warp": WARP's proxy answers; "warp_data": a request through it gets out (default yes);
            # "warp_fix": what fix_warp_mode reports on that pass only.
            "detect_warp": lambda s=None: bool(state.get("warp")),
            "warp_through": lambda port, timeout=6.0: ((True, "104.28.220.169") if state.get("warp_data", True)
                                                       else (False, "curl: (97) Can't complete SOCKS5 connection")),
            "fix_warp_mode": lambda s: state.pop("warp_fix", None),
            # "p_ms"/"w_ms": how long Proton / WARP take to open a connection (None: it fails).
            "connect_ms": lambda ip, iface=None, port=443: state.get("p_ms", 60.0),
            "warp_connect_ms": lambda port, ip, dport=443, timeout=2.0: (state.get("w_ms", 50.0)
                                                                          if state.get("warp") else None),
            "write_speed": lambda data: None,
            "iface_info": iface_info,
            "pid_alive": lambda pid: True,
            "rotate_log_if_big": lambda: None,
            "fix_tether_sharing": lambda: [],
            "phone_network": lambda window="1h": state.get("net"),
            "pin_wifi_routes": lambda s, d: None,
            "clash_get": lambda *a, **k: {"version": "1.14"},
            "dns_through_tunnel_ok": lambda: state["ip"] is not None,
            "wifi_doh_ok": lambda s, d: state["ip"] is not None and state["nextdns"],
            "fallback_doh_ok": fallback_doh_ok,
            "get_dhcp_dns": lambda dev: ["10.0.58.108"],
            "write_and_check_config": write_config,
            "apply_selectors": apply_selectors,
            "supervise_restart": restarts,
            "read_pid": lambda path: os.getpid(),  # this watcher is the one on file
            "DNS_SWAP_PATH": dns_swaps / "dns-swap.json",
            "swap_in_new": swaps,  # the real one runs `splitnet restart`
            "wifi_is_phone": lambda dev, ipv4=None: bool(state.get("hotspot")),
            "write_mode": lambda m: None,
            "refresh_resolver": lambda: True,
            "append_splitnet_log": lambda m: logs.append(m) if logs is not None else None,
            "LogTail": lambda: mock.Mock(read=lambda: b""),
            "ResolverWatch": lambda: mock.Mock(stuck=lambda: False),
            # Never the real ones: a thread and probes that would reach the live SplitNet.
            "GamePatchGuard": lambda port: mock.Mock(),
            "GameAuthWatch": lambda: mock.Mock(),
            # A pass's "feed" is what the live log reader reports on that pass only.
            "PhoneNetFeed": lambda: mock.Mock(poll=lambda: state.pop("feed", None), close=lambda: None),
        }
        if extra_fakes:
            fakes.update(extra_fakes)
        ends = (fakes["supervise_restart"], fakes["swap_in_new"])
        with mock.patch.multiple(sn, **fakes), mock.patch.object(sn.time, "sleep", side_effect=next_pass), \
                mock.patch.object(sn.signal, "signal"):
            try:
                sn.cmd_cell_watch(mock.Mock(pid=1234))
            except Done:
                pass
            else:  # the watcher only ends by handing over to a restarted SplitNet
                self.assertGreaterEqual(sum(m.call_count for m in ends), 1)
        return sum(m.call_count for m in ends), written

    def test_the_download_guard_hears_the_phone_is_gone_before_routes_are_picked(self):
        order = []
        guard = mock.Mock(set_phone=lambda up: order.append(("phone", up)))
        base = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True}

        def write(settings_, **kw):
            order.append(("config", kw["cell_up"]))
            return True, "OK", {"shape": "S", "selectors": {}, "routes": {"steam": "wifi", "blocked": "wifi"}}
        self.run_passes([base] * 3 + [dict(base, phone=False)] * 3, start_sig="cell=en7 proton=- dns=wifi",
                        extra_fakes={"GamePatchGuard": lambda port: guard, "write_and_check_config": write})
        self.assertLess(order.index(("phone", False)), order.index(("config", False)), order)

    def test_the_download_guard_is_not_told_of_a_phone_link_that_hasnt_passed_its_check(self):
        events = []
        guard = mock.Mock(set_phone=lambda up: events.append(("phone", up)))
        base = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True}

        def write(settings_, **kw):
            events.append(("config", kw["cell_up"]))
            return True, "OK", {"shape": "S", "selectors": {}, "routes": {"steam": "wifi", "blocked": "wifi"}}
        fakes = {"GamePatchGuard": lambda port: guard, "write_and_check_config": write}
        # Plugged in with dead data: saying "phone" here would end a hold on a download, for nothing.
        self.run_passes([dict(base, data=False, fetch=False)] * 4, extra_fakes=fakes)
        self.assertNotIn(("phone", True), events)
        self.assertIn(("config", False), events)
        events.clear()
        self.run_passes([base] * 4, extra_fakes=fakes)  # one that works, once the routes use it
        self.assertLess(events.index(("config", True)), events.index(("phone", True)), events)

    def moved_to_new_interfaces(self, passes=8, **fakes):
        """A watcher whose links move onto new interfaces; returns (selectors applied, restart mocks)."""
        base = {"ip": self.IP, "nextdns": True, "alt": False}
        full, swap, selected = mock.Mock(), mock.Mock(return_value=True), []
        extra = {"supervise_restart": full, "swap_in_new": swap, **fakes}
        self.run_passes([base] * 3 + [dict(base, hotspot=True)] * passes, shape="new interfaces",
                        selected=selected, extra_fakes=extra)
        return selected, full, extra["swap_in_new"]

    def test_a_healthy_singbox_takes_the_new_routes_and_routes_until_the_new_one_is_ready(self):
        order = []
        swap = mock.Mock(side_effect=lambda why: order.append("swap") or True)
        _, full, _ = self.moved_to_new_interfaces(
            swap_in_new=swap, apply_selectors=lambda sel, port=9090: order.append("selectors") or True)
        self.assertEqual(order, ["selectors", "swap"])
        full.assert_not_called()  # nothing was stopped first

    def test_a_failed_swap_leaves_the_old_one_routing_and_is_tried_again(self):
        selected, full, swap = self.moved_to_new_interfaces(
            swap_in_new=mock.Mock(side_effect=[False, False, True]), SWAP_RETRY=0.0)
        self.assertEqual(swap.call_count, 3)
        self.assertEqual(len(selected), 3)  # kept in step with the links between tries
        full.assert_not_called()
        _, full, swap = self.moved_to_new_interfaces(swap_in_new=mock.Mock(return_value=False))
        self.assertEqual(swap.call_count, 1)  # not on every pass
        full.assert_not_called()

    def test_a_dead_or_hung_singbox_is_stopped_and_started(self):
        _, full, swap = self.moved_to_new_interfaces(clash_get=lambda *a, **k: None)  # hung
        swap.assert_not_called()
        full.assert_called_once()
        alive = [True]  # the swap stopped the old one, then the new one failed to launch
        _, full, swap = self.moved_to_new_interfaces(
            swap_in_new=mock.Mock(side_effect=lambda why: alive.clear() or False),
            pid_alive=lambda pid: bool(alive))
        full.assert_called_once()

    def test_one_missed_answer_is_not_a_hang(self):
        answers = iter([None, None])
        _, full, swap = self.moved_to_new_interfaces(
            clash_get=lambda *a, **k: next(answers, {"version": "1.14"}))
        full.assert_not_called()
        swap.assert_called_once()

    def test_broken_dns_is_replaced_while_the_old_one_routes(self):
        base = {"ip": self.IP, "nextdns": True, "alt": False}
        full, swap = mock.Mock(), mock.Mock(return_value=True)
        self.run_passes([base] * 40, extra_fakes={
            "dns_through_tunnel_ok": lambda: False, "supervise_restart": full, "swap_in_new": swap})
        swap.assert_called_once_with(sn.DNS_BROKEN)
        full.assert_not_called()

    def test_a_dns_swap_that_replaced_nothing_does_not_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dns-swap.json"
            swap = mock.Mock(side_effect=lambda why: self.assertTrue(path.exists()))  # (and returns None: it failed)
            self.run_passes([{"ip": self.IP, "nextdns": True, "alt": False}] * 40, extra_fakes={
                "dns_through_tunnel_ok": lambda: False, "supervise_restart": mock.Mock(),
                "swap_in_new": swap, "DNS_SWAP_PATH": path})
            swap.assert_called()
            self.assertFalse(path.exists())

    def test_dns_a_new_splitnet_did_not_cure_is_not_a_reason_again_at_once(self):
        # Every swap brings a new watcher, so what the last one did is read from a file.
        base = {"ip": self.IP, "nextdns": True, "alt": False}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dns-swap.json"
            swaps = []
            for ago in (None, 60, sn.DNS_SWAP_EVERY + 60, -3600):  # never, just now, long ago, a clock set back
                path.unlink(missing_ok=True)
                if ago is not None:
                    path.write_text(json.dumps({"at": sn.time.time() - ago}))
                swap = mock.Mock(return_value=True)
                self.run_passes([base] * 40, extra_fakes={
                    "dns_through_tunnel_ok": lambda: False, "supervise_restart": mock.Mock(),
                    "swap_in_new": swap, "DNS_SWAP_PATH": path})
                swaps.append(swap.call_count)
                self.assertLess(abs(sn.time.time() - json.loads(path.read_text())["at"]), 120)
        self.assertEqual(swaps, [1, 0, 1, 1])

    def test_dns_that_comes_back_ends_the_wait_for_a_new_singbox(self):
        base = {"ip": self.IP, "nextdns": True, "alt": False}
        full, swap = mock.Mock(), mock.Mock(return_value=False)
        lookups = iter([False] * 3)
        self.run_passes([base] * 60, extra_fakes={
            "dns_through_tunnel_ok": lambda: next(lookups, True), "supervise_restart": full,
            "swap_in_new": swap, "SWAP_RETRY": 0.0})
        self.assertLessEqual(swap.call_count, 11)  # only until the next lookup, ten passes later
        full.assert_not_called()

    def test_stop_during_a_swap_is_not_undone(self):
        # The new sing-box and its watcher were up and `stop` ended both while the swap still checked them:
        # no sing-box, and the old watcher isn't the one on file.
        for on_file in (None, 999999):
            alive = [True]
            _, full, swap = self.moved_to_new_interfaces(
                swap_in_new=mock.Mock(side_effect=lambda why: alive.clear() or False),
                pid_alive=lambda pid: bool(alive), read_pid=lambda path: on_file)
            swap.assert_called_once()
            full.assert_not_called()

    def test_game_domain_learning_uses_the_configured_api_port(self):
        ports = []
        base = {"ip": self.IP, "nextdns": True, "alt": False}
        self.run_passes([base] * 2, extra_fakes={
            "load_settings": lambda: {**settings(learn_blocked=False), "clash_api_port": 9191},
            "find_game_apps": lambda: {"Game": "^game$"}, "write_game_apps_ruleset": lambda path, games: False,
            "load_game_domains": lambda: {}, "write_source_ruleset": lambda path, names: None,
            "learn_game_domains": lambda *a: [], "misrouted_game_downloads": lambda conns, db: ["c1"],
            "clash_get": lambda path, port=9090, **k: ports.append(("get", port)) or {"connections": []},
            "clash_close": lambda cid, port=9090: ports.append(("close", port)) or True,
        })
        self.assertIn(("close", 9191), ports)
        self.assertEqual({port for _, port in ports}, {9191}, ports)

    def test_joining_the_phones_hotspot_switches_steam_live(self):
        configs, selected = [], []
        passes = [{"ip": self.IP, "nextdns": True, "alt": False}] * 3 + \
                 [{"ip": "172.20.10.3", "nextdns": True, "alt": False, "hotspot": True}] * 8
        restarts, _ = self.run_passes(passes, configs=configs, config_changed=False, selected=selected)
        self.assertEqual(restarts, 0)
        self.assertEqual([c["wifi_phone"] for c in configs], [True])
        self.assertEqual(len(selected), 1)  # switched live, not reloaded

    def test_phone_data_dropping_is_noticed_and_its_return_too(self):
        # 2026-12-07 17:49: the phone stayed plugged in but its mobile data died for minutes. The
        # watcher now notices (blocked sites and engines leave it, live; Steam waits on it) and
        # notices the data coming back. One failed check is not enough.
        configs, selected, logs = [], [], []
        phone = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "data": True}
        passes = ([phone] * 6 + [dict(phone, data=False)] * 4 + [phone] * 2  # one bad check
                  + [dict(phone, data=False)] * 14 + [phone] * 16)
        restarts, _ = self.run_passes(passes, configs=configs, config_changed=False, selected=selected,
                                      start_sig="cell=en7 proton=- dns=wifi", logs=logs)
        self.assertEqual(restarts, 0)
        self.assertEqual([(c["cell_up"], c["phone_no_data"]) for c in configs], [(False, True), (True, False)])
        self.assertEqual(len(selected), 2)  # both switched live
        self.assertTrue(any("mobile data isn't getting through" in m for m in logs), logs)
        self.assertTrue(any("getting through again" in m for m in logs), logs)

    def test_the_phone_is_used_again_within_a_few_passes_of_its_data_returning(self):
        # 2026-12-08: 17 drops in a day, and after each one Steam got the phone back only ~30 s
        # after its data had (one check every 5 passes, two good ones needed).
        configs, logs = [], []
        dead = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "data": False}
        passes = [dead] * 3 + [dict(dead, data=True)] * 3
        self.run_passes(passes, configs=configs, config_changed=False, selected=[],
                        start_sig="cell=- proton=- dns=wifi phone=nodata", logs=logs)
        self.assertTrue(any("getting through again" in m for m in logs), logs)

    def test_a_failed_check_before_switching_back_is_logged(self):
        # 2026-12-07 18:14-18:15: two good connects logged "getting through again", the full check
        # before switching back failed and silently marked the phone dead again, and the next two
        # good connects logged "getting through again" a second time with nothing in between.
        configs, logs = [], []
        dead = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "data": False}
        back = dict(dead, data=True, fetch=False)
        passes = [dead] * 4 + [back] * 12 + [dict(back, fetch=True)] * 40  # each pass updates the last
        self.run_passes(passes, configs=configs, config_changed=False, selected=[],
                        start_sig="cell=- proton=- dns=wifi phone=nodata", logs=logs)
        events = ["back" if "getting through again" in m else "dead" for m in logs if "mobile data" in m]
        self.assertIn(["back", "dead", "back"], [events[i:i + 3] for i in range(len(events))], events)
        self.assertNotIn(["back", "back"], [events[i:i + 2] for i in range(len(events))], events)
        failed = [m for m in logs if "isn't getting through" in m]
        self.assertTrue(failed[-1].endswith("(the full check: operation timed out)"), failed)
        self.assertEqual([(c["cell_up"], c["phone_no_data"]) for c in configs], [(True, False)])

    def test_the_phones_network_changes_are_logged(self):
        # 2026-12-07: the phone's data stalled on 5G and its USB link restarted on switches to it.
        # The watcher reads the phone's network about once a minute and logs each change only.
        logs = []
        lte = {"type": "LTE", "signal": 2, "at": "18:43:55"}
        five_g = {"type": "5G", "signal": 1, "at": "18:44:26"}
        on = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True}
        passes = [dict(on, net=lte)] * 45 + [dict(on, net=five_g)] * 45
        self.run_passes(passes, config_changed=False, selected=[], start_sig="cell=en7 proton=- dns=wifi",
                        logs=logs)
        nets = [m for m in logs if m.startswith("Phone network")]
        self.assertEqual(nets, ["Phone network: ? -> LTE (signal 2/4, at 18:43:55)",
                                "Phone network: LTE -> 5G (signal 1/4, at 18:44:26)"])

    def test_steam_only_on_5g_holds_the_phone_back_on_lte(self):
        # The toggle: on LTE the phone counts as gone (Steam waits, live), on 5G it's back.
        configs, selected, logs = [], [], []
        lte = {"type": "LTE", "signal": 2, "at": "00:33:10"}
        five_g = {"type": "5G", "signal": 2, "at": "00:35:40"}
        on = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True}
        passes = [dict(on, net=lte)] * 20 + [dict(on, net=five_g)] * 20
        restarts, _ = self.run_passes(passes, configs=configs, config_changed=False, selected=selected,
                                      start_sig="cell=en7 proton=- dns=wifi", logs=logs, five_g_only=True)
        self.assertEqual(restarts, 0)
        self.assertEqual([(c["cell_up"], c["phone_not_5g"]) for c in configs], [(False, True), (True, False)])
        self.assertEqual([c["cell_alive"] for c in configs], [True, True])
        self.assertEqual(len(selected), 2)  # both switched live
        self.assertIn("Steam only on 5G: the phone is on LTE; Steam waits for 5G", logs)
        self.assertIn("Steam only on 5G: the phone is on 5G; Steam may use it again", logs)

    def test_steam_only_on_5g_acts_on_the_pass_the_phone_reports_lte(self):
        # 2026-12-07/08: polling noticed a switch a median 9 s late (up to 6 min), all of it LTE data.
        configs, logs = [], []
        lte = {"type": "LTE", "signal": 2, "at": "19:02:42"}
        on = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True,
              "net": {"type": "5G", "signal": 3, "at": "19:01:03"}}
        passes = [on] * 3 + [dict(on, net=lte, feed=lte)] + [{}]
        self.run_passes(passes, configs=configs, config_changed=False, selected=[],
                        start_sig="cell=en7 proton=- dns=wifi", logs=logs, five_g_only=True)
        self.assertEqual([(c["cell_up"], c["phone_not_5g"]) for c in configs], [(False, True)])
        self.assertIn("Phone network: 5G -> LTE (signal 2/4, at 19:02:42)", logs)

    def test_proton_auth_drops_cellular_immediately_when_phone_unplugged_on_lte(self):
        configs = []
        lte = {"type": "LTE", "signal": 2, "at": "19:02:42"}
        on = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "net": lte}
        # Pass 1: drops to LTE -> cell_up=False, cell_alive=True. Pass 2: unplugged -> immediate switch, cell_alive=False.
        passes = [dict(on, feed=lte), dict(on, phone=False), {}]
        self.run_passes(passes, configs=configs, config_changed=False, selected=[],
                        start_sig="cell=en7 proton=- dns=wifi", five_g_only=True)
        self.assertEqual(
            [(c["cell_up"], c["phone_not_5g"], c["cell_alive"]) for c in configs],
            [(False, True, True), (False, False, False)],
        )

    def test_proton_auth_drops_cellular_when_mobile_data_dies_on_lte(self):
        # On LTE (phone=not5g auth=en7), periodic health checks still run so dead mobile data moves
        # proton-auth-via off cellular-out instead of hanging indefinitely.
        configs, logs = [], []
        lte = {"type": "LTE", "signal": 2, "at": "19:02:42"}
        on = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "data": True, "net": lte}
        passes = [dict(on, feed=lte)] + [dict(on, data=False)] * 10 + [{}]
        self.run_passes(passes, configs=configs, config_changed=False, selected=[],
                        start_sig="cell=en7 proton=- dns=wifi", logs=logs, five_g_only=True)
        self.assertEqual(
            [(c["cell_up"], c["phone_not_5g"], c["phone_no_data"], c["cell_alive"]) for c in configs],
            [(False, True, False, True), (False, False, True, False)],
        )
        self.assertTrue(any("mobile data isn't getting through" in m for m in logs), logs)
        self.assertFalse(any("Steam may use it again" in m for m in logs), logs)

    def test_plugging_in_dead_phone_on_lte_does_not_mark_cell_alive(self):
        configs, logs = [], []
        lte = {"type": "LTE", "signal": 2, "at": "19:02:42"}
        dead_lte = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "data": True, "fetch": False, "net": lte}
        passes = [dict(dead_lte, feed=lte), dead_lte, dead_lte, {}]
        self.run_passes(passes, configs=configs, config_changed=False, selected=[],
                        start_sig="cell=- proton=- dns=wifi", logs=logs, five_g_only=True)
        self.assertEqual(
            [(c["cell_up"], c["phone_no_data"], c["cell_alive"]) for c in configs],
            [(False, True, False)],
        )

    def test_unplugging_usb_while_on_lte_wifi_hotspot_switches_immediately(self):
        configs = []
        lte = {"type": "LTE", "signal": 2, "at": "19:02:42"}
        both = {"ip": "172.20.10.2", "nextdns": True, "alt": False, "phone": True, "hotspot": True, "net": lte}
        # Pass 1: drops to LTE with USB + hotspot -> auth=en7, cell_alive=True, wifi_phone_alive=True.
        # Pass 2: USB unplugged while still on hotspot LTE -> auth=en7 gone, immediate switch to cell_alive=False.
        passes = [dict(both, feed=lte), dict(both, phone=False), {}]
        self.run_passes(passes, configs=configs, config_changed=False, selected=[],
                        start_sig="cell=en7 proton=- dns=wifi wifi=phone", five_g_only=True)
        self.assertEqual(
            [(c["cell_up"], c["phone_not_5g"], c["cell_alive"], c["wifi_phone_alive"]) for c in configs],
            [(False, True, True, True), (False, True, False, True)],
        )

    def test_interface_change_on_lte_triggers_shape_restart(self):
        lte = {"type": "LTE", "signal": 2, "at": "19:02:42"}
        dev_box = ["en7"]
        on = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "net": lte}
        passes = [dict(on, feed=lte), on, on, on]
        call_n = [0]

        def detect(s):
            call_n[0] += 1
            if call_n[0] >= 2:
                dev_box[0] = "en9"
            return ("en0", dev_box[0], "Phone")

        def write_cfg(s, **kw):
            return True, "OK", {
                "shape": "S" if dev_box[0] == "en7" else "S-en9",
                "selectors": {}, "routes": {"steam": "none", "blocked": "wifi"}, "cell_dev": dev_box[0],
            }

        restarts, _ = self.run_passes(
            passes, config_changed=False, selected=[],
            start_sig="cell=en7 proton=- dns=wifi", five_g_only=True,
            extra_fakes={"detect_interfaces": detect, "write_and_check_config": write_cfg},
        )
        self.assertEqual(restarts, 1)

    def test_returning_to_5g_from_lte_spares_live_proton_auth_sockets(self):
        closed_calls = []
        lte = {"type": "LTE", "signal": 2, "at": "19:02:42"}
        five_g = {"type": "5G", "signal": 3, "at": "19:03:00"}
        on = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "net": lte}
        passes = [dict(on, feed=lte), dict(on, net=five_g, feed=five_g), {}]

        def fake_close(port=9090, ids=None, exclude_chains=()):
            closed_calls.append(exclude_chains)
            return 0

        with mock.patch.object(sn, "close_phone_connections", side_effect=fake_close):
            self.run_passes(passes, config_changed=False, selected=[],
                            start_sig="cell=en7 proton=- dns=wifi", five_g_only=True)
        self.assertEqual(closed_calls, [("proton-auth-via",)])

        # Verify close_phone_connections actually filters exclude_chains.
        conns = [
            {"id": "steam1", "chains": ["cellular-out", "steam-via"]},
            {"id": "auth1", "chains": ["cellular-out", "proton-auth-via"]},
        ]
        closed_ids = []
        with mock.patch.object(sn, "phone_connections", return_value=conns), \
                mock.patch.object(sn, "clash_close", side_effect=lambda cid, port=9090: closed_ids.append(cid) or True):
            self.assertEqual(sn.close_phone_connections(exclude_chains=("proton-auth-via",)), 1)
        self.assertEqual(closed_ids, ["steam1"])

    def test_returning_to_5g_switches_immediately_without_extra_pass(self):
        configs, logs = [], []
        lte = {"type": "LTE", "signal": 2, "at": "19:02:42"}
        five_g = {"type": "5G", "signal": 3, "at": "19:03:00"}
        on = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "net": lte}
        # Pass 1: LTE reported (switches to hold-out). Pass 2: 5G reported live (switches back on that same pass).
        passes = [dict(on, feed=lte), dict(on, net=five_g, feed=five_g), {}]
        self.run_passes(passes, configs=configs, config_changed=False, selected=[],
                        start_sig="cell=en7 proton=- dns=wifi", logs=logs, five_g_only=True)
        self.assertEqual([(c["cell_up"], c["phone_not_5g"]) for c in configs], [(False, True), (True, False)])

    def test_active_download_rx_skips_tcp_connects_probe(self):
        # Sustained incoming bytes on en7 already prove mobile data is alive: skip tcp_connects so
        # we don't contend with Steam or false-trip PHONE_NO_DATA under 5G bufferbloat.
        probed = []
        # Checked on tick % 5 == 3 (ticks 3, 8, 13, 18):
        # tick 3: baseline -> probes with http_check=True
        # tick 8: +10 MB rx -> skips tcp_connects completely
        # tick 13: 0 rx, +10 MB tx -> probes with http_check=False (upload only still verifies rx path)
        # tick 18: 0 rx, 0 tx -> idle -> probes with http_check=True
        samples = iter([
            {"en7": (0, 0)},
            {"en7": (10_000_000, 100_000)},
            {"en7": (10_000_000, 10_100_000)},
            {"en7": (10_000_000, 10_100_000)},
        ])
        now_box = [0.0]

        def fake_monotonic():
            now_box[0] += 3.0
            return now_box[0]

        def fake_tcp(dev, *a, **kw):
            probed.append(kw.get("http_check"))
            return True

        phone = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "data": True}
        with mock.patch.object(sn.time, "monotonic", side_effect=fake_monotonic):
            self.run_passes(
                [phone] * 20, config_changed=False, selected=[],
                start_sig="cell=en7 proton=- dns=wifi",
                extra_fakes={
                    "net_bytes": lambda: next(samples, {"en7": (10_000_000, 10_100_000)}),
                    "tcp_connects": fake_tcp,
                    "phone_connections": lambda port=9090: [],
                },
            )
        self.assertEqual(probed, [True, False, True])

    def test_proton_scope_toggle_switches_live_without_reload(self):
        # Toggling `splitnet set general proton|wifi` (proton_scope) must be picked up immediately
        # by cmd_cell_watch and applied live via general-via/dns-via without restarting sing-box.
        scope_box = ["blocked"]
        applied_sels = []
        base = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True}

        def fake_load():
            return settings(learn_blocked=False, proton_scope=scope_box[0])

        def fake_write(s, **kw):
            sel = sn.plan_selectors(s, kw["cell_up"], kw["proton_dev"], kw["dns_path"],
                                    wifi_phone=kw["wifi_phone"], phone_not_5g=kw["phone_not_5g"],
                                    cell_alive=kw["cell_alive"], wifi_phone_alive=kw["wifi_phone_alive"])
            routes = sn.plan_routes(kw["cell_up"], kw["proton_dev"], kw["wifi_phone"],
                                    cell_alive=kw["cell_alive"], wifi_phone_alive=kw["wifi_phone_alive"],
                                    proton_scope=s["proton_scope"])
            return True, "OK", {
                "shape": "S", "selectors": sel, "routes": routes, "cell_dev": "en7",
                "proton_dev": kw["proton_dev"], "proton_scope": s["proton_scope"],
            }

        step = [0]

        def next_load():
            step[0] += 1
            if step[0] == 2:
                scope_box[0] = "all"
            elif step[0] == 4:
                scope_box[0] = "blocked"
            return fake_load()

        restarts, _ = self.run_passes(
            [base] * 5,
            start_sig="cell=en7 proton=utun13 dns=wifi",
            selected=applied_sels,
            extra_fakes={
                "load_settings": next_load,
                "detect_proton": lambda: "utun13",
                "write_and_check_config": fake_write,
                "phone_connections": lambda port=9090: [],
            },
        )
        self.assertEqual(restarts, 0)
        self.assertEqual(len(applied_sels), 2)
        self.assertEqual((applied_sels[0]["general-via"], applied_sels[0]["dns-via"]), ("proton-out", "proton-out"))
        self.assertEqual((applied_sels[1]["general-via"], applied_sels[1]["dns-via"]), ("wifi-out", "wifi-out"))

    def test_proton_tunnel_stall_fails_over_and_recovers(self):
        # A stalled Proton utun keeps 10.2.0.2 up while dropping packets; two failed probes must fail
        # over general-via, blocked-via, and proton-auth-via live, then two good probes recover.
        configs, selected, logs = [], [], []
        probe_state = {"proton_ok": True}

        def fake_tcp(dev, *a, **kw):
            return probe_state["proton_ok"] if dev == "utun13" else True

        def fake_write(s, **kw):
            configs.append(kw)
            sel = sn.plan_selectors(s, kw["cell_up"], kw["proton_dev"], kw["dns_path"],
                                    cell_alive=kw["cell_alive"], proton_hold=kw.get("proton_hold", False))
            routes = sn.plan_routes(kw["cell_up"], kw["proton_dev"], cell_alive=kw["cell_alive"],
                                    proton_scope=s["proton_scope"], proton_hold=kw.get("proton_hold", False))
            return True, "OK", {
                "shape": "S", "selectors": sel, "routes": routes, "cell_dev": "en7",
                "proton_dev": kw["proton_dev"], "proton_no_data": kw.get("proton_no_data", False),
                "proton_hold": kw.get("proton_hold", False),
                "proton_scope": s["proton_scope"],
            }

        tick_n = [0]

        def fake_detect():
            tick_n[0] += 1
            # Ticks 1..10: stalled (ticks 4 and 9 probe -> 2 failures -> proton_no_data=True).
            # Ticks 11..16: recovered (ticks 11 and 12 probe -> 2 successes -> back to utun13).
            probe_state["proton_ok"] = tick_n[0] >= 11
            return "utun13"

        base = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True}
        restarts, _ = self.run_passes(
            [base] * 16,
            start_sig="cell=en7 proton=utun13 dns=wifi scope=all",
            selected=selected,
            logs=logs,
            extra_fakes={
                "load_settings": lambda: settings(learn_blocked=False, proton_scope="all", proton_killswitch="auto"),
                "detect_proton": fake_detect,
                "tcp_connects": fake_tcp,
                "net_bytes": lambda: {"utun13": (0, 0), "en7": (0, 0)},
                "write_and_check_config": fake_write,
                "phone_connections": lambda port=9090: [],
                "close_proton_connections": lambda port=9090: 0,
            },
        )
        self.assertEqual(restarts, 0)
        self.assertEqual(
            [(c["proton_dev"], c["proton_no_data"], c["proton_hold"]) for c in configs],
            [(None, True, True), ("utun13", False, False)],
        )
        # Stalled with killswitch="auto": general -> hold-out (never leaks to Wi-Fi!), proton-auth -> cellular.
        # Recovered: both back to proton-out.
        self.assertEqual((selected[0]["general-via"], selected[0]["proton-auth-via"]), ("hold-out", "cellular-out"))
        self.assertEqual((selected[1]["general-via"], selected[1]["proton-auth-via"]), ("proton-out", "proton-out"))
        self.assertTrue(any("traffic isn't getting through" in m for m in logs), logs)
        self.assertTrue(any("traffic is getting through again" in m for m in logs), logs)

    def test_proton_utun_switch_closes_stale_proton_connections(self):
        # Switching servers moves Proton from utun13 -> utun14 while keeping 10.2.0.2; selectors
        # stay on proton-out so stale sockets must be closed explicitly on the first pass.
        closed = []
        configs = []
        base = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True}
        restarts, _ = self.run_passes(
            [base] * 2,
            start_sig="cell=en7 proton=utun13 dns=wifi scope=all",
            configs=configs,
            selected=[],
            extra_fakes={
                "load_settings": lambda: settings(learn_blocked=False, proton_scope="all"),
                "detect_proton": lambda: "utun14",
                "tcp_connects": lambda dev, *a, **kw: True,
                "close_proton_connections": lambda port=9090: closed.append(port) or 3,
                "phone_connections": lambda port=9090: [],
            },
        )
        self.assertEqual(restarts, 0)
        self.assertEqual([c["proton_dev"] for c in configs], ["utun14"])
        self.assertEqual(closed, [9090])

    def test_learner_does_not_probe_wifi_while_everyday_traffic_uses_proton(self):
        # When everyday traffic is configured for Proton (proton_scope="all"), SophosLearner must
        # never send SNI probes over campus Wi-Fi — neither while Proton is connected nor during a
        # transient disconnect/stall — yet must still advance its log offset.
        for pdev in ("utun13", None):
            fake_learner = mock.Mock()
            base = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True}
            self.run_passes(
                [base] * 3,
                start_sig=f"cell=en7 proton={pdev or '-'} dns=wifi scope=all",
                extra_fakes={
                    "load_settings": lambda: settings(learn_blocked=True, proton_scope="all", proton_killswitch="off"),
                    "detect_proton": lambda p=pdev: p,
                    "proton_app_expects_vpn": lambda: False,
                    "SophosLearner": lambda: fake_learner,
                    "phone_connections": lambda port=9090: [],
                },
            )
            self.assertEqual(fake_learner.step.call_count, 0, pdev)
            self.assertGreaterEqual(fake_learner.new_lookups.call_count, 1, pdev)

    def test_proton_coming_up_immediately_clears_stale_dhcp_dns_fallback(self):
        # If dns_path fell back to plaintext campus DHCP while Proton was down, connecting Proton
        # under proton_scope="all" must immediately move DNS back to NextDNS over Proton.
        configs, logs = [], []
        base = {"ip": self.IP, "nextdns": False, "alt": False, "phone": False}
        restarts, _ = self.run_passes(
            [base] * 3,
            start_sig="cell=- proton=- dns=dhcp scope=all",
            configs=configs,
            selected=[],
            logs=logs,
            extra_fakes={
                "read_mode": lambda: {"sig": "cell=- proton=- dns=dhcp scope=all", "shape": "S", "dns": "dhcp", "proton_scope": "all"},
                "load_settings": lambda: settings(learn_blocked=False, proton_scope="all"),
                "detect_proton": lambda: "utun13",
                "tcp_connects": lambda dev, *a, **kw: True,
                "close_proton_connections": lambda port=9090: 0,
            },
        )
        self.assertEqual(restarts, 0)
        self.assertTrue(configs)
        self.assertEqual(configs[-1]["dns_path"], "wifi")
        self.assertEqual(configs[-1]["proton_dev"], "utun13")
        self.assertTrue(any("NextDNS over Proton" in m for m in logs), logs)

    def test_proton_killswitch_modes_and_app_plist_detection(self):
        # Verify proton_should_hold across auto / on / off, plus binary plist parsing in proton_app_expects_vpn.
        self.assertTrue(sn.proton_should_hold(settings(proton_scope="all", proton_killswitch="auto"), None, proton_no_data=True))
        self.assertTrue(sn.proton_should_hold(settings(proton_scope="all", proton_killswitch="auto"), None, proton_expected=True))
        self.assertFalse(sn.proton_should_hold(settings(proton_scope="all", proton_killswitch="auto"), None))
        self.assertFalse(sn.proton_should_hold(settings(proton_scope="all", proton_killswitch="auto"), "utun13", proton_expected=True))
        self.assertTrue(sn.proton_should_hold(settings(proton_scope="all", proton_killswitch="on"), None))
        self.assertFalse(sn.proton_should_hold(settings(proton_scope="all", proton_killswitch="off"), None, proton_no_data=True, proton_expected=True))
        self.assertFalse(sn.proton_should_hold(settings(proton_scope="blocked", proton_killswitch="on"), None, proton_no_data=True))

        # Routes & selectors under proton_hold=True: general & unrouted blocked hold on hold-out,
        # while proton-auth stays reachable so ProtonVPN can reconnect.
        sel_no_phone = sn.plan_selectors(settings(proton_scope="all"), False, None, "wifi", proton_hold=True)
        self.assertEqual(sel_no_phone["general-via"], "hold-out")
        self.assertEqual(sel_no_phone["blocked-via"], "hold-out")
        self.assertEqual(sel_no_phone["proton-auth-via"], "wifi-out")
        self.assertEqual(sel_no_phone["dns-via"], "wifi-out")
        sel_with_phone = sn.plan_selectors(settings(proton_scope="all"), True, None, "wifi", proton_hold=True)
        self.assertEqual(sel_with_phone["general-via"], "hold-out")
        self.assertEqual(sel_with_phone["blocked-via"], "cellular-out")
        self.assertEqual(sel_with_phone["proton-auth-via"], "cellular-out")

        # Binary plist parsing for IntentionallyDisconnected in proton_app_expects_vpn.
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        plist_path = tmp / sn.PROTON_PREFS_REL
        plist_path.parent.mkdir(parents=True)
        ok_proc = subprocess.CompletedProcess(["pgrep"], 0, "123\n", "")
        with mock.patch.multiple(sn, USER_HOME=tmp, run=lambda cmd, timeout=5.0: ok_proc):
            plist_path.write_bytes(plistlib.dumps({"IntentionallyDisconnected": False, "ConnectOnDemand": True}, fmt=plistlib.FMT_BINARY))
            self.assertTrue(sn.proton_app_expects_vpn())
            plist_path.write_bytes(plistlib.dumps({"IntentionallyDisconnected": True, "ConnectOnDemand": True}, fmt=plistlib.FMT_BINARY))
            self.assertFalse(sn.proton_app_expects_vpn())

    def test_wifi_doh_blip_does_not_yank_dns_off_proton_when_scope_all(self):
        # With everyday traffic (and DNS) on Proton, failing Wi-Fi DoH must not move dns_path to cellular.
        down_wifi_doh = {"ip": self.IP, "nextdns": False, "alt": False, "phone": True}
        restarts, written = self.run_passes(
            [down_wifi_doh] * 12,
            start_sig="cell=en7 proton=utun13 dns=wifi scope=all",
            extra_fakes={
                "load_settings": lambda: settings(learn_blocked=False, proton_scope="all"),
                "detect_proton": lambda: "utun13",
                "tcp_connects": lambda dev, *a, **kw: True,
                "net_bytes": lambda: {"utun13": (0, 0), "en7": (0, 0)},
                "phone_connections": lambda port=9090: [],
            },
        )
        self.assertEqual(restarts, 0)
        self.assertEqual(written, [])

    def test_proton_auth_sockets_are_spared_from_stall_watch(self):
        seen_ids = []

        class SpyStall:
            def step(self, conns, now):
                seen_ids.append([c["id"] for c in conns])
                return []

        conns = [
            {"id": "steam1", "chains": ["cellular-out", "steam-via"], "metadata": {"network": "tcp"}},
            {"id": "auth1", "chains": ["cellular-out", "proton-auth-via"], "metadata": {"network": "tcp"}},
        ]
        base = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True}
        self.run_passes(
            [base] * 2,
            start_sig="cell=en7 proton=- dns=wifi",
            extra_fakes={
                "StallWatch": SpyStall,
                "phone_connections": lambda port=9090: conns,
                "phone_addresses": lambda dev: frozenset(["192.0.0.2"]),
            },
        )
        self.assertTrue(seen_ids)
        self.assertTrue(all(ids == ["steam1"] for ids in seen_ids), seen_ids)

    def test_the_live_phone_feed_parses_and_hands_each_report_over_once(self):
        feed = sn.PhoneNetFeed.__new__(sn.PhoneNetFeed)
        feed.lock, feed.proc, feed.started = sn.threading.Lock(), mock.Mock(poll=lambda: None), 0.0
        feed.text = ["2026-12-08 19:17:12.842 Df sharingd[785:11708b7] [com.apple.\n",
                     ": network type: 5G, signal strength: 3, group: 1, model iPhone\n"]
        self.assertEqual(feed.poll(), {"type": "5G", "signal": 3, "at": "19:17:12"})
        self.assertIsNone(feed.poll())

    def test_steam_on_lte_is_left_alone_with_the_toggle_off(self):
        configs = []
        on = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True,
              "net": {"type": "LTE", "signal": 2, "at": "00:33:10"}}
        self.run_passes([on] * 40, configs=configs, config_changed=False, selected=[],
                        start_sig="cell=en7 proton=- dns=wifi")
        self.assertEqual(configs, [])

    def test_steam_only_on_5g_lets_an_unknown_network_through(self):
        configs = []
        on = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True}  # Bluetooth off: no reports
        self.run_passes([on] * 40, configs=configs, config_changed=False, selected=[],
                        start_sig="cell=en7 proton=- dns=wifi", five_g_only=True)
        self.assertEqual(configs, [])

    def bounces(self, net, passes=30):
        logs, bounced = [], []
        stuck = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "data": False, "net": net}
        with mock.patch.object(sn, "PHONE_BOUNCE_AFTER", 0), \
                mock.patch.object(sn, "bounce_phone_service", lambda dev: bounced.append(dev) or "iPhone USB"):
            self.run_passes([stuck] * passes, config_changed=False, selected=[],
                            start_sig="cell=en7 proton=- dns=wifi", logs=logs)
        return bounced, logs

    def test_a_phone_stuck_on_5g_gets_its_service_turned_off_and_on(self):
        bounced, logs = self.bounces({"type": "5G", "signal": 2, "at": "00:50:37"})
        self.assertEqual(bounced, ["en7"])  # once: not again within PHONE_BOUNCE_GAP
        self.assertTrue(any(m.startswith("The phone shows 5G but its data has been stuck") and
                            m.endswith("turned iPhone USB off and on") for m in logs), logs)

    def test_a_phone_without_data_on_lte_or_unknown_is_left_alone(self):
        self.assertEqual(self.bounces({"type": "LTE", "signal": 2, "at": "00:33:10"})[0], [])
        self.assertEqual(self.bounces(None)[0], [])

    def test_the_phones_service_is_found_by_its_device(self):
        order = [("Wi-Fi", "en0"), ("iPhone USB", "en7")]
        calls = []
        with mock.patch.object(sn, "service_order_list", lambda: order), \
                mock.patch.object(sn, "run", lambda cmd, **k: calls.append(cmd)), mock.patch.object(sn.time, "sleep"):
            self.assertEqual(sn.bounce_phone_service("en7"), "iPhone USB")
            self.assertIsNone(sn.bounce_phone_service("en9"))
        self.assertEqual([c[-1] for c in calls], ["off", "on"])
        self.assertTrue(all(c[:3] == ["networksetup", "-setnetworkserviceenabled", "iPhone USB"] for c in calls))

    def test_the_phones_network_is_not_read_without_the_phone(self):
        logs = []
        passes = [{"ip": self.IP, "nextdns": True, "alt": False, "net": {"type": "5G", "signal": 3, "at": "1"}}] * 45
        self.run_passes(passes, config_changed=False, selected=[], logs=logs)
        self.assertFalse([m for m in logs if m.startswith("Phone network")], logs)

    def test_a_busy_phone_is_not_logged_as_an_ip(self):
        phone = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True}
        busy = "busy: a full fetch operation timed out, but it connects"
        self.assertEqual(sn.is_ip("198.51.100.7"), True)
        self.assertEqual(sn.is_ip("2001:db8::1"), True)
        self.assertEqual(sn.is_ip(busy), False)
        for detail, said in (("203.0.113.9", "(cellular IP 203.0.113.9)"), (busy, f"(cellular {busy})")):
            logs = []
            self.run_passes([dict(phone, detail=detail)] * 8, config_changed=False, selected=[], logs=logs)
            switched = [m for m in logs if m.startswith("links changed")]
            self.assertTrue(switched and switched[0].endswith(said), logs)

    def test_a_phone_unplugged_without_data_takes_steam_offline(self):
        configs = []
        phone = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "data": False}
        passes = [phone] * 4 + [dict(phone, phone=False)] * 6
        self.run_passes(passes, configs=configs, config_changed=False, selected=[],
                        start_sig="cell=- proton=- dns=wifi phone=nodata")
        self.assertEqual([(c["cell_up"], c["phone_no_data"]) for c in configs], [(False, False)])

    def test_phone_disconnect_and_reconnect_flushes_connections_before_switching_back(self):
        configs, events, logs = [], [], []
        phone = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "data": True}
        passes = [phone] * 2 + [dict(phone, phone=False)] * 3 + [phone] * 4

        def fake_close(port=9090, ids=None):
            events.append("close")
            return 2

        with mock.patch.object(sn, "close_phone_connections", side_effect=fake_close), \
                mock.patch.object(sn, "phone_connections", return_value=[]):
            selected = []
            self.run_passes(passes, configs=configs, config_changed=False, selected=selected,
                            start_sig="cell=en7 proton=- dns=wifi", logs=logs)
        self.assertEqual([c["cell_up"] for c in configs], [False, True])
        self.assertEqual(events, ["close"])
        self.assertTrue(any("Closed 2 leftover connections" in m for m in logs), logs)

    def test_phone_unplugged_on_lte_does_not_claim_steam_may_use_it_again(self):
        # 2026-12-08 23:04:22: unplugging the phone on LTE falsely logged "the phone is on LTE; Steam may use it again".
        logs = []
        lte = {"type": "LTE", "signal": 2, "at": "23:02:59"}
        on = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "net": lte}
        passes = [dict(on, feed=lte)] + [on] * 2 + [dict(on, phone=False)] * 4
        self.run_passes(passes, config_changed=False, selected=[],
                        start_sig="cell=en7 proton=- dns=wifi", logs=logs, five_g_only=True)
        self.assertIn("Steam only on 5G: the phone is on LTE; Steam waits for 5G", logs)
        self.assertFalse(any("Steam may use it again" in m for m in logs), logs)

    def test_phone_address_change_mid_session_closes_stale_connections(self):
        logs, closed = [], []
        addrs = iter([frozenset({"172.20.10.2"}), frozenset({"172.20.10.2"}), frozenset({"172.20.10.3"}),
                      frozenset({"172.20.10.3"})])
        phone = {"ip": self.IP, "nextdns": True, "alt": False, "phone": True, "data": True}
        with mock.patch.object(sn, "phone_addresses", side_effect=lambda dev: next(addrs, frozenset({"172.20.10.3"}))), \
                mock.patch.object(sn, "close_phone_connections", side_effect=lambda *a, **k: closed.append(a) or 3), \
                mock.patch.object(sn, "phone_connections", return_value=[]):
            self.run_passes([phone] * 4, config_changed=False, selected=[],
                            start_sig="cell=en7 proton=- dns=wifi", logs=logs)
        self.assertEqual(len(closed), 1)
        self.assertTrue(any("address changed (172.20.10.3); closed 3 connections" in m for m in logs), logs)

    def test_a_new_interface_restarts_instead_of_reloading(self):
        # sing-box's own reload (SIGHUP) died every time on 2026-12-07; the watcher restarted after.
        passes = [{"ip": self.IP, "nextdns": True, "alt": False}] * 3 + \
                 [{"ip": self.IP, "nextdns": True, "alt": False, "hotspot": True}] * 8
        restarts, written = self.run_passes(passes, shape="new interfaces")
        self.assertEqual((restarts, written), (1, ["wifi"]))

    def test_no_reloads_while_wifi_has_no_address_then_one_when_it_is_back(self):
        # 2026-12-07 10:08-10:28: Wi-Fi lost its address. DNS was switched to a "dhcp" fallback
        # (a reload, into a server that couldn't work either), then reloaded again on recovery.
        reloads, written = self.run_watcher(["10.2.34.156"] * 3 + [None] * 40 + ["10.2.40.7"] * 12)
        self.assertEqual(reloads, 1)
        self.assertNotIn("dhcp", written)
        self.assertEqual(written, ["wifi"])

    def test_wifi_back_with_the_same_config_does_not_reload(self):
        # 2026-12-07 14:48: Wi-Fi lost its address for 13 s and came back with the same one. The
        # watcher reloaded an identical config and sing-box 1.14 died on the reload ("listen tcp
        # 127.0.0.1:9090: bind: address already in use"); SplitNet was down for 43 s.
        ips = ["10.2.34.156"] * 3 + [None] * 5 + ["10.2.34.156"] * 12
        reloads, written = self.run_passes([{"ip": ip, "nextdns": ip is not None, "alt": False} for ip in ips],
                                           config_changed=False)
        self.assertEqual((reloads, written), (0, ["wifi"]))
        # A config that did change (another network's DNS, say) is still reloaded.
        reloads, written = self.run_passes([{"ip": ip, "nextdns": ip is not None, "alt": False} for ip in ips],
                                           config_changed=True)
        self.assertEqual((reloads, written), (1, ["wifi"]))

    def test_steady_wifi_never_reloads(self):
        reloads, written = self.run_watcher(["10.2.34.156"] * 40)
        self.assertEqual((reloads, written), (0, []))

    IP = "10.2.34.156"

    def phase(self, n, nextdns, alt):
        return [{"ip": self.IP, "nextdns": nextdns, "alt": alt}] * n

    def test_nextdns_blocked_on_wifi_uses_encrypted_dns_not_the_networks(self):
        probes = []
        _, written = self.run_passes(self.phase(15, False, True), probes)
        self.assertEqual(written, ["alt"])
        self.assertTrue(probes and set(probes) == {"en0"}, probes)

    def test_fallbacks_follow_the_encrypted_dns_and_return_to_nextdns(self):
        # NextDNS blocked throughout the first three phases: the encrypted fallback answers, stops
        # answering (-> the network's DNS), answers again (-> back to it); then NextDNS is back.
        # NextDNS is checked every 5 passes; on a fallback the choice is re-checked every other time.
        passes = (self.phase(30, False, True) + self.phase(30, False, False) + self.phase(30, False, True)
                  + self.phase(15, True, True))
        _, written = self.run_passes(passes)
        self.assertEqual(written, ["alt", "dhcp", "alt", "wifi"])

    def test_one_dropped_fallback_probe_changes_nothing(self):
        passes = self.phase(30, False, True) + self.phase(10, False, False) + self.phase(30, False, True)
        _, written = self.run_passes(passes)
        self.assertEqual(written, ["alt"])

    def test_fallback_is_probed_every_other_check_once_on_it(self):
        probes = []
        self.run_passes(self.phase(60, False, True), probes)
        # NextDNS checks at passes 5..60 (12): the switch at the 2nd, then re-checks at 4, 6, ... 12.
        self.assertEqual(len(probes), 1 + 5)

    def test_without_the_encrypted_fallback_the_networks_dns_is_used(self):
        _, written = self.run_passes(self.phase(15, False, False))
        self.assertEqual(written, ["dhcp"])

    def test_new_wifi_address_gives_nextdns_another_try(self):
        passes = self.phase(15, False, True) + [{"ip": "10.2.40.7", "nextdns": True, "alt": True}] * 5
        _, written = self.run_passes(passes)
        self.assertEqual(written, ["alt", "wifi"])


class ConfigChanged(unittest.TestCase):
    """write_and_check_config tells the watcher whether the file really changed, so an identical
    config isn't reloaded (a SIGHUP can kill sing-box 1.14)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = {"log": {"level": "info"}}
        patches = mock.patch.multiple(
            sn, RUNTIME_DIR=self.tmp, CONFIG_PATH=self.tmp / "config.json",
            build_config=lambda *a, **k: (dict(self.cfg), {"shape": "S"}),
            run=lambda *a, **k: subprocess.CompletedProcess(a[0], 0, "", ""))
        patches.start()
        self.addCleanup(patches.stop)

    def test_reports_whether_the_file_changed(self):
        ok, _, meta = sn.write_and_check_config(settings())
        self.assertTrue(ok and meta["config_changed"])  # no file before
        ok, _, meta = sn.write_and_check_config(settings())
        self.assertTrue(ok)
        self.assertFalse(meta["config_changed"])
        self.cfg["log"]["level"] = "warn"
        ok, _, meta = sn.write_and_check_config(settings())
        self.assertTrue(ok and meta["config_changed"])
        self.assertEqual(json.loads((self.tmp / "config.json").read_text())["log"]["level"], "warn")


class PinnedCidrSettings(unittest.TestCase):
    """wifi_pinned_cidrs: root turns them into routes that skip the tunnel, so only specific public
    ranges are taken, and saving any other setting must not erase them (or keys SplitNet doesn't know)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patches = mock.patch.multiple(
            sn, CONFIG_DIR=self.tmp, CUSTOM_APPS_PATH=self.tmp / "custom-apps.json",
            SECRET_PATH=self.tmp / "secret", RUNTIME_DIR=self.tmp / "run", append_splitnet_log=lambda m: None)
        patches.start()
        self.addCleanup(patches.stop)
        (self.tmp / "run").mkdir()

    def test_parse(self):
        ok, bad = sn.parse_pinned_cidrs(["160.79.104.0/23", "1.1.1.0/24", " 1.1.1.0/24", "8.8.0.0/16"])
        self.assertEqual(ok, ["160.79.104.0/23", "1.1.1.0/24", "8.8.0.0/16"])
        self.assertEqual(bad, [])
        rejected = ["0.0.0.0/0", "8.0.0.0/8", "8.8.0.0/15", "10.0.0.0/24", "172.19.0.0/30", "192.168.1.0/24",
                    "100.64.0.0/16", "224.0.0.0/24", "127.0.0.0/16", "1.1.1.1/24", "1.1.1.1", "-net",
                    "1.1.1.0/24 -ifscope en0", "::/0", "2606:4700::/32", 5, None, "1.1.1.0/33", "300.1.1.0/24"]
        ok, bad = sn.parse_pinned_cidrs(rejected)
        self.assertEqual(ok, [])
        self.assertEqual(len(bad), len(rejected), bad)
        self.assertIn("too broad", " ".join(bad))
        self.assertEqual(sn.parse_pinned_cidrs("1.1.1.0/24")[0], [])  # not a list
        many = [f"1.1.{i}.0/24" for i in range(40)]
        self.assertEqual(len(sn.parse_pinned_cidrs(many)[0]), sn.MAX_PINNED_CIDRS)

    def write(self, data):
        sn.CUSTOM_APPS_PATH.write_text(json.dumps(data))

    def test_loaded_and_used_by_the_tunnel(self):
        self.write({"wifi_pinned_cidrs": ["1.1.1.0/24", "10.0.0.0/8"]})
        s = sn.load_settings()
        # Default proton_scope is "all" (and kill-switch "auto"), so Anthropic isn't secretly pinned to Wi-Fi.
        self.assertEqual(s["proton_scope"], "all")
        self.assertEqual(s["proton_killswitch"], "auto")
        self.assertEqual(s["wifi_pinned_cidrs"], ["1.1.1.0/24"])
        self.assertEqual(len(s["wifi_pinned_cidrs_ignored"]), 1)
        self.assertEqual(sn.pinned_cidrs(s), ["1.1.1.0/24"])
        # When proton_scope="blocked", DEFAULT_WIFI_PINNED_CIDRS (Anthropic) is included automatically.
        self.assertEqual(sn.pinned_cidrs(dict(s, proton_scope="blocked")), ["160.79.104.0/23", "1.1.1.0/24"])
        # A settings dict that skipped load_settings is checked again before it reaches the routes.
        self.assertEqual(sn.pinned_cidrs({"proton_scope": "blocked", "wifi_pinned_cidrs": ["0.0.0.0/1"]}), ["160.79.104.0/23"])
        self.assertEqual(sn.pinned_cidrs({"wifi_pinned_cidrs": ["0.0.0.0/1"]}), [])

    def test_saving_other_settings_keeps_them(self):
        original = {"nextdns_id": "abc123", "wifi_pinned_cidrs": ["1.1.1.0/24", "10.0.0.0/8"],
                    "a_future_key": {"x": 1}, "extra_domain_suffixes": []}
        self.write(original)
        with mock.patch.object(sn, "write_and_check_config", return_value=(True, "", {})), \
                contextlib.redirect_stdout(io.StringIO()):
            sn.cmd_add_domain(mock.Mock(domain="Example.com"))
        saved = json.loads(sn.CUSTOM_APPS_PATH.read_text())
        self.assertEqual(saved, dict(original, extra_domain_suffixes=["example.com"]))
        self.assertEqual(stat_mode(sn.CUSTOM_APPS_PATH), 0o600)

    def test_route_through_is_validated_and_saved_without_touching_other_settings(self):
        for given, want in (("warp", "warp"), ("splitnet", "splitnet"), ("auto", "auto"),
                            ("wrap", "auto"), (None, "auto"), (True, "auto")):
            self.write({"nextdns_id": "abc123", "route_via": given})
            self.assertEqual(sn.load_settings()["route_via"], want, given)
        self.write({"nextdns_id": "abc123", "a_future_key": 1})
        with mock.patch.object(sn, "singbox_pid", return_value=None), mock.patch.object(sn, "warp_cli", lambda: "/x/warp-cli"), \
                mock.patch.object(sn, "warp_socks_answers", lambda port, timeout=0.5: True), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sn.cmd_route_via(mock.Mock(mode="warp")), 0)
            self.assertEqual(sn.cmd_route_via(mock.Mock(mode=None)), 0)
        self.assertEqual(json.loads(sn.CUSTOM_APPS_PATH.read_text()),
                         {"nextdns_id": "abc123", "a_future_key": 1, "route_via": "warp"})
        self.assertTrue(out.getvalue().rstrip().endswith("warp"))
        with mock.patch.object(sn, "singbox_pid", return_value=None), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(sn.cmd_route_via(mock.Mock(mode="splitnet")), 0)
            self.assertEqual(sn.cmd_route_via(mock.Mock(mode="auto")), 0)
        self.assertEqual(sn.load_settings()["route_via"], "auto")

    def test_retired_game_udp_wifi_setting_is_ignored_and_kept_in_the_file(self):
        # 2026-12-19: game traffic never takes the campus Wi-Fi, so `game-udp-wifi` is gone. A settings
        # file that still says "on" must not bring it back, and saving leaves the old key alone.
        self.write({"nextdns_id": "abc123", "game_udp_wifi": True})
        s = sn.load_settings()
        self.assertNotIn("game_udp_wifi", s)
        sel = sn.plan_selectors({**s, "game_udp_wifi": True}, False, None, "wifi", warp=True)
        self.assertEqual(sel["game-udp-via"], "hold-out")
        sn.save_settings(s)
        self.assertIs(json.loads(sn.CUSTOM_APPS_PATH.read_text())["game_udp_wifi"], True)
        with mock.patch("sys.argv", ["splitnet", "game-udp-wifi", "on"]), \
                mock.patch.object(sn.os, "execv", side_effect=AssertionError("exec in a test")), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ex:
            sn.main()
        self.assertEqual(ex.exception.code, 2)  # argparse: no such command any more

    def test_route_through_warp_gets_warp_connected_in_proxy_mode(self):
        self.write({"nextdns_id": "abc123"})
        answers = iter([False, True])  # not answering before, answering once told to connect
        asked = []
        with mock.patch.object(sn, "singbox_pid", return_value=None), mock.patch.object(sn, "warp_cli", lambda: "/x/warp-cli"), \
                mock.patch.object(sn, "warp_socks_answers", lambda port, timeout=0.5: next(answers, True)), \
                mock.patch.object(sn, "warp_to_proxy_mode", lambda port: asked.append(port) or (True, "WARP is a proxy")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(sn.cmd_route_via(mock.Mock(mode="warp")), 0)
        self.assertEqual(asked, [sn.WARP_DEFAULT_PORT])
        self.assertEqual(sn.load_settings()["route_via"], "warp")

    def test_route_through_warp_is_refused_without_warp_and_changes_nothing(self):
        self.write({"nextdns_id": "abc123"})
        with mock.patch.object(sn, "warp_cli", lambda: None), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sn.cmd_route_via(mock.Mock(mode="warp")), 1)
        self.assertIn("isn't installed", out.getvalue())
        self.write({"nextdns_id": "abc123", "warp": "off"})
        with mock.patch.object(sn, "warp_cli", lambda: "/x/warp-cli"), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sn.cmd_route_via(mock.Mock(mode="warp")), 1)
        self.assertIn("switched off", out.getvalue())
        self.assertNotIn("route_via", json.loads(sn.CUSTOM_APPS_PATH.read_text()))
        # Leaving WARP alone is always allowed, installed or not.
        with mock.patch.object(sn, "warp_cli", lambda: None), mock.patch.object(sn, "singbox_pid", return_value=None), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(sn.cmd_route_via(mock.Mock(mode="splitnet")), 0)

    def test_quick_picks(self):
        # The menu bar's right-click picks: names shared with the Windows and Linux versions.
        self.write({"nextdns_id": "abc123", "a_future_key": 1})
        with mock.patch.object(sn, "singbox_pid", return_value=None), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sn.cmd_set(mock.Mock(key="general", value="proton")), 0)
            self.assertEqual(sn.cmd_set(mock.Mock(key="proton", value="off")), 0)
            self.assertEqual(sn.cmd_set(mock.Mock(key="killswitch", value="on")), 0)
            self.assertEqual(sn.cmd_set(mock.Mock(key="proton", value="sometimes")), 2)
            self.assertEqual(sn.cmd_set(mock.Mock(key="everyday", value=None)), 0)
        saved = json.loads(sn.CUSTOM_APPS_PATH.read_text())
        self.assertEqual(saved, {
            "nextdns_id": "abc123", "a_future_key": 1, "proton_scope": "all",
            "proton": "off", "proton_killswitch": "on",
        })
        self.assertTrue(out.getvalue().rstrip().endswith("proton"))

    def test_status_reports_ignored_entries(self):
        snap, _ = PeriodicChecks.snapshot(self, settings_over={"wifi_pinned_cidrs_ignored": ["8.0.0.0/8 (too broad)"]})
        self.assertIn("wifi_pinned_cidrs: ignoring 8.0.0.0/8 (too broad)", snap["issues"])

    def fake_routes(self, routes):
        calls = []

        def run(cmd, timeout=None):
            calls.append(cmd)
            out = ""
            if cmd[:4] == ["/sbin/route", "-n", "get", "-ifscope"]:
                out = "gateway: 192.0.2.1\ninterface: en0\n"
            elif cmd[:3] == ["/sbin/route", "-n", "get"]:
                net = cmd[3]
                out = (f"destination: {net}\ngateway: 192.0.2.1\ninterface: {routes[net]}\n" if net in routes
                       else "destination: default\ngateway: 192.0.2.1\ninterface: utun19\n")
            elif cmd[2] == "add":
                routes[cmd[4].partition("/")[0]] = "en0"
            elif cmd[2] == "delete":
                routes.pop(cmd[4].partition("/")[0], None)
            return subprocess.CompletedProcess(cmd, 0, out, "")

        return run, calls

    def test_removed_ranges_are_unpinned(self):
        routes = {}
        run, calls = self.fake_routes(routes)
        with mock.patch.object(sn, "run", run):
            sn.pin_wifi_routes(settings(wifi_pinned_cidrs=["1.1.1.0/24", "8.8.8.0/24"]), "en0")
            self.assertEqual(set(routes), {"160.79.104.0", "1.1.1.0", "8.8.8.0"})
            sn.pin_wifi_routes(settings(wifi_pinned_cidrs=["8.8.8.0/24"]), "en0")  # 1.1.1.0/24 removed live
            self.assertEqual(set(routes), {"160.79.104.0", "8.8.8.0"})
            sn.pin_wifi_routes(settings(wifi_pinned_cidrs=["8.8.8.0/24"]), "en0")
            self.assertEqual(set(routes), {"160.79.104.0", "8.8.8.0"})
            # Removed from the settings and then SplitNet stopped: still unpinned.
            sn.unpin_wifi_routes(settings())
            self.assertEqual(routes, {})
        self.assertFalse(sn.pinned_record_path().exists())


def stat_mode(path):
    return os.stat(path).st_mode & 0o777


class PrivateFiles(unittest.TestCase):
    """The log, learned list and probe cache record browsing: only root and the owner may read them."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.me = __import__("pwd").getpwuid(os.getuid()).pw_name
        p = mock.patch.object(sn, "OWNER_USER", self.me)
        p.start()
        self.addCleanup(p.stop)

    def test_state_dir_closed_except_to_the_owner(self):
        d = self.tmp / "state"
        d.mkdir(mode=0o755)
        (d / "splitnet.log").write_text("old\n")
        subprocess.run(["/bin/chmod", "+a", "everyone allow list,search", str(d)], check=True)
        self.assertIsNone(sn.secure_state_dir(d))
        self.assertEqual(stat_mode(d), 0o700)
        self.assertEqual(sn.dir_acl(d), [f"user:{self.me} {sn.STATE_DIR_ACE}"])  # the stray entry is gone
        self.assertIsNone(sn.secure_state_dir(d))  # again: still exactly one entry
        self.assertEqual(sn.dir_acl(d), [f"user:{self.me} {sn.STATE_DIR_ACE}"])
        self.assertEqual((d / "splitnet.log").read_text(), "old\n")  # still readable by the owner

    def test_hard_links_from_before_stop_seeing_the_log(self):
        d = self.tmp / "state"
        d.mkdir()
        log = d / "splitnet.log"
        log.write_text("before\n")
        outside = self.tmp / "copy-someone-kept"
        os.link(log, outside)
        self.assertIsNone(sn.secure_state_dir(d))
        with open(log, "a") as f:
            f.write("after\n")
        self.assertEqual(outside.read_text(), "before\n")
        self.assertEqual(log.read_text(), "before\nafter\n")
        self.assertEqual(os.stat(log).st_nlink, 1)

    def test_probe_cache_is_root_only_and_user_folder_closed(self):
        p = self.tmp / "probe-cache.json"
        sn._save_json(p, {"a": 1}, 0o600)
        self.assertEqual(stat_mode(p), 0o600)
        sn._save_json(p, {"a": 2})
        self.assertEqual(stat_mode(p), 0o644)
        cfg = self.tmp / "cfg"
        cfg.mkdir(mode=0o755)
        with mock.patch.multiple(sn, CONFIG_DIR=cfg, SECRET_PATH=cfg / "secret", CUSTOM_APPS_PATH=cfg / "c.json"):
            sn.ensure_dirs()
        self.assertEqual(stat_mode(cfg), 0o700)
        self.assertEqual(stat_mode(cfg / "secret"), 0o600)

    def test_start_and_install_restrict_the_state_dir(self):
        src = (ROOT / "cli" / "splitnet").read_text()
        start = src[src.index("def cmd_start"):src.index("def ", src.index("def cmd_start") + 10)]
        install = src[src.index("def cmd_install_helper"):src.index("def cmd_uninstall_helper")]
        self.assertIn("secure_state_dir()", start)
        self.assertIn("secure_state_dir()", install)


class DetectProton(unittest.TestCase):
    def detect(self, ifconfig, proton_running=True):
        ran = []

        def run(cmd, timeout=5.0):
            ran.append(cmd[0])
            out, code = (ifconfig, 0) if cmd[0] == "ifconfig" else ("", 0 if proton_running else 1)
            return subprocess.CompletedProcess(cmd, code, out, "")
        with mock.patch.object(sn, "run", run):
            return sn.detect_proton(), ran

    def test_pgrep_runs_only_when_there_is_a_tunnel_proton_could_own(self):
        lo = "lo0: flags=8049<UP>\n\tinet 127.0.0.1 netmask 0xff000000\n"
        tun = "utun5: flags=8051<UP>\n\tinet 10.2.0.2 --> 10.2.0.2 netmask 0xffffffff\n"
        self.assertEqual(self.detect(lo), (None, ["ifconfig"]))
        self.assertEqual(self.detect(lo + tun), ("utun5", ["ifconfig", "pgrep"]))
        self.assertEqual(self.detect(lo + tun, proton_running=False)[0], None)


class GameSignInWatch(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        self.log, self.state = d / "log", d / "state.json"
        self.log.write_text("")
        self.net, self.answers, self.control, self.t = "10.2.0.1", "open", "open", 1000.0
        probe = lambda host, ip, dev, *a: self.control if ip == "1.1.1.1" else self.answers
        for name, new in (("LOG_PATH", self.log), ("GAME_AUTH_STATE", self.state), ("tls_probe", probe),
                          ("wifi_gateway", lambda dev: self.net), ("append_splitnet_log", lambda m: None)):
            p = mock.patch.object(sn, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.w = sn.GameAuthWatch()

    def go(self, answers, passes=1, ask="aws-na.intlgame.com"):
        self.answers = answers
        for _ in range(passes):
            if ask:
                with open(self.log, "a") as f:
                    f.write(f"INFO dns: cached A {ask}. 293 IN A 192.0.2.1\n")
            self.w.step("en0", now=self.t)
            self.t += 10
        return sn.game_auth_blocked()

    def test_only_several_blocks_in_a_row_move_it(self):
        self.assertFalse(self.go("reset", 2))
        self.assertFalse(self.go("open"))
        self.t += 200
        self.assertFalse(self.go("sophos", 2))
        self.assertTrue(self.go("sophos"))

    def test_silence_counts_only_while_the_internet_works(self):
        self.control = "error"
        self.assertFalse(self.go("error", 6))
        self.control = "open"
        self.assertTrue(self.go("error", 3))

    def test_each_network_keeps_its_own_verdict(self):
        self.assertTrue(self.go("reset", 3))
        self.net = "192.168.1.1"
        self.assertFalse(self.go("open"))
        self.net = "10.2.0.1"
        self.assertTrue(self.go("reset"))
        self.w = sn.GameAuthWatch()  # a restart remembers it too
        self.assertTrue(self.go("reset"))

    def test_comes_back_when_the_network_stops_blocking(self):
        self.assertTrue(self.go("reset", 3))
        self.assertTrue(self.go("open", 5))  # not before the recheck is due
        self.t += 900
        self.assertTrue(self.go("open"))
        self.assertFalse(self.go("open"))

    def test_no_probes_unless_a_game_asks(self):
        self.assertFalse(self.go("reset", 6, ask=None))
        self.assertFalse(self.go("reset", 6, ask="example.com"))


class GamePatches(unittest.TestCase):
    MB = 1024 * 1024

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        self.log, self.selected = d / "log", []
        self.log.write_text("")
        for name, new in (("LOG_PATH", self.log), ("GAME_PATCH_STATE", d / "patch.json"),
                          ("append_splitnet_log", lambda m: None),
                          ("clash_select", lambda s, o, port=0: self.selected.append((s, o)) or True)):
            p = mock.patch.object(sn, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.g = sn.GamePatchGuard()

    def conn(self, mb, cid="a", host="cloud.nikke-kr.com", out="wifi-out"):
        return {"id": cid, "download": int(mb * self.MB), "metadata": {"host": host}, "chains": [out, "game-patch-via"]}

    def test_a_version_check_passes_and_a_download_is_held(self):
        self.g.step([self.conn(3), self.conn(400, "b", host="example.com")], 0)
        self.assertFalse(sn.game_patch_bulk())
        self.g.step([self.conn(20), self.conn(11, "c", out="warp-out")], 1)
        self.assertTrue(sn.game_patch_bulk())
        self.assertEqual(self.selected, [("game-patch-via", "hold-out")])

    def test_the_phone_carries_any_amount(self):
        self.g.step([self.conn(900, out="cellular-out")], 0)
        self.assertFalse(sn.game_patch_bulk())

    def test_opens_again_once_the_game_stops_trying_or_the_phone_comes(self):
        self.g.step([self.conn(40)], 0)
        with open(self.log, "a") as f:
            f.write("INFO dns: cached A cloud.nikke-kr.com. 9 IN A 192.0.2.7\n")
        for t in (100, 200, 300):
            with open(self.log, "a") as f:
                f.write("INFO [1 1ms] outbound/direct[hold-out]: outbound connection to 192.0.2.7:443\n")
            self.g.step([], t)
        self.g.step([], 470)
        self.assertTrue(sn.game_patch_bulk())
        self.g.step([], 481)
        self.assertFalse(sn.game_patch_bulk())
        self.g.step([self.conn(40, "z")], 500)
        self.assertTrue(sn.game_patch_bulk())
        self.g.phone = True
        self.g.step([], 501)
        self.assertFalse(sn.game_patch_bulk())

    def test_a_download_the_phone_was_carrying_waits_when_the_phone_goes(self):
        self.g.set_phone(True, now=0)
        self.g.step([self.conn(400, out="cellular-out")], 10)
        self.assertFalse(sn.game_patch_bulk())
        self.g.set_phone(False, now=50)  # its data died 40 s ago, or it was just unplugged
        self.assertTrue(sn.game_patch_bulk())
        self.g.step([], 50 + self.g.QUIET)  # nothing kept trying: the version check may pass again
        self.assertFalse(sn.game_patch_bulk())

    def test_only_the_download_running_when_the_phone_goes_counts(self):
        self.g.set_phone(True, now=0)
        self.g.step([self.conn(400, out="cellular-out")], 10)  # finished long ago...
        self.g.step([self.conn(1, "v", out="cellular-out")], 300)  # ...then only a version check
        self.g.set_phone(False, now=310)
        self.assertFalse(sn.game_patch_bulk())
        self.g.set_phone(True, now=320)
        for i, t in enumerate(range(330, 334)):  # one download, noticed a second at a time
            self.g.step([self.conn(10 * (i + 1), "d", out="cellular-out")], t)
        self.g.set_phone(False, now=340)
        self.assertTrue(sn.game_patch_bulk())

    def test_the_phone_going_after_a_download_or_a_version_check_holds_nothing(self):
        for mb, gone_at in ((400, 100), (3, 12)):  # finished over a minute ago, or only a version check
            self.g.set_phone(True, now=0)
            self.g.step([self.conn(mb, f"c{mb}", out="cellular-out")], 10)
            self.g.set_phone(False, now=gone_at)
            self.assertFalse(sn.game_patch_bulk(), (mb, gone_at))
            # ...and what the phone carried doesn't count against the Wi-Fi's 30 MB.
            self.g.step([self.conn(20, f"w{mb}")], gone_at + 1)
            self.assertFalse(sn.game_patch_bulk(), (mb, gone_at))


@unittest.skipUnless(SING_BOX, "sing-box not installed")
class LearnerSkipsListedSites(unittest.TestCase):
    """A probe is a TLS handshake over Wi-Fi: sites already on a list must never get one."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        src = self.tmp / "games.json"
        src.write_text(json.dumps({"version": 1, "rules": [{
            "domain": ["steampipe.akamaized.net"],
            "domain_suffix": ["speedrun.com", ".subonly.example"],
            "domain_keyword": ["steamchina"],
            "domain_regex": [r"^cdn\d+\.games\.example$"],
        }]}))
        res = subprocess.run([SING_BOX, "rule-set", "compile", "-o", str(self.tmp / "geo-games.srs"), str(src)],
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        patches = [mock.patch.object(sn, "rules_dir", lambda: self.tmp),
                   mock.patch.object(sn, "SING_BOX_BIN", SING_BOX),
                   mock.patch.object(sn, "append_splitnet_log", lambda m: None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.learner = sn.SophosLearner.__new__(sn.SophosLearner)  # without reading the real cache files
        self.learner.db, self.learner.cache = {}, {}
        self.learner.rulesets = sn.RuleSetMatcher()
        self.learner.pool = sn.concurrent.futures.ThreadPoolExecutor(max_workers=2)
        self.addCleanup(self.learner.pool.shutdown)

    def test_matcher(self):
        paths = [self.tmp / "geo-games.srs"]
        m = self.learner.rulesets
        for host in ("steampipe.akamaized.net", "speedrun.com", "www.speedrun.com", "a.subonly.example",
                     "store.steamchina.com", "cdn12.games.example"):
            self.assertTrue(m.matches(host, paths), host)
        for host in ("github.com", "subonly.example", "notspeedrun.com", "cdn.games.example"):
            self.assertFalse(m.matches(host, paths), host)
        self.assertFalse(m.matches("speedrun.com", [self.tmp / "missing.srs"]))

    def test_known_follows_enabled_categories(self):
        on = settings()
        off = settings(categories={"games": False, "gambling": True, "streaming": True, "torrents": True})
        self.assertTrue(self.learner.known("speedrun.com", on, "www.speedrun.com"))
        self.assertTrue(self.learner.known("akamaized.net", on, "steampipe.akamaized.net"))  # by host
        self.assertFalse(self.learner.known("speedrun.com", off, "www.speedrun.com"))

    def test_listed_sites_are_never_probed(self):
        self.learner.cache = {"steamconnecttest.com": {"v": "pending", "t": 0, "host": "steamchina.com", "ip": "192.0.2.9"}}
        lookups = {"www.speedrun.com": "192.0.2.1", "steampipe.akamaized.net": "192.0.2.2",
                   "cdn7.games.example": "192.0.2.3", "unlisted.example": "192.0.2.4"}
        probed = []

        def tls_probe(host, ip, iface, timeout=4.0):
            probed.append((host, iface))
            return "open"

        with mock.patch.object(self.learner, "new_lookups", return_value=lookups), \
                mock.patch.object(sn, "tls_probe", tls_probe), mock.patch.object(sn, "_save_json"):
            self.learner.step(settings(), "en0", ["en7"])
        self.assertEqual(probed, [("unlisted.example", "en0")])
        self.assertNotIn("steamconnecttest.com", self.learner.cache)  # pending re-check dropped

    def test_steampipe_is_a_steam_domain(self):
        self.assertIn("steampipe.akamaized.net", sn.DEFAULT_STEAM_DOMAINS)
        self.assertTrue(self.learner.known("steamconnecttest.com", settings(), "steamconnecttest.com"))
        self.assertTrue(self.learner.known("windows.net", settings(), "steamcloudmumbai2.blob.core.windows.net"))

    def test_proton_auth_domains_are_known_without_hiding_proton_mail(self):
        for host in ("vpn-api.proton.me", "account.proton.me", "status.proton.me", "api.protonvpn.ch",
                     "protonvpn.com", "protonstatus.com", "proton.ch"):
            self.assertTrue(self.learner.known(sn.site_key(host), settings(), host), host)
        for host in ("mail.proton.me", "drive.proton.me"):
            self.assertFalse(self.learner.known(sn.site_key(host), settings(), host), host)


APP_SRC = (ROOT / "menubar" / "SplitNetApp.swift").read_text()


def swift_func(src, signature):
    """The source of one Swift function or type, from its signature line to its closing brace."""
    start = src.index(signature)
    line_start = src.rindex("\n", 0, start) + 1
    indent = start - line_start
    end = src.index("\n" + " " * indent + "}\n", start)
    return src[line_start:end + indent + 2]


class MenuBarIdle(unittest.TestCase):
    """The menu bar app must not pile up work or render while its popover is closed."""

    def test_one_refresh_at_a_time(self):
        body = swift_func(APP_SRC, "func refreshFastStats(")
        self.assertIn("if fastStatsInFlight { return }", body)
        self.assertLess(body.index("if fastStatsInFlight { return }"), body.index("pollQueue.async"))
        self.assertIn("self.fastStatsInFlight = false", body)

    def test_popover_content_exists_only_while_open(self):
        launch = swift_func(APP_SRC, "func applicationDidFinishLaunching(")
        self.assertNotIn("NSHostingController", launch)
        self.assertIn("popover.contentViewController = nil", swift_func(APP_SRC, "func popoverDidClose("))
        self.assertNotIn("popover.show(", APP_SRC.replace(swift_func(APP_SRC, "private func showPopover("), ""))

    def test_pulse_animation_cannot_stack(self):
        self.assertEqual(APP_SRC.count(".repeatForever("), 1)
        ring = swift_func(APP_SRC, "private struct PulseRing")
        self.assertIn(".repeatForever(", ring)
        self.assertNotIn("onChange", swift_func(APP_SRC, "struct LivePulseDot"))

    def test_health_checks_drop_stale_results_and_recheck_active_warnings(self):
        fast = swift_func(APP_SRC, "func refreshFastStats(")
        self.assertIn("self.healthCheckGeneration &+= 1", fast)
        self.assertIn("self.scheduleHealthCheck(", fast)
        check = swift_func(APP_SRC, "func runHealthCheckAsync(")
        self.assertIn("if gen != self.healthCheckGeneration", check)
        self.assertIn("healthRecheckQueued", check)
        apply_fn = swift_func(APP_SRC, "private func applyHealthJSON(")
        self.assertIn("scheduleHealthCheck(after: 10)", apply_fn)
        # Failed or busy HTTP/DNS checks must clear their latency instead of showing timeout ms.
        self.assertIn("self.cellLatencyMs = nil", apply_fn)
        self.assertIn("self.wifiLatencyMs = nil", apply_fn)
        self.assertIn("ok ? (sn[\"latency_ms\"] as? Int) : nil", apply_fn)
        self.assertIn('store.cellPublicIP == "Busy" ? "C busy"', APP_SRC)

    @unittest.skipUnless(shutil.which("xcrun"), "needs the Swift compiler")
    def test_command_runner(self):
        """The app's own runCmdExit, compiled: fast, keeps big output, cuts off a hung command."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        runner = swift_func(APP_SRC, "nonisolated static func runCmdExit(")
        box = swift_func(APP_SRC, "private final class OutputBox")
        main = r'''
import Foundation
func ms(_ s: Date) -> Int { Int(Date().timeIntervalSince(s) * 1000) }
DispatchQueue.global().async {
    var s = Date(); var r = runCmdExit("/usr/bin/true", [], timeout: 2); let fast = ms(s)
    s = Date(); r = runCmdExit("/bin/sh", ["-c", "head -c 300000 /dev/zero | tr '\\0' x"], timeout: 5)
    let big = r.output.utf8.count; let bigMs = ms(s)
    s = Date(); r = runCmdExit("/bin/sleep", ["10"], timeout: 1)
    print(fast, big, bigMs, ms(s), r.code)
    exit(0)
}
dispatchMain()
'''
        src = "import Foundation\n" + runner.replace("nonisolated static func", "func") + "\n" \
              + box.replace("private final class", "final class") + main
        (tmp / "t.swift").write_text(src)
        build = subprocess.run(["xcrun", "swiftc", "-O", "-o", str(tmp / "t"), str(tmp / "t.swift")],
                               capture_output=True, text=True, timeout=300)
        self.assertEqual(build.returncode, 0, build.stderr[-2000:])
        out = subprocess.run([str(tmp / "t")], capture_output=True, text=True, timeout=30).stdout.split()
        fast, big, big_ms, hung_ms, code = map(int, out)
        self.assertLess(fast, 60)             # was ~110 ms per command (40 ms polling plus a late exit)
        self.assertEqual(big, 300000)         # more than the pipe holds, and none lost
        self.assertLess(big_ms, 2000)         # before: blocked on the full pipe until its timeout
        self.assertTrue(900 <= hung_ms < 3000, hung_ms)
        self.assertNotEqual(code, 0)


class PeriodicChecks(unittest.TestCase):
    """The app runs `json --checks` every 30 s. Nothing in it may name Steam to the Wi-Fi."""

    def snapshot(self, settings_over=None, extra_fakes=None, **kw):
        probes = []

        def curl_probe(url, iface=None, head_only=False, timeout=4.0, **_):
            probes.append((url, iface))
            return True, "200", 5

        fakes = {
            "load_settings": lambda: settings(**(settings_over or {})),
            "detect_interfaces": lambda s: ("en0", "en7", "iPhone USB"),
            "singbox_pid": lambda: None,
            "net_bytes": lambda: {},
            "iface_info": lambda dev: {"exists": True, "active": True, "ipv4": "192.0.2.5", "ipv6": []},
            "has_ifscope_default": lambda dev: True,
            "service_order_list": lambda: [],
            "nextdns_app_status": lambda: "Connected",
            "tether_conflicts": lambda: [],
            "detect_proton": lambda: None,
            "learned_sites": lambda: {},
            "get_dhcp_dns": lambda dev: ["192.0.2.53"],
            "curl_probe": curl_probe,
            "ping_probe": lambda *a, **k: {"ok": True, "loss_pct": 0.0, "detail": "ok"},
            "test_udp_dns": lambda *a, **k: (True, "ok"),
            "test_nextdns_live": lambda *a, **k: {"ok": True, "data": {}},
            "helper_passwordless_ready": lambda: False,
            "helper_is_current": lambda: False,
            "primary_default_dev": lambda: "en0",
            "recent_log_issues": lambda n=8: [],
            "dns_capturing_proxies": lambda: [],
        }
        fakes.update(extra_fakes or {})
        with mock.patch.multiple(sn, **fakes), mock.patch.object(sn.time, "sleep"):
            kw.setdefault("run_network_checks", True)
            snap = sn.gather_snapshot(**kw)
        return snap, probes

    def test_periodic_checks_never_ask_steam_over_wifi(self):
        snap, probes = self.snapshot()
        self.assertNotIn("steam_wifi", snap["checks"])
        self.assertIn("steam_cell", snap["checks"])  # Steam over the phone is still checked
        self.assertFalse([p for p in probes if "steam" in p[0] and p[1] == "en0"], probes)

    def test_steam_over_wifi_only_when_asked(self):
        snap, probes = self.snapshot(steam_wifi_probe=True)
        self.assertIn(("https://store.steampowered.com", "en0"), probes)
        self.assertIn("steam_wifi", snap["checks"])

    def test_phone_gone_says_steam_and_games_are_offline(self):
        # Steam and games use the phone only: with Proton or without, they're offline, not elsewhere.
        running = {
            "singbox_pid": lambda: 4242,
            "clash_get": lambda *a, **k: None,
            "read_mode": lambda: {"dns": "wifi"},
            "run": lambda *a, **k: subprocess.CompletedProcess([], 0, "", ""),
            "default_dns_server": lambda out: "172.19.0.1",
            "iface_info": lambda dev: {"exists": True, "active": dev != "en7", "ipv4": "192.0.2.5", "ipv6": []},
        }
        for proton in ("utun12", None):
            snap, _ = self.snapshot(extra_fakes=dict(running, detect_proton=lambda p=proton: p))
            msg = next(i for i in snap["issues"] if i.startswith("Cellular"))
            self.assertIn("Steam and game stores only use the phone, so they're offline until the iPhone", msg)
            self.assertNotIn("Proton", msg)
            self.assertNotIn("using Wi-Fi", msg)

    def test_the_phone_failing_nextdns_is_no_dns_warning_while_dns_uses_wifi(self):
        # 2026-12-07 23:12: new connections over the phone failed under a Steam download, so NextDNS's
        # handshake over it was cut; every lookup (over Wi-Fi) worked, yet the app warned about DNS.
        cut = "curl: (35) LibreSSL SSL_connect: SSL_ERROR_SYSCALL in connection to dns.nextdns.io:443"
        wifi_dns_down = False

        def curl_probe(url, iface=None, head_only=False, timeout=4.0, **_):
            if "nextdns" in url and (iface == "en7" or wifi_dns_down):
                return False, cut, 5000
            return True, "203.0.113.7", 5

        def live(timeout=5.0, iface=None, doh_profile=None):
            return {"ok": False, "error": cut} if iface == "en7" else {"ok": True, "data": {}}

        fakes = {"curl_probe": curl_probe, "test_nextdns_live": live}
        snap, _ = self.snapshot(extra_fakes=fakes)
        self.assertFalse([i for i in snap["issues"] if "NextDNS" in i], snap["issues"])
        self.assertTrue(snap["checks"]["cell_nextdns"]["standby"])
        self.assertTrue(snap["checks"]["cell_nextdns_live"]["standby"])
        wifi_dns_down = True  # then the phone is DNS's way out, and its failing matters
        snap, _ = self.snapshot(extra_fakes=fakes)
        self.assertEqual(len([i for i in snap["issues"] if "Cellular" in i and "NextDNS" in i]), 2, snap["issues"])
        self.assertNotIn("standby", snap["checks"]["cell_nextdns"])

    def test_periodic_checks_include_proton_ip_and_flag_stalled_tunnel(self):
        def curl_probe(url, iface=None, head_only=False, timeout=4.0, **_):
            if iface == "utun13":
                return True, "146.70.142.134", 42
            return True, "200", 5

        snap, _ = self.snapshot(
            settings_over={"proton_scope": "all"},
            extra_fakes={"detect_proton": lambda: "utun13", "curl_probe": curl_probe},
        )
        self.assertEqual(snap["checks"]["proton_ip"]["ok"], True)
        self.assertEqual(snap["checks"]["proton_ip"]["detail"], "146.70.142.134")
        self.assertEqual(snap["routes"]["general"], "proton")

        def fail_proton(url, iface=None, head_only=False, timeout=4.0, **_):
            if iface == "utun13":
                return False, "curl: (28) Connection timed out", 4000
            return True, "200", 5

        snap_bad, _ = self.snapshot(
            extra_fakes={"detect_proton": lambda: "utun13", "curl_probe": fail_proton},
        )
        self.assertFalse(snap_bad["checks"]["proton_ip"]["ok"])
        self.assertTrue(any("Proton VPN (utun13)" in i for i in snap_bad["issues"]), snap_bad["issues"])

    def test_status_shows_everyday_traffic_and_watch_tags_vpn(self):
        snap = {
            "running": True, "pid": 123, "mode": {}, "proton": {"connected": True, "iface": "utun13", "no_data": False},
            "proton_scope": "all",
            "routes": {"steam": "cellular", "engines": "proton", "games_online": "proton",
                       "proton_auth": "proton", "blocked": "proton", "general": "proton", "dns": "wifi"},
            "categories": ["games"], "learned": {"count": 0, "recent": []}, "tether_conflicts": [],
            "helper_ready": True, "nextdns_id": "829db5", "nextdns_app": "Connected", "primary_default": "utun13",
            "wifi": {"dev": "en0", "active": True, "ipv4": "10.2.34.156", "rx_bps": 0, "tx_bps": 0, "rx_total": 0, "tx_total": 0},
            "cellular": {"dev": "en7", "active": True, "ipv4": "192.0.0.2", "rx_bps": 0, "tx_bps": 0, "rx_total": 0, "tx_total": 0, "label": "iPhone USB"},
            "clash_totals": {"download": 0, "upload": 0},
            "apps": [
                {"process": "zen", "outbound": "proton-out", "count": 2, "download": 1024, "upload": 512, "hosts": ["example.com"]},
                {"process": "steam", "outbound": "hold-out", "count": 1, "download": 0, "upload": 0, "hosts": ["steamcontent.com"]},
            ],
            "checks": {"proton_ip": {"ok": True, "detail": "146.70.142.134", "latency_ms": 30}},
            "log_issues": [], "issues": [],
        }
        out = io.StringIO()
        with mock.patch.object(sn, "gather_snapshot", return_value=snap), \
                mock.patch.object(sn, "print_phone_outages"), \
                mock.patch.object(sn, "use_color", return_value=False), \
                contextlib.redirect_stdout(out):
            sn.cmd_status(mock.Mock(fast=True, steam_wifi=False))
        text = out.getvalue()
        self.assertIn("Everyday traffic via:  Proton", text)
        self.assertIn("Proton VPN Internet", text)
        self.assertIn("[VPN ] zen", text)
        self.assertIn("[HOLD] steam", text)

        watch_out = io.StringIO()
        with mock.patch.object(sn, "gather_snapshot", side_effect=[snap, KeyboardInterrupt]), \
                mock.patch.object(sn, "use_color", return_value=False), \
                contextlib.redirect_stdout(watch_out):
            sn.cmd_watch(mock.Mock())
        wtext = watch_out.getvalue()
        self.assertIn("[VPN ] zen", wtext)
        self.assertIn("[HOLD] steam", wtext)

    def test_busy_fallback_also_excuses_steam_cell_timeout(self):
        # 2026-12-08: cell_ip timed out below 1 MB/s, tcp_connects passed and marked cell_ip busy,
        # but cell_busy stayed False so steam_cell raised a false "Steam blocked" orange warning.
        err_msg = "curl: (28) Connection timed out after 8002 milliseconds"
        calls = iter([{"en7": (0, 0)}, {"en7": (350_000, 10_000)}, {"en7": (350_000, 10_000)}, {"en7": (700_000, 20_000)}])
        tcp_kwargs = []

        def curl_probe(url, iface=None, head_only=False, timeout=4.0, **_):
            if iface == "en7":
                return False, err_msg, 8000
            return True, "203.0.113.7", 5

        def fake_tcp(dev, *a, **kw):
            tcp_kwargs.append(kw)
            return True

        snap, _ = self.snapshot(extra_fakes={
            "net_bytes": lambda: next(calls, {"en7": (700_000, 20_000)}),
            "curl_probe": curl_probe,
            "tcp_connects": fake_tcp,
            "test_nextdns_live": lambda *a, **k: {"ok": False, "error": err_msg} if k.get("iface") == "en7" or (len(a) > 1 and a[1] == "en7") else {"ok": True, "data": {}},
        })
        self.assertEqual(snap["issues"], [])
        self.assertTrue(snap["checks"]["cell_ip"]["busy"])
        self.assertTrue(snap["checks"]["steam_cell"]["busy"])
        self.assertEqual(tcp_kwargs, [{"hosts": ("1.1.1.1",), "timeout": 3.0, "http_check": False}])

    def test_upload_traffic_counts_as_busy_and_skips_cell_retries(self):
        # High upload (tx >= 1 MB/s, rx == 0) must count as busy and run each cell curl once (no
        # retries piling onto a saturated phone link or stalling health checks for 20 s).
        err_msg = "curl: (28) Connection timed out after 5000 milliseconds"
        calls = iter([{"en7": (0, 0)}, {"en7": (0, 2_000_000)}, {"en7": (0, 2_000_000)}, {"en7": (0, 4_000_000)}])
        seen_cell_probes = []

        def curl_probe(url, iface=None, head_only=False, timeout=4.0, **_):
            if iface == "en7":
                seen_cell_probes.append((url, timeout))
                return False, err_msg, 5000
            return True, "203.0.113.7", 5

        snap, _ = self.snapshot(extra_fakes={
            "net_bytes": lambda: next(calls, {"en7": (0, 4_000_000)}),
            "curl_probe": curl_probe,
            "test_nextdns_live": lambda *a, **k: {"ok": False, "error": err_msg} if (len(a) > 1 and a[1] == "en7") else {"ok": True, "data": {}},
        })
        self.assertEqual(snap["issues"], [])
        self.assertTrue(snap["checks"]["cell_ip"]["busy"])
        self.assertTrue(snap["checks"]["steam_cell"]["busy"])
        # Each cellular curl ran once (no retry_once) with the shorter busy timeouts.
        self.assertEqual(len(seen_cell_probes), 3, seen_cell_probes)
        self.assertIn(("https://store.steampowered.com", 5.0), seen_cell_probes)

    def test_idle_half_dead_phone_requires_http_reply_and_reports_no_data(self):
        # 2026-12-08 23:39-23:52: on an idle half-dead 5G link, SYN/SYN-ACK answered while all HTTP
        # payloads timed out. gather_snapshot must pass http_check=True and report PHONE_NO_DATA
        # rather than falsely claiming "Link busy" or "Steam blocked".
        err_msg = "curl: (28) Connection timed out after 6000 milliseconds"
        tcp_kwargs = []

        def curl_probe(url, iface=None, head_only=False, timeout=4.0, **_):
            if iface == "en7":
                return False, err_msg, 6000
            return True, "203.0.113.7", 5

        def fake_tcp(dev, *a, **kw):
            tcp_kwargs.append(kw)
            return not kw.get("http_check")

        snap, _ = self.snapshot(extra_fakes={
            "curl_probe": curl_probe,
            "tcp_connects": fake_tcp,
            "test_nextdns_live": lambda *a, **k: {"ok": False, "error": err_msg} if (len(a) > 1 and a[1] == "en7") else {"ok": True, "data": {}},
        })
        self.assertEqual(tcp_kwargs, [{"hosts": ("1.1.1.1",), "timeout": 3.0, "http_check": True}])
        self.assertEqual(len(snap["issues"]), 1, snap["issues"])
        self.assertIn("mobile data isn't getting through", snap["issues"][0])
        self.assertNotIn("Steam blocked", snap["issues"][0])

    def test_idle_phone_with_plain_http_reply_but_failing_https_still_reports_no_data(self):
        # 2026-12-09 12:02: on an idle phone (454 B/s), all HTTPS checks timed out, plain HTTP HEAD
        # to 1.1.1.1:80 answered, and gather_snapshot falsely stamped every check [BUSY] with 0 issues.
        err_msg = "curl: (28) Connection timed out after 6000 milliseconds"

        def curl_probe(url, iface=None, head_only=False, timeout=4.0, **_):
            if iface == "en7":
                return False, err_msg, 6000
            return True, "203.0.113.7", 5

        snap, _ = self.snapshot(extra_fakes={
            "curl_probe": curl_probe,
            "tcp_connects": lambda *a, **k: True,
            "test_nextdns_live": lambda *a, **k: {"ok": False, "error": err_msg} if (len(a) > 1 and a[1] == "en7") else {"ok": True, "data": {}},
        })
        self.assertEqual(len(snap["issues"]), 1, snap["issues"])
        self.assertIn("mobile data isn't getting through", snap["issues"][0])
        self.assertFalse(snap["checks"]["cell_ip"].get("busy"))

    def test_idle_phone_recovering_mid_snapshot_shows_real_ip_not_busy(self):
        err_msg = "curl: (28) Connection timed out after 6000 milliseconds"
        ip_tries = iter([(False, err_msg, 6000), (False, err_msg, 6000), (True, "198.51.100.42", 210)])
        steam_tries = iter([(False, err_msg, 8000), (False, err_msg, 8000), (True, "200", 350)])

        def curl_probe(url, iface=None, head_only=False, timeout=4.0, **_):
            if iface != "en7":
                return True, "203.0.113.7", 5
            if url == sn.IP_URL:
                return next(ip_tries)
            if url == "https://store.steampowered.com":
                return next(steam_tries)
            return True, "ok", 50

        snap, _ = self.snapshot(extra_fakes={
            "curl_probe": curl_probe,
            "tcp_connects": lambda *a, **k: True,
            "test_nextdns_live": lambda *a, **k: {"ok": True, "data": {}},
        })
        self.assertEqual(snap["issues"], [])
        self.assertTrue(snap["checks"]["cell_ip"]["ok"])
        self.assertEqual(snap["checks"]["cell_ip"]["detail"], "198.51.100.42")
        self.assertFalse(snap["checks"]["cell_ip"].get("busy"))
        self.assertTrue(snap["checks"]["steam_cell"]["ok"])

    def test_fast_status_reports_active_phone_no_data_issue(self):
        snap, _ = self.snapshot(run_network_checks=False, extra_fakes={
            "singbox_pid": lambda: 1234,
            "default_dns_server": lambda _: "172.19.0.1",
            "read_mode": lambda: {"dns": "wifi", "phone_no_data": True},
            "clash_get": lambda *a, **k: {"connections": []},
        })
        self.assertEqual(len(snap["issues"]), 1, snap["issues"])
        self.assertIn("mobile data isn't getting through", snap["issues"][0])

    def test_active_cellular_transfers_below_1mb_skip_retries(self):
        # 2026-12-09: a congested 5G download dipping to 500 KB/s (< 1 MB/s) caused gather_snapshot
        # to retry every cellular curl twice (~18 s), piling 8 doomed handshakes onto the phone.
        err_msg = "curl: (28) Connection timed out after 5000 milliseconds"
        calls = iter([{"en7": (0, 0)}, {"en7": (500_000, 10_000)}, {"en7": (500_000, 10_000)}, {"en7": (900_000, 20_000)}])
        seen_cell_probes = []
        conns = {"connections": [{"chains": ["cellular-out"], "download": 5_000_000, "upload": 4000,
                                  "metadata": {"process": "steam_osx", "host": "cache1-sgp1.steamcontent.com"}}]}

        def curl_probe(url, iface=None, head_only=False, timeout=4.0, **_):
            if iface == "en7":
                seen_cell_probes.append((url, timeout))
                return False, err_msg, 5000
            return True, "203.0.113.7", 5

        snap, _ = self.snapshot(extra_fakes={
            "singbox_pid": lambda: 1234,
            "default_dns_server": lambda _: "172.19.0.1",
            "read_mode": lambda: {"dns": "wifi"},
            "dns_capturing_proxies": lambda: [],
            "net_bytes": lambda: next(calls, {"en7": (900_000, 20_000)}),
            "clash_get": lambda path, **_: conns if path == "/connections" else None,
            "curl_probe": curl_probe,
            "tcp_connects": lambda *a, **k: True,
            "test_nextdns_live": lambda *a, **k: {"ok": False, "error": err_msg} if (len(a) > 1 and a[1] == "en7") else {"ok": True, "data": {}},
        })
        self.assertEqual(snap["issues"], [])
        self.assertTrue(snap["checks"]["cell_ip"]["busy"])
        self.assertEqual(len(seen_cell_probes), 3, seen_cell_probes)
        self.assertIn(("https://store.steampowered.com", 5.0), seen_cell_probes)

    def test_active_download_skips_heavy_cellular_https_probes(self):
        # When en7 is actively downloading >= 1 MB/s and DNS is on Wi-Fi, skip the 4 heavy HTTPS/TLS
        # probes over en7 so periodic 30 s checks don't compete with a live Steam download.
        calls = iter([{"en7": (0, 0)}, {"en7": (5_000_000, 50_000)}, {"en7": (5_000_000, 50_000)}, {"en7": (10_000_000, 100_000)}])
        cell_curls = []
        cell_live = []

        def curl_probe(url, iface=None, head_only=False, timeout=4.0, **_):
            if iface == "en7":
                cell_curls.append(url)
            return True, "203.0.113.7", 5

        def fake_live(timeout=5.0, iface=None, doh_profile=None):
            if iface == "en7":
                cell_live.append(iface)
            return {"ok": True, "data": {}}

        snap, _ = self.snapshot(extra_fakes={
            "singbox_pid": lambda: 1234,
            "default_dns_server": lambda _: "172.19.0.1",
            "read_mode": lambda: {"dns": "wifi"},
            "net_bytes": lambda: next(calls, {"en7": (10_000_000, 100_000)}),
            "clash_get": lambda *a, **k: {"connections": []},
            "curl_probe": curl_probe,
            "test_nextdns_live": fake_live,
        })
        self.assertEqual(snap["issues"], [])
        self.assertEqual(cell_curls, [])
        self.assertEqual(cell_live, [])
        self.assertTrue(snap["checks"]["cell_ip"]["busy"])
        self.assertTrue(snap["checks"]["steam_cell"]["busy"])
        self.assertTrue(snap["checks"]["cell_nextdns_live"]["busy"])
        self.assertTrue(snap["checks"]["cell_ping"]["ok"])

        # When DNS IS relying on cellular (dns == "cellular"), keep probing cellular HTTPS/DNS.
        calls2 = iter([{"en7": (0, 0)}, {"en7": (5_000_000, 50_000)}, {"en7": (5_000_000, 50_000)}, {"en7": (10_000_000, 100_000)}])
        snap2, _ = self.snapshot(extra_fakes={
            "singbox_pid": lambda: 1234,
            "default_dns_server": lambda _: "172.19.0.1",
            "read_mode": lambda: {"dns": "cellular"},
            "net_bytes": lambda: next(calls2, {"en7": (10_000_000, 100_000)}),
            "clash_get": lambda *a, **k: {"connections": []},
            "curl_probe": curl_probe,
            "test_nextdns_live": fake_live,
        })
        self.assertEqual(len(cell_curls), 3)
        self.assertEqual(cell_live, ["en7"])

    def test_nextdns_live_queries_direct_subdomain_and_reports_dns_ms(self):
        captured = []

        def fake_run(cmd, timeout=5.0):
            captured.append(cmd)
            body = json.dumps({"status": "ok", "protocol": "DOH", "server": "vultr-blr-1"})
            return mock.Mock(returncode=0, stdout=body + "\n__SPLITNET_DNS_S__0.0294", stderr="")

        with mock.patch.object(sn, "run", side_effect=fake_run):
            res = sn.test_nextdns_live(timeout=4.0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["latency_ms"], 29)
        self.assertEqual(res["data"]["server"], "vultr-blr-1")
        self.assertRegex(captured[0][-1], r"^https://[0-9a-f]{10}\.test\.nextdns\.io/$")

    def test_cli_flag(self):
        with mock.patch.object(sn, "gather_snapshot", return_value={}) as g, \
                mock.patch.object(sn.sys, "argv", ["splitnet", "json", "--checks"]), \
                contextlib.redirect_stdout(io.StringIO()):
            sn.main()
        g.assert_called_once_with(run_network_checks=True, steam_wifi_probe=False)


class EncryptedFallback(unittest.TestCase):
    """When NextDNS is blocked on Wi-Fi with no phone or Proton, lookups went to the campus DNS in
    plain text. Another encrypted DNS is tried first."""

    def test_setting(self):
        for value, want in (("quad9", "quad9"), ("off", "off"), ("cloudflare", "cloudflare"),
                            ("8.8.8.8", "cloudflare"), (None, "cloudflare"), (3, "cloudflare")):
            raw = {} if value is None else {"fallback_dns": value}
            with mock.patch.object(sn, "raw_settings", return_value=raw), mock.patch.object(sn, "ensure_dirs"):
                self.assertEqual(sn.load_settings()["fallback_dns"], want, value)

    def test_probe_query_is_example_com_a(self):
        import base64
        wire = base64.urlsafe_b64decode(sn.EXAMPLE_DNS_QUERY + "=" * (-len(sn.EXAMPLE_DNS_QUERY) % 4))
        self.assertEqual(wire[4:6], b"\x00\x01")  # one question
        self.assertEqual(wire[12:], b"\x07example\x03com\x00\x00\x01\x00\x01")  # example.com IN A

    def probe(self, provider, out="200 application/dns-message", code=0):
        calls = []

        def run(cmd, timeout=None):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, code, out, "")

        with mock.patch.object(sn, "run", run):
            return sn.fallback_doh_ok(settings(fallback_dns=provider), "en0"), calls

    def test_probe_goes_over_wifi_to_the_providers_ip(self):
        ok, calls = self.probe("quad9")
        self.assertTrue(ok)
        cmd = calls[0]
        self.assertEqual(cmd[cmd.index("--interface") + 1], "en0")
        self.assertTrue(cmd[-1].startswith("https://9.9.9.9/dns-query?dns="), cmd[-1])

    def test_probe_failures(self):
        self.assertFalse(self.probe("cloudflare", out="403 text/html")[0])  # a firewall's block page
        self.assertFalse(self.probe("cloudflare", out="000 ", code=28)[0])  # timed out
        ok, calls = self.probe("off")
        self.assertEqual((ok, calls), (False, []))

    def test_labels(self):
        self.assertEqual(sn.dns_path_label("alt", settings(fallback_dns="quad9")), "Quad9's encrypted DNS over Wi-Fi")
        self.assertIn("unencrypted", sn.dns_path_label("dhcp", settings()))


PROTON_PROXY = {"name": "Proton VPN Split tunneling", "app": "ProtonVPN", "bundle": "ch.protonvpn.mac.Transparent-Proxy"}
PROTON_PROXY_PROCESS = "98836 /Library/SystemExtensions/BD24/ch.protonvpn.mac.Transparent-Proxy.systemextension/x\n"
# nettop -p 98836 -L 1 -n -x -J bytes_in,bytes_out, while it relays lookups that get no answer
PROXY_FLOWS = ",bytes_in,bytes_out,\nch.protonvpn.ma.98836,26843,233702,\nudp4 *:60861<->*:*,71,32,\nudp4 *:55300<->*:*,0,2400,\n"
NO_FLOWS = ",bytes_in,bytes_out,\n"


class TransparentProxies(unittest.TestCase):
    """Proton VPN's Split Tunneling took over macOS's DNS lookups for the apps on its list and sent
    them out bound to Wi-Fi, where 172.19.0.1 never answers: www.google.com failed for 30 s at a time."""

    def prefs(self, *configs):
        """A keyed archive shaped like /Library/Preferences/com.apple.networkextension.plist."""
        objs = ["$null"]

        def add(obj):
            objs.append(obj)
            return plistlib.UID(len(objs) - 1)

        for name, app, tunnel_type, enabled, bundle in configs:
            proto = add({"NEProviderBundleIdentifier": add(bundle), "ServerAddress": add("127.0.0.1")})
            vpn = add({"TunnelType": tunnel_type, "Enabled": enabled, "Protocol": proto})
            add({"Name": add(name), "ApplicationName": add(app), "VPN": vpn})
        add({"Name": add("com.apple.preferences.application-firewall"), "ContentFilter": plistlib.UID(0)})
        path = Path(tempfile.mkdtemp()) / "ne.plist"
        path.write_bytes(plistlib.dumps({"$archiver": "NSKeyedArchiver", "$objects": objs}, fmt=plistlib.FMT_BINARY))
        self.addCleanup(shutil.rmtree, path.parent)
        return str(path)

    def found(self, prefs, processes=PROTON_PROXY_PROCESS, flows=PROXY_FLOWS):
        asked = []

        def run(cmd, **kw):
            asked.append(cmd)
            out = {"ps": processes, "nettop": flows}[cmd[0]]
            return subprocess.CompletedProcess(cmd, 0, out, "")

        with mock.patch.object(sn, "run", run):
            result = sn.dns_capturing_proxies(prefs)
        nettop = [c for c in asked if c[0] == "nettop"]
        self.assertTrue(all(c[1:3] == ["-p", "98836"] for c in nettop), nettop)
        return result

    PROTON = ("Proton VPN Split tunneling", "ProtonVPN", 2, True, "ch.protonvpn.mac.Transparent-Proxy")

    def test_finds_a_switched_on_proxy_whose_extension_runs(self):
        self.assertEqual(self.found(self.prefs(self.PROTON)), [PROTON_PROXY])

    def test_disabled_or_not_running_is_ignored(self):
        off = self.PROTON[:3] + (False,) + self.PROTON[4:]
        self.assertEqual(self.found(self.prefs(off)), [])
        self.assertEqual(self.found(self.prefs(self.PROTON), processes="1140 /usr/sbin/mDNSResponder\n"), [])

    def test_toggled_off_in_proton_is_ignored(self):
        """Seen live: after the toggle the config stays Enabled and the extension keeps running,
        but the proxy session is disconnected and holds no connections."""
        self.assertEqual(self.found(self.prefs(self.PROTON), flows=NO_FLOWS), [])

    def test_packet_tunnel_vpns_are_ignored(self):
        vpns = [("ProtonVPN", "ProtonVPN", 1, True, "ch.protonvpn.mac.WireGuard-Extension"),
                ("NextDNS", "NextDNS", 1, True, "io.nextdns.NextDNSMac.extension")]
        running = "22634 ch.protonvpn.mac.WireGuard-Extension\n500 io.nextdns.NextDNSMac.extension\n"
        self.assertEqual(self.found(self.prefs(*vpns), processes=running), [])

    def test_unreadable_settings_mean_none(self):
        bad = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, bad)
        (bad / "junk.plist").write_text("not a plist")
        self.assertEqual(self.found(str(bad / "missing.plist")), [])
        self.assertEqual(self.found(str(bad / "junk.plist")), [])

    def test_warning_names_the_setting_to_turn_off(self):
        self.assertIn("Turn it off in Proton VPN's settings", sn.proxy_dns_warning(PROTON_PROXY))
        other = sn.proxy_dns_warning({"name": "Web Shield", "app": "Acme", "bundle": "com.acme.proxy"})
        self.assertTrue(other.startswith("Web Shield (Acme) is a transparent proxy and is on. If it handles DNS"), other)
        same = sn.proxy_dns_warning({"name": "Acme Filter", "app": "Acme", "bundle": "com.acme.proxy"})
        self.assertTrue(same.startswith("Acme Filter is a transparent proxy"), same)

    def running_snapshot(self, proxies, running=True):
        extra = {
            "singbox_pid": lambda: 4242 if running else None,
            "clash_get": lambda *a, **k: None,
            "read_mode": lambda: {"dns": "wifi"},
            "run": lambda *a, **k: subprocess.CompletedProcess([], 0, "", ""),
            "default_dns_server": lambda out: "172.19.0.1",
            "get_dhcp_dns": lambda dev: [],  # adds an issue of its own, which must come after
            "dns_capturing_proxies": lambda: proxies,
        }
        snap, _ = PeriodicChecks.snapshot(PeriodicChecks(), extra_fakes=extra)
        return snap["issues"]

    def test_checks_put_the_warning_first_while_running(self):
        issues = self.running_snapshot([PROTON_PROXY])
        self.assertTrue(issues[0].startswith("Proton VPN's Split Tunneling is on"), issues)
        self.assertGreater(len(issues), 1)
        self.assertFalse(any("Split Tunneling" in i for i in self.running_snapshot([])))

    def test_no_warning_while_stopped(self):
        self.assertFalse(any("Split Tunneling" in i for i in self.running_snapshot([PROTON_PROXY], running=False)))


class PublicIP(unittest.TestCase):
    """The IP checks ask Cloudflare's trace page: ~90 ms against ~400 ms for api.ipify.org, which
    made the app's HTTP Probe read 381 ms on a 22 ms Wi-Fi."""

    def probe(self, out, url=None):
        done = subprocess.CompletedProcess([], 0, out, "")
        with mock.patch.object(sn, "run", lambda *a, **k: done):
            return sn.curl_probe(url or sn.IP_URL, iface="en0")

    def test_the_ip_is_read_from_the_trace(self):
        trace = "fl=1f1\nh=www.cloudflare.com\nip=203.0.113.7\nts=1.2\nloc=IN\n"
        ok, ip, _ = self.probe(trace)
        self.assertEqual((ok, ip), (True, "203.0.113.7"))

    def test_an_answer_without_an_ip_fails(self):
        ok, detail, _ = self.probe("<html>captive portal</html>")
        self.assertEqual((ok, detail), (False, "no IP in Cloudflare's answer"))

    def test_other_urls_are_left_alone(self):
        self.assertEqual(self.probe("200", url="https://store.steampowered.com")[:2], (True, "200"))


class StartPreflight(unittest.TestCase):
    """`splitnet restart` failed with "Resolving timed out" because the pre-flight lookup ran 0.4 s
    after the stop, while macOS was still moving DNS off SplitNet."""

    def preflight(self, results):
        check = mock.Mock(side_effect=results)
        with mock.patch.object(sn, "curl_check", check), mock.patch.object(sn.time, "sleep") as nap:
            return sn.wifi_preflight("en0"), check.call_count, nap.call_count

    def test_a_slow_first_lookup_is_retried(self):
        timeout = (False, "curl: (28) Resolving timed out after 4001 milliseconds")
        self.assertEqual(self.preflight([timeout, (True, "203.0.113.9")]), ((True, "203.0.113.9"), 2, 1))

    def test_success_is_not_retried(self):
        self.assertEqual(self.preflight([(True, "203.0.113.9")]), ((True, "203.0.113.9"), 1, 0))

    def test_gives_up_after_three_tries(self):
        results = [(False, "a"), (False, "b"), (False, "c")]
        self.assertEqual(self.preflight(results), ((False, "c"), 3, 2))

    def start(self, curl_results, proxies=(), euid=501, write=None):
        class Handover(Exception):
            pass

        def handover(args):
            raise Handover

        meta = {"wifi_dev": "en0", "cell_dev": "en7", "cell_label": "iPhone USB"}
        fakes = {
            "load_settings": lambda: settings(),
            "write_and_check_config": write or (lambda s, **k: (True, "", meta)),
            "iface_info": lambda dev: {"exists": True, "active": True, "ipv4": "192.0.2.5", "ipv6": []},
            "has_ifscope_default": lambda dev: True,
            "curl_check": mock.Mock(side_effect=curl_results),
            "singbox_pid": lambda: None,
            "dns_capturing_proxies": lambda: list(proxies),
            "require_sudo": handover,
        }
        out = io.StringIO()
        with mock.patch.multiple(sn, **fakes), mock.patch.object(sn.time, "sleep"), \
                mock.patch.object(sn.os, "geteuid", return_value=euid), contextlib.redirect_stdout(out):
            try:
                code = sn.cmd_start(mock.Mock())
            except Handover:
                code = "handed to root"
        return code, out.getvalue()

    def test_start_waits_out_warps_proxy_restarting(self):
        # 2026-12-19 18:35: a restart caught WARP's proxy restarting (the network had just changed),
        # one 0.5 s probe missed it, and everything was held ("Offline") until the watcher found WARP.
        answers = iter([False, False, False, True])
        detect = mock.Mock(side_effect=lambda s=None: next(answers))
        with mock.patch.object(sn, "detect_warp", detect), mock.patch.object(sn, "warp_cli", return_value="/bin/warp-cli"), \
                mock.patch.object(sn.time, "sleep") as nap:
            self.assertTrue(sn.wait_for_warp(settings()))
        self.assertEqual((detect.call_count, nap.call_count), (4, 3))
        passed = {}

        def write(s, **k):
            passed.update(k)
            return True, "", {"wifi_dev": "en0", "cell_dev": "en7", "cell_label": "iPhone USB"}

        with mock.patch.object(sn, "wait_for_warp", return_value=True):
            self.start([(True, "203.0.113.9"), (True, "198.51.100.7")], write=write)
        self.assertIs(passed.get("warp"), True)

    def test_start_gives_up_on_warp_after_a_few_seconds_and_skips_the_wait_without_it(self):
        detect = mock.Mock(return_value=False)
        with mock.patch.object(sn, "detect_warp", detect), mock.patch.object(sn, "warp_cli", return_value="/bin/warp-cli"), \
                mock.patch.object(sn.time, "sleep") as nap:
            self.assertFalse(sn.wait_for_warp(settings()))
        self.assertEqual((detect.call_count, nap.call_count), (8, 7))
        for s, cli in ((settings(), None), (settings(warp="off"), "/bin/warp-cli"), (settings(route_via="splitnet"), "/bin/warp-cli")):
            detect = mock.Mock(return_value=False)
            with mock.patch.object(sn, "detect_warp", detect), mock.patch.object(sn, "warp_cli", return_value=cli), \
                    mock.patch.object(sn.time, "sleep") as nap:
                self.assertFalse(sn.wait_for_warp(s))
            self.assertEqual((detect.call_count, nap.call_count), (1, 0), (s.get("warp"), s.get("route_via"), cli))

    def test_start_survives_a_slow_first_lookup(self):
        code, out = self.start([(False, "curl: (28) Resolving timed out"), (True, "203.0.113.9"), (True, "198.51.100.7")])
        self.assertEqual(code, "handed to root", out)
        self.assertNotIn("Pre-flight", out)

    def test_start_still_stops_when_wifi_has_no_internet(self):
        code, out = self.start([(False, "timed out")] * 3)
        self.assertEqual(code, 1)
        self.assertIn("Pre-flight Wi-Fi (en0) check failed", out)

    def test_start_warns_about_a_dns_capturing_proxy_once(self):
        ok = [(True, "203.0.113.9"), (True, "198.51.100.7")]
        code, out = self.start(list(ok), proxies=[PROTON_PROXY])
        self.assertEqual(code, "handed to root")
        self.assertEqual(out.count("Split Tunneling is on"), 1, out)
        _, as_root = self.start(list(ok), proxies=[PROTON_PROXY], euid=0)
        self.assertNotIn("Split Tunneling", as_root)

    def test_start_marks_idle_half_dead_phone_as_no_data(self):
        # 2026-12-09 12:01: start saw en7 idle + half-dead (SYN answered, HTTPS timed out) and
        # wrongly started with cell_up=True, causing Steam check to time out for 12 s.
        writes = []
        meta = {"wifi_dev": "en0", "cell_dev": "en7", "cell_label": "iPhone USB"}

        def write_cfg(s, **kw):
            writes.append(kw)
            return True, "", meta

        class Handover(Exception):
            pass

        fakes = {
            "load_settings": lambda: settings(),
            "write_and_check_config": write_cfg,
            "iface_info": lambda dev: {"exists": True, "active": True, "ipv4": "192.0.2.5", "ipv6": []},
            "has_ifscope_default": lambda dev: True,
            "net_bytes": lambda: {"en7": (1000, 500)},
            "curl_check": mock.Mock(side_effect=[
                (True, "203.0.113.9"),
                (False, "curl: (28) Connection timed out after 4001 milliseconds"),
            ]),
            "tcp_connects": lambda dev, *a, **kw: not kw.get("http_check"),
            "singbox_pid": lambda: None,
            "dns_capturing_proxies": lambda: [],
            "require_sudo": mock.Mock(side_effect=Handover),
        }
        with mock.patch.multiple(sn, **fakes), mock.patch.object(sn.time, "sleep"), \
                mock.patch.object(sn.os, "geteuid", return_value=501):
            with self.assertRaises(Handover):
                sn.cmd_start(mock.Mock())
        self.assertEqual(writes[-1].get("cell_up"), False)
        self.assertEqual(writes[-1].get("phone_no_data"), True)

    def test_start_respects_steam_5g_only_when_phone_is_on_lte(self):
        writes = []
        meta = {"wifi_dev": "en0", "cell_dev": "en7", "cell_label": "iPhone USB"}

        def write_cfg(s, **kw):
            writes.append(kw)
            return True, "", meta

        class Handover(Exception):
            pass

        phone_check = mock.Mock(return_value=(True, "198.51.100.7"))
        fakes = {
            "load_settings": lambda: settings(steam_5g_only=True),
            "write_and_check_config": write_cfg,
            "iface_info": lambda dev: {"exists": True, "active": True, "ipv4": "192.0.2.5", "ipv6": []},
            "has_ifscope_default": lambda dev: True,
            "curl_check": mock.Mock(return_value=(True, "203.0.113.9")),
            "phone_network": lambda window="15m": {"type": "LTE", "signal": 2, "at": "12:03:45"},
            "phone_internet": phone_check,
            "singbox_pid": lambda: None,
            "dns_capturing_proxies": lambda: [],
            "require_sudo": mock.Mock(side_effect=Handover),
        }
        with mock.patch.multiple(sn, **fakes), mock.patch.object(sn.time, "sleep"), \
                mock.patch.object(sn.os, "geteuid", return_value=501):
            with self.assertRaises(Handover):
                sn.cmd_start(mock.Mock())
        self.assertEqual(writes[-1].get("cell_up"), False)
        self.assertEqual(writes[-1].get("phone_not_5g"), True)
        self.assertEqual(writes[-1].get("wifi_phone"), False)
        self.assertEqual(writes[-1].get("cell_alive"), True)
        phone_check.assert_called_once()

    def test_start_on_lte_with_dead_phone_data_does_not_mark_cell_alive(self):
        writes = []
        meta = {"wifi_dev": "en0", "cell_dev": "en7", "cell_label": "iPhone USB"}

        def write_cfg(s, **kw):
            writes.append(kw)
            return True, "", meta

        class Handover(Exception):
            pass

        fakes = {
            "load_settings": lambda: settings(steam_5g_only=True),
            "write_and_check_config": write_cfg,
            "iface_info": lambda dev: {"exists": True, "active": True, "ipv4": "192.0.2.5", "ipv6": []},
            "has_ifscope_default": lambda dev: True,
            "curl_check": mock.Mock(return_value=(True, "203.0.113.9")),
            "phone_network": lambda window="15m": {"type": "LTE", "signal": 2, "at": "12:03:45"},
            "phone_internet": mock.Mock(return_value=(False, "curl: (28) Connection timed out")),
            "singbox_pid": lambda: None,
            "dns_capturing_proxies": lambda: [],
            "require_sudo": mock.Mock(side_effect=Handover),
        }
        with mock.patch.multiple(sn, **fakes), mock.patch.object(sn.time, "sleep"), \
                mock.patch.object(sn.os, "geteuid", return_value=501):
            with self.assertRaises(Handover):
                sn.cmd_start(mock.Mock())
        self.assertEqual(writes[-1].get("cell_up"), False)
        self.assertEqual(writes[-1].get("phone_no_data"), True)
        self.assertEqual(writes[-1].get("phone_not_5g"), False)
        self.assertEqual(writes[-1].get("cell_alive"), False)

    def test_start_on_lte_wifi_hotspot_without_usb_does_not_mark_cell_alive(self):
        writes = []
        meta = {"wifi_dev": "en0", "cell_dev": "en7", "cell_label": "iPhone USB", "wifi_phone": True}

        def write_cfg(s, **kw):
            writes.append(kw)
            return True, "", meta

        class Handover(Exception):
            pass

        phone_check = mock.Mock()
        fakes = {
            "load_settings": lambda: settings(steam_5g_only=True),
            "write_and_check_config": write_cfg,
            "iface_info": lambda dev: ({"exists": True, "active": True, "ipv4": "172.20.10.2", "ipv6": []}
                                       if dev == "en0" else {"exists": True, "active": False, "ipv4": None, "ipv6": []}),
            "has_ifscope_default": lambda dev: False,
            "curl_check": mock.Mock(return_value=(True, "203.0.113.9")),
            "phone_network": lambda window="15m": {"type": "LTE", "signal": 2, "at": "12:03:45"},
            "phone_internet": phone_check,
            "singbox_pid": lambda: None,
            "dns_capturing_proxies": lambda: [],
            "require_sudo": mock.Mock(side_effect=Handover),
        }
        with mock.patch.multiple(sn, **fakes), mock.patch.object(sn.time, "sleep"), \
                mock.patch.object(sn.os, "geteuid", return_value=501):
            with self.assertRaises(Handover):
                sn.cmd_start(mock.Mock())
        self.assertEqual(writes[-1].get("cell_up"), False)
        self.assertEqual(writes[-1].get("phone_not_5g"), True)
        self.assertEqual(writes[-1].get("cell_alive"), False)
        self.assertEqual(writes[-1].get("wifi_phone_alive"), True)
        phone_check.assert_not_called()

    def test_start_falls_back_cleanly_when_proton_tunnel_is_stalled(self):
        writes = []
        meta = {"wifi_dev": "en0", "cell_dev": "en7", "cell_label": "iPhone USB",
                "cell_up": True, "proton_dev": "utun13", "wifi_phone": False}

        def write_cfg(s, **kw):
            writes.append(kw)
            return True, "", meta

        class Handover(Exception):
            pass

        fakes = {
            "load_settings": lambda: settings(proton_scope="all"),
            "write_and_check_config": write_cfg,
            "iface_info": lambda dev: {"exists": True, "active": True, "ipv4": "192.0.2.5", "ipv6": []},
            "has_ifscope_default": lambda dev: True,
            "curl_check": mock.Mock(return_value=(True, "203.0.113.9")),
            "phone_internet": mock.Mock(return_value=(True, "198.51.100.7")),
            "tcp_connects": mock.Mock(return_value=False),
            "singbox_pid": lambda: None,
            "dns_capturing_proxies": lambda: [],
            "require_sudo": mock.Mock(side_effect=Handover),
        }
        out = io.StringIO()
        with mock.patch.multiple(sn, **fakes), mock.patch.object(sn.time, "sleep"), \
                mock.patch.object(sn.os, "geteuid", return_value=501), contextlib.redirect_stdout(out):
            with self.assertRaises(Handover):
                sn.cmd_start(mock.Mock())
        self.assertIsNone(writes[-1].get("proton_dev"))
        self.assertEqual(writes[-1].get("proton_no_data"), True)
        self.assertEqual(writes[-1].get("proton_hold"), True)
        self.assertIn("Proton VPN (utun13)", out.getvalue())

    def test_start_warms_doh_before_dns_keeper_and_skips_redundant_config_writes(self):
        # On root startup with no phone and cached rulesets: write_and_check_config runs once,
        # sing-box's DoH transport is warmed before splitnet-dns advertises 172.19.0.1 to macOS,
        # and flush_system_dns runs right after splitnet-dns registers (before cell-watch starts).
        events = []
        writes = []
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            cfg_path = td / "config.json"
            log_path = td / "splitnet.log"
            pid_path = td / "sing-box.pid"
            dns_pid_path = td / "dns-keeper.pid"
            watch_pid_path = td / "cell-watch.pid"
            singbox_bin = td / "sing-box"
            dns_bin = td / "splitnet-dns"
            singbox_bin.write_text("#!/bin/sh\n")
            dns_bin.write_text("#!/bin/sh\n")
            meta = {
                "wifi_dev": "en0", "cell_dev": "en7", "cell_label": "iPhone USB",
                "cell_up": False, "proton_dev": None, "wifi_phone": False,
                "routes": {"steam": "none", "engines": "wifi", "games_online": "none",
                           "proton_auth": "wifi", "blocked": "wifi", "general": "wifi"},
            }

            def write_cfg(s, **kw):
                writes.append(kw)
                cfg_path.write_text("{}")
                return True, "", meta

            class FakeProc:
                def __init__(self, pid):
                    self.pid = pid

                def poll(self):
                    return None

            next_pid = iter([41001, 41002, 41003])

            def fake_popen(cmd, **kw):
                cmd0 = str(cmd[0])
                if cmd0 == str(singbox_bin):
                    events.append("sing-box")
                elif cmd0 == str(dns_bin):
                    events.append("dns-keeper")
                elif "cell-watch" in cmd:
                    events.append("cell-watch")
                return FakeProc(next(next_pid))

            def fake_subproc_run(cmd, **kw):
                if cmd == ["/usr/sbin/scutil"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="ServerAddresses : 172.19.0.1\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            def fake_warmup(timeout=4.0):
                events.append("warmup-doh")
                return True

            def fake_flush():
                events.append("flush-dns")

            fakes = {
                "load_settings": lambda: settings(proton_scope="blocked"),
                "write_and_check_config": write_cfg,
                "iface_info": lambda dev: ({"exists": True, "active": True, "ipv4": "192.0.2.5", "ipv6": []}
                                           if dev == "en0" else {"exists": True, "active": False, "ipv4": None, "ipv6": []}),
                "has_ifscope_default": lambda dev: False,
                "curl_check": mock.Mock(return_value=(True, "203.0.113.9")),
                "test_nextdns_live": lambda timeout=5: {"ok": True, "data": {"protocol": "DOH", "server": "vultr-blr-1"}},
                "singbox_pid": lambda: None,
                "require_sudo": lambda a: None,
                "HELPER_SINGBOX_PATH": singbox_bin,
                "SING_BOX_BIN": str(singbox_bin),
                "HELPER_STATE_DIR": td,
                "CONFIG_PATH": cfg_path,
                "LOG_PATH": log_path,
                "PID_PATH": pid_path,
                "DNS_KEEPER_BIN": dns_bin,
                "DNS_PID_PATH": dns_pid_path,
                "WATCH_PID_PATH": watch_pid_path,
                "secure_state_dir": lambda: None,
                "fix_tether_sharing": lambda: [],
                "refresh_rulesets": lambda: [],
                "nextdns_app_status": lambda: "Connected",
                "rotate_log_if_big": lambda **kw: None,
                "clash_get": lambda path, **kw: {"version": "1.14.8"},
                "pin_wifi_routes": lambda s, d: None,
                "dns_through_tunnel_ok": fake_warmup,
                "flush_system_dns": fake_flush,
                "write_mode": lambda rec: None,
                "self_command": lambda: ["/usr/local/libexec/splitnet-ctl"],
                "append_splitnet_log": lambda msg: None,
                "run": lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr=""),
            }
            out = io.StringIO()
            with mock.patch.multiple(sn, **fakes), mock.patch.object(sn.time, "sleep"), \
                    mock.patch.object(sn.os, "geteuid", return_value=0), \
                    mock.patch.object(sn.subprocess, "Popen", side_effect=fake_popen), \
                    mock.patch.object(sn.subprocess, "run", side_effect=fake_subproc_run), \
                    contextlib.redirect_stdout(out):
                code = sn.cmd_start(mock.Mock())
            self.assertEqual(code, 0, out.getvalue())
            self.assertEqual(len(writes), 1, writes)
            self.assertEqual(events, ["sing-box", "warmup-doh", "dns-keeper", "flush-dns", "cell-watch"])

    def test_udp_dns_default_host_and_wifi_nextdns_standby_on_proton(self):
        # Periodic Wi-Fi DHCP checks must not query dns.nextdns.io in plaintext UDP:53, and when
        # everyday traffic+DNS already runs over healthy Proton, a Wi-Fi NextDNS DoH blip is standby.
        import inspect
        self.assertEqual(inspect.signature(sn.test_udp_dns).parameters["host"].default, "captive.apple.com")

        def fake_curl(url, iface=None, head_only=False, timeout=4.0, **_):
            if "dns.nextdns.io" in url and iface == "en0":
                return False, "timed out", 3500
            if iface == "utun13":
                return True, "146.70.142.134", 45
            return True, "200", 5

        snap, _ = PeriodicChecks.snapshot(
            self,
            settings_over={"proton_scope": "all"},
            extra_fakes={
                "singbox_pid": lambda: 4242,
                "clash_get": lambda path, port=9090, timeout=1.5: {"connections": []},
                "read_mode": lambda: {"proton": "utun13", "proton_no_data": False, "general": "proton",
                                      "steam": "cellular", "blocked": "proton", "dns": "wifi"},
                "detect_proton": lambda: "utun13",
                "default_dns_server": lambda s: "172.19.0.1",
                "run": lambda *a, **k: subprocess.CompletedProcess([], 0, "", ""),
                "curl_probe": fake_curl,
            },
        )
        self.assertTrue(snap["checks"]["wifi_nextdns"].get("standby"))
        self.assertFalse(any("NextDNS DoH over Wi-Fi" in i for i in snap["issues"]), snap["issues"])


class RootHardening(unittest.TestCase):
    """Passwordless root must never run, load or trust anything the user's account can change."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    @with_real_root_paths
    def test_root_uses_only_system_folders_and_its_own_files(self):
        self.assertEqual(ROOT_PATH, "/usr/bin:/bin:/usr/sbin:/sbin")
        self.assertTrue(rsn.AS_ROOT)
        self.assertEqual(rsn.RUNTIME_DIR, rsn.HELPER_STATE_DIR)
        self.assertEqual(rsn.state_dirs(), (rsn.HELPER_STATE_DIR,))
        self.assertEqual(rsn.SING_BOX_BIN, "/usr/local/libexec/splitnet/sing-box")
        self.assertEqual(rsn.DNS_KEEPER_BIN, rsn.HELPER_DNS_PATH)
        with self.assertRaises(RuntimeError):
            rsn.ensure_dirs()  # root never writes in the user's folder
        self.assertIn("/opt/homebrew/bin", os.environ["PATH"].split(":"))  # the user's copy is unchanged

    def test_root_reads_only_regular_files_the_user_owns(self):
        f = self.tmp / "custom-apps.json"
        f.write_text('{"proton": "off"}')
        self.assertEqual(rsn.read_owner_file(f), '{"proton": "off"}')
        link = self.tmp / "link.json"
        link.symlink_to(f)
        self.assertIsNone(rsn.read_owner_file(link))
        with mock.patch.object(rsn, "OWNER_UID", os.getuid() + 1):
            self.assertIsNone(rsn.read_owner_file(f))  # someone else's file
        self.assertIsNone(rsn.read_owner_file(self.tmp))

    @with_real_root_paths
    def test_process_identity(self):
        cfg = "/var/db/splitnet/config.json"
        cases = [
            ("sing-box", (0, f"/usr/local/libexec/splitnet/sing-box run -c {cfg}"), True),
            ("sing-box", (0, f"/opt/homebrew/bin/sing-box run -c {cfg}"), True),  # started by an older helper
            ("sing-box", (501, f"/opt/homebrew/bin/sing-box run -c {cfg}"), False),  # not root's
            ("sing-box", (0, "/usr/sbin/sshd -i"), False),
            ("cell-watch", (0, "/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/"
                               "Versions/3.9/Resources/Python.app/Contents/MacOS/Python -I "
                               "/usr/local/libexec/splitnet-ctl cell-watch 52932"), True),
            ("cell-watch", (0, "/usr/bin/vim cell-watch.txt"), False),
            ("dns-keeper", (0, "/usr/local/libexec/splitnet-dns 52932 172.19.0.1 utun19 172.19.0.1"), True),
            ("dns-keeper", (0, "/sbin/launchd"), False),
        ]
        for kind, info, want in cases:
            with mock.patch.object(rsn, "process_args", return_value=info):
                self.assertEqual(rsn.is_our_process(1234, kind), want, (kind, info))
        with mock.patch.object(rsn, "process_args", return_value=None):
            self.assertFalse(rsn.is_our_process(1234, "sing-box"))

    def test_root_stop_signals_only_its_own_processes(self):
        root_dir, user_dir = self.tmp / "root", self.tmp / "user"
        root_dir.mkdir()
        user_dir.mkdir()
        (user_dir / "cell-watch.pid").write_text("4242\n")  # the user's folder: never read by root
        (user_dir / "dns-keeper.pid").write_text("4243\n")
        (root_dir / "cell-watch.pid").write_text("4244\n")
        (root_dir / "dns-keeper.pid").write_text("4245\n")  # a PID now reused by another program
        (root_dir / "sing-box.pid").write_text("4246\n")
        procs = {
            4242: (0, "python /usr/local/libexec/splitnet-ctl cell-watch 1"),
            4243: (0, "/usr/local/libexec/splitnet-dns 1 172.19.0.1 utun19 172.19.0.1"),
            4244: (0, "python -I /usr/local/libexec/splitnet-ctl cell-watch 4246"),
            4245: (0, "/usr/sbin/sshd -i"),
            4246: (0, f"/usr/local/libexec/splitnet/sing-box run -c {root_dir / 'config.json'}"),
        }
        signals = []

        def kill(pid, sig):
            if sig == 0:
                raise ProcessLookupError()  # gone at once
            signals.append((pid, sig))

        none = subprocess.CompletedProcess([], 1, "", "")
        fakes = {
            "HELPER_STATE_DIR": root_dir, "CONFIG_DIR": user_dir,
            "process_args": lambda pid: procs.get(pid),
            "run": lambda cmd, timeout=5.0: none,
            "load_settings": lambda: settings(), "unpin_wifi_routes": lambda s: None,
            "flush_system_dns": lambda: None, "run_as_owner": lambda cmd, timeout=5.0: none,
        }
        with mock.patch.multiple(rsn, **fakes), mock.patch.object(rsn.os, "kill", side_effect=kill), \
                mock.patch.object(rsn.subprocess, "run", return_value=none):
            rsn._stop_internal()
        self.assertEqual(sorted(signals), [(4244, signal.SIGTERM), (4246, signal.SIGTERM)])
        self.assertTrue((user_dir / "cell-watch.pid").exists())
        self.assertEqual(sorted(p.name for p in root_dir.iterdir()), [])

    @with_real_root_paths
    def test_root_start_goes_through_the_helper(self):
        out = io.StringIO()
        with mock.patch.object(rsn, "helper_is_current", return_value=False), \
                mock.patch.object(rsn.os, "execv") as ex, contextlib.redirect_stdout(out):
            for cmd in ("start", "restart", "cell-watch"):
                with self.assertRaises(SystemExit):
                    rsn.root_guard(cmd, [cmd])
            ex.assert_not_called()
            rsn.root_guard("stop", ["stop"])  # one-shot, with a password: may run from the user's copy
        with mock.patch.object(rsn, "helper_is_current", return_value=True), \
                mock.patch.object(rsn.os, "execv") as ex:
            rsn.root_guard("start", ["start"])
            ex.assert_called_once_with("/usr/local/libexec/splitnet-ctl", ["/usr/local/libexec/splitnet-ctl", "start"])
        self.assertEqual(rsn.self_command()[0], rsn.sys.executable)  # not the helper: the user's copy
        with mock.patch.object(rsn, "IS_ROOT_HELPER", True):
            self.assertEqual(rsn.self_command(), ["/usr/local/libexec/splitnet-ctl"])  # its #! line: -I

    def test_sudo_prefers_the_helper(self):
        helper = str(sn.HELPER_CTL_PATH)
        with mock.patch.object(sn, "helper_is_current", return_value=True), \
                mock.patch.object(sn, "helper_passwordless_ready", return_value=True), \
                mock.patch.object(sn.os, "execv") as ex:
            sn.require_sudo(["start"])
            ex.assert_called_once_with("/usr/bin/sudo", ["/usr/bin/sudo", "-n", helper, "start"])
        with mock.patch.object(sn, "helper_is_current", return_value=True), \
                mock.patch.object(sn, "helper_passwordless_ready", return_value=False), \
                mock.patch.object(sn.os, "execv") as ex:
            sn.require_sudo(["fix-tether"])  # sudoers rule removed: still the helper, with a password
            ex.assert_called_once_with("/usr/bin/sudo", ["/usr/bin/sudo", helper, "fix-tether"])
        with mock.patch.object(sn, "helper_is_current", return_value=False), \
                mock.patch.object(sn.os, "execv") as ex, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                sn.require_sudo(["start"])
            ex.assert_not_called()
            sn.require_sudo(["stop"])
            ex.assert_called_once_with("/usr/bin/sudo", ["/usr/bin/sudo", str(sn._SCRIPT_PATH), "stop"])

    def test_root_owned_checks(self):
        self.assertIsNone(sn.root_owned_problem(Path("/usr/bin/true")))
        mine = self.tmp / "x"
        mine.write_text("")
        self.assertIn("not owned by root", sn.root_owned_problem(mine))
        brew = Path("/opt/homebrew/bin/python3")
        if brew.exists():
            self.assertIn("not owned by root", sn.root_python_problem(brew))

    @unittest.skipUnless(sn.ROOT_PYTHON.exists(), "Apple's Command Line Tools Python is not installed")
    def test_helper_runs_on_roots_python_in_isolated_mode(self):
        self.assertIsNone(sn.root_python_problem())
        src = sn.helper_source((ROOT / "cli" / "splitnet").read_text())
        self.assertTrue(src.startswith("#!/Library/Developer/CommandLineTools/usr/bin/python3 -I\n"))
        self.assertIn(f"DEFAULT_OWNER = {sn.OWNER_USER!r}", src)
        helper = self.tmp / "splitnet-ctl"
        helper.write_text(src)
        helper.chmod(0o755)
        # Without -I, the script's folder and PYTHONPATH come first, and this would run on `import json`.
        (self.tmp / "json.py").write_text("raise SystemExit('planted module ran')\n")
        env = dict(os.environ, PYTHONPATH=str(self.tmp), PYTHONSTARTUP=str(self.tmp / "json.py"))
        res = subprocess.run([str(helper), "export-rules"], capture_output=True, text=True, cwd=self.tmp,
                             env=env, timeout=60)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIsInstance(json.loads(res.stdout), dict)


class LogTrim(Sandbox):
    def test_a_big_log_keeps_its_last_part(self):
        # 2026-12-07 19:44: `start` deleted a log past 5 MB, and with it the "Restarting (asked ...)"
        # line written just before. Now its last part moves to splitnet.log.1.
        last = b"Restarting (asked from the menu bar or `splitnet restart`)\n"
        sn.LOG_PATH.write_bytes(b"x" * (6 * 1024 * 1024) + last)
        sn.rotate_log_if_big(limit=5 * 1024 * 1024)
        self.assertEqual(sn.LOG_PATH.stat().st_size, 0)
        kept = sn.LOG_PATH.with_suffix(".log.1").read_bytes()
        self.assertTrue(kept.endswith(last))
        self.assertEqual(len(kept), 512 * 1024)

    def test_a_small_log_is_left_alone(self):
        sn.LOG_PATH.write_bytes(b"short\n")
        sn.rotate_log_if_big(limit=5 * 1024 * 1024)
        self.assertEqual(sn.LOG_PATH.read_bytes(), b"short\n")
        self.assertFalse(sn.LOG_PATH.with_suffix(".log.1").exists())

    def test_start_trims_instead_of_deleting(self):
        src = (Path(__file__).resolve().parent.parent / "cli" / "splitnet").read_text()
        start = src[src.index("def cmd_start("):src.index("\ndef ", src.index("def cmd_start(") + 1)]
        self.assertIn("rotate_log_if_big(limit=5 * 1024 * 1024)", start)
        self.assertNotIn("LOG_PATH.unlink()", start)



class PhoneHistory(Sandbox):
    def append(self, msg):
        self.saved["append_splitnet_log"](msg)

    def test_events_survive_the_log_being_trimmed(self):
        # 2026-12-07 22:00: sing-box's lines had pushed all but the last 15 minutes of SplitNet's
        # own out of the log. They now also go to events.log, which starts from what the log has.
        sn.LOG_PATH.with_suffix(".log.1").write_text("[splitnet] 2026-12-07 21:46:55 older\nsing-box line\n")
        sn.LOG_PATH.write_text("+0530 2026-12-07 21:50:00 INFO router: noise\n[splitnet] 2026-12-07 21:50:57 old\n")
        self.append("new")
        events = (self.tmp / "events.log").read_text().splitlines()
        self.assertEqual(len(events), 3)
        self.assertTrue(events[0].endswith(" older") and events[1].endswith(" old") and events[2].endswith(" new"))
        sn.LOG_PATH.write_text("")  # trimmed
        sn.rotate_log_if_big(limit=0)
        self.append("newer")
        self.assertEqual(len((self.tmp / "events.log").read_text().splitlines()), 4)

    def test_events_log_keeps_its_last_whole_lines(self):
        path = self.tmp / "events.log"
        path.write_bytes(b"".join(b"[splitnet] 2026-12-07 10:00:00 line %06d\n" % i for i in range(40000)))
        sn.trim_events(path, limit=1024 * 1024, keep=256 * 1024)
        data = path.read_bytes()
        self.assertLessEqual(len(data), 256 * 1024)
        self.assertTrue(data.startswith(b"[splitnet] "))
        self.assertTrue(data.endswith(b"line 039999\n"))
        sn.trim_events(path, limit=1024 * 1024)
        self.assertEqual(path.read_bytes(), data)

    # SplitNet's events on 2026-12-07 from 21:46 to 22:03, with the phone's network as sharingd logged it.
    DAY = """[splitnet] 2026-12-07 21:40:00 Phone network: ? -> 5G (signal 3/4, at 21:39:42)
[splitnet] 2026-12-07 21:46:55 links changed [cell=en7 proton=utun7 dns=wifi], switched live: Steam and games via cellular, blocked sites via proton (cellular IP 203.0.113.1)
[splitnet] 2026-12-07 21:48:00 Phone network: 5G -> LTE (signal 2/4, at 21:47:47)
[splitnet] 2026-12-07 21:49:30 Phone network: LTE -> 5G (signal 3/4, at 21:48:46)
[splitnet] 2026-12-07 21:50:57 links changed [cell=- proton=utun7 dns=wifi], switched live: Steam and games via nothing (no phone), blocked sites via proton
[splitnet] 2026-12-07 21:51:23 The phone (en7) is connected, but its mobile data isn't getting through: toggle Airplane mode on the phone (restarting SplitNet won't help); Steam and games wait for it (the full check: connection timed out)
[splitnet] 2026-12-07 21:51:24 links changed [cell=- proton=utun7 dns=wifi phone=nodata], switched live: Steam and games via nothing (waiting for the phone's mobile data), blocked sites via proton
[splitnet] 2026-12-07 22:00:02 Restarting (asked from the menu bar or `splitnet restart`)
[splitnet] 2026-12-07 22:00:18 Started cleanly (wifi=192.0.2.5, cell=down: The phone (en7) is connected, but its mobile data isn't getting through: check its signal and data plan; Steam and games wait for it, steam=offline (waiting for the phone's mobile data))
[splitnet] 2026-12-07 22:02:32 The phone's (en7) mobile data is getting through again
[splitnet] 2026-12-07 22:02:39 links changed [cell=- proton=utun7 dns=wifi], switched live: Steam and games via nothing (no phone), blocked sites via proton
[splitnet] 2026-12-07 22:02:46 links changed [cell=en7 proton=utun7 dns=wifi], switched live: Steam and games via cellular, blocked sites via proton (cellular IP 203.0.113.2)
[splitnet] 2026-12-07 22:05:00 Phone network: 5G -> LTE (signal 2/4, at 22:03:15)
[splitnet] 2026-12-07 22:06:00 links changed [cell=- proton=utun7 dns=wifi], switched live: Steam and games via nothing (no phone), blocked sites via proton
[splitnet] 2026-12-07 22:07:00 Stopped (asked from the menu bar or `splitnet stop`)
[splitnet] 2026-12-07 22:08:00 Started cleanly (wifi=192.0.2.5, cell=down: no phone, steam=offline (no phone))
""".splitlines()

    @staticmethod
    def at(hms):
        return sn.time.mktime(sn.time.strptime("2026-12-07 " + hms, "%Y-%m-%d %H:%M:%S"))

    def test_outages_from_the_events(self):
        outs = sn.phone_outages(self.DAY, now=self.at("22:10:00"))
        got = [(o["start"], o["end"], o["no_data"], o["net"], o["to_5g"]) for o in outs]
        self.assertEqual(got, [
            # gone at 21:50:57 on 5G (switched 2 min 11 s before: not "right after"); then up without
            # data until 22:02:46
            (self.at("21:50:57"), self.at("22:02:46"), True, "5G", False),
            # unplugged at 22:06 on LTE; ended by `stop`
            (self.at("22:06:00"), self.at("22:07:00"), False, "LTE", False),
            # started without the phone and still going
            (self.at("22:08:00"), None, False, "LTE", False),
        ])

    def test_a_drop_right_after_a_switch_to_5g(self):
        # 18:44 that day: the USB link restarted at 18:44:19, sharingd said 5G at 18:44:26, and the
        # watcher, reading it about once a minute, logged that after the phone was back.
        lines = """[splitnet] 2026-12-07 18:44:00 Phone network: ? -> LTE (signal 2/4, at 18:43:55)
[splitnet] 2026-12-07 18:44:19 links changed [cell=- proton=- dns=wifi], switched live: x
[splitnet] 2026-12-07 18:44:30 links changed [cell=en7 proton=- dns=wifi], switched live: x
[splitnet] 2026-12-07 18:45:00 Phone network: LTE -> 5G (signal 1/4, at 18:44:26)""".splitlines()
        outs = sn.phone_outages(lines, now=self.at("19:00:00"))
        self.assertEqual([(o["net"], o["to_5g"]) for o in outs], [("LTE", True)])

    def test_old_outages_are_left_out(self):
        outs = sn.phone_outages(self.DAY, now=self.at("22:10:00") + 24 * 3600, hours=24)
        self.assertEqual([o["start"] for o in outs], [self.at("22:08:00")])  # still going

    def test_phone_network_from_sharingd(self):
        log = """2026-12-07 22:02:51.136 Df sharingd[785:4118b7] [com.apple.sharing:TetheringAgent] Devices changed: yes {
    "AAAA" : <SFRemoteHotspotDevice: 0xc0, name: Phone, identifier: AAAA, battery life: 75, network type: 5G, signal strength: 2, group: 1, model iPhone14,7, has duplicates: no,
    "77AA" : <SFRemoteHotspotDevice: 0xd0, name: Tablet, identifier: 77AA, battery life: 40, network type: 4G, signal strength: 4, group: 1, model iPad13,1, has duplicates: no,
2026-12-07 22:03:37.564 Df sharingd[785:4130a4] [com.apple.sharing:TetheringAgent] Devices changed: yes {
    "AAAA" : <SFRemoteHotspotDevice: 0x40, name: Phone, identifier: AAAA, battery life: 75, network type: LTE, signal strength: 1, group: 1, model iPhone14,7, has duplicates: no
"""
        self.assertEqual(sn.parse_phone_network(log), {"type": "LTE", "signal": 1, "at": "22:03:37"})
        self.assertIsNone(sn.parse_phone_network("Filtering the log data using ...\n"))
        # iOS sharingd sometimes advertises "network type: None" transiently; never treat that as a
        # real non-5G network type (2026-12-09 17:15: "The phone is on None (Steam only on 5G is on)").
        none_log = """2026-12-09 17:15:10.100 Df sharingd[785:1] Devices changed: yes {
    "AAAA" : <SFRemoteHotspotDevice: 0x40, name: Phone, identifier: AAAA, battery life: 75, network type: 5G, signal strength: 2, group: 1, model iPhone16,2, has duplicates: no
2026-12-09 17:15:15.200 Df sharingd[785:1] Devices changed: yes {
    "AAAA" : <SFRemoteHotspotDevice: 0x40, name: Phone, identifier: AAAA, battery life: 75, network type: None, signal strength: 0, group: 1, model iPhone16,2, has duplicates: no
"""
        self.assertEqual(sn.parse_phone_network(none_log), {"type": "5G", "signal": 2, "at": "17:15:10"})
        only_none = '2026-12-09 17:15:15.200 Df sharingd[785:1] <SFRemoteHotspotDevice: 0x40, network type: None, signal strength: 0, group: 1, model iPhone16,2>\n'
        self.assertIsNone(sn.parse_phone_network(only_none))

    def test_status_shows_the_5g_tip_only_with_drops(self):
        five_g = {"type": "5G", "signal": 2, "at": "22:09:54"}
        events = self.tmp / "events.log"
        events.write_text("\n".join(self.DAY) + "\n")
        with mock.patch.object(sn, "active_log_path", lambda: sn.LOG_PATH), \
                mock.patch.object(sn.time, "time", lambda: self.at("22:10:00")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                sn.print_phone_outages(five_g)
            text = out.getvalue()
            self.assertIn("Voice & Data → 5G On (not 5G Auto)", text)
            self.assertIn("1 of the phone's 3 drops", text)
            self.assertIn("mobile data down  on 5G", text)
            events.write_text("")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                sn.print_phone_outages(five_g)
            self.assertIn("5G", out.getvalue())
            self.assertNotIn("Voice & Data", out.getvalue())


class SteamStallWatch(unittest.TestCase):
    """Stuck downloads, uploads, handshakes and half-dead CM connections over the phone are closed."""

    MB = 1 << 20
    KB = 1 << 10

    def conn(self, cid, down, up=0, host="", network="tcp"):
        meta = {"network": network}
        if host:
            meta["host"] = host
        return {"id": cid, "download": down, "upload": up, "chains": ["cellular-out", "steam-via"], "metadata": meta}

    def test_a_moving_download_is_left_alone(self):
        w = sn.StallWatch()
        for t in range(0, 300, 3):
            self.assertEqual(w.step([self.conn("a", (t + 1) * self.MB), self.conn("b", (t + 2) * self.MB)], t), [])

    def test_a_moving_upload_is_left_alone(self):
        w = sn.StallWatch()
        for t in range(0, 120, 3):
            # Active Steam Cloud upload: upload grows every pass while download stays small (TLS only)
            self.assertEqual(
                w.step([self.conn("up", 4000, up=(t + 1) * 50 * self.KB, host="steamcloudmumbai2.blob.core.windows.net")], t),
                [],
            )

    def test_a_whole_stalled_download_is_closed_once(self):
        w = sn.StallWatch()
        w.step([self.conn("a", 5 * self.MB), self.conn("b", 9 * self.MB), self.conn("cm", 4000)], 0)
        self.assertEqual(w.step([self.conn("a", 5 * self.MB), self.conn("b", 9 * self.MB), self.conn("cm", 4000)], 29), [])
        closed = w.step([self.conn("a", 5 * self.MB), self.conn("b", 9 * self.MB), self.conn("cm", 4000)], 31)
        self.assertEqual(sorted(closed), ["a", "b"])  # never Steam's small idle login connection
        # New connections that stall right away aren't closed again before STALL_GAP
        w.step([self.conn("c", 2 * self.MB)], 32)
        self.assertEqual(w.step([self.conn("c", 2 * self.MB)], 70), [])
        self.assertEqual(w.step([self.conn("c", 2 * self.MB)], 92), ["c"])

    def test_a_stalled_upload_is_closed(self):
        # 2026-12-08: world.b64 (1.44 MB upload to steamcloudmumbai2, down=7964) hung for 3 minutes.
        w = sn.StallWatch()
        c = self.conn("cloud", 7964, up=1_447_256, host="steamcloudmumbai2.blob.core.windows.net")
        w.step([c], 0)
        self.assertEqual(w.step([c], 29), [])
        self.assertEqual(w.step([c], 31), ["cloud"])
        # Smaller Steam Cloud save uploads (< 1 MB) on steamcloud hosts are caught too.
        w2 = sn.StallWatch()
        small_cloud = self.conn("save", 3800, up=94 * self.KB, host="steamcloud-mumbai.storage.googleapis.com")
        w2.step([small_cloud], 0)
        self.assertEqual(w2.step([small_cloud], 30), ["save"])

    def test_stuck_handshake_and_small_cdn_transfers_are_closed(self):
        # 2026-12-08: 10 steamcontent connections hung at down=0, up=517 (TLS ClientHello) and 6 hung
        # at down=3825, up=892 for 60 s because they were under 1 MB.
        w = sn.StallWatch()
        hs = self.conn("hs", 0, up=517, host="fastly.cdn.steampipe.steamcontent.com")
        cdn = self.conn("cdn", 3825, up=892, host="cache4-sgp1.steamcontent.com")
        w.step([hs, cdn], 0)
        self.assertEqual(w.step([hs, cdn], 14), [])
        self.assertEqual(sorted(w.step([hs, cdn], 15)), ["cdn", "hs"])  # full stall: closes both

        # While another download saturates the phone, slow TLS handshakes get 30 s (not 15 s) and
        # quiet < 1 MB CDN keep-alives are spared instead of churning every 30 s.
        w2 = sn.StallWatch()
        w2.step([hs, cdn, self.conn("ok", 5 * self.MB)], 0)
        self.assertEqual(w2.step([hs, cdn, self.conn("ok", 10 * self.MB)], 15), [])
        self.assertEqual(w2.step([hs, cdn, self.conn("ok", 15 * self.MB)], 30), ["hs"])

    def test_half_dead_cm_websocket_is_closed_while_healthy_cm_is_spared(self):
        # 2026-12-08: ext1-maa2.steamserver.net kept sending RPCs/heartbeats (up grew 17866 -> 19032)
        # while down stayed frozen at 25516 for 3.5 minutes, breaking downloads and cloud uploads.
        w = sn.StallWatch()
        w.step([self.conn("cm", 25_516, up=17_866, host="ext1-maa2.steamserver.net")], 0)
        w.step([self.conn("cm", 25_516, up=18_400, host="ext1-maa2.steamserver.net")], 3)
        self.assertEqual(w.step([self.conn("cm", 25_516, up=19_032, host="ext1-maa2.steamserver.net")], 32), [])
        self.assertEqual(w.step([self.conn("cm", 25_516, up=19_032, host="ext1-maa2.steamserver.net")], 33), ["cm"])

        # A healthy CM WebSocket (idle OR receiving replies, even after > 1 MB lifetime bytes) is never killed.
        w2 = sn.StallWatch()
        for t in range(0, 200, 15):
            # Heartbeat gets a reply on the next pass, or sits completely idle
            w2.step([self.conn("cm", 2 * self.MB + t * 10, up=2 * self.MB + t * 10, host="ext1-maa2.steamserver.net")], t)
        self.assertEqual(
            w2.step([self.conn("cm", 2 * self.MB + 2000, up=2 * self.MB + 2000, host="ext1-maa2.steamserver.net")], 300),
            [],
        )

    def test_only_the_stuck_one_goes_while_others_move(self):
        w = sn.StallWatch()
        got = []
        for t in range(0, 60, 3):
            got += w.step([self.conn("stuck", 3 * self.MB), self.conn("ok", (t + 2) * self.MB)], t)
        self.assertEqual(got, ["stuck"])

    def test_partial_close_does_not_block_a_full_stall_close(self):
        w = sn.StallWatch()
        w.step([self.conn("a", 2 * self.MB), self.conn("b", 5 * self.MB)], 0)
        # While "b" is moving, a quiet pooled >= 1 MB socket gets STALL_PARTIAL_SECS (45 s) before closing.
        self.assertEqual(w.step([self.conn("a", 2 * self.MB), self.conn("b", 10 * self.MB)], 30), [])
        self.assertEqual(w.step([self.conn("a", 2 * self.MB), self.conn("b", 15 * self.MB)], 45), ["a"])
        # Immediately after, "b" also stalls -> full stall must close at t=75 (not wait for partial cooldown).
        self.assertEqual(w.step([self.conn("b", 15 * self.MB)], 74), [])
        self.assertEqual(w.step([self.conn("b", 15 * self.MB)], 75), ["b"])

    def test_brief_download_pause_with_slow_handshake_never_wipes_healthy_cdn_pool(self):
        # 2026-12-09 00:44:57: a 5 s pause across active sgp1 streams while 1 slow handshake hit 15 s
        # falsely triggered a full stall and wiped all 16 healthy connections, demoting Steam to hkg1.
        w = sn.StallWatch()
        hs = self.conn("hs", 0, up=517, host="fastly.cdn.steampipe.steamcontent.com")
        w.step([hs, self.conn("s1", 5 * self.MB, host="cache1-sgp1.steamcontent.com"),
                self.conn("s2", 6 * self.MB, host="cache2-sgp1.steamcontent.com")], 0)
        # Active streams move at t=10, then pause 6 s (e.g. 5G jitter or disk staging) at t=16.
        w.step([hs, self.conn("s1", 8 * self.MB, host="cache1-sgp1.steamcontent.com"),
                self.conn("s2", 9 * self.MB, host="cache2-sgp1.steamcontent.com")], 10)
        self.assertEqual(
            w.step([hs, self.conn("s1", 8 * self.MB, host="cache1-sgp1.steamcontent.com"),
                    self.conn("s2", 9 * self.MB, host="cache2-sgp1.steamcontent.com")], 16),
            [],
        )
        # If the whole link really stays frozen past STALL_MOVING_GRACE (t=25 = 15 s silent), full stall fires.
        self.assertEqual(
            sorted(w.step([hs, self.conn("s1", 8 * self.MB, host="cache1-sgp1.steamcontent.com"),
                           self.conn("s2", 9 * self.MB, host="cache2-sgp1.steamcontent.com")], 25)),
            ["hs", "s1", "s2"],
        )

    def test_pooled_cdn_socket_with_unreplied_request_closes_faster_than_clean_idle(self):
        w = sn.StallWatch()
        w.step([self.conn("req", 2 * self.MB, up=400, host="cache1-sgp1.steamcontent.com"),
                self.conn("idle", 2 * self.MB, up=400, host="cache2-sgp1.steamcontent.com"),
                self.conn("ok", 5 * self.MB, host="google2.cdn.steampipe.steamcontent.com")], 0)
        # "req" sends a new 300 B HTTP GET at t=0->3 with no reply; "idle" sends only a 40 B control frame.
        w.step([self.conn("req", 2 * self.MB, up=700, host="cache1-sgp1.steamcontent.com"),
                self.conn("idle", 2 * self.MB, up=440, host="cache2-sgp1.steamcontent.com"),
                self.conn("ok", 8 * self.MB, host="google2.cdn.steampipe.steamcontent.com")], 3)
        # At t=33: "req" has a 30 s unreplied request -> closed; "idle" is spared until STALL_PARTIAL_SECS.
        self.assertEqual(
            w.step([self.conn("req", 2 * self.MB, up=700, host="cache1-sgp1.steamcontent.com"),
                    self.conn("idle", 2 * self.MB, up=440, host="cache2-sgp1.steamcontent.com"),
                    self.conn("ok", 20 * self.MB, host="google2.cdn.steampipe.steamcontent.com")], 33),
            ["req"],
        )

    def test_tiny_control_frame_does_not_trigger_half_dead_close(self):
        w = sn.StallWatch()
        w.step([self.conn("h2", 40_000, up=2000, host="store.steampowered.com")], 0)
        # A 48 B HTTP/2 WINDOW_UPDATE or TLS close_notify with no reply expected must not kill the socket.
        w.step([self.conn("h2", 40_000, up=2048, host="store.steampowered.com")], 3)
        self.assertEqual(w.step([self.conn("h2", 40_000, up=2048, host="store.steampowered.com")], 60), [])

    def test_small_idle_and_udp_connections_never_count(self):
        w = sn.StallWatch()
        for t in range(0, 200, 3):
            self.assertEqual(
                w.step([
                    self.conn("cm", 50_000, up=10_000, host="ext1-maa2.steamserver.net"),
                    self.conn("store", 26_000, up=3_600, host="store.steampowered.com"),
                    self.conn("udp", 0, up=512, network="udp"),
                ], t),
                [],
            )

    def test_phone_prefixes_and_addresses(self):
        info = {"exists": True, "active": True, "ipv4": "192.0.0.2",
                "ipv6": ["2001:db8:1a:2b::5", "2001:db8:1a:2b:abcd::9", "fd00::1"]}
        with mock.patch.object(sn, "iface_info", return_value=info):
            self.assertEqual(sn.phone_prefixes("en7"), frozenset({"2001:db8:1a:2b"}))
            self.assertEqual(sn.phone_addresses("en7"), frozenset({"192.0.0.2", "2001:db8:1a:2b"}))
        ipv4_only = {"exists": True, "active": True, "ipv4": "172.20.10.2", "ipv6": ["fe80::1%en7"]}
        with mock.patch.object(sn, "iface_info", return_value=ipv4_only):
            self.assertEqual(sn.phone_addresses("en7"), frozenset({"172.20.10.2"}))


class Update(unittest.TestCase):
    """`splitnet update` and `version`: install the checkout's version in one step, and say which runs.
    2026-12-08: the helper counted as up to date (SPLITNET_BUILD is bumped by hand) while it held
    another branch's build, so `restart` ran that build after the CLI had been updated."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        (self.repo / "cli").mkdir(parents=True)
        (self.repo / ".git").mkdir()
        self.src = self.repo / "cli" / "splitnet"
        self.src.write_text("#!/usr/bin/env python3\nDEFAULT_OWNER = \"\"\nprint('new')\n")
        self.helper = self.tmp / "splitnet-ctl"
        self.helper.write_text(sn.helper_source("#!/usr/bin/env python3\nDEFAULT_OWNER = \"\"\nprint('old')\n"))
        self.calls = []
        for name, value in {"USER_BIN": self.tmp / "bin" / "splitnet", "SOURCE_PATH": self.tmp / "source",
                            "INSTALLED_PATH": self.tmp / "installed.json", "HELPER_CTL_PATH": self.helper,
                            "AS_ROOT": False, "helper_is_current": lambda: True,
                            "git_info": lambda repo: {"branch": "main", "commit": "abc1234", "subject": "S", "dirty": False},
                            "singbox_pid": lambda: 4242}.items():
            p = mock.patch.object(sn, name, value)
            p.start()
            self.addCleanup(p.stop)

    def install_helper(self, argv):  # what the root half of `install-helper` does to the helper file
        self.calls.append(("admin", argv))
        self.helper.write_text(sn.helper_source(Path(argv[0]).read_text()))
        return 0

    def update(self, no_restart=False):
        args = mock.Mock(source=str(self.repo), no_restart=no_restart)
        with mock.patch.object(sn, "run_as_admin", side_effect=self.install_helper), \
                mock.patch.object(sn.subprocess, "call", side_effect=lambda a: self.calls.append(("call", a)) or 0), \
                mock.patch("builtins.print"):
            return sn.cmd_update(args)

    def test_installs_both_copies_then_restarts(self):
        self.assertEqual(self.update(), 0)
        self.assertEqual(sn.USER_BIN.read_bytes(), self.src.read_bytes())
        self.assertTrue(sn.helper_matches(self.src.read_text()))
        self.assertEqual(self.calls, [("admin", [str(sn.USER_BIN), "install-helper"]),
                                      ("call", [str(sn.USER_BIN), "restart"])])
        self.assertEqual(json.loads(sn.INSTALLED_PATH.read_text())["commit"], "abc1234")
        self.assertEqual(sn.SOURCE_PATH.read_text().strip(), str(self.repo))

    def test_a_helper_with_the_same_build_tag_but_other_code_is_replaced(self):
        # helper_is_current() says yes (the tags match), but the code differs: it must be installed.
        self.update()
        self.assertIn(("admin", [str(sn.USER_BIN), "install-helper"]), self.calls)

    def test_no_password_when_the_helper_already_matches(self):
        self.update()
        self.calls.clear()
        self.assertEqual(self.update(), 0)
        self.assertEqual(self.calls, [("call", [str(sn.USER_BIN), "restart"])])

    def test_a_cancelled_password_restarts_nothing(self):
        with mock.patch.object(sn, "run_as_admin", return_value=1), mock.patch("builtins.print"), \
                mock.patch.object(sn.subprocess, "call") as call:
            self.assertEqual(sn.cmd_update(mock.Mock(source=str(self.repo), no_restart=False)), 1)
        call.assert_not_called()
        self.assertFalse(sn.INSTALLED_PATH.exists())

    def test_not_running_is_not_started(self):
        with mock.patch.object(sn, "singbox_pid", return_value=None):
            self.update()
        self.assertNotIn(("call", [str(sn.USER_BIN), "restart"]), self.calls)

    def test_no_restart_flag(self):
        self.assertEqual(self.update(no_restart=True), 0)
        self.assertEqual([k for k, _ in self.calls], ["admin"])

    def test_refuses_to_run_as_root(self):
        with mock.patch.object(sn, "AS_ROOT", True), mock.patch("builtins.print"):
            self.assertEqual(sn.cmd_update(mock.Mock(source=str(self.repo), no_restart=False)), 2)
        self.assertFalse(sn.USER_BIN.exists())

    def test_password_through_macos_dialog_without_a_terminal(self):
        cmd = sn.admin_command(["/Users/a b/.local/bin/splitnet", "install-helper"], tty=False)
        self.assertEqual(cmd[:2], ["/usr/bin/osascript", "-e"])
        self.assertTrue(cmd[2].startswith('do shell script "/usr/bin/env SUDO_USER='), cmd[2])
        self.assertIn("'/Users/a b/.local/bin/splitnet' install-helper", cmd[2])
        self.assertTrue(cmd[2].endswith('" with administrator privileges'))
        self.assertEqual(sn.admin_command(["/x", "install-helper"], tty=True), ["/usr/bin/sudo", "/x", "install-helper"])

    def test_dialog_command_survives_quotes_in_a_path(self):
        cmd = sn.admin_command(['/tmp/we"ird\\/splitnet', "install-helper"], tty=False)[2]
        body = cmd[len('do shell script "'):-len('" with administrator privileges')]
        unescaped = body.replace('\\"', '"').replace("\\\\", "\\")
        self.assertEqual(shlex.split(unescaped)[2:], ['/tmp/we"ird\\/splitnet', "install-helper"])

    def test_output_stays_in_order_when_piped(self):
        # 2026-12-08, from the ! prompt: restart's output came out before "Installing ...".
        order = []
        with mock.patch.object(sn.sys.stdout, "flush", side_effect=lambda: order.append("flush")):
            with mock.patch.object(sn, "run_as_admin", side_effect=lambda a: order.append("admin") or self.install_helper(a)), \
                    mock.patch.object(sn.subprocess, "call", side_effect=lambda a: order.append("restart") or 0), \
                    mock.patch("builtins.print"):
                sn.cmd_update(mock.Mock(source=str(self.repo), no_restart=False))
        self.assertEqual(order[-2:], ["flush", "restart"])
        with mock.patch.object(sn.sys.stdout, "flush", side_effect=lambda: order.append("flush")), \
                mock.patch.object(sn.subprocess, "run", side_effect=lambda *a, **k: order.append("dialog") or mock.Mock(returncode=0, stdout="", stderr="")), \
                mock.patch.object(sn.sys.stdin, "isatty", return_value=False):
            order.clear()
            sn.run_as_admin(["/x", "install-helper"])
        self.assertEqual(order, ["flush", "dialog"])

    def test_finds_its_checkout(self):
        self.assertEqual(sn.checkout_of(self.src), self.repo)
        self.assertIsNone(sn.checkout_of(self.tmp / "bin" / "splitnet"))

    def test_upgrade_alias_calls_update(self):
        with mock.patch.object(sn.sys, "argv", ["splitnet", "upgrade", "--no-restart"]), \
                mock.patch.object(sn, "cmd_update", return_value=0) as m:
            self.assertEqual(sn.main(), 0)
        self.assertEqual(m.call_count, 1)
        self.assertTrue(m.call_args[0][0].no_restart)

    def test_update_rebuilds_and_relaunches_menubar_app_when_changed(self):
        (self.repo / "menubar").mkdir()
        swift_src = self.repo / "menubar" / "SplitNetApp.swift"
        swift_src.write_text("print(\"v1\")\n")
        app_dest = self.tmp / "SplitNet.app"
        app_bin = app_dest / "Contents" / "MacOS" / "SplitNet"
        app_bin.parent.mkdir(parents=True)
        app_bin.write_text("old-bin")
        built, relaunched = [], []
        with mock.patch.object(sn, "USER_APP", app_dest), \
                mock.patch.object(sn, "build_menubar_app", side_effect=lambda r, d: built.append((r, d)) or None), \
                mock.patch.object(sn, "relaunch_menubar_app", side_effect=lambda d: relaunched.append(d) or True):
            self.assertEqual(self.update(no_restart=True), 0)
            self.assertEqual(len(built), 1)
            self.assertEqual(relaunched, [app_dest])
            self.assertEqual(json.loads(sn.INSTALLED_PATH.read_text())["menubar_sha"], sn.menubar_source_hash(self.repo))
            # Running update again with unchanged Swift skips rebuilding and relaunching.
            built.clear()
            relaunched.clear()
            self.assertEqual(self.update(no_restart=True), 0)
            self.assertEqual(built, [])
            self.assertEqual(relaunched, [])
            # Editing the Swift file triggers a fresh rebuild and relaunch.
            swift_src.write_text("print(\"v2\")\n")
            self.assertEqual(self.update(no_restart=True), 0)
            self.assertEqual(len(built), 1)
            self.assertEqual(relaunched, [app_dest])



class Warp(Sandbox):
    """Cloudflare WARP as Proton's stand-in, through its local SOCKS proxy (TCP only)."""

    def test_warp_stands_in_for_proton_but_never_for_the_phone_on_steam_downloads(self):
        # Asked for on 2026-12-14: Proton first; without it everyday traffic and blocked sites use
        # WARP instead of the bare Wi-Fi or the phone; Steam downloads stay phone-only.
        for cell in (True, False):
            r = sn.plan_routes(cell, None, proton_scope="all", warp=True)
            self.assertEqual((r["general"], r["blocked"], r["engines"]), ("warp", "warp", "warp"), cell)
            self.assertEqual(r["steam"], "cellular" if cell else "none")
            # Game services (Steam login/store/community): WARP, then the phone, never the bare Wi-Fi.
            self.assertEqual(r["games_online"], "warp")
            self.assertEqual(sn.plan_routes(cell, None, proton_scope="all")["games_online"],
                             "cellular" if cell else "none")
            self.assertEqual(sn.plan_routes(cell, "utun5", proton_scope="all", warp=True)["games_online"], "proton")
            self.assertEqual(r["proton_auth"], "cellular" if cell else "wifi")  # Proton's login never needs WARP
            with_proton = sn.plan_routes(cell, "utun5", proton_scope="all", warp=True)
            self.assertEqual((with_proton["general"], with_proton["blocked"]), ("proton", "proton"))
        # Everyday traffic kept on Wi-Fi by choice stays there.
        self.assertEqual(sn.plan_routes(False, None, proton_scope="blocked", warp=True)["general"], "wifi")

    def test_warp_replaces_the_kill_switch_hold_for_tcp_and_udp_stays_held(self):
        # "Internet stops" while Proton reconnects: with WARP up, everyday TCP goes through WARP
        # instead of being held; UDP (which WARP's proxy can't carry) stays held, never bare Wi-Fi.
        sel = sn.plan_selectors(settings(proton_scope="all"), False, None, "wifi", proton_hold=True, warp=True)
        self.assertEqual((sel["general-via"], sel["general-udp-via"]), ("warp-out", "hold-out"))
        self.assertEqual((sel["blocked-via"], sel["blocked-udp-via"]), ("warp-out", "hold-out"))
        # Proton off on purpose: everyday TCP via WARP; its UDP and blocked sites' UDP are refused
        # (browsers then use TCP through WARP) rather than sent over the campus Wi-Fi with its IP.
        sel = sn.plan_selectors(settings(proton_scope="all"), False, None, "wifi", warp=True)
        self.assertEqual((sel["general-via"], sel["general-udp-via"]), ("warp-out", "hold-out"))
        self.assertEqual((sel["blocked-via"], sel["blocked-udp-via"]), ("warp-out", "hold-out"))
        # Everyday traffic kept on Wi-Fi by choice: its UDP stays on Wi-Fi too.
        sel_wifi = sn.plan_selectors(settings(proton_scope="blocked"), False, None, "wifi", warp=True)
        self.assertEqual(sel_wifi["general-udp-via"], "wifi-out")
        # WARP down and Proton off on purpose (kill switch "auto"): plain Wi-Fi for both, as before.
        sel_bare = sn.plan_selectors(settings(proton_scope="all"), False, None, "wifi", warp=False)
        self.assertEqual((sel_bare["general-via"], sel_bare["general-udp-via"]), ("wifi-out", "wifi-out"))
        # With the phone, blocked UDP takes the phone.
        sel = sn.plan_selectors(settings(proton_scope="all"), True, None, "wifi", warp=True)
        self.assertEqual((sel["blocked-via"], sel["blocked-udp-via"]), ("warp-out", "cellular-out"))
        # Steam login/store/community go through WARP before the phone; their UDP keeps the phone.
        self.assertEqual((sel["game-via"], sel["game-udp-via"]), ("warp-out", "cellular-out"))
        # Lookups never go to WARP (the DNS selectors have no WARP option).
        self.assertNotIn("warp-out", (sel["dns-via"], sel["blocked-dns-via"], sel["steam-dns-via"]))

    def test_game_udp_never_takes_the_wifi_even_when_warp_is_the_only_link(self):
        # 2026-12-14 sent it to the Wi-Fi for Forza's matchmaking beacons; on 2026-12-19 game traffic,
        # UDP included, was limited to WARP or the phone (and Proton). WARP carries TCP only, so with
        # WARP as the only link game UDP waits for the phone.
        for extra in ({}, {"game_udp_wifi": True}):
            sel = sn.plan_selectors(settings(proton_scope="all", **extra), False, None, "wifi", warp=True)
            self.assertEqual((sel["game-via"], sel["game-udp-via"]), ("warp-out", "hold-out"), extra)
        # Steam downloads stay held, blocked sites' UDP stays refused.
        self.assertEqual((sel["steam-via"], sel["steam-udp-via"]), ("hold-out", "hold-out"))
        self.assertEqual(sel["blocked-udp-via"], "hold-out")
        # Proton or the phone keep the UDP, WARP or not.
        sel = sn.plan_selectors(settings(proton_scope="all"), True, None, "wifi", warp=True)
        self.assertEqual(sel["game-udp-via"], "cellular-out")
        sel = sn.plan_selectors(settings(proton_scope="all"), False, "utun5", "wifi", warp=True)
        self.assertEqual((sel["game-via"], sel["game-udp-via"]), ("proton-out", "proton-out"))
        # WARP down: nothing carries the TCP either, so the game is offline as before (no UDP leak).
        sel = sn.plan_selectors(settings(proton_scope="all"), False, None, "wifi", warp=False)
        self.assertEqual((sel["game-via"], sel["game-udp-via"]), ("hold-out", "hold-out"))
        # WARP first (Route Through > WARP) with no phone: same, the UDP can't go through WARP.
        sel = sn.plan_selectors(settings(proton_scope="all", route_via="warp"), False, None, "wifi", warp=True)
        self.assertEqual((sel["game-via"], sel["game-udp-via"]), ("warp-out", "hold-out"))
        # No combination of links and settings sends game, engine or download traffic to the bare Wi-Fi.
        for cell in (True, False):
            for proton in (None, "utun5"):
                for warp in (True, False):
                    for hold in (True, False):
                        for s in (settings(proton_scope="all"), settings(proton_scope="blocked"),
                                  settings(route_via="warp"), settings(route_via="splitnet"),
                                  settings(steam_via_warp=True), settings(game_udp_wifi=True)):
                            sel = sn.plan_selectors(s, cell, proton, "wifi", warp=warp, proton_hold=hold)
                            for tag in ("game-via", "game-udp-via", "engines-via", "engines-udp-via",
                                        "steam-via", "steam-udp-via", "downloads-via", "downloads-udp-via"):
                                self.assertNotEqual(sel[tag], "wifi-out", (tag, cell, proton, warp, hold, s))

    def test_game_udp_rule_in_the_config_follows_the_game_udp_selector(self):
        cfg, meta = sn.build_config(settings(proton_scope="all"), cell_up=False, proton_dev=None, warp=True)
        self.assertEqual(meta["selectors"]["game-udp-via"], "hold-out")
        rules = cfg["route"]["rules"]
        i = next(n for n, r in enumerate(rules) if r.get("outbound") == "game-udp-via"
                 and r.get("process_path_regex") == sn.GAME_ONLINE_APP_PATHS)
        self.assertEqual(rules[i]["network"], ["udp"])
        self.assertEqual(rules[i + 1], {"process_path_regex": sn.GAME_ONLINE_APP_PATHS, "outbound": "game-via"})

    def test_without_warp_each_udp_twin_matches_its_selector(self):
        for cell in (True, False):
            for proton in (None, "utun5"):
                for hold in (True, False):
                    sel = sn.plan_selectors(settings(proton_scope="all"), cell, proton, "wifi", proton_hold=hold)
                    for tcp, udp in sn.UDP_TWINS.items():
                        if tcp == "game-patch-via":
                            self.assertIn(sel[udp], ("cellular-out", "hold-out"))  # counted over TCP only
                            continue
                        self.assertEqual(sel[tcp], sel[udp], (cell, proton, hold, tcp))

    def test_config_has_a_tcp_only_warp_outbound_and_udp_twins_for_every_warp_rule(self):
        cfg, meta = sn.build_config(settings(proton_scope="all"), cell_up=False, proton_dev=None, warp=True)
        warp = next(o for o in cfg["outbounds"] if o["tag"] == "warp-out")
        self.assertEqual((warp["type"], warp["server"], warp["server_port"], warp["network"]),
                         ("socks", "127.0.0.1", sn.WARP_DEFAULT_PORT, "tcp"))
        tags = {o["tag"]: o for o in cfg["outbounds"]}
        for o in cfg["outbounds"]:
            if o["type"] == "selector":
                self.assertIn(o["default"], o["outbounds"], o["tag"])
        for udp in sn.UDP_TWINS.values():
            self.assertNotIn("warp-out", tags[udp]["outbounds"])
        rules = cfg["route"]["rules"]
        for i, r in enumerate(rules):
            if r.get("outbound") in sn.UDP_TWINS:
                twin = rules[i - 1]
                self.assertEqual(twin["outbound"], sn.UDP_TWINS[r["outbound"]], r)
                if r.get("type") == "logical":
                    self.assertEqual(twin["rules"], r["rules"] + [{"network": ["udp"]}])
                    continue
                self.assertEqual(twin["network"], ["udp"])
                self.assertEqual({k: v for k, v in twin.items() if k not in ("network", "outbound")},
                                 {k: v for k, v in r.items() if k != "outbound"})
        self.assertEqual(rules[-1], {"network": ["udp"], "outbound": "general-udp-via"})
        self.assertEqual(cfg["route"]["final"], "general-via")
        # WARP's own connection to Cloudflare is pinned to Wi-Fi ahead of everything that could reach
        # warp-out or Proton.
        pin = next(i for i, r in enumerate(rules) if r.get("process_path_regex") == sn.WARP_DAEMON_PATHS)
        self.assertEqual(rules[pin]["outbound"], "wifi-out")
        self.assertTrue(any(re.match(x, "/Applications/Cloudflare WARP.app/Contents/Resources/CloudflareWARP")
                            for x in sn.WARP_DAEMON_PATHS))
        self.assertLess(pin, next(i for i, r in enumerate(rules) if r.get("ip_is_private")))
        self.assertEqual((meta["warp"], meta["selectors"]["general-via"]), (True, "warp-out"))
        self.assertIn(f"warp={sn.WARP_DEFAULT_PORT}", meta["shape"])

    def test_warp_off_in_settings_is_never_used(self):
        _, meta = sn.build_config(settings(proton_scope="all", warp="off"), cell_up=False, proton_dev=None, warp=True)
        self.assertEqual((meta["warp"], meta["selectors"]["general-via"]), (False, "wifi-out"))

    def test_warps_own_tunnel_skips_utun19(self):
        # Through sing-box's userspace stack WARP measured ~320 ms to its edge; straight out ~40 ms.
        cfg, _ = sn.build_config(settings(proton_scope="all"), cell_up=False, proton_dev=None, warp=True)
        excl = cfg["inbounds"][0]["route_exclude_address"]
        for cidr in ("162.159.198.0/24", "162.159.197.0/24", "2606:4700:102::/48"):
            self.assertIn(cidr, excl)
        self.assertIn("fe80::/10", excl)
        off, _ = sn.build_config(settings(proton_scope="all", warp="off"), cell_up=False, proton_dev=None)
        self.assertNotIn("162.159.198.0/24", off["inbounds"][0]["route_exclude_address"])

    @unittest.skipUnless(SING_BOX, "sing-box not installed")
    def test_sing_box_accepts_the_warp_config(self):
        for proton in (None, "utun5"):
            cfg, _ = sn.build_config(settings(proton_scope="all"), cell_up=True, proton_dev=proton, warp=True)
            path = self.tmp / "warp.json"
            path.write_text(json.dumps(cfg))
            res = subprocess.run([SING_BOX, "check", "-c", str(path)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_settings(self):
        cases = [({}, ("auto", sn.WARP_DEFAULT_PORT)), ({"warp": "off", "warp_port": 40001}, ("off", 40001)),
                 ({"warp": "yes", "warp_port": "40000"}, ("auto", sn.WARP_DEFAULT_PORT)),
                 ({"warp_port": 80}, ("auto", sn.WARP_DEFAULT_PORT)), ({"warp_port": True}, ("auto", sn.WARP_DEFAULT_PORT))]
        for raw, want in cases:
            with mock.patch.object(sn, "raw_settings", return_value=dict({"nextdns_id": "abc123"}, **raw)), \
                    mock.patch.object(sn, "ensure_dirs", lambda: None):
                s = sn.load_settings()
            self.assertEqual((s["warp"], s["warp_port"]), want, raw)

    def test_warp_mode_is_read_from_warp_cli(self):
        self.assertEqual(sn.parse_warp_mode("(consumer overrides)\tMode: WarpProxy on port 40000\n"), "WarpProxy")
        self.assertEqual(sn.parse_warp_mode("Always On: true\n(network policy)\tMode: Warp\n"), "Warp")
        self.assertEqual(sn.parse_warp_mode("Mode: TunnelOnly"), "TunnelOnly")
        self.assertIsNone(sn.parse_warp_mode("nothing here"))

    def test_a_tunnel_mode_is_switched_to_the_local_proxy(self):
        # 2026-12-11: WARP in its Warp/DoH/TunnelOnly modes loaded a deny-all firewall and SplitNet's
        # start failed its Wi-Fi check; Proton couldn't connect.
        calls = []

        def fake_owner(cmd, timeout=5.0):
            calls.append(cmd[2:])
            out = {"status": "Status update: Connected\nNetwork: healthy\n",
                   "settings": "(consumer overrides)\tMode: Warp\n"}.get(cmd[2], "Success\n")
            return subprocess.CompletedProcess(cmd, 0, out, "")

        with mock.patch.object(sn, "run_as_owner", fake_owner), mock.patch.object(sn, "warp_cli", lambda: "/x/warp-cli"):
            note = REAL_FIX_WARP_MODE(settings(warp_port=40001))
            self.assertIn("Warp mode", note)
            self.assertIn("127.0.0.1:40001", note)
            self.assertIn(["proxy", "port", "40001"], calls)
            self.assertIn(["mode", "proxy"], calls)
            calls.clear()
            self.assertIsNone(REAL_FIX_WARP_MODE(settings(warp="off")))
            self.assertEqual(calls, [])  # "off" leaves WARP alone

    def test_proxy_mode_or_a_disconnected_warp_is_left_alone(self):
        for status, mode in (("Status update: Connected", "Mode: WarpProxy on port 40000"),
                             ("Status update: Disconnected", "Mode: Warp")):
            def fake_owner(cmd, timeout=5.0, status=status, mode=mode):
                self.assertIn(cmd[2], ("status", "settings"))
                return subprocess.CompletedProcess(cmd, 0, status if cmd[2] == "status" else mode, "")
            with mock.patch.object(sn, "run_as_owner", fake_owner), mock.patch.object(sn, "warp_cli", lambda: "/x/warp-cli"):
                self.assertIsNone(REAL_FIX_WARP_MODE(settings()))

    def test_detect_warp_wants_a_socks5_answer(self):
        import socket as _socket
        import threading as _threading
        for reply, want in ((b"\x05\x00", True), (b"HTTP/1.1 400 Bad\r\n", False)):
            srv = _socket.socket()
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]

            def serve(srv=srv, reply=reply):
                conn, _ = srv.accept()
                conn.recv(3)
                conn.sendall(reply)
                conn.close()

            t = _threading.Thread(target=serve, daemon=True)
            t.start()
            self.assertEqual(REAL_DETECT_WARP(settings(warp_port=port)), want, reply)
            t.join(2)
            srv.close()
        self.assertFalse(REAL_DETECT_WARP(settings(warp="off")))

    def test_warp_through_needs_cloudflare_to_see_warp(self):
        def fake_run(out, rc=0, err=""):
            return lambda cmd, timeout=5.0: subprocess.CompletedProcess(cmd, rc, out, err)
        with mock.patch.object(sn, "run", fake_run("ip=104.28.220.169\nwarp=on\n")):
            self.assertEqual(REAL_WARP_THROUGH(40000), (True, "104.28.220.169"))
        with mock.patch.object(sn, "run", fake_run("ip=115.240.130.46\nwarp=off\n")):
            self.assertFalse(REAL_WARP_THROUGH(40000)[0])
        with mock.patch.object(sn, "run", fake_run("", 97, "curl: (97) Can't complete SOCKS5 connection\n")):
            self.assertEqual(REAL_WARP_THROUGH(40000), (False, "curl: (97) Can't complete SOCKS5 connection"))

    def test_route_through_warp_selectors_send_tcp_to_warp_and_udp_the_bare_way(self):
        for cell in (True, False):
            for proton in (None, "utun5"):
                sel = sn.plan_selectors(settings(proton_scope="all", route_via="warp"), cell, proton, "wifi", warp=True)
                for tcp in ("engines-via", "game-via", "blocked-via", "general-via"):
                    self.assertEqual(sel[tcp], "warp-out", (cell, proton, tcp))
                self.assertEqual(sel["steam-via"], "cellular-out" if cell else "hold-out")
                self.assertEqual(sel["downloads-via"], "cellular-out" if cell else "hold-out")
                # WARP's proxy can't carry UDP: Steam's takes the phone (or waits), never WARP or the bare Wi-Fi.
                self.assertEqual(sel["steam-udp-via"], "cellular-out" if cell else "hold-out")
                # Everyday UDP: Proton, else refused (never the bare Wi-Fi while its TCP hides in WARP).
                self.assertEqual(sel["general-udp-via"], "proton-out" if proton else "hold-out")
                for udp in sn.UDP_TWINS.values():
                    self.assertNotEqual(sel[udp], "warp-out", udp)
                self.assertNotIn("warp-out", (sel["dns-via"], sel["steam-dns-via"], sel["blocked-dns-via"]))

    def test_steam_udp_twin_exists_in_the_config_and_never_leads_to_warp(self):
        for via, steam_warp in (("auto", True), ("warp", False), ("splitnet", True)):
            cfg, meta = sn.build_config(settings(proton_scope="all", route_via=via, steam_via_warp=steam_warp),
                                        cell_up=True, proton_dev=None, warp=True,
                                        wifi_phone=False)
            tags = {o["tag"]: o for o in cfg["outbounds"]}
            self.assertNotIn("warp-out", tags["steam-udp-via"]["outbounds"])
            self.assertEqual(meta["selectors"]["steam-udp-via"], "cellular-out", via)
            # Custom cellular rules and the Steam CDNs keep a UDP twin ahead of them.
            rules = cfg["route"]["rules"]
            steam_rule = next(i for i, r in enumerate(rules) if r.get("outbound") == "steam-via")
            self.assertEqual(rules[steam_rule - 1]["outbound"], "steam-udp-via")
            self.assertEqual(rules[steam_rule - 1]["network"], ["udp"])

    def test_route_through_splitnet_only_never_uses_warp(self):
        # Even with WARP's proxy answering, and Steam-via-WARP on: SplitNet's own routes carry everything.
        for proton in (None, "utun5"):
            cfg, meta = sn.build_config(settings(proton_scope="all", route_via="splitnet", steam_via_warp=True),
                                        cell_up=True, proton_dev=proton, warp=True)
            self.assertFalse(meta["warp"])
            self.assertNotIn("warp-out", meta["selectors"].values())
            self.assertEqual(meta["routes"]["steam"], "cellular")
            self.assertEqual(meta["routes"]["general"], "proton" if proton else "wifi")
        self.assertFalse(REAL_DETECT_WARP(settings(route_via="splitnet")))
        # Not the same as "warp": "off": WARP is still kept out of its tunnel modes.
        self.assertTrue(sn.warp_routing_allowed(settings(route_via="auto")))
        self.assertTrue(sn.warp_routing_allowed(settings(route_via="warp")))
        self.assertFalse(sn.warp_routing_allowed(settings(route_via="splitnet")))
        self.assertFalse(sn.warp_routing_allowed(settings(warp="off")))

    def test_route_through_warp_keeps_steam_downloads_on_the_phone_unless_the_steam_option_is_on(self):
        cfg, meta = sn.build_config(settings(proton_scope="all", route_via="warp", steam_via_warp=False),
                                    cell_up=True, proton_dev="utun5", warp=True)
        self.assertEqual((meta["selectors"]["steam-via"], meta["selectors"]["general-via"]), ("cellular-out", "warp-out"))
        self.assertEqual((meta["routes"]["steam"], meta["routes"]["games_online"]), ("cellular", "warp"))
        _, meta = sn.build_config(settings(proton_scope="all", route_via="warp", steam_via_warp=True),
                                  cell_up=True, proton_dev="utun5", warp=True)
        self.assertEqual(meta["routes"]["steam"], "warp")
        # With WARP down it is plain SplitNet again.
        _, meta = sn.build_config(settings(proton_scope="all", route_via="warp"), cell_up=True, proton_dev="utun5",
                                  warp=False)
        self.assertEqual((meta["routes"]["steam"], meta["routes"]["general"]), ("cellular", "proton"))

    def test_link_sig_says_when_warp_is_in_use(self):
        self.assertIn(" warp=on", sn.link_sig(None, None, "wifi", warp=True))
        self.assertNotIn("warp", sn.link_sig(None, None, "wifi"))


class WarpWatch(unittest.TestCase):
    IP = WifiOutage.IP
    run_passes = WifiOutage.run_passes

    def test_warp_is_used_once_it_gets_through_and_dropped_after_two_failed_checks(self):
        configs, logs = [], []
        up = {"ip": self.IP, "nextdns": True, "alt": False, "warp": True, "warp_data": True}
        passes = [dict(up, warp=False)] * 2 + [up] * 12 + [dict(up, warp_data=False)] * 12 + [up] * 10
        restarts, _ = self.run_passes(passes, configs=configs, selected=[], logs=logs,
                                      start_sig="cell=- proton=- dns=wifi")
        self.assertEqual(restarts, 0)
        self.assertEqual([c["warp"] for c in configs], [True, False, True])
        self.assertTrue(any("WARP's proxy isn't getting through" in m for m in logs), logs)
        self.assertTrue(any("WARP's proxy is getting through again" in m for m in logs), logs)

    def test_a_blocked_warp_hands_everyday_traffic_to_wifi_with_nextdns_quickly(self):
        # Asked for on 2026-12-14: if the network blocks WARP, back to the Wi-Fi with NextDNS.
        configs = []
        up = {"ip": self.IP, "nextdns": True, "alt": False, "warp": True, "warp_data": True}
        restarts, dns = self.run_passes([up] * 6 + [dict(up, warp_data=False)] * 7, configs=configs, selected=[],
                                        start_sig="cell=- proton=- dns=wifi warp=on scope=all",
                                        extra_fakes={"load_settings": lambda: settings(learn_blocked=False,
                                                                                       proton_scope="all")})
        self.assertEqual([c["warp"] for c in configs], [False])
        self.assertNotIn("alt", dns or [])
        sel = sn.plan_selectors(settings(proton_scope="all"), False, None, "wifi", warp=False)
        self.assertEqual((sel["general-via"], sel["dns-via"]), ("wifi-out", "wifi-out"))

    def test_warp_going_away_is_acted_on_after_two_misses(self):
        configs = []
        up = {"ip": self.IP, "nextdns": True, "alt": False, "warp": True}
        restarts, _ = self.run_passes([up] * 3 + [dict(up, warp=False)] * 2, configs=configs, selected=[],
                                      start_sig="cell=- proton=- dns=wifi warp=on")
        self.assertEqual([c["warp"] for c in configs], [False])

    def test_switching_route_through_is_applied_live_within_a_few_passes(self):
        # The signature the watcher compares used to ignore routing choices: flipping one did nothing
        # until a link happened to change. Now each one is acted on at once, without a reload.
        for start_via, now_via, start_tokens in (("auto", "warp", ""), ("warp", "splitnet", " via=warp"),
                                                 ("splitnet", "auto", " via=splitnet")):
            configs, selected, sigs = [], [], []
            via = {"now": start_via, "reads": 0}

            def load_settings():
                via["reads"] += 1
                if via["reads"] > 4:  # the user picks another route a few passes in
                    via["now"] = now_via
                return settings(learn_blocked=False, proton_scope="all", route_via=via["now"])

            up = {"ip": self.IP, "nextdns": True, "alt": False, "warp": True, "warp_data": True}
            restarts, _ = self.run_passes(
                [up] * 12, configs=configs, selected=selected, config_changed=False,
                start_sig="cell=- proton=- dns=wifi warp=on scope=all" + start_tokens,
                extra_fakes={"load_settings": load_settings, "write_mode": lambda m: sigs.append(m["sig"])})
            self.assertEqual(restarts, 0, (start_via, now_via))
            self.assertEqual(len(selected), 1, (start_via, now_via))  # switched live, once
            self.assertEqual((" via=" + now_via) in sigs[-1], now_via != "auto", sigs[-1])

    def test_an_unchanged_route_through_is_left_alone(self):
        configs = []
        up = {"ip": self.IP, "nextdns": True, "alt": False, "warp": True, "warp_data": True}
        self.run_passes([up] * 10, configs=configs, selected=[], config_changed=False,
                        start_sig="cell=- proton=- dns=wifi warp=on scope=all via=warp steam=warp",
                        extra_fakes={"load_settings": lambda: settings(learn_blocked=False, proton_scope="all",
                                                                       route_via="warp", steam_via_warp=True)})
        self.assertEqual(configs, [])

    def test_a_proton_much_slower_than_warp_is_not_compared_when_everything_is_on_warp(self):
        logs = []
        up = {"ip": self.IP, "nextdns": True, "alt": False, "warp": True, "w_ms": 60.0, "p_ms": 1500.0}
        self.run_passes([up] * 20, configs=[], selected=[], logs=logs, config_changed=False,
                        start_sig="cell=- proton=utun5 dns=wifi warp=on scope=all via=warp",
                        extra_fakes={"detect_proton": lambda: "utun5",
                                     "load_settings": lambda: settings(learn_blocked=False, proton_scope="all",
                                                                       route_via="warp")})
        self.assertFalse(any("slower" in m for m in logs), logs)

    def test_warp_restarting_its_proxy_for_one_pass_keeps_it(self):
        # WARP shuts its port for a moment when Proton connects or disconnects.
        configs = []
        up = {"ip": self.IP, "nextdns": True, "alt": False, "warp": True}
        self.run_passes([up] * 3 + [dict(up, warp=False)] + [up] * 3, configs=configs, selected=[],
                        start_sig="cell=- proton=- dns=wifi warp=on")
        self.assertEqual(configs, [])

    def test_a_warp_tunnel_mode_fix_is_logged(self):
        logs = []
        up = {"ip": self.IP, "nextdns": True, "alt": False, "warp_fix": "Cloudflare WARP was connected in its Warp mode"}
        self.run_passes([up] * 2, logs=logs, selected=[])
        self.assertTrue(any("its Warp mode" in m for m in logs), logs)


class ProtonSpeedFailover(unittest.TestCase):
    """Health + speed failover (asked for on 2026-12-14): Proton keeps priority, but a connected
    Proton far slower than WARP hands its traffic to WARP until it speeds up."""

    def test_two_slow_samples_move_to_warp_and_three_fine_ones_move_back(self):
        sp = sn.ProtonSpeed()
        self.assertIsNone(sp.step(900, 60))   # one slow sample isn't enough
        self.assertEqual(sp.step(950, 60), "slow")
        self.assertTrue(sp.slow)
        self.assertIsNone(sp.step(100, 60))
        self.assertIsNone(sp.step(110, 60))
        self.assertEqual(sp.step(90, 60), "recovered")
        self.assertFalse(sp.slow)

    def test_failures_count_as_slow_only_while_warp_answers(self):
        sp = sn.ProtonSpeed()
        for _ in range(5):
            self.assertIsNone(sp.step(None, None))  # nothing to compare with
        self.assertFalse(sp.slow)
        sp.step(None, 50)
        self.assertEqual(sp.step(None, 50), "slow")

    def test_a_borderline_proton_neither_leaves_nor_flaps(self):
        sp = sn.ProtonSpeed()
        for p in (200, 260, 300, 240):  # slower than WARP's 80 ms, but not 3x and 250 ms worse
            self.assertIsNone(sp.step(p, 80))
        self.assertFalse(sp.slow)
        sp.step(900, 80), sp.step(900, 80)
        for p in (300, 100, 300, 100, 100):  # in between: the fine streak restarts
            sp.step(p, 80)
        self.assertTrue(sp.slow)
        self.assertEqual(sp.step(100, 80), "recovered")

    def test_link_sig_marks_a_slow_proton(self):
        self.assertIn(" proton=slow", sn.link_sig(None, None, "wifi", warp=True, proton_slow=True))
        self.assertNotIn("slow", sn.link_sig(None, "utun5", "wifi", warp=True, proton_slow=True))

    def test_warp_connect_ms_times_the_socks_connect(self):
        import socket as _socket
        import threading as _threading
        for reply, ok in ((b"\x05\x00\x00\x01" + bytes(6), True), (b"\x05\x04\x00\x01" + bytes(6), False)):
            srv = _socket.socket()
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]

            def serve(srv=srv, reply=reply):
                conn, _ = srv.accept()
                conn.recv(3)
                conn.sendall(b"\x05\x00")
                conn.recv(10)
                conn.sendall(reply)
                conn.close()

            th = _threading.Thread(target=serve, daemon=True)
            th.start()
            ms = REAL_WARP_CONNECT_MS(port, "8.8.8.8")
            th.join(2)
            srv.close()
            self.assertEqual(ms is not None, ok, reply)
        self.assertIsNone(REAL_WARP_CONNECT_MS(1, "8.8.8.8"))  # nothing listening


class ProtonSpeedWatch(unittest.TestCase):
    IP = WifiOutage.IP
    run_passes = WifiOutage.run_passes

    def test_a_slow_proton_hands_traffic_to_warp_and_gets_it_back(self):
        configs, logs = [], []
        up = {"ip": self.IP, "nextdns": True, "alt": False, "warp": True, "w_ms": 60.0, "p_ms": 80.0}
        passes = [up] * 6 + [dict(up, p_ms=1200.0)] * 15 + [up] * 20
        self.run_passes(passes, configs=configs, selected=[], logs=logs,
                        start_sig="cell=- proton=utun5 dns=wifi warp=on scope=all",
                        extra_fakes={"detect_proton": lambda: "utun5",
                                     "load_settings": lambda: settings(learn_blocked=False, proton_scope="all")})
        self.assertEqual([c["proton_dev"] for c in configs], [None, "utun5"], configs)
        self.assertTrue(any("much slower than Cloudflare WARP" in m for m in logs), logs)
        self.assertTrue(any("fast again" in m for m in logs), logs)

    def test_without_warp_a_slow_proton_is_kept(self):
        configs = []
        up = {"ip": self.IP, "nextdns": True, "alt": False, "warp": False, "p_ms": 1500.0}
        self.run_passes([up] * 20, configs=configs, selected=[],
                        start_sig="cell=- proton=utun5 dns=wifi scope=all",
                        extra_fakes={"detect_proton": lambda: "utun5",
                                     "load_settings": lambda: settings(learn_blocked=False, proton_scope="all")})
        self.assertEqual(configs, [])


class EthernetHotspot(unittest.TestCase):
    """A 4G/5G router plugged in by Ethernet stands in for the phone (asked for on 2026-12-14)."""
    PORTS = [("Wi-Fi", "en0"), ("USB 10/100/1G/2.5G LAN", "en8"), ("iPhone USB", "en7"),
             ("Thunderbolt Bridge", "bridge0")]

    def table(self, *up):
        return {d: {"active": d in up, "ipv4": "192.168.8.100" if d in up else None, "ipv6": []}
                for _, d in self.PORTS}

    def test_router_is_picked_ahead_of_the_phone(self):
        with mock.patch.object(sn, "iface_is_metered", lambda d: d == "en7"), \
                mock.patch.object(sn, "ethernet_is_hotspot", lambda d, w, s: d == "en8"):
            dev, label = sn.pick_phone_link(self.PORTS, "en0", self.table("en0", "en8", "en7"), settings())
            self.assertEqual((dev, label), ("en8", "USB 10/100/1G/2.5G LAN" + sn.HOTSPOT_ROUTER_SUFFIX))
            # Without settings (older callers) nothing changes.
            self.assertEqual(sn.pick_phone_link(self.PORTS, "en0", self.table("en0", "en8", "en7"))[0], "en7")

    def test_a_wired_network_that_isnt_one_is_left_alone(self):
        with mock.patch.object(sn, "iface_is_metered", lambda d: False), \
                mock.patch.object(sn, "ethernet_is_hotspot", lambda d, w, s: False):
            self.assertEqual(sn.pick_phone_link(self.PORTS, "en0", self.table("en0", "en8"), settings())[0], "en7")

    def test_auto_detection(self):
        def check(router, wifi_router, dom, wifi_dom, eth_ip, wifi_ip):
            sn._eth_hotspot_cache.clear()
            fakes = {
                "iface_router": lambda d: router if d == "en8" else wifi_router,
                "get_dhcp_domain": lambda d: dom if d == "en8" else wifi_dom,
                "curl_check": lambda url, iface=None, timeout=4: ((True, eth_ip) if iface == "en8" and eth_ip
                                                                   else (True, wifi_ip) if iface == "en0"
                                                                   else (False, "curl: (28)")),
                "iface_info": lambda d: {"ipv4": "192.168.8.100"},
            }
            with mock.patch.multiple(sn, **fakes):
                return REAL_ETH_IS_HOTSPOT("en8", "en0", settings())

        self.assertTrue(check("192.168.8.1", "10.2.0.1", None, "campus.example", "49.36.1.2", "115.240.130.46"))
        # The campus's own wired network: same DHCP domain, or same public address as the Wi-Fi.
        self.assertFalse(check("10.4.0.1", "10.2.0.1", "CAMPUS.EXAMPLE", "campus.example", "49.36.1.2", "1.2.3.4"))
        self.assertFalse(check("10.4.0.1", "10.2.0.1", None, "x", "115.240.130.46", "115.240.130.46"))
        self.assertFalse(check("10.2.0.1", "10.2.0.1", None, None, "49.36.1.2", "1.2.3.4"))  # same router
        self.assertFalse(check("192.168.8.1", "10.2.0.1", None, None, None, "1.2.3.4"))   # no internet
        self.assertFalse(check(None, "10.2.0.1", None, None, "49.36.1.2", "1.2.3.4"))     # no router

    def test_the_setting(self):
        self.assertFalse(REAL_ETH_IS_HOTSPOT("en8", "en0", settings(ethernet_hotspot="off")))
        self.assertTrue(REAL_ETH_IS_HOTSPOT("en8", "en0", settings(ethernet_hotspot="en8")))
        self.assertFalse(REAL_ETH_IS_HOTSPOT("en9", "en0", settings(ethernet_hotspot="en8")))
        self.assertFalse(REAL_ETH_IS_HOTSPOT("en8", "en0", None))

    def test_wifi_is_kept_ahead_of_the_router(self):
        order = ("An asterisk (*) denotes that a network service is disabled.\n"
                 "(1) USB 10/100/1G/2.5G LAN\n(Hardware Port: USB 10/100/1G/2.5G LAN, Device: en8)\n\n"
                 "(2) Wi-Fi\n(Hardware Port: Wi-Fi, Device: en0)\n\n"
                 "(*) Bluetooth PAN\n(Hardware Port: Bluetooth PAN, Device: en9)\n\n"
                 "(3) iPhone USB\n(Hardware Port: iPhone USB, Device: en7)\n")
        calls = []

        def run(cmd, timeout=None, **kw):
            calls.append(cmd)
            return mock.Mock(returncode=0, stdout=order if "-listnetworkserviceorder" in cmd else "", stderr="")

        with mock.patch.object(sn, "run", run):
            note = sn.keep_wifi_ahead("en8", "en0")
        self.assertIn("moved Wi-Fi ahead", note)
        self.assertEqual(calls[-1], ["networksetup", "-ordernetworkservices", "Wi-Fi", "USB 10/100/1G/2.5G LAN",
                                     "Bluetooth PAN", "iPhone USB"])
        calls.clear()
        with mock.patch.object(sn, "run", run):
            self.assertIsNone(sn.keep_wifi_ahead("en7", "en0"))  # Wi-Fi is already ahead of en7
        self.assertEqual([c for c in calls if "-ordernetworkservices" in c], [])

    # A travel router in client/bridge mode passes the iPhone's Personal Hotspot through (2026-12-22):
    # the Mac's Ethernet then gets 172.20.10.x from the phone itself, which looks "metered".
    LABEL = "USB 10/100/1G/2.5G LAN"
    BRIDGED = "  InterfaceType : Ethernet\n      Router : 172.20.10.1\n"

    def summaries(self, **text):
        """`ipconfig getsummary <dev>` answers by device (a dict key like en8); nothing else runs."""
        def fake(cmd, timeout=None, **kw):
            self.assertEqual(cmd[:2], ["ipconfig", "getsummary"])
            return subprocess.CompletedProcess(cmd, 0, text.get(cmd[2], ""), "")
        return mock.patch.object(sn, "run", fake)

    def test_a_bridged_iphone_hotspot_on_ethernet_is_a_router(self):
        table = self.table("en0", "en8")
        with self.summaries(en8=self.BRIDGED), \
                mock.patch.object(sn, "ethernet_is_hotspot", lambda d, w, s: d == "en8"):
            self.assertEqual(sn.pick_phone_link(self.PORTS, "en0", table, settings()),
                             ("en8", self.LABEL + sn.HOTSPOT_ROUTER_SUFFIX))
            # With the detection turned off it stays what it was: the phone's link.
            self.assertEqual(sn.pick_phone_link(self.PORTS, "en0", table, settings(ethernet_hotspot="off")),
                             ("en8", self.LABEL))
            # Older callers (no settings) see no change either.
            self.assertEqual(sn.pick_phone_link(self.PORTS, "en0", table), ("en8", self.LABEL))

    def test_the_marks_in_the_summary(self):
        with self.summaries(en8=self.BRIDGED, en9="  IsExpensive : TRUE\n      Router : 172.20.10.1\n",
                            en10="  IsExpensive : TRUE\n", en11="      Router : 192.168.0.1\n"):
            self.assertTrue(sn.iface_is_bridged_iphone_hotspot("en8"))
            self.assertFalse(sn.iface_is_bridged_iphone_hotspot("en9"))   # macOS calls it a phone's too
            self.assertFalse(sn.iface_is_bridged_iphone_hotspot("en10"))
            self.assertFalse(sn.iface_is_bridged_iphone_hotspot("en11"))  # a router's own network
            self.assertTrue(all(sn.iface_is_metered(d) for d in ("en8", "en9", "en10")))
            self.assertFalse(sn.iface_is_metered("en11"))

    def test_a_named_adapter_is_a_router_even_when_metered(self):
        asked = []
        marks = {"en8": (True, False)}  # IsExpensive TRUE, router not the iPhone's: a real tether

        def metered(d):
            asked.append(d)
            return marks.get(d, (False, False))[0]

        with mock.patch.object(sn, "iface_is_metered", metered), \
                mock.patch.object(sn, "iface_is_bridged_iphone_hotspot", lambda d: False), \
                mock.patch.object(sn, "ethernet_is_hotspot", REAL_ETH_IS_HOTSPOT):
            table = self.table("en0", "en8")
            self.assertEqual(sn.pick_phone_link(self.PORTS, "en0", table, settings(ethernet_hotspot="en8")),
                             ("en8", self.LABEL + sn.HOTSPOT_ROUTER_SUFFIX))
            self.assertEqual(asked, [])  # named, so macOS's opinion isn't needed
            # Naming another adapter leaves this one the phone's tether it looks like.
            self.assertEqual(sn.pick_phone_link(self.PORTS, "en0", table, settings(ethernet_hotspot="en9")),
                             ("en8", self.LABEL))

    def test_wifi_on_the_same_iphone_hotspot_is_not_a_second_router(self):
        sn._eth_hotspot_cache.clear()
        table = self.table("en0", "en8")
        fakes = {"ethernet_is_hotspot": REAL_ETH_IS_HOTSPOT,
                 "iface_router": lambda d: "172.20.10.1",  # the Wi-Fi and the Ethernet share the phone
                 "iface_info": lambda d: {"ipv4": "172.20.10.5"},
                 "get_dhcp_domain": lambda d: None,
                 "curl_check": mock.Mock(side_effect=AssertionError("same router: nothing to fetch"))}
        with self.summaries(en8=self.BRIDGED), mock.patch.multiple(sn, **fakes):
            self.assertEqual(sn.pick_phone_link(self.PORTS, "en0", table, settings()), ("en8", self.LABEL))

    def test_a_real_tether_under_a_generic_name_stays_the_phone(self):
        asked = []
        table = self.table("en0", "en8")
        tethers = {"en8": "  InterfaceType : Ethernet\n  IsExpensive : TRUE\n      Router : 192.168.42.129\n"}
        # (also when its router happens to be the iPhone's: the "expensive" mark settles it)
        iphone = {"en8": "  IsExpensive : TRUE\n      Router : 172.20.10.1\n"}
        for text in (tethers, iphone):
            with self.summaries(**text), mock.patch.object(
                    sn, "ethernet_is_hotspot", lambda d, w, s: asked.append(d) or True):
                self.assertEqual(sn.pick_phone_link(self.PORTS, "en0", table, settings()), ("en8", self.LABEL))
        self.assertEqual(asked, [])

    def test_the_watcher_keeps_wifi_ahead_of_a_bridged_iphone_hotspot(self):
        ahead = []
        table = self.table("en0", "en8")
        fakes = {
            "detect_interfaces": lambda s: ("en0", *sn.pick_phone_link(self.PORTS, "en0", table, s)),
            "iface_is_metered": lambda d: d == "en8",
            "iface_is_bridged_iphone_hotspot": lambda d: d == "en8",
            "ethernet_is_hotspot": lambda d, w, s: d == "en8",
            "keep_wifi_ahead": lambda dev, wifi: ahead.append((dev, wifi)),
            "AS_ROOT": True,
        }
        up = {"ip": "10.2.3.4", "nextdns": True, "alt": False, "phone": True}
        WifiOutage.run_passes(self, [up] * 4, start_sig="cell=en8 proton=- dns=wifi", extra_fakes=fakes)
        self.assertEqual(ahead, [("en8", "en0")])  # once per plug-in, not every pass



class GamesNeverTakeTheCampusWifi(unittest.TestCase):
    """2026-12-19: game servers, games and their sign-in go through WARP or the phone (or Proton), never
    the bare campus Wi-Fi; game downloads only through the phone."""

    MB = 1 << 20

    def conn(self, cid, down, up=0, chains=("cellular-out", "game-via"), host=""):
        meta = {"network": "tcp"}
        if host:
            meta["host"] = host
        return {"id": cid, "download": down, "upload": up, "chains": list(chains), "metadata": meta}

    def test_a_quiet_game_session_over_the_phone_is_not_closed_as_a_stalled_download(self):
        # A game that loaded 5 MB through its session connection and then went quiet is playing, not
        # stuck; the same idle socket on Steam's download route is a stalled download.
        w = sn.StallWatch()
        for t in (0, 20, 40, 60, 120):
            closed = w.step([self.conn("game", 5 * self.MB, 40_000),
                             self.conn("engine", 3 * self.MB, chains=("cellular-out", "engines-via")),
                             self.conn("dl", 9 * self.MB, chains=("cellular-out", "steam-via")),
                             self.conn("patch", 2 * self.MB, chains=("cellular-out", "downloads-via"))], t)
            self.assertNotIn("game", closed, t)
            self.assertNotIn("engine", closed, t)
        w = sn.StallWatch()
        w.step([self.conn("dl", 9 * self.MB, chains=("cellular-out", "steam-via"))], 0)
        self.assertEqual(w.step([self.conn("dl", 9 * self.MB, chains=("cellular-out", "steam-via"))], 31), ["dl"])

    def test_a_game_connection_that_gets_no_reply_is_still_closed(self):
        # The phone's data dropped under it: requests go out, nothing comes back. Closing it lets the
        # game reconnect at once instead of waiting for its own timeout.
        w = sn.StallWatch()
        w.step([self.conn("g", 0, 600)], 0)
        self.assertEqual(w.step([self.conn("g", 0, 600)], sn.STALL_HANDSHAKE_SECS + 1), ["g"])
        w = sn.StallWatch()
        w.step([self.conn("g", 2 * self.MB, 1000)], 0)
        w.step([self.conn("g", 2 * self.MB, 1000 + 400)], 1)
        self.assertEqual(w.step([self.conn("g", 2 * self.MB, 1000 + 400)], 1 + sn.STALL_SECS + 1), ["g"])


class GamesGithubDownloads(Sandbox):
    """2026-12-19: GitHub fetched by a game, its launcher or an engine is a game download. (A Sandbox:
    building the config looks up the Wi-Fi's DNS and writes the rule sets, which must stay fake.)"""

    def test_github_fetched_by_games_is_a_download_on_the_phone(self):
        with mock.patch.object(sn, "find_game_apps", return_value={"Prism Launcher": r"^/Applications/Prism.*"}), \
                mock.patch.object(sn, "load_game_domains", return_value=set()):
            cfg, meta = sn.build_config(settings(), cell_up=False, proton_dev=None, warp=True)
        rules = cfg["route"]["rules"]
        gh = {"domain_suffix": sn.UPDATE_DOMAINS}
        game = [r for r in rules if r.get("type") == "logical" and gh in r.get("rules", [])
                and {"network": ["udp"]} not in r["rules"]]
        procs = [next(x for x in r["rules"] if x != gh) for r in game]
        self.assertIn({"process_name": sn.DEFAULT_STEAM_PROCESSES}, procs)
        self.assertIn({"rule_set": ["game-apps"]}, procs)
        paths = next(x["process_path_regex"] for x in procs if "process_path_regex" in x)
        for want in sn.DEFAULT_STEAM_PATH_REGEX + sn.GAME_ONLINE_APP_PATHS + sn.ENGINE_APP_PATHS:
            self.assertIn(want, paths)
        self.assertEqual({r["outbound"] for r in game}, {"downloads-via"})
        # Ahead of the everyday GitHub rule (other apps' updates), which keeps general-via.
        everyday = next(i for i, r in enumerate(rules) if r.get("domain_suffix") == sn.UPDATE_DOMAINS
                        and "network" not in r)
        self.assertEqual(rules[everyday]["outbound"], "general-via")
        self.assertLess(max(rules.index(r) for r in game), everyday)
        # Phone gone: they wait, never WARP or the Wi-Fi.
        self.assertEqual((meta["selectors"]["downloads-via"], meta["selectors"]["downloads-udp-via"]),
                         ("hold-out", "hold-out"))


class RestartKeepsRouting(unittest.TestCase):
    """`splitnet restart` keeps the running SplitNet routing through start's checks and swaps it out just
    before the new sing-box runs: stopping first left ~20 s with nothing routing, and Steam and games
    reconnecting then went straight out over the campus Wi-Fi (2026-12-19)."""

    def replace_running(self, keep_if_unverified=False, stop_at=None, **overrides):
        """cmd_start(replace=True) over a running SplitNet, everything faked. Returns (code, events, output)."""
        events = []
        running = {"pid": 4242}
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            singbox_bin = td / "sing-box"
            singbox_bin.write_text("#!/bin/sh\n")
            meta = {"wifi_dev": "en0", "cell_dev": "en7", "cell_label": "iPhone USB", "cell_up": False,
                    "proton_dev": None, "wifi_phone": False,
                    "routes": {"steam": "none", "engines": "none", "games_online": "none",
                               "proton_auth": "wifi", "blocked": "wifi", "general": "wifi"}}

            def write_cfg(s, **kw):
                events.append("config")
                return True, "", meta

            def stop(keep_pins=False):
                events.append(("stop", keep_pins))
                running["pid"] = None
                return True

            class FakeProc:
                pid = 41001

                def poll(self):
                    return None

            def fake_popen(cmd, **kw):
                if str(cmd[0]) == str(singbox_bin):
                    events.append("sing-box")
                elif "cell-watch" in cmd:
                    events.append("watcher")
                return FakeProc()

            fakes = {
                "load_settings": lambda: settings(proton_scope="blocked"),
                "write_and_check_config": write_cfg,
                "wait_for_warp": lambda s: False,
                "fix_warp_mode": lambda s: None,
                "wifi_preflight": lambda dev: (events.append("preflight") or (True, "203.0.113.9")),
                "tcp_connects": lambda dev, **kw: False,
                "iface_info": lambda dev: ({"exists": True, "active": True, "ipv4": "192.0.2.5", "ipv6": []}
                                           if dev == "en0" else {"exists": True, "active": False, "ipv4": None, "ipv6": []}),
                "has_ifscope_default": lambda dev: False,
                "signal_ours": lambda path, kind: events.append(("signal", kind)),
                "_stop_internal": stop,
                "singbox_pid": lambda: running["pid"],
                "require_sudo": lambda a: None,
                "HELPER_SINGBOX_PATH": singbox_bin,
                "SING_BOX_BIN": str(singbox_bin),
                "HELPER_STATE_DIR": td,
                "CONFIG_PATH": td / "config.json",
                "LOG_PATH": td / "splitnet.log",
                "PID_PATH": td / "sing-box.pid",
                "DNS_KEEPER_BIN": td / "missing-dns-keeper",
                "DNS_PID_PATH": td / "dns-keeper.pid",
                "WATCH_PID_PATH": td / "cell-watch.pid",
                "secure_state_dir": lambda: None,
                "fix_tether_sharing": lambda: [],
                "refresh_rulesets": lambda: [],
                "nextdns_app_status": lambda: "Connected",
                "rotate_log_if_big": lambda **kw: None,
                "clash_get": lambda path, **kw: {"version": "1.14.8"},
                "pin_wifi_routes": lambda s, d: None,
                "dns_through_tunnel_ok": lambda timeout=4.0: True,
                "flush_system_dns": lambda: None,
                "write_mode": lambda rec: None,
                "self_command": lambda: ["/usr/local/libexec/splitnet-ctl"],
                "append_splitnet_log": lambda msg: None,
                "run": lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr=""),
                "curl_check": mock.Mock(return_value=(True, "203.0.113.9")),
                "test_nextdns_live": lambda timeout=5: {"ok": True, "data": {"protocol": "DOH", "server": "test"}},
                **overrides,
            }
            watch_file = td / "cell-watch.pid"
            watch_file.write_text(f"{os.getppid()}\n")  # the watcher that asks (as this process's parent)
            if stop_at:  # `stop`, at one of the steps: it ends that watcher, and a sing-box if there is one
                def stopping(real):
                    def step(*a, **k):
                        result = real(*a, **k)
                        watch_file.unlink(missing_ok=True)
                        (td / "sing-box.pid").unlink(missing_ok=True)
                        return result
                    return step
                fakes[stop_at] = stopping(fakes[stop_at])
            with mock.patch.multiple(sn, **fakes), mock.patch.object(sn.time, "sleep"), \
                    mock.patch.object(sn.os, "geteuid", return_value=0), \
                    mock.patch.object(sn.os, "execv", side_effect=AssertionError("exec in a test")), \
                    mock.patch.object(sn.subprocess, "Popen", side_effect=fake_popen), \
                    mock.patch.object(sn.subprocess, "run",
                                      side_effect=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", "")), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                code = sn.cmd_start(mock.Mock(from_watcher=keep_if_unverified), replace=True,
                                    keep_if_unverified=keep_if_unverified)
        return code, events, out.getvalue()

    def test_stop_wins_at_every_step_of_a_watchers_restart(self):
        for step, launched in (("write_and_check_config", []), ("_stop_internal", []),
                               ("clash_get", ["sing-box"]), ("write_mode", ["sing-box", "watcher"])):
            with self.subTest(step):
                code, events, _ = self.replace_running(keep_if_unverified=True, stop_at=step)
                self.assertEqual(code, 1)
                self.assertEqual([e for e in events if e in ("sing-box", "watcher")], launched)
                if launched:
                    self.assertEqual(events[-1], ("stop", False))  # and what was launched is ended

    def test_a_restart_you_asked_for_does_not_look_for_a_watcher(self):
        code, events, _ = self.replace_running(
            _stop_internal=lambda keep_pins=False: True, singbox_pid=lambda: 4242,
            read_pid=lambda path: 41001 if path.name == "sing-box.pid" else None)
        self.assertEqual(code, 0)
        self.assertIn("watcher", events)

    def test_old_instance_is_stopped_after_the_checks_and_right_before_the_new_one(self):
        code, events, out = self.replace_running()
        self.assertEqual(code, 0, out)
        self.assertNotIn("already running", out)
        # The old watcher first (it can't restart sing-box under us), the old sing-box only after every
        # check, and the new one right after it.
        self.assertEqual(events[0], ("signal", "cell-watch"))
        stop_at = events.index(("stop", True))
        self.assertLess(events.index("preflight"), stop_at)
        self.assertLess(max(i for i, e in enumerate(events) if e == "config"), stop_at)
        self.assertEqual(events[stop_at + 1], "sing-box")

    def stops(self, events):
        return [e for e in events if isinstance(e, tuple) and e[0] == "stop"]

    def test_a_start_that_fails_its_checks_leaves_the_old_instance_up(self):
        for broken in ({"wifi_preflight": lambda dev: (False, "timed out")},
                       {"write_and_check_config": lambda s, **kw: (False, "bad", {})}):
            code, events, out = self.replace_running(keep_if_unverified=True, **broken)
            self.assertEqual(code, 1, out)
            self.assertEqual(self.stops(events), [], broken)

    def test_the_watchers_swap_goes_ahead_when_only_names_fail(self):
        no_names = {"wifi_preflight": lambda dev: (False, "curl: (6) Could not resolve host")}
        for by_address, asked_by_watcher, want in ((True, True, 0), (False, True, 1), (True, False, 1)):
            code, _events, out = self.replace_running(
                keep_if_unverified=asked_by_watcher, tcp_connects=lambda dev, **kw: by_address, **no_names)
            self.assertEqual(code, want, out)

    def test_the_watchers_swap_keeps_a_new_instance_that_fails_the_check_after_starting(self):
        failing = {"curl_check": lambda *a, **k: (False, "timed out")}
        code, events, out = self.replace_running(keep_if_unverified=True, **failing)
        self.assertEqual((code, self.stops(events)), (0, [("stop", True)]), out)  # only the swap itself
        code, events, out = self.replace_running(**failing)  # asked by the owner: rolled back as before
        self.assertEqual((code, self.stops(events)), (1, [("stop", True), ("stop", False)]), out)

    def test_the_watchers_restart_never_stops_a_running_splitnet_first_or_after_a_failure(self):
        for code_from_start in (0, 1):
            calls = []
            with mock.patch.object(sn, "AS_ROOT", True), mock.patch.object(sn, "IS_ROOT_HELPER", True), \
                    mock.patch.object(sn, "HELPER_CTL_PATH", Path("/nonexistent/splitnet-ctl")), \
                    mock.patch.object(sn.os, "execv", side_effect=AssertionError("exec in a test")), \
                    mock.patch.object(sn.subprocess, "call", side_effect=AssertionError("subprocess in a test")), \
                    mock.patch.object(sn, "singbox_pid", return_value=4242), \
                    mock.patch.object(sn, "cmd_start", side_effect=lambda a, **kw: calls.append(kw) or code_from_start), \
                    mock.patch.object(sn, "_stop_internal", side_effect=lambda **kw: calls.append("stop")), \
                    mock.patch("sys.argv", ["splitnet", "restart", "--from-watcher"]):
                self.assertEqual(sn.main(), code_from_start)
            self.assertEqual(calls, [{"replace": True, "keep_if_unverified": True}])

    def test_swap_in_new_asks_for_a_replacing_restart_and_stops_nothing_itself(self):
        for rc, pid, want in ((0, 4242, True), (1, 4242, False), (0, None, False)):
            ran = []
            with mock.patch.object(sn, "run", lambda cmd, timeout=5: ran.append(cmd)
                                   or subprocess.CompletedProcess(cmd, rc, "", "")), \
                    mock.patch.object(sn, "self_command", lambda: ["splitnet-ctl"]), \
                    mock.patch.object(sn, "singbox_pid", return_value=pid), \
                    mock.patch.object(sn, "append_splitnet_log"), \
                    mock.patch.object(sn, "_stop_internal", side_effect=AssertionError("stopped first")):
                self.assertIs(sn.swap_in_new("links changed"), want)
            self.assertEqual(ran, [["splitnet-ctl", "restart", "--from-watcher"]])

    def test_the_watcher_that_asked_is_not_signalled_by_the_start_it_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "cell-watch.pid"
            with mock.patch.object(sn, "is_our_process", return_value=True), \
                    mock.patch.object(sn.os, "getppid", return_value=4321), \
                    mock.patch.object(sn.os, "kill") as kill:
                pid_file.write_text("4321\n")
                sn.signal_ours(pid_file, "cell-watch")
                kill.assert_not_called()
                self.assertTrue(pid_file.exists())  # `stop` can still end it
                pid_file.write_text("999\n")
                sn.signal_ours(pid_file, "cell-watch")
                kill.assert_called_once_with(999, signal.SIGTERM)
                self.assertFalse(pid_file.exists())

    def stopping(self, td, during_scutil=lambda: None, **kw):
        """Runs the real _stop_internal on a temporary state folder; returns the pids it signalled."""
        def scutil(cmd, **_):
            during_scutil()
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with mock.patch.multiple(sn, state_dirs=lambda: [td], singbox_pid=lambda: None, is_our_process=lambda p, k: True,
                                 active_restore_paths=lambda: [], unpin_wifi_routes=mock.Mock(),
                                 load_settings=lambda: settings(), run_as_owner=mock.Mock(side_effect=AssertionError),
                                 flush_system_dns=lambda: None), \
                mock.patch.object(sn.subprocess, "run", side_effect=scutil), \
                mock.patch.object(sn.os, "kill") as kill:
            sn._stop_internal(**kw)
        return [c.args[0] for c in kill.call_args_list]

    def test_stop_also_ends_a_watcher_that_a_start_adds_meanwhile(self):
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            watch = td / "cell-watch.pid"
            watch.write_text("999001\n")
            (td / "sing-box.pid").write_text("999002\n")
            self.assertEqual(self.stopping(td, lambda: watch.write_text("999003\n")), [999001, 999003])
            self.assertEqual([p.name for p in td.iterdir()], [])

    def test_a_watcher_that_tries_again_leaves_the_one_of_your_own_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            watch = Path(tmp) / "cell-watch.pid"
            self.assertEqual(self.stopping(Path(tmp), lambda: watch.write_text("999003\n"), keep_pins=True), [])
            self.assertEqual(sn.read_pid(watch), 999003)

    def test_a_pid_file_written_while_the_old_one_is_ended_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            watch = Path(tmp) / "cell-watch.pid"
            watch.write_text("999001\n")
            with mock.patch.object(sn, "is_our_process", return_value=True), \
                    mock.patch.object(sn.os, "kill", side_effect=lambda *a: watch.write_text("999003\n")):
                sn.signal_ours(watch, "cell-watch")
            self.assertEqual(sn.read_pid(watch), 999003)  # for the second look in _stop_internal

    def test_restart_swaps_a_running_splitnet_and_stops_it_if_the_new_one_fails(self):
        for code_from_start, want_stop in ((0, False), (1, True)):
            calls = []
            # As the root helper itself, so root_guard doesn't hand the command to the real installed
            # helper (that exec restarted the live SplitNet once); any exec at all fails the test.
            with mock.patch.object(sn, "AS_ROOT", True), mock.patch.object(sn, "IS_ROOT_HELPER", True), \
                    mock.patch.object(sn, "HELPER_CTL_PATH", Path("/nonexistent/splitnet-ctl")), \
                    mock.patch.object(sn.os, "execv", side_effect=AssertionError("exec in a test")), \
                    mock.patch.object(sn.subprocess, "call", side_effect=AssertionError("subprocess in a test")), \
                    mock.patch.object(sn, "singbox_pid", return_value=4242), \
                    mock.patch.object(sn, "append_splitnet_log"), \
                    mock.patch.object(sn, "cmd_start",
                                      side_effect=lambda a, replace=False: calls.append(("start", replace)) or code_from_start), \
                    mock.patch.object(sn, "_stop_internal", side_effect=lambda **kw: calls.append("stop")), \
                    mock.patch("sys.argv", ["splitnet", "restart"]):
                self.assertEqual(sn.main(), code_from_start)
            self.assertEqual(calls, [("start", True)] + (["stop"] if want_stop else []), code_from_start)


if __name__ == "__main__":
    unittest.main()
