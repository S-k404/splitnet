"""Tests for the SplitNet CLI's routing logic. No network access and no root needed.

Run with:  make test   (or: python3 -m unittest discover -s tests -v)
"""

import importlib.machinery
import importlib.util
import json
import plistlib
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
SING_BOX = shutil.which("sing-box") or ("/opt/homebrew/bin/sing-box" if Path("/opt/homebrew/bin/sing-box").exists() else None)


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
            "get_dhcp_dns": lambda dev: ["192.0.2.53"],
            "get_dhcp_domain": lambda dev: "campus.example",
            "get_scoped_dns": lambda dev: ["192.0.2.1"],
            "resolve_nextdns_ips": lambda iface=None: ["192.0.2.10", "192.0.2.11"],
            "get_secret": lambda: "test-secret",
            "chown_to_owner": lambda p: None,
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
        # (phone link up, Proton connected) -> (Steam, blocked sites)
        expect = {
            (True, True): ("cellular", "proton"),
            (True, False): ("cellular", "cellular"),
            (False, True): ("proton", "proton"),
            (False, False): ("wifi", "wifi"),
        }
        for (cell, proton), (steam, blocked) in expect.items():
            r = sn.plan_routes(cell, "utun5" if proton else None)
            self.assertEqual((r["steam"], r["blocked"]), (steam, blocked), (cell, proton))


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
                self.assertEqual(self.selected(cfg, "steam-via"), sn.OUT_FOR[meta["routes"]["steam"]])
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
                                          proton_iface="utun5")
                shapes.add(meta["shape"])
        self.assertEqual(len(shapes), 1)
        _, a = sn.build_config(settings(), cell_up=True, proton_dev=None, dns_path="wifi")
        _, b = sn.build_config(settings(), cell_up=True, proton_dev=None, dns_path="cellular")
        self.assertEqual(a["shape"], b["shape"])
        # A new Proton interface name does need a reload.
        _, c = sn.build_config(settings(), cell_up=True, proton_dev="utun7", proton_iface="utun5")
        self.assertNotEqual(a["shape"], c["shape"])

    def test_anthropic_stays_out_of_the_tunnel(self):
        cfg, _ = self.build(True, False)
        self.assertIn("160.79.104.0/23", cfg["inbounds"][0]["route_exclude_address"])

    def test_steam_stays_on_cellular_with_proton(self):
        cfg, _ = self.build(True, True)
        self.assertEqual(self.selected(cfg, self.outbound_for_rule(cfg, "process_name")), "cellular-out")
        rs = [r for r in cfg["route"]["rules"] if "rule_set" in r][0]
        self.assertEqual(self.selected(cfg, rs["outbound"]), "proton-out")
        self.assertEqual(cfg["route"]["final"], "wifi-out")

    def test_proton_scope_all(self):
        cfg, _ = self.build(True, True, proton_scope="all")
        self.assertEqual(self.selected(cfg, cfg["route"]["final"]), "proton-out")
        cfg, _ = self.build(True, False, proton_scope="all")
        self.assertEqual(self.selected(cfg, cfg["route"]["final"]), "wifi-out")

    def dns_link(self, cfg, rule_key):
        """The outbound a DNS rule's lookups leave on."""
        if rule_key == "steam":
            rule = next(r for r in cfg["dns"]["rules"] if "steampowered.com" in r.get("domain_suffix", []))
        else:
            rule = next(r for r in cfg["dns"]["rules"] if rule_key in r and "server" in r)
        srv = next(x for x in cfg["dns"]["servers"] if x["tag"] == rule["server"])
        return self.selected(cfg, srv["detour"])

    def test_lookups_stay_off_the_busy_phone_link(self):
        # (phone link up, Proton connected) -> (Steam lookups, blocked-site lookups). Lookups are
        # encrypted, so they use Wi-Fi even when the traffic uses the phone; a site sent through
        # Proton is looked up through Proton so it stays private.
        expect = {
            (True, True): ("wifi-out", "proton-out"),
            (True, False): ("wifi-out", "wifi-out"),
            (False, True): ("proton-out", "proton-out"),
            (False, False): ("wifi-out", "wifi-out"),
        }
        for (cell, proton), (steam, blocked) in expect.items():
            cfg, _ = self.build(cell, proton)
            self.assertEqual(self.dns_link(cfg, "steam"), steam, (cell, proton))
            self.assertEqual(self.dns_link(cfg, "rule_set"), blocked, (cell, proton))
            self.assertEqual(self.selected(cfg, "dns-via"), "wifi-out", (cell, proton))

    def test_lookups_follow_their_traffic_when_nextdns_is_down_on_wifi(self):
        cfg, _ = sn.build_config(settings(), cell_up=True, proton_dev=None, dns_path="dhcp")
        self.assertEqual(self.dns_link(cfg, "steam"), "cellular-out")
        self.assertEqual(self.dns_link(cfg, "rule_set"), "cellular-out")
        cfg, _ = sn.build_config(settings(), cell_up=True, proton_dev=None, dns_path="cellular")
        self.assertEqual(self.dns_link(cfg, "steam"), "cellular-out")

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
        curated = json.loads((self.tmp / "rules" / "curated.json").read_text())
        self.assertNotIn("itch.io", curated["rules"][0]["domain_suffix"])

    def test_disabled_category_is_left_out(self):
        self.build(True, False, categories={"games": True, "gambling": False, "streaming": True, "torrents": True})
        curated = json.loads((self.tmp / "rules" / "curated.json").read_text())
        self.assertNotIn("bet365.com", curated["rules"][0]["domain_suffix"])
        self.assertIn("itch.io", curated["rules"][0]["domain_suffix"])

    def test_dns_fallback_when_wifi_doh_fails(self):
        cfg, _ = sn.build_config(settings(), cell_up=True, proton_dev=None, dns_path="cellular")
        self.assertEqual(cfg["dns"]["final"], "nextdns")
        self.assertEqual(self.selected(cfg, "dns-via"), "cellular-out")
        cfg, _ = sn.build_config(settings(), cell_up=False, proton_dev=None, dns_path="dhcp")
        self.assertEqual(cfg["dns"]["final"], "wifi-dhcp")

    @unittest.skipUnless(SING_BOX, "sing-box not installed")
    def test_sing_box_accepts_every_combination(self):
        for cell in (True, False):
            for proton in (True, False):
                cfg, _ = self.build(cell, proton)
                path = self.tmp / f"cfg-{cell}-{proton}.json"
                path.write_text(json.dumps(cfg))
                res = subprocess.run([SING_BOX, "check", "-c", str(path)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f"cell={cell} proton={proton}: {res.stderr}")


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
        old_run, old_log = sn.run, sn.append_splitnet_log
        sn.run, sn.append_splitnet_log = run, lambda m: None
        try:
            sn.pin_wifi_routes({}, "en0")
        finally:
            sn.run, sn.append_splitnet_log = old_run, old_log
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

    def test_windows_template_is_current(self):
        self.assertEqual(json.loads((ROOT / "windows" / "config.template.json").read_text()), sn.export_windows_config())

    @unittest.skipUnless(SING_BOX, "sing-box not installed")
    def test_windows_template_passes_sing_box_check(self):
        # The same token swap windows/splitnet.ps1 does, for each link combination.
        text = (ROOT / "windows" / "config.template.json").read_text()
        combos = [("Ethernet 3", "ProtonVPN", "cellular-out", "proton-out"),
                  ("Wi-Fi", "Wi-Fi", "wifi-out", "wifi-out")]
        with tempfile.TemporaryDirectory() as d:
            for cell, vpn, steam, blocked in combos:
                t = text
                for k, v in {"__WIFI__": "Wi-Fi", "__CELL__": cell, "__PROTON__": vpn, "__STEAM_VIA__": steam,
                             "__BLOCKED_VIA__": blocked, "__DOH_HOST__": "dns.nextdns.io",
                             "__DOH_PATH__": "/abc123", "__SECRET__": "x"}.items():
                    t = t.replace(k, v)
                self.assertNotIn("__", t.replace("__pycache__", ""))
                path = Path(d) / "win.json"
                path.write_text(t)
                res = subprocess.run([SING_BOX, "check", "-c", str(path)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stderr)

    def test_powershell_script_uses_every_token(self):
        ps = (ROOT / "windows" / "splitnet.ps1").read_text()
        import re
        for tok in set(re.findall(r"__[A-Z_]+__", (ROOT / "windows" / "config.template.json").read_text())):
            self.assertIn(tok, ps)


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


if __name__ == "__main__":
    unittest.main()
