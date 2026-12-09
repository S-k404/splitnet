"""Tests for the SplitNet CLI's routing logic. No network access and no root needed.

Run with:  make test   (or: python3 -m unittest discover -s tests -v)
"""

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

    def test_game_engines_use_proton_then_the_phone_and_never_go_offline(self):
        # Asked for on 2026-12-07: apps other than Steam use Proton while it's connected, leaving the
        # phone to Steam, and the phone again when Proton stops. Without either, the Wi-Fi.
        expect = {(True, True): "proton", (True, False): "cellular", (False, True): "proton", (False, False): "wifi"}
        for (cell, proton), engines in expect.items():
            self.assertEqual(sn.plan_routes(cell, "utun5" if proton else None)["engines"], engines, (cell, proton))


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

    def test_link_signature_marks_a_phone_without_data(self):
        self.assertEqual(sn.link_sig(None, None, "wifi", phone_no_data=True), "cell=- proton=- dns=wifi phone=nodata")
        self.assertEqual(sn.link_sig("en7", None, "wifi", phone_no_data=True), "cell=en7 proton=- dns=wifi")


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
        with mock.patch.object(sn, "curl_check", return_value=slow), \
                mock.patch.object(sn, "tcp_connects", return_value=True):
            ok, detail = sn.phone_internet("en7")
        self.assertTrue(ok)
        self.assertEqual(detail, "busy: a full fetch operation timed out, but it connects")
        with mock.patch.object(sn, "curl_check", return_value=slow), \
                mock.patch.object(sn, "tcp_connects", return_value=False):
            self.assertEqual(sn.phone_internet("en7"), slow)
        with mock.patch.object(sn, "curl_check", return_value=(True, "203.0.113.7")), \
                mock.patch.object(sn, "tcp_connects") as connects:
            self.assertEqual(sn.phone_internet("en7"), (True, "203.0.113.7"))
        connects.assert_not_called()


class SiteKey(unittest.TestCase):
    def test_registrable_domain(self):
        self.assertEqual(sn.site_key("www.ign.com"), "ign.com")
        self.assertEqual(sn.site_key("cdn.store.example.co.uk"), "example.co.uk")
        self.assertEqual(sn.site_key("api.game.co.in"), "game.co.in")

    def test_shared_hosting_keeps_full_host(self):
        # Learning "akamaihd.net" would send half the internet over cellular.
        self.assertEqual(sn.site_key("steamcdn-a.akamaihd.net"), "steamcdn-a.akamaihd.net")
        self.assertEqual(sn.site_key("x.blob.core.windows.net"), "x.blob.core.windows.net")


class BuildConfig(Sandbox):
    def build(self, cell_up, proton, **over):
        cfg, meta = sn.build_config(settings(**over), cell_up=cell_up, proton_dev="utun5" if proton else None)
        return cfg, meta

    def outbound_for_rule(self, cfg, key):
        for r in cfg["route"]["rules"]:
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
                self.assertEqual(outs["steam-via"]["outbounds"], ["cellular-out", "wifi-out", "hold-out"])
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
        self.assertEqual(proton, {"type": "direct", "tag": "proton-out", "inet4_bind_address": "10.2.0.2"})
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
        for scope, want in (("blocked", "wifi-out"), ("all", "general-via")):
            cfg, _ = self.build(True, True, proton_scope=scope)
            rules = cfg["route"]["rules"]
            gh = next(i for i, r in enumerate(rules) if "github.com" in r.get("domain_suffix", []))
            self.assertEqual(rules[gh]["outbound"], want)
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

    def test_anthropic_and_local_continuity_stay_out_of_the_tunnel(self):
        cfg, _ = self.build(True, False)
        excl = cfg["inbounds"][0]["route_exclude_address"]
        self.assertIn("160.79.104.0/23", excl)
        self.assertIn("169.254.0.0/16", excl)
        self.assertIn("224.0.0.0/4", excl)
        self.assertIn("255.255.255.255/32", excl)

    def test_steam_stays_on_cellular_with_proton(self):
        cfg, _ = self.build(True, True)
        self.assertEqual(self.selected(cfg, self.outbound_for_rule(cfg, "process_name")), "cellular-out")
        rs = next(r for r in cfg["route"]["rules"] if "curated" in r.get("rule_set", []))
        self.assertEqual(self.selected(cfg, rs["outbound"]), "proton-out")
        self.assertEqual(cfg["route"]["final"], "wifi-out")

    def game_rule(self, cfg, key):
        return next(r for r in cfg["route"]["rules"]
                    if key in r and (r[key] == ["curated-games"] or "curated-games" in r[key] or "Epic" in str(r[key])))

    def test_steam_and_games_never_leave_the_phone(self):
        # Bulk Steam downloads and game stores/launchers stay strictly on the phone (steam-via);
        # low-bandwidth Steam web/Community/Store/CM/Cloud use game-via (Proton first, then phone,
        # never campus Wi-Fi) so they stay online and responsive even under 5G download saturation.
        for cell in (True, False):
            for proton in (True, False):
                cfg, _ = self.build(cell, proton)
                rules = cfg["route"]["rules"]
                self.assertEqual(self.outbound_for_rule(cfg, "process_name"), "steam-via")
                # Steam's own app path (Bridgeplay's runners come first, to games-online: see below).
                steam_app = next(r for r in rules
                                 if r"^/Applications/Steam\.app/.*" in r.get("process_path_regex", []))
                self.assertEqual(steam_app["outbound"], "steam-via")
                dl_idx = next(i for i, r in enumerate(rules) if "steamcontent.com" in r.get("domain_suffix", []))
                web_idx = next(i for i, r in enumerate(rules) if "steamcommunity.com" in r.get("domain_suffix", []))
                cloud_idx = next(i for i, r in enumerate(rules) if sn.STEAM_CLOUD_REGEX == r.get("domain_regex"))
                proc_idx = next(i for i, r in enumerate(rules) if "process_name" in r)
                self.assertEqual(rules[dl_idx]["outbound"], "steam-via")
                self.assertEqual(rules[web_idx]["outbound"], "game-via")
                self.assertEqual(rules[cloud_idx]["outbound"], "game-via")
                self.assertLess(dl_idx, web_idx)
                self.assertLess(web_idx, proc_idx)
                self.assertLess(cloud_idx, proc_idx)
                self.assertEqual(self.game_rule(cfg, "rule_set")["outbound"], "steam-via")
                self.assertEqual(self.game_rule(cfg, "process_path_regex")["outbound"], "steam-via")
                sel = next(o for o in cfg["outbounds"] if o["tag"] == "steam-via")
                self.assertEqual((sel["outbounds"], sel["default"]),
                                 (["cellular-out", "wifi-out", "hold-out"], "cellular-out" if cell else "hold-out"))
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
        self.assertFalse([r for r in cfg["route"]["rules"] if "bridgeplay" in str(r.get("process_path_regex")) and r.get("outbound") == "game-via"])
        self.assertFalse([r for r in cfg["route"]["rules"] if "domain" in r])

    def test_bridgeplay_games_go_online_ahead_of_wifi_exceptions_and_steam(self):
        # Bridgeplay's runners also match Steam's paths, and a domain kept on the Wi-Fi (login.live.com)
        # must not pull a game onto the campus Wi-Fi.
        cfg, _ = self.build(False, True, wifi_domain_suffixes=["login.live.com"])
        rules = cfg["route"]["rules"]
        runner = "/Users/x/Library/Application Support/bridgeplay/runners/crossover-winecx-11.17/CrossOver/bin/wineserver"
        game = next(i for i, r in enumerate(rules) if r.get("outbound") == "game-via" and "process_path_regex" in r)
        self.assertTrue(any(re.match(x, runner) for x in rules[game]["process_path_regex"]))
        xbox = next(i for i, r in enumerate(rules) if "xboxlive.com" in r.get("domain_suffix", []))
        self.assertEqual(rules[xbox]["outbound"], "game-via")
        wifi = next(i for i, r in enumerate(rules) if "login.live.com" in r.get("domain_suffix", []))
        steam = next(i for i, r in enumerate(rules) if r.get("outbound") == "steam-via")
        self.assertLess(max(game, xbox), min(wifi, steam))
        self.assertEqual(self.selected(cfg, "game-via"), "proton-out")
        self.assertEqual(self.selected(self.build(False, False)[0], "game-via"), "hold-out")

    def engine_rules(self, cfg):
        rules = cfg["route"]["rules"]
        doms = next(i for i, r in enumerate(rules) if "unity.com" in r.get("domain_suffix", []))
        apps = next(i for i, r in enumerate(rules) if "Unity Hub" in str(r.get("process_path_regex")))
        return rules, doms, apps

    def test_game_engines_stay_online_without_the_phone(self):
        # Unity and Godot were briefly phone-only with the game stores, which took their docs, Unity
        # Hub's sign-in and Unity's license check offline whenever the phone was unplugged.
        for tag in ("geo-games", "geo-game-downloads"):
            (self.tmp / "rules").mkdir(exist_ok=True)
            (self.tmp / "rules" / f"{tag}.srs").write_bytes(b"x" * 32)
        for (cell, proton), want in {(True, True): "proton-out", (True, False): "cellular-out",
                                     (False, True): "proton-out", (False, False): "wifi-out"}.items():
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
        for scope, final in (("blocked", "wifi-out"), ("all", "general-via")):
            for cell in (True, False):
                cfg, _ = self.build(cell, False, proton_scope=scope)
                rules = cfg["route"]["rules"]
                i = next(i for i, r in enumerate(rules) if r.get("domain") == sn.NOT_GAME_HOSTS)
                self.assertEqual(rules[i]["outbound"], final)
                self.assertEqual(cfg["route"]["final"], final)
                self.assertLess(i, next(i for i, r in enumerate(rules) if "geo-game-downloads" in r.get("rule_set", [])))
                dns = cfg["dns"]["rules"]
                j = next(j for j, r in enumerate(dns) if r.get("domain") == sn.NOT_GAME_HOSTS)
                self.assertEqual(dns[j]["server"], cfg["dns"]["final"])
                self.assertLess(j, next(j for j, r in enumerate(dns) if "geo-game-downloads" in r.get("rule_set", [])))

    def test_proton_scope_all(self):
        cfg, _ = self.build(True, True, proton_scope="all")
        self.assertEqual(self.selected(cfg, cfg["route"]["final"]), "proton-out")
        cfg, _ = self.build(True, False, proton_scope="all")
        self.assertEqual(self.selected(cfg, cfg["route"]["final"]), "wifi-out")

    def dns_link(self, cfg, rule_key):
        """The outbound a DNS rule's lookups leave on."""
        if rule_key == "steam":
            rule = next(r for r in cfg["dns"]["rules"] if "steampowered.com" in r.get("domain_suffix", []))
        elif rule_key == "games":
            rule = next(r for r in cfg["dns"]["rules"] if "curated-games" in r.get("rule_set", []))
        elif rule_key == "rule_set":  # the blocked sites
            rule = next(r for r in cfg["dns"]["rules"] if "curated" in r.get("rule_set", []))
        else:
            rule = next(r for r in cfg["dns"]["rules"] if rule_key in r and "server" in r)
        srv = next(x for x in cfg["dns"]["servers"] if x["tag"] == rule["server"])
        return self.selected(cfg, srv["detour"])

    def test_lookups_stay_off_the_busy_phone_link(self):
        # (phone link up, Proton connected) -> (Steam and game lookups, blocked-site lookups). Lookups
        # are encrypted, so they use Wi-Fi even when the traffic uses the phone; a site sent through
        # Proton is looked up through Proton so it stays private.
        expect = {
            (True, True): ("wifi-out", "proton-out"),
            (True, False): ("wifi-out", "wifi-out"),
            (False, True): ("wifi-out", "proton-out"),
            (False, False): ("wifi-out", "wifi-out"),
        }
        for (cell, proton), (steam, blocked) in expect.items():
            cfg, _ = self.build(cell, proton)
            self.assertEqual(self.dns_link(cfg, "steam"), steam, (cell, proton))
            self.assertEqual(self.dns_link(cfg, "games"), steam, (cell, proton))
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
        # Normal mode shares the warm "nextdns" HTTP/2 client instead of an idle second pool.
        steam_rule = next(r for r in cfg["dns"]["rules"] if "steampowered.com" in r.get("domain_suffix", []))
        self.assertEqual(steam_rule["server"], "nextdns")
        # Only when Wi-Fi NextDNS is down ("alt"/"dhcp") does Steam use its separate pool.
        cfg_dhcp, _ = sn.build_config(settings(), cell_up=True, proton_dev=None, dns_path="dhcp")
        steam_dhcp = next(r for r in cfg_dhcp["dns"]["rules"] if "steampowered.com" in r.get("domain_suffix", []))
        self.assertEqual(steam_dhcp["server"], "nextdns-steam")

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

    def pin(self, state):
        run, calls = self.fake_route(state)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.multiple(sn, run=run, append_splitnet_log=lambda m: None, RUNTIME_DIR=Path(tmp)):
            sn.pin_wifi_routes({}, "en0")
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
                   start_sig="cell=- proton=- dns=wifi", logs=None, five_g_only=False):
        """Like run_watcher, but each pass says Wi-Fi's address and whether NextDNS ("nextdns") and
        the encrypted fallback ("alt") answer over Wi-Fi, and optionally whether the Wi-Fi is the
        phone's hotspot ("hotspot"), whether the phone's link is up ("phone") and whether its data
        gets through ("data", default yes), whether a full fetch does ("fetch", default: as "data")
        and what a good one returns ("detail", default an IP). A key stays set until a later pass
        changes it. "net" is what phone_network reports (default None). Fallback probes are appended to `probes`, each written
        config's arguments to `configs`, log lines to `logs`. config_changed, when given, is what each written config reports
        (default: changed); `shape` is the shape it reports. Returns (restarts, dns_path written)."""

        class Done(BaseException):
            pass

        script = iter(passes)
        state = dict(next(script))

        def next_pass(seconds):  # every pass of the loop ends in a sleep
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

        restarts = mock.Mock()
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
            "wifi_is_phone": lambda dev, ipv4=None: bool(state.get("hotspot")),
            "write_mode": lambda m: None,
            "refresh_resolver": lambda: True,
            "append_splitnet_log": lambda m: logs.append(m) if logs is not None else None,
            "LogTail": lambda: mock.Mock(read=lambda: b""),
            "ResolverWatch": lambda: mock.Mock(stuck=lambda: False),
            # A pass's "feed" is what the live log reader reports on that pass only.
            "PhoneNetFeed": lambda: mock.Mock(poll=lambda: state.pop("feed", None), close=lambda: None),
        }
        with mock.patch.multiple(sn, **fakes), mock.patch.object(sn.time, "sleep", side_effect=next_pass), \
                mock.patch.object(sn.signal, "signal"):
            try:
                sn.cmd_cell_watch(mock.Mock(pid=1234))
            except Done:
                pass
            else:  # the watcher only ends by handing over to a restarted SplitNet
                self.assertEqual(restarts.call_count, 1)
        return restarts.call_count, written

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
        self.assertEqual(s["wifi_pinned_cidrs"], ["1.1.1.0/24"])
        self.assertEqual(len(s["wifi_pinned_cidrs_ignored"]), 1)
        self.assertEqual(sn.pinned_cidrs(s), ["160.79.104.0/23", "1.1.1.0/24"])
        # A settings dict that skipped load_settings is checked again before it reaches the routes.
        self.assertEqual(sn.pinned_cidrs({"wifi_pinned_cidrs": ["0.0.0.0/1"]}), ["160.79.104.0/23"])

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

    def test_quick_picks(self):
        # The menu bar's right-click picks: names shared with the Windows and Linux versions.
        self.write({"nextdns_id": "abc123", "a_future_key": 1})
        with mock.patch.object(sn, "singbox_pid", return_value=None), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sn.cmd_set(mock.Mock(key="general", value="proton")), 0)
            self.assertEqual(sn.cmd_set(mock.Mock(key="proton", value="off")), 0)
            self.assertEqual(sn.cmd_set(mock.Mock(key="proton", value="sometimes")), 2)
            self.assertEqual(sn.cmd_set(mock.Mock(key="everyday", value=None)), 0)
        saved = json.loads(sn.CUSTOM_APPS_PATH.read_text())
        self.assertEqual(saved, {"nextdns_id": "abc123", "a_future_key": 1, "proton_scope": "all", "proton": "off"})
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
            snap = sn.gather_snapshot(run_network_checks=True, **kw)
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

    def start(self, curl_results, proxies=(), euid=501):
        class Handover(Exception):
            pass

        def handover(args):
            raise Handover

        meta = {"wifi_dev": "en0", "cell_dev": "en7", "cell_label": "iPhone USB"}
        fakes = {
            "load_settings": lambda: settings(),
            "write_and_check_config": lambda s, **k: (True, "", meta),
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


class RootHardening(unittest.TestCase):
    """Passwordless root must never run, load or trust anything the user's account can change."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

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
        # At t=30, "a" is stuck while "b" is still moving -> partial close of "a" only.
        self.assertEqual(w.step([self.conn("a", 2 * self.MB), self.conn("b", 10 * self.MB)], 30), ["a"])
        # Immediately after, "b" also stalls -> full stall must close at t=60 (not wait for partial cooldown).
        self.assertEqual(w.step([self.conn("b", 10 * self.MB)], 59), [])
        self.assertEqual(w.step([self.conn("b", 10 * self.MB)], 60), ["b"])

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


if __name__ == "__main__":
    unittest.main()
