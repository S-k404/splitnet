# SplitNet

Use Wi-Fi and your phone's mobile data at the same time on a Mac, a Windows PC or a Linux machine,
with an iPhone or an Android phone.

Everyday traffic stays on Wi-Fi. Steam and the other game stores and launchers go out through the
phone, and only the phone: without it (or its mobile data) they wait, offline, never on Proton or
the Wi-Fi. A game download over the Wi-Fi, even inside Proton, can get the Mac thrown off a campus
network. Anything else the Wi-Fi network blocks (gambling, streaming and torrent sites and apps),
and game engines (Unity, Godot), go through Proton VPN while it's connected, which leaves the
phone's bandwidth to Steam, and through the phone when it isn't.

It is built on [sing-box](https://github.com/SagerNet/sing-box): a local TUN adapter decides, per
connection, which network to send it out on. It is not a VPN service; nothing leaves your machine
except your own traffic on your own links.

## What goes where

| Traffic | Phone connected | Phone and Proton connected | Only Proton | Neither |
|---|---|---|---|---|
| Steam (client, downloads, games, Wine/CrossOver games), other game stores and launchers (Epic and Unreal, GOG, itch.io, Battle.net, EA, Ubisoft, Riot, Roblox, Minecraft…) and your custom apps | phone | **phone** | offline | offline |
| Game engines: Unity (Unity Hub, its editors, sign-in, licensing, docs) and Godot | phone | Proton | Proton | Wi-Fi |
| Other sites and apps the Wi-Fi blocks | phone | Proton | Proton | Wi-Fi |
| Everything else, plus LAN, printers, the captive portal, Microsoft's download servers, and GitHub (app updates such as Bridgeplay's) | Wi-Fi | Wi-Fi | Wi-Fi | Wi-Fi |

Plugging the phone in or out, or turning Proton on or off, switches the routes within a few seconds
without a reload, so your other connections stay up. Without the phone, Steam's and the games'
connections fail at once, so they go offline instead of hanging. If sing-box ever stops, SplitNet
starts it again by itself. The phone moving to another adapter (USB to Bluetooth, say) needs a new
config, and then SplitNet restarts, which drops open connections once.

A phone plugged in while a Steam download fills it is still counted as working: SplitNet checks that
connections open through it, not just that a page loads in a few seconds. SplitNet checks this every
15 seconds or so. When two checks in a row fail, the phone's mobile data has really stopped (no
signal, or the plan's limit): `splitnet status` and the menu bar say so, blocked sites and engines
move to Proton or the Wi-Fi, and Steam stays on the phone and waits. Two good checks bring the
rest back, and Steam's download carries on.

Some addresses always stay on Wi-Fi, outside the tunnel, so they survive SplitNet starting, stopping
and switching: Anthropic's API (`160.79.104.0/23`, so Claude sessions don't drop), plus anything you
add to `wifi_pinned_cidrs`.

To send *everything* through Proton when it's connected (Steam and games still stay on the phone), set
`"proton_scope": "all"` in your settings.

### How it decides what's blocked

Four layers, all of which send matching sites **and their DNS lookups** off the Wi-Fi: games the
phone-only way with Steam, everything else the blocked-sites way:

1. **Category lists** from [sing-geosite](https://github.com/SagerNet/sing-geosite): games, game
   download platforms, Twitch and public torrent trackers. They're refreshed every three days, and the
   last good copy is kept if a download fails. Two Microsoft servers on the game-downloads list
   (`dl.delivery.mp.microsoft.com`, `tlu.dl.delivery.mp.microsoft.com`) also deliver Edge, Office and
   Windows updates, so they're taken back out and follow everyday traffic.
2. **A built-in list** of stores, launchers, gambling, streaming and tracker sites that those lists
   miss, such as itch.io, Epic, GOG, bet365, Stremio and Prime Video (see `shared/rules.json`).
3. **Apps by location**, so browser-less traffic and helper processes match too. Examples: Epic
   Games Launcher, Roblox, Prism Launcher, PlayCover, Stremio and its streaming server, VLC, IINA,
   qBittorrent and Transmission (and the engines: Unity Hub and its editors, and Godot).
4. **Learning.** While SplitNet runs it watches which sites you open. If a site fails on Wi-Fi with a
   connection reset or a firewall's block-page certificate (Sophos, for example) and works over the
   phone or Proton, it's added to the list. The next reload of that tab goes the other way. A site that
   only *resets* is added only after the other link confirms it opens, so a flaky server isn't
   mistaken for a block.

Turn whole categories off in settings (`"categories": {"gambling": false}`), or keep one site on
Wi-Fi with `splitnet keep-on-wifi example.com`.

### DNS

- NextDNS over HTTPS when you set a profile ID; each link uses its own copy, so a blocked site's
  lookup goes over the same link as the site.
- If NextDNS stops answering over Wi-Fi (twice in a row), lookups move to the first of these that
  works: NextDNS over the phone, NextDNS over Proton, Cloudflare's encrypted DNS over Wi-Fi (or
  Quad9's, see `fallback_dns`), and only then the Wi-Fi's own, unencrypted DNS. They move back when
  NextDNS answers over Wi-Fi again.
- Campus and local names use the Wi-Fi's DHCP DNS, so intranet sites and the login portal keep
  working.
- The NextDNS app can stay connected alongside SplitNet.
- Keep Proton VPN's **Split Tunneling** off (SplitNet already decides what goes through Proton). It
  takes over DNS lookups for the apps on its list and sends them where SplitNet can't answer, so
  sites fail to load in those apps. `splitnet status`, `start` and the menu bar warn when it, or
  another app's transparent proxy, is on.

### The phone keeps its own internet

If macOS **Internet Sharing** lists the phone's USB adapter, the Mac shares its connection *back* to
the phone and the phone loses internet. SplitNet removes phone adapters from Internet Sharing when it
starts, and checks again every 10 seconds. `splitnet fix-tether` does the same by hand. Internet
Sharing to other devices (for example a Raspberry Pi over Ethernet) is left alone. macOS forwards
their traffic itself, outside SplitNet's tunnel, so it always leaves over the Mac's Wi-Fi and never
uses the phone or Proton.

## Phones and computers

| | iPhone | Android |
|---|---|---|
| **Mac**, USB | Works. Turn on Personal Hotspot, plug in, and trust the Mac. | Works with phones that tether over **NCM** (most Pixel, Samsung and other Android 11+ phones). Older RNDIS-only phones need Bluetooth tethering instead. |
| **Mac**, Bluetooth | Works (Bluetooth PAN), but slower. | Works (Bluetooth tethering), but slower. |
| **Windows**, USB | Works once Apple's driver is installed (from the **Apple Devices** app or iTunes). The adapter is *Apple Mobile Device Ethernet*. | Works natively over RNDIS (*Remote NDIS based Internet Sharing Device*) or NCM. |
| **Windows**, Bluetooth | Works (*Bluetooth Device (Personal Area Network)*). | Works. |
| **Linux**, USB | Works with the kernel's `ipheth` driver; `usbmuxd` (installed by most desktops) pairs the phone. | Works: `rndis_host`, or `cdc_ncm`/`cdc_ether` when the USB maker is a phone maker (so a plain USB Ethernet dongle is never taken for the phone). |
| **Linux**, Bluetooth | Works (`bnep0`, from NetworkManager or Blueman). | Works. |
| **Any computer**, Wi-Fi joined to the phone's hotspot | Works: spotted by the iPhone hotspot's router address. | Works when the network is marked metered (Android hotspots say so), or pick it in the menu. |

Every version picks the adapters by itself, and every tray and menu bar app lets you pick them by
hand. On the Mac, SplitNet finds the phone: first an adapter macOS names after a phone (*iPhone USB*, an
Android phone's name), then any other wired adapter macOS marks as a metered phone connection, then
Bluetooth. Other Ethernet adapters,
Thunderbolt ports and adapters shared by Internet Sharing are never picked.

If the Mac's Wi-Fi itself is joined to the phone's hotspot, there is no other Wi-Fi to split from:
SplitNet sees that, and Steam and the games use the Wi-Fi (the phone) instead of going offline. A
phone plugged in as well is still preferred.

## macOS

Needs macOS 14 or later, Apple's Command Line Tools (`xcode-select --install`), and
`brew install sing-box`. The Command Line Tools are enough to build everything; Xcode is used
instead when it's installed. Xcode alone is not enough, because the root helper runs the Command Line
Tools' Python.

```bash
./install.sh                                   # CLI, DNS helper and menu bar app, all for your user
sudo ~/.local/bin/splitnet install-helper      # once: Start/Stop then never ask for a password
open ~/Applications/SplitNet.app
```

The root helper (`/usr/local/libexec/splitnet-ctl`) runs nothing your account can change: Apple's
Python from the Command Line Tools in isolated mode (`-I`), its own copy of sing-box
(`/usr/local/libexec/splitnet/sing-box`), system commands only, and runtime files in `/var/db/splitnet`.

Put your NextDNS profile ID in `~/.config/sing-box/custom-apps.json` (`"nextdns_id"`). Without one,
lookups still go over NextDNS's encrypted DNS, just without your profile's filtering.

Phone settings on the Mac: in *System Settings → Network → iPhone USB → Details*, turn **Disable
unless needed** off. In *Set Service Order*, keep Wi-Fi above the phone.

The menu bar app opens at login, but SplitNet itself stays off until you press **Start** (or run
`splitnet start`), so a reboot always leaves you on plain Wi-Fi.

#### Updating

After pulling changes, or after `brew upgrade sing-box`, install again and refresh the root helper
(it keeps its own copies, so it won't pick up the new version by itself):

```bash
./install.sh
sudo ~/.local/bin/splitnet install-helper
splitnet restart
```

Then quit the menu bar app and open it again to load its new build.

#### Uninstalling

```bash
splitnet stop
sudo ~/.local/bin/splitnet uninstall-helper    # also deletes /var/db/splitnet (log, learned sites)
launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/local.splitnet.menubar.plist
rm -rf ~/Applications/SplitNet.app ~/Library/LaunchAgents/local.splitnet.menubar.plist \
       ~/.local/bin/splitnet ~/.local/libexec/splitnet-dns
```

Your settings stay in `~/.config/sing-box/custom-apps.json`; delete it too if you won't reinstall.

### Menu bar app

- Live upload and download speeds per link, with a 60-second graph.
- Ping, jitter and loss for each link.
- Which apps are using which link: **WI-FI**, **CELL** or **VPN**.
- Where Steam and blocked sites go right now, whether Proton is connected, and how many sites were
  learned. Hover to see which.
- Start/Stop, plus custom app and domain rules.
- Icon theme: **Colour** (green running, red off, orange busy or a problem) or **Monochrome** (no colour;
  off is dimmed, and warnings show in the popover). Switch it by right-clicking the icon, or in Settings.
- Right-click quick picks: Start/Stop and Restart, **Everyday Traffic** (Wi-Fi, or Proton VPN while it's
  connected), **Blocked Sites & Engines** (Proton first, or the phone only), and **Steam Only on 5G**.
  The same picks are `splitnet set general wifi|proton` and `splitnet set proton auto|off`.

### Commands

| Command | What it does |
|---|---|
| `splitnet start` / `stop` / `restart` | Turn routing on or off. Stop puts everything back on plain Wi-Fi. |
| `splitnet status` | Links, routes, DNS, active apps and any problems (`--fast` skips the network checks). |
| `splitnet watch` | Live speeds and apps in the terminal. |
| `splitnet apps` | The apps and domains sent over the phone. |
| `splitnet probe <site>…` | Is a site blocked on Wi-Fi, and does it open over the phone or Proton? |
| `splitnet learned` | Sites learned as blocked. |
| `splitnet keep-on-wifi <domain>` | Never send this domain over the phone (`--undo` to remove). |
| `splitnet add-app <App.app or name>` / `remove-app` | Send an app over the phone. |
| `splitnet add-domain <domain>` / `remove-domain` | Send a domain over the phone. |
| `splitnet fix-tether` | Stop sharing the Mac's connection back to the phone. |
| `splitnet refresh-rules` | Download the category lists now. |
| `splitnet sync` | Rebuild and check the sing-box config from your settings. |
| `splitnet install-helper` / `uninstall-helper` | Install or remove the root helper. |

### Settings (`~/.config/sing-box/custom-apps.json`)

See `config/custom-apps.example.json`. Main keys:

| Key | Default | Meaning |
|---|---|---|
| `steam_5g_only` | `false` | Steam and games use the phone only while it's on 5G (see Troubleshooting). |
| `nextdns_id` | `""` | NextDNS profile ID. Empty means NextDNS without a profile (no filtering). |
| `categories` | all `true` | `games` (stores phone only, with Steam; engines phone first), `gambling`, `streaming`, `torrents` |
| `learn_blocked` | `true` | Learn blocked sites automatically. |
| `proton` | `"auto"` | `"off"` ignores Proton VPN. |
| `proton_scope` | `"blocked"` | `"all"` sends everything except Steam and the game stores through Proton when it's connected. |
| `fallback_dns` | `"cloudflare"` | Encrypted DNS used over Wi-Fi when NextDNS can't be reached there and neither the phone nor Proton is connected: `"cloudflare"`, `"quad9"`, or `"off"` to go straight to the Wi-Fi's own DNS. |
| `extra_process_names`, `extra_process_path_regex`, `extra_domain_suffixes` | `[]` | More apps and sites for the phone. |
| `wifi_domain_suffixes` | `[]` | Sites that always stay on Wi-Fi. |
| `wifi_pinned_cidrs` | `[]` | IP ranges kept on Wi-Fi and outside the tunnel entirely: public IPv4 networks written like `"160.79.104.0/23"`, `/16` or narrower, at most 32. Anything else is ignored and listed by `splitnet status`. |

### Troubleshooting

- **Run `splitnet status` first.** It checks every link and DNS and lists anything wrong. The full
  log is `/var/db/splitnet/splitnet.log`. It also notes each stop and restart and who asked for it,
  and why a check of the phone's data failed. SplitNet's own lines also go to `events.log` next to
  it, which keeps weeks of them (sing-box fills the log within hours).
- **Status shows the phone's network and its last day.** *Phone Network* is 5G or LTE and the signal,
  as the iPhone advertises them for Instant Hotspot (Bluetooth on, same Apple Account). *Phone Link*
  lists each time Steam couldn't use the phone, why, and the network the phone was on. If the drops
  come on 5G, set *Settings → Mobile Service → Mobile Data Options → Voice & Data → 5G On* (not
  *5G Auto*) on the phone: it stays on 5G instead of switching to LTE and back.
- **Steam only on 5G:** turn on *Steam Only on 5G* in the menu bar (or `splitnet steam-5g-only on`)
  and Steam and games use the phone only while it says it's on 5G. On LTE they wait, offline, and
  come back by themselves within about 15 seconds of 5G returning; blocked sites and game engines use
  Proton or the Wi-Fi meanwhile. It needs the same Bluetooth report as *Phone Network*: with no report
  for 15 minutes, Steam isn't held back.
- **Phone stuck on 5G:** if the phone says it's on 5G but its data hasn't got through for 2 minutes,
  SplitNet turns its network service (*iPhone USB*) off and on, at most every 10 minutes, and logs it.
  If the phone is on LTE or its network isn't known, it's left alone: toggle Airplane Mode on the phone.
- **Steam downloads are slow on a good phone link:** Steam can hand out download servers far away,
  even for the nearest *Download Region*, and every extra 100 ms of round trip slows each download.
  The server names in Steam's `logs/content_log.txt` carry airport codes (`hkg`, `sgp`, `bom`...);
  if they're far from you, try a neighbouring region in *Steam → Settings → Downloads → Download Region*.
- **Steam or a game store won't connect:** they only use the phone. Check that the phone is plugged in
  with Personal Hotspot (or USB tethering) on, and that *Disable unless needed* is off for its network
  service.
- **The icon turns yellow and status says the phone *is connected, but its mobile data isn't getting
  through*:** the phone itself has lost its data (signal, or the plan's daily limit): open a page on
  the phone to check. Restarting SplitNet won't bring it back; turning Airplane mode on and off on
  the phone usually does. Steam waits for it, and SplitNet picks the phone up again when its data
  returns.
- **Steam pages (store, Community) are slow while a game downloads:** both share the phone. Set a
  limit in *Steam → Settings → Downloads → Limit bandwidth to* to leave room.
- **Sites fail in one app but work in others:** turn off Proton VPN's Split Tunneling (see DNS above).
- **The phone has no internet while plugged in:** run `splitnet fix-tether`.
- **The menu bar shows old labels after an update:** quit it and open it again.

## Windows and Linux

The same routes as on the Mac, from the same lists: Steam and the game stores over the phone only
(offline without it), blocked sites and engines through Proton, then the phone, then the Wi-Fi, and
everything else on the Wi-Fi. Each has a tray icon with the state at a glance and the quick picks:

| | Windows 10/11 | Linux |
|---|---|---|
| Core | `windows/splitnet.ps1` (Windows PowerShell 5.1, built in) | `linux/splitnet` (Python 3.8+), run by a systemd service |
| Tray icon | `SplitNetTray.exe` (.NET Framework 4.8, built in) | `splitnet-tray` (GTK 3, AppIndicator) |
| Quick picks | Everyday traffic (Wi-Fi, Proton or the phone), blocked sites (Proton first, or the phone only), which adapter is the phone or the Wi-Fi, and whether the Wi-Fi is the phone's hotspot | the same |
| Icon | green on, blue waiting for the phone, amber a problem, grey off | the same |
| After a restart | Off until you press Start, like the Mac; the tray icon opens at sign-in | Off until you press Start; `sudo systemctl enable splitnet` turns it on at boot instead |

Both build their sing-box config from `shared/config.template.json` and switch routes live through
sing-box's local API, so plugging the phone in or out, or connecting Proton, switches within a few
seconds without dropping other connections. Neither learns blocked sites yet: add them with
`add-domain`.

Setup: [windows/README.md](windows/README.md) and [linux/README.md](linux/README.md).

> Neither has been tried with a real phone yet. The Linux version is tested end to end in Docker
> (real routing through network namespaces standing in for the Wi-Fi, phone and Proton, the tray in a
> virtual display, and the installer). The Windows version is tested with PowerShell 7 and stubbed
> network cmdlets, and its tray is built and checked against the Linux tray, but it hasn't run on a
> Windows PC yet. Please report problems.

## Layout

| Path | What |
|---|---|
| `cli/splitnet` | The macOS CLI and background watcher (Python 3.9+, standard library only) |
| `dns-keeper/SplitNetDNS.swift` | Points macOS DNS at SplitNet while it runs, and cleans up if it crashes |
| `menubar/` | The menu bar app (SwiftUI), its icon and `Info.plist` |
| `config/custom-apps.example.json` | The starting settings file that `install.sh` copies |
| `install.sh`, `Makefile` | Install for your user; checks, tests and builds |
| `windows/splitnet.ps1`, `windows/tray/` | The Windows core and its tray app (C#) |
| `linux/` | The Linux core, tray app, icons, systemd unit, polkit rule and installer |
| `shared/rules.json` | The built-in lists, generated from the CLI (`make rules`) |
| `shared/config.template.json` | The Windows and Linux sing-box config, generated from the same lists (`make rules`) |
| `tests/` | Routing tests, including `sing-box check` of every link combination; `tests/linux`, `tests/windows` for the other versions |

```bash
make check test     # static checks and tests
make build          # build the menu bar app and DNS helper into build/
make rules          # regenerate shared/rules.json and shared/config.template.json after editing the lists
make test-linux     # Linux: real routing, the tray and the installer, in Docker
make test-windows   # Windows: the PowerShell core (pwsh or Docker) and the tray's menu, compared with Linux
make windows-tray   # build SplitNetTray.exe (needs the .NET SDK; works on macOS and Linux too)
```

## Privacy

Nothing is uploaded anywhere. The log, learned-site list and probe cache stay on your Mac, in
`/var/db/splitnet` while the root helper runs SplitNet. Only root and your account can open that
folder (and `~/.config/sing-box`), so other accounts on the Mac can't read them. Probes only make a TLS
handshake to sites you already opened, and never to sites already on a list. The menu bar's stats come
from sing-box's local API on `127.0.0.1`, which is protected by a random secret.

## License

MIT. See [LICENSE](LICENSE).
