# SplitNet

Mac version 1.3.0 (24 December 2026). What changed: [CHANGELOG.md](CHANGELOG.md).

Use Wi-Fi and your phone's mobile data at the same time on a Mac, a Windows PC or a Linux machine,
with an iPhone or an Android phone.

On the Mac, everyday traffic goes through Proton VPN while it's connected, then Cloudflare WARP, then
the Wi-Fi (`splitnet set general wifi` keeps it on the Wi-Fi). Windows and Linux keep it on the Wi-Fi.
Steam's game downloads go out through the phone (or a 4G/5G router on Ethernet), and only there:
without it they wait, offline, never on Proton or the Wi-Fi. A game download over the Wi-Fi, even
inside Proton, can get the computer thrown off a campus network.
The rest of Steam and the game stores (sign-in, store, community, market), anything the Wi-Fi
network blocks (gambling, streaming and torrent sites and apps), and game engines (Unity, Godot) go
through Proton VPN while it's connected. On the Mac, Cloudflare WARP stands in for Proton while it
isn't, and the phone after that, so the phone's bandwidth is left to Steam's downloads.

It is built on [sing-box](https://github.com/SagerNet/sing-box): a local TUN adapter decides, per
connection, which network to send it out on. It is not a VPN service; nothing leaves your machine
except your own traffic on your own links.

**Contents:** [Install](#install) · [What goes where](#what-goes-where) ·
[Phones and computers](#phones-and-computers) · [macOS setup in detail](#macos-setup-in-detail) ·
[Using it on the Mac](#using-it-on-the-mac) · [Bypassing SplitNet](#bypassing-splitnet) ·
[Troubleshooting](#troubleshooting) · [Windows and Linux](#windows-and-linux) ·
[Layout](#layout) · [Privacy](#privacy)

## Install

SplitNet runs on macOS, Windows and Linux. Each version needs [sing-box](https://github.com/SagerNet/sing-box)
1.14 or newer and a phone that can share its mobile data (see [Phones and computers](#phones-and-computers)).
Proton VPN, Cloudflare WARP (Mac only) and a NextDNS profile are optional.

First get this repository, with git or as a ZIP (*Code → Download ZIP* on GitHub, then unzip it):

```bash
git clone https://github.com/S-k404/splitnet.git
cd splitnet
```

### macOS

Needs macOS 14 or later (Apple silicon or Intel), Apple's Command Line Tools and [Homebrew](https://brew.sh).

```bash
xcode-select --install                         # once, if you don't have the Command Line Tools
brew install sing-box
./install.sh                                   # the splitnet command, DNS helper and menu bar app
sudo ~/.local/bin/splitnet install-helper      # once: Start/Stop then never ask for a password
open ~/Applications/SplitNet.app               # the menu bar app; it opens at login from now on
```

Then connect the phone (iPhone: Personal Hotspot on, plug it in, trust the Mac; in *System Settings
→ Network → iPhone USB → Details*, turn **Disable unless needed** off), press **Start** in the menu
bar, and run `splitnet status`. If the shell says `splitnet: command not found`, add `~/.local/bin`
to your `PATH`. Every step, and the optional Proton, WARP and NextDNS setup, is in
[macOS setup in detail](#macos-setup-in-detail).

### Windows

Needs Windows 10 or 11 (PowerShell 5.1 and .NET Framework 4.8 are built in).

1. Download `sing-box-<version>-windows-amd64.zip` (`-arm64` on ARM PCs), 1.14 or newer, from
   [sing-box releases](https://github.com/SagerNet/sing-box/releases), and put `sing-box.exe` in the
   `windows` folder.
2. Optional, for the tray icon: build it with the [.NET SDK](https://dotnet.microsoft.com/download)
   (`dotnet build windows\tray -c Release`, or `make windows-tray` on a Mac or Linux machine).
   Without it, use the commands.
3. Connect the phone. iPhone: install the **Apple Devices** app (or iTunes) for its USB driver, turn
   on Personal Hotspot, plug it in and trust the PC. Android: turn on USB tethering.
4. Open **PowerShell as Administrator** in the `windows` folder:

   ```powershell
   Set-ExecutionPolicy -Scope Process Bypass
   .\splitnet.ps1 install                    # copies everything to C:\Program Files\SplitNet
   .\splitnet.ps1 set nextdns abc123         # optional: your NextDNS profile ID
   Start-ScheduledTask 'SplitNet Tray'       # the tray icon; it opens at sign-in from now on
   ```

5. Press **Start SplitNet** in the tray (or run `.\splitnet.ps1 start`), then `.\splitnet.ps1 status`.

More: [windows/README.md](windows/README.md).

### Linux

Needs Python 3.8+, systemd, and sing-box 1.14+. Install sing-box with your package manager
([all options](https://sing-box.sagernet.org/en/docs/installation/package-manager/)):

| Distribution | sing-box |
|---|---|
| Arch | `sudo pacman -S sing-box` |
| Debian, Ubuntu and derivatives | SagerNet's APT repository (`deb.sagernet.org`), set up as on the page above, then `sudo apt install sing-box` |
| Anything else | `curl -fsSL https://sing-box.app/install.sh \| sh` (the official script), or the release tarball |

For the tray icon, also GTK 3 and AppIndicator:

| Distribution | Tray packages |
|---|---|
| Debian, Ubuntu, Mint, Pop!_OS | `sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1` |
| Fedora | `sudo dnf install python3-gobject gtk3 libayatana-appindicator-gtk3` |
| Arch | `sudo pacman -S python-gobject gtk3 libayatana-appindicator` |

On GNOME, the icon also needs the *AppIndicator and KStatusNotifierItem Support* extension (Ubuntu
has it already). Then:

```bash
sudo linux/install.sh          # the command, its systemd service, the tray icon, and the splitnet group
```

Log out and back in once (for the `splitnet` group), connect the phone (iPhone: Personal Hotspot
on, plug it in, trust the computer; Android: USB tethering), press **Start SplitNet** in the tray or
run `splitnet start`, then `splitnet status`. More: [linux/README.md](linux/README.md).

### Updating and uninstalling

| | Update (after `git pull`) | Uninstall |
|---|---|---|
| macOS | `./install.sh`, `sudo ~/.local/bin/splitnet install-helper`, `splitnet restart`, then reopen the menu bar app | [Uninstalling](#uninstalling) |
| Windows | Administrator PowerShell in `windows`: `.\splitnet.ps1 install`, then `.\splitnet.ps1 restart` | `.\splitnet.ps1 uninstall` (settings stay in `C:\ProgramData\SplitNet`) |
| Linux | `sudo linux/install.sh`, then `splitnet restart` | `sudo linux/install.sh --uninstall` (settings stay in `/etc/splitnet`) |

Every version stays off after a restart until you press Start, so a reboot always leaves you on
your normal network.

### What each version can do

| | macOS | Windows | Linux |
|---|---|---|---|
| Steam's game downloads over the phone only | ✓ | ✓ | ✓ |
| Proton VPN for blocked sites and game engines | ✓ | ✓ | ✓ |
| The rest of Steam and the game stores through Proton first | ✓ | — (phone only) | — (phone only) |
| Cloudflare WARP as Proton's stand-in, with speed failover between them | ✓ | — | — |
| A 4G/5G router on Ethernet in place of the phone | ✓ | — | — |
| Learns blocked sites by itself | ✓ | — (use `add-domain`) | — (use `add-domain`) |
| Tray or menu bar app | menu bar | tray | tray |
| Tested on real hardware | ✓ | not yet | not yet (end to end in Docker) |

## What goes where

On the Mac, by default (each column is which links are up; the first one that is up is used):

| Traffic | Order | Nothing but Wi-Fi |
|---|---|---|
| Steam's game downloads (its content servers), Wine/CrossOver games, and your custom apps | phone or hotspot router only | offline |
| The rest of Steam and the other game stores and launchers (sign-in, store, community, market, Epic, GOG, itch.io, Battle.net, EA, Ubisoft, Riot, Roblox, Minecraft…) | Proton → WARP → phone | offline |
| Game engines: Unity (Unity Hub, its editors, sign-in, licensing, docs) and Godot | Proton → WARP → phone | offline |
| Other sites and apps the Wi-Fi blocks | Proton → WARP → phone | Wi-Fi |
| GitHub when a game, launcher, Wine runner or engine fetches it (mods, runtimes, export templates) | phone or hotspot router only | offline |
| Everything else, including Microsoft's download servers and GitHub for other apps (app updates such as Bridgeplay's) | Proton → WARP → Wi-Fi | Wi-Fi |
| LAN, printers and the captive portal | Wi-Fi | Wi-Fi |

`splitnet set general wifi` (`"proton_scope": "blocked"`) keeps everything else on the Wi-Fi.
Lookups always go to NextDNS, encrypted, whatever link the traffic takes. WARP is
used only in its *Local proxy* mode, and only for TCP: UDP takes the route it would have without
WARP. Game traffic of any kind (servers, sign-in, voice, matchmaking, engines, downloads) never
takes the bare campus Wi-Fi: with WARP as the only link, games' UDP waits for the phone. NIKKE is the one
exception: its sign-in and play follow everyday traffic, and without the phone so does the start of a
download (see [Game downloads and game apps](#game-downloads-and-game-apps)). If WARP stops getting through (or the network blocks it), SplitNet notices within about 20
seconds and goes on to the next link. Windows and Linux have no WARP, and keep all of Steam and
the game stores on the phone (see [What each version can do](#what-each-version-can-do)).

Plugging the phone in or out, or turning Proton on or off, switches the routes within a few seconds
without a reload, so your other connections stay up. Without the phone, Steam's and the games'
connections fail at once, so they go offline instead of hanging. If sing-box ever stops, SplitNet
starts it again by itself. The phone moving to another adapter (USB to Bluetooth, say) needs a new
config, and then SplitNet restarts, which drops open connections once.

A phone plugged in while a Steam download fills it is still counted as working: SplitNet checks that
connections open through it, not just that a page loads in a few seconds. SplitNet checks this every
15 seconds or so. When two checks in a row fail, the phone's mobile data has really stopped (no
signal, or the plan's limit): `splitnet status` and the menu bar say so, blocked sites move to
Proton, WARP or the Wi-Fi, engines to Proton or WARP (else they wait), and Steam stays on the phone
and waits. Two good checks bring the
rest back, and Steam's download carries on: SplitNet closes the connections Steam had left hanging
on the dead link, so it reconnects by itself instead of needing a restart. Only downloads are closed
for going quiet; a game's own connection over the phone is closed only when it gets no reply at all,
so a game that has loaded and sits idle isn't dropped.

`splitnet restart` (and Restart in the menu bar, and SplitNet's own restarts while sing-box is healthy) keeps the running SplitNet routing while the new one
checks the phone, Proton and WARP, and swaps it out only once those checks are done, so there is
about a second with nothing routing rather than up to 20. If one of SplitNet's own restarts fails those
checks, the old one keeps running and it tries again, after 15 seconds at first and then less often (up
to every 5 minutes). A `splitnet restart` you ask for stops SplitNet instead. Stopping SplitNet (`splitnet stop`) puts
everything, games included, back on the plain Wi-Fi.

Some addresses always stay on Wi-Fi, outside the tunnel, so they survive SplitNet starting, stopping
and switching: Anthropic's API (`160.79.104.0/23`, so Claude sessions don't drop), plus anything you
add to `wifi_pinned_cidrs`.

Everyday traffic uses Proton while it's connected by default (`"proton_scope": "all"`); Steam's
downloads still use the phone. To keep everyday traffic on the Wi-Fi, set `"proton_scope": "blocked"`
in your settings, or run `splitnet set general wifi`.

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
Wi-Fi with `splitnet keep-on-wifi example.com` (see [Bypassing SplitNet](#bypassing-splitnet)).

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

### The Mac's Wi-Fi for the phone while SplitNet is off

With `splitnet share-to-phone on`, `splitnet stop` gives the phone the Mac's Wi-Fi over the cable,
and `splitnet start` takes it back so the phone's hotspot serves the Mac again. On the phone, turn
**Personal Hotspot off** after stopping and back **on** after starting. SplitNet can't switch it.

This uses **Tethered Caching** (System Settings → General → Sharing → Content Caching → Share
Internet connection), not Internet Sharing. Fixed on 2026-12-19, when Internet Sharing failed and the
phone got nothing:

- With Personal Hotspot on, macOS rejects the phone's port as *ineligible interface (Hotspot)*.
  With the hotspot off, the phone's cable link is a different, hidden port (an NCM port, en10 here,
  not the hotspot's en7).
- Tethered Caching bridges that port and serves the phone DHCP and NAT from the Wi-Fi. Apple
  documents Ethernet as the uplink, but the Wi-Fi works.
- It needs Content Caching on. SplitNet turns it on if it was off. Before tethering starts it limits
  Content Caching to the tethered subnet (`LocalSubnetsOnly` off, `ListenRangesOnly` on, `ListenRanges`
  192.168.234.1–254; Apple ignores `ListenRanges` while `LocalSubnetsOnly` is on, so all three are
  needed), so devices on the campus Wi-Fi can't pull Apple downloads through the Mac. If
  `AssetCacheManagerUtil settings` doesn't show the limit, tethering stays off. At `splitnet start`
  those three settings go back to what they were, and Content Caching is turned off only if SplitNet
  turned it on.
- Internet Sharing must not list the phone's ports at the same time. The two fought over the bridge
  (*sharing service failed over*, *resource busy*) and the phone's link kept dropping. SplitNet takes
  every phone port out of Internet Sharing first, including the hidden one, which it finds in the I/O
  registry under the iPhone. Other shared ports stay.
- By hand: `sudo AssetCacheManagerUtil activate` then `sudo AssetCacheTetheratorUtil enable`
  (`disable` to undo). `AssetCacheTetheratorUtil status` lists the phone as *bridged* once it works.
  It prints to stderr.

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
Bluetooth. Other Ethernet adapters, Thunderbolt ports and adapters shared by Internet Sharing are
never picked. If it still guesses wrong, set `cellular_interface` (see [Settings](#settings)).

If the Mac's Wi-Fi itself is joined to the phone's hotspot, there is no other Wi-Fi to split from:
SplitNet sees that, and Steam and the games use the Wi-Fi (the phone) instead of going offline. A
phone plugged in as well is still preferred.

## macOS setup in detail

### 1. What you need

- macOS 14 or later, on an Apple silicon or Intel Mac.
- Apple's **Command Line Tools**: `xcode-select --install`. They're enough to build everything;
  Xcode is used instead when it's installed. Xcode *alone* is not enough, because the root helper
  runs the Command Line Tools' Python (`/Library/Developer/CommandLineTools/usr/bin/python3`).
- [Homebrew](https://brew.sh), then **sing-box**: `brew install sing-box` (tested with 1.14).
- A phone that can share its mobile data (see [Phones and computers](#phones-and-computers)).
- Optional: the **Proton VPN** app (for blocked sites and engines) and a **NextDNS** profile ID.

### 2. Install

Clone this repository (or download it from GitHub as a ZIP and unzip it), open a terminal in its
folder, and run:

```bash
./install.sh                                   # CLI, DNS helper and menu bar app, all for your user
sudo ~/.local/bin/splitnet install-helper      # once: Start/Stop then never ask for a password
open ~/Applications/SplitNet.app
```

`install.sh` puts:

| What | Where |
|---|---|
| The `splitnet` command | `~/.local/bin/splitnet` |
| The DNS helper | `~/.local/libexec/splitnet-dns` |
| The menu bar app | `~/Applications/SplitNet.app`, opened at login by `~/Library/LaunchAgents/local.splitnet.menubar.plist` |
| Your settings (only made if missing, never overwritten) | `~/.config/sing-box/custom-apps.json` |

`install-helper` copies the CLI, the DNS helper and sing-box into root-owned places and lets your
account run exactly `start`, `stop`, `restart` and `fix-tether` without a password
(`/etc/sudoers.d/splitnet`). The root helper (`/usr/local/libexec/splitnet-ctl`) runs nothing your
account can change: Apple's Python from the Command Line Tools in isolated mode (`-I`), its own copy
of sing-box (`/usr/local/libexec/splitnet/sing-box`), system commands only, and runtime files in
`/var/db/splitnet`.

If your shell says `splitnet: command not found`, add `~/.local/bin` to your `PATH`:

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc && exec zsh
```

### 3. Connect the phone

**iPhone over USB** (the fastest and steadiest):

1. On the phone, turn on *Settings → Personal Hotspot → Allow Others to Join*.
2. Plug it in with a data cable, unlock it and tap **Trust**.
3. On the Mac, in *System Settings → Network → iPhone USB → Details*, turn **Disable unless needed**
   off. Otherwise macOS drops the phone whenever the Wi-Fi works, and Steam goes offline.
4. In *System Settings → Network → ⋯ → Set Service Order*, keep **Wi-Fi above iPhone USB**.

**Android over USB:** turn on *USB tethering* in the phone's hotspot settings. On a Mac this needs a
phone that tethers over NCM (most Android 11+ phones); otherwise use Bluetooth tethering.

**Bluetooth (either phone):** pair the phone, then connect to its network from the Bluetooth menu.
It works, but slowly.

**No cable at all:** join the Mac's Wi-Fi to the phone's hotspot. Steam and games then use the
Wi-Fi, because it *is* the phone.

**A 4G/5G hotspot router on Ethernet** (instead of the phone): plug it into the Mac with a cable
or USB Ethernet adapter. SplitNet finds it by itself and uses it the way it uses the phone, ahead
of the phone if both are there. It counts as a hotspot router when the wired network has its own
router (not the Wi-Fi's), a different DHCP domain from the Wi-Fi (so the campus's own wired
network doesn't count), and reaches the internet from a different public address than the Wi-Fi.
SplitNet then sets it up: it moves the Wi-Fi above it in macOS's service order (so only what
SplitNet sends there uses its data, not the whole Mac) and keeps it out of Internet Sharing.
`steam_5g_only` doesn't apply to it (SplitNet can't see which network type the router is on).
Both kinds of travel router work: one in router mode (the Mac gets an address on the router's own
network, e.g. 192.168.0.x) and one in client/bridge mode that passes the iPhone's Personal Hotspot
through (the Mac gets 172.20.10.x from the phone itself; it counts like any other router unless
the Wi-Fi is on that same hotspot). `splitnet ethernet-hotspot en8` names the adapter yourself
(even when macOS marks it as a phone's), and `splitnet ethernet-hotspot off` turns this off.

### 4. Optional: Proton VPN and NextDNS

- **Proton VPN:** use the Proton VPN app with the **WireGuard** protocol. SplitNet finds it by
  itself (by its `10.2.0.2` address) whenever it's connected; nothing to set up. Keep Proton's
  **Split Tunneling off** (see [DNS](#dns)). Set `"proton": "off"` to ignore Proton entirely.
- **Cloudflare WARP (1.1.1.1), as Proton's stand-in:** in WARP's preferences, set the mode to
  **Local proxy** (port `40000`), or run `warp-cli mode proxy`, and leave it connected. While Proton
  isn't connected, everyday traffic, blocked sites and engines then go through WARP instead of the
  bare Wi-Fi or the phone, and so do game services (Steam's sign-in, store, community and market;
  the phone only when WARP isn't there). WARP also replaces
  Proton's kill-switch hold, so the internet keeps working while Proton reconnects. Steam downloads
  stay on the phone unless you send them through WARP (`splitnet steam-via-warp on`). WARP's proxy carries TCP only: UDP (QUIC, voice, game traffic) takes the route it
  would have without WARP, and blocked sites' UDP is refused rather than sent over the campus Wi-Fi,
  so browsers fall back to TCP through WARP. Don't use WARP's other modes (WARP, DNS only, Tunnel
  only) with SplitNet: they load a firewall that blocks everything not going through WARP, and that
  includes SplitNet's Wi-Fi and phone links and Proton's tunnel. Their DNS part also can't start while
  Internet Sharing is on. SplitNet moves a connected WARP to Local proxy by itself (at start, and about
  once a minute after that), and says so in its log. Set `"warp": "off"` to leave WARP alone and
  never use it. WARP's own tunnel to Cloudflare (`162.159.192.0/24`, `.193`, `.197`, `.198` and
  `2606:4700:100::/48`, `:102::`, `:103::`) is kept outside SplitNet's tunnel: through it, WARP
  measured about 320 ms and called the connection unstable; straight out, about 40 ms.
- **Route Through (menu bar, right-click > Route Through, or `splitnet route-via`):** *Automatic*
  is everything above. *Cloudflare WARP* puts WARP first for everything it can carry, ahead of Proton
  and the phone: everyday traffic, blocked sites, engines and game services (sign-in and play). Big
  downloads keep the phone's 5G (see [Game downloads and game apps](#game-downloads-and-game-apps)).
  Choosing it also connects WARP in Local proxy mode. Proton's own app still connects as before, UDP takes the
  route it would have without WARP (Steam's UDP stays on the phone), and if WARP stops getting
  through, SplitNet's own routes carry everything until it does. *SplitNet only* never sends
  traffic through WARP (it is still kept out of its tunnel modes, unlike `"warp": "off"`). Changes
  apply within a few seconds and cut the connections they move.
- <a id="game-downloads-and-game-apps"></a>**Game downloads and game apps:** big downloads go over the
  phone's 5G, and sign-in and play over Proton or WARP. Besides Steam's, that covers other
  launchers' download servers (Epic, GOG, Battle.net, EA, Ubisoft, Riot) and the App Store's app files
  (`GAME_DOWNLOAD_DOMAINS`). Those use the phone only: without its data they wait, never taking WARP or
  the campus Wi-Fi. Games installed as apps are found by themselves: iPhone/iPad games from the App
  Store (filed under Games) and Mac apps whose category is games, in `/Applications` and
  `~/Applications`. Their traffic goes the game-services way. An iPhone game runs from a temporary
  copy, not from `/Applications`, so the rule matches the app inside its `Wrapper`. Patch and asset
  servers (host names with `cdn`, `hotupdate`, `patch`, `download`, `res`, `assets` and so on) go the
  downloads way, except the servers a game only asks for its version (`GAME_VERSION_HOSTS`, Reverse: 1999's
  `hotupdate-hw`): those go the game-services way, so the game starts without the phone. NIKKE runs in an Android emulator, where
  SplitNet can't tell apps apart, so it goes by server name. Its sign-in and play (`GAME_ACCOUNT_DOMAINS`) follow
  everyday traffic. With that set to Wi-Fi (`splitnet set general wifi`), they stay on the Wi-Fi until that
  network blocks them three times in a row; then they go the game-services way there. Each
  network keeps its own verdict, and a blocked one is tried again every 15 minutes while the game runs. Its
  downloads come from the server it asks for its version (`GAME_PATCH_DOMAINS`): with the phone or an Ethernet
  hotspot they use that; without one, the first 30 MB go the sign-in's way so the game starts, and anything bigger
  waits for the phone. So does a download that had already moved 30 MB over the phone when it is unplugged or its data stops.
  The 30 MB is a soft limit: more can get out before the hold takes, another 30 MB is allowed once the game
  has stopped trying for three minutes, and less than 30 MB in 10 minutes is never held. A game installed later is picked up within 20 seconds without a restart: the
  watcher rewrites `game-apps.json` and sing-box reloads it. `splitnet status` lists the games found
  (*Game apps found*), and the menu bar shows *Downloads* and *Games & sign-in* with the link each
  uses (*5G* or *WARP · Wi-Fi*).
- **Proton and WARP together (speed failover):** Proton always comes first. While both are
  connected, SplitNet times how long each takes to open a connection (to `8.8.8.8` and `9.9.9.9`,
  every 15 seconds or so). When Proton is over 3 times slower than WARP and at least 250 ms slower,
  or fails while WARP works, twice in a row (about 30 seconds), its traffic moves to WARP. It moves
  back after three good checks in a row (about 45 seconds; within twice WARP's time or 120 ms of
  it), so a borderline server doesn't make traffic flap. `splitnet status` shows both times and why,
  and the menu bar's WARP chip says Proton is slow. It never falls back onto the bare Wi-Fi this way:
  Proton's own health checks (stalled traffic, the kill-switch hold) still handle that.
- **NextDNS:** put your profile ID (the 6 characters in your NextDNS setup page) in
  `~/.config/sing-box/custom-apps.json` as `"nextdns_id"`. Without one, lookups still go over
  NextDNS's encrypted DNS, just without your profile's filtering. The NextDNS app can stay on.

### 5. Start it and check

Press **Start** in the menu bar app, or run `splitnet start`, then:

```bash
splitnet status        # every link, the routes, DNS and any problems; "--fast" skips the network checks
splitnet watch         # live: open Steam and its connections should show on CELL
```

A healthy `status` says *Steam & games go via* the phone, shows Proton as connected if it is, and
passes every check under *Connectivity, DNS & Block Checks*. If something's wrong, it says what and
how to fix it; see [Troubleshooting](#troubleshooting).

`start` checks the Wi-Fi works before it changes anything, and checks again afterwards: if the
Wi-Fi or DNS fails once SplitNet is on, it undoes itself, so a bad start leaves you on plain Wi-Fi.
SplitNet can start without the phone: Steam waits, offline, until it's plugged in.

The menu bar app opens at login, but SplitNet itself stays off until you press **Start** (or run
`splitnet start`), so a reboot always leaves you on plain Wi-Fi.

### Updating

After pulling changes, or after `brew upgrade sing-box`, install again and refresh the root helper
(it keeps its own copies, so it won't pick up the new version by itself):

```bash
git pull
./install.sh
sudo ~/.local/bin/splitnet install-helper
splitnet restart
```

Then quit the menu bar app and open it again to load its new build. Your settings file is kept.

### Uninstalling

```bash
splitnet stop
sudo ~/.local/bin/splitnet uninstall-helper    # also deletes /var/db/splitnet (log, learned sites)
launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/local.splitnet.menubar.plist
rm -rf ~/Applications/SplitNet.app ~/Library/LaunchAgents/local.splitnet.menubar.plist \
       ~/.local/bin/splitnet ~/.local/libexec/splitnet-dns
```

Your settings stay in `~/.config/sing-box/custom-apps.json`; delete it too if you won't reinstall.

## Using it on the Mac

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
| `splitnet json` | The status as JSON, for scripts (`--checks` adds the network checks). |
| `splitnet apps` | The apps and domains sent over the phone. |
| `splitnet probe <site>…` | Is a site blocked on Wi-Fi, and does it open over the phone or Proton? |
| `splitnet learned` | Sites learned as blocked. |
| `splitnet keep-on-wifi <domain>` | Never send this domain over the phone or Proton (`--undo` to remove). |
| `splitnet add-app <App.app or name>` / `remove-app` | Send an app over the phone, with Steam. |
| `splitnet add-domain <domain>` / `remove-domain` | Send a domain (and its subdomains) over the phone, with Steam. |
| `splitnet set general wifi\|proton` | Everyday traffic: Wi-Fi, or Proton while it's connected. |
| `splitnet set proton auto\|off` | Blocked sites and engines: Proton first, or the phone only. |
| `splitnet steam-5g-only on\|off` | Steam and games use the phone only while it's on 5G. |
| `splitnet steam-via-warp on\|off` | Steam downloads go through Cloudflare WARP while it is up (the phone otherwise). |
| `splitnet route-via auto\|warp\|splitnet` | Route through: Proton first with WARP standing in, WARP first, or SplitNet only. |
| `splitnet ethernet-hotspot auto\|off\|enN` | A 4G/5G router on Ethernet for Steam downloads: found by itself, never, or this adapter. |
| `splitnet fix-tether` | Stop sharing the Mac's connection back to the phone. |
| `splitnet refresh-rules` | Download the category lists now. |
| `splitnet sync` | Rebuild and check the sing-box config from your settings. |
| `splitnet install-helper` / `uninstall-helper` | Install or remove the root helper. |
| `splitnet update` | Install the checkout's CLI, root helper and menu bar app in one step, then restart. The first time, run `./cli/splitnet update` from the checkout. The DNS helper is built by `./install.sh`. |
| `splitnet version` | Which build is installed, and whether the root helper matches it. |

`set`, `steam-5g-only`, `steam-via-warp` and `route-via` take effect within a few seconds while SplitNet runs. After the other rule
commands, or after editing the settings file by hand, run `splitnet restart` to apply them.

### Settings

`~/.config/sing-box/custom-apps.json`, started from `config/custom-apps.example.json`. Main keys:

| Key | Default | Meaning |
|---|---|---|
| `steam_5g_only` | `false` | Steam and games use the phone only while it's on 5G (see [Troubleshooting](#steam-and-games)). |
| `nextdns_id` | `""` | NextDNS profile ID. Empty means NextDNS without a profile (no filtering). |
| `categories` | all `true` | `games` (stores phone only, with Steam; engines phone first), `gambling`, `streaming`, `torrents` |
| `learn_blocked` | `true` | Learn blocked sites automatically. |
| `proton` | `"auto"` | `"off"` ignores Proton VPN. |
| `warp` | `"auto"` | Use Cloudflare WARP's local proxy while Proton isn't connected, and move WARP out of its tunnel modes. `"off"` leaves WARP alone and never routes through it. |
| `route_via` | `"auto"` | `"warp"` puts Cloudflare WARP first for everything it can carry; `"splitnet"` never routes traffic through WARP (see Route Through above). |
| `steam_via_warp` | `false` | Steam downloads go through WARP while it is up (the phone otherwise). `route_via: "warp"` does not: big downloads keep the phone. |
| `warp_port` | `40000` | The port of WARP's local proxy (`warp-cli proxy port`). |
| `ethernet_hotspot` | `"auto"` | A 4G/5G router on Ethernet used like the phone: `"auto"` finds one, `"off"` never, or an adapter name (`"en8"`). |
| `proton_scope` | `"all"` | `"all"` sends everything except Steam and the game stores through Proton when it's connected; `"blocked"` keeps everyday traffic on the Wi-Fi. |
| `fallback_dns` | `"cloudflare"` | Encrypted DNS used over Wi-Fi when NextDNS can't be reached there and neither the phone nor Proton is connected: `"cloudflare"`, `"quad9"`, or `"off"` to go straight to the Wi-Fi's own DNS. |
| `wifi_interface`, `cellular_interface` | `"auto"` | Force the Wi-Fi or phone adapter by its BSD name (`en0`, `en7`…), when SplitNet picks the wrong one. `networksetup -listallhardwareports` lists them. |
| `extra_process_names`, `extra_process_path_regex`, `extra_domain_suffixes` | `[]` | More apps and sites for the phone. |
| `wifi_domain_suffixes` | `[]` | Sites that always stay on Wi-Fi. |
| `wifi_pinned_cidrs` | `[]` | IP ranges kept on Wi-Fi and outside the tunnel entirely: public IPv4 networks written like `"160.79.104.0/23"`, `/16` or narrower, at most 32. Anything else is ignored and listed by `splitnet status`. |

## Bypassing SplitNet

Ways to keep something off the phone and Proton, from the narrowest to the widest:

| To… | Do this | Notes |
|---|---|---|
| Keep one site (and its subdomains) on Wi-Fi | `splitnet keep-on-wifi example.com`, then `splitnet restart` | Wins over the category lists and learned sites. `--undo` removes it. Same as adding it to `wifi_domain_suffixes`. |
| Keep an IP range completely outside the tunnel | Add it to `wifi_pinned_cidrs`, then `splitnet restart` | Routed straight to the Wi-Fi's gateway, so it survives SplitNet and Proton starting, stopping and switching. For services that hate their connections moving, like Anthropic's API (always pinned). |
| Stop sending blocked sites through Proton | `splitnet set proton off` (or *Blocked Sites & Engines → Phone Only*) | They use the phone instead. |
| Stop learning blocked sites | `"learn_blocked": false` | Undo a wrong guess with `keep-on-wifi`; `splitnet learned` lists them. |
| Turn off a whole category | `"categories": {"streaming": false}` | That category then follows everyday traffic. |
| Put everything back on plain Wi-Fi for a while | **Stop** in the menu bar, or `splitnet stop` | Nothing is left behind: routes, DNS and the NextDNS app go back to how they were. **Start** brings it all back. |

There is no setting that sends Steam or the game stores over the Wi-Fi or Proton: that's the point
of SplitNet. To use Steam without the phone, stop SplitNet first, and mind your network's rules.

Your own traffic to other devices (Internet Sharing to a Raspberry Pi, for example) never goes
through SplitNet anyway: see [The phone keeps its own internet](#the-phone-keeps-its-own-internet).

### Emergency: back to plain Wi-Fi

If the internet is broken and **Stop** doesn't fix it, try these in order. Each one is safe to run
even if SplitNet is already off.

```bash
# 1. The normal way.
splitnet stop

# 2. The root helper itself, if the splitnet command is broken or missing (no password needed).
sudo /usr/local/libexec/splitnet-ctl stop

# 3. By hand: the watcher first, or it starts sing-box again.
sudo kill $(pgrep -f 'splitnet-ctl cell-watch')
sudo kill $(pgrep -f '/usr/local/libexec/splitnet/sing-box')
sudo dscacheutil -flushcache; sudo killall -HUP mDNSResponder

# Check: no output means macOS no longer uses SplitNet's DNS.
scutil --dns | grep 172.19.0.1
```

macOS drops SplitNet's DNS entry and its tunnel's routes by itself once sing-box exits, so step 3
leaves nothing behind except the pinned Wi-Fi routes. They only matter if you then join a different
network and Claude (or another pinned range) stops connecting:
`sudo route -n delete -net 160.79.104.0/23`.

4. **Restart the Mac.** SplitNet always stays off after a reboot until you press **Start**.

On Windows run `.\splitnet.ps1 stop` from an Administrator PowerShell (or **Stop** in the tray); on
Linux `sudo systemctl stop splitnet`, and `sudo systemctl disable splitnet` if you made it start at
boot. Both stay off after a restart unless you set them up otherwise.

## Troubleshooting

**Run `splitnet status` first.** It checks every link and DNS, lists anything wrong, and says how to
fix most of it. Then look in the logs:

- `/var/db/splitnet/splitnet.log`: everything, including sing-box. It notes each stop and restart and
  who asked for it, and why a check of the phone's data failed. sing-box fills it within hours; past
  5 MB, `start` keeps its last part as `splitnet.log.1`.
- `/var/db/splitnet/events.log`: only SplitNet's own lines, so it keeps weeks of them.

### Start doesn't work

| What you see | What to do |
|---|---|
| `splitnet: command not found` | Add `~/.local/bin` to your `PATH` (see [Install](#2-install)), or run `~/.local/bin/splitnet`. |
| *The root helper is missing or out of date* | Run `sudo ~/.local/bin/splitnet install-helper`. Needed once after installing and after every update. |
| Start asks for a password every time | Same: the helper is missing or older than the CLI. |
| *Wi-Fi (en0) is not connected. Connect Wi-Fi first.* | SplitNet needs a working Wi-Fi to split from. Join one (or the phone's hotspot). |
| *Pre-flight Wi-Fi check failed* | The Wi-Fi is joined but has no internet yet. On a campus or hotel network, log in to its portal first, then start. |
| *Config check failed* | Run `splitnet sync` to see the error. Usually a typo in the settings file: `python3 -m json.tool ~/.config/sing-box/custom-apps.json` points at it. |
| *sing-box failed to start. Rolling back...* | The lines after it say why. If it's *address already in use* on `127.0.0.1:9090`, something else holds the port the menu bar reads: `lsof -nP -iTCP:9090 -sTCP:LISTEN` shows what, so quit it. Run `splitnet sync` to check the config. |
| *Post-start DNS/Wi-Fi check FAILED! Automatically rolling back* | SplitNet started but the Wi-Fi or DNS didn't work through it, so it undid itself. Check for another VPN's split tunneling or a proxy app (`splitnet status` warns about them), then start again. |

### No internet, or some sites won't load

- **Nothing loads while SplitNet runs:** stop it. If plain Wi-Fi works, run `splitnet status` and
  start again. If even stopping doesn't help, see [Emergency](#emergency-back-to-plain-wi-fi).
- **Nothing loads, Proton won't connect, or campus sites fail since you installed Cloudflare WARP:**
  WARP is in one of its tunnel modes. Set it to **Local proxy** (`warp-cli mode proxy`). SplitNet
  does this by itself when it starts, unless `"warp": "off"`. `splitnet status` shows WARP's mode.
- **Sites fail in one app but work in others:** turn off Proton VPN's Split Tunneling (see
  [DNS](#dns)), or the transparent proxy that `status` names.
- ***SplitNet DNS (172.19.0.1) is not the first resolver*:** another VPN or DNS app took over DNS
  after SplitNet started. Run `splitnet restart`; if it comes back, look for that app.
- ***NextDNS is unreachable over Wi-Fi; DNS is going via …*:** not a fault. The Wi-Fi blocks NextDNS
  right now, so lookups use the next way that works, and move back by themselves.
- **A campus or intranet site, or the login portal, doesn't open:** it should stay on Wi-Fi. If it
  was learned as blocked by mistake (`splitnet learned`), run `splitnet keep-on-wifi <domain>` and
  `splitnet restart`.
- **A blocked site still doesn't open:** run `splitnet probe <site>` to see how it fares on each link.
  If it's blocked on Wi-Fi but opens over the phone or Proton, and wasn't learned, run
  `splitnet add-domain <site>` and `splitnet restart` (that sends it over the phone, with Steam).
- **Claude Code or other API sessions drop when SplitNet starts or stops:** add the service's range to
  `wifi_pinned_cidrs` (Anthropic's is already there).

### The phone

- ***Cellular (iPhone USB / en7) is inactive*:** the Mac doesn't see the phone. Check the cable,
  that Personal Hotspot (or USB tethering) is on, that the phone is unlocked and trusts the Mac, and
  that *Disable unless needed* is off for *iPhone USB*.
- ***Service Order: 'iPhone USB' is above 'Wi-Fi'*:** drag Wi-Fi to the top in *System Settings →
  Network → ⋯ → Set Service Order*.
- ***Cellular (en7) lacks an IFSCOPE default route*:** the phone's adapter is up but macOS hasn't
  given it a route yet. Wait a few seconds, or unplug the phone and plug it in again.
- **SplitNet picks the wrong adapter as the phone (or the Wi-Fi):** set `cellular_interface` (or
  `wifi_interface`) in the settings to the right BSD name from `networksetup -listallhardwareports`,
  then `splitnet restart`. `"auto"` goes back to finding it by itself.
- **The phone has no internet while plugged in** (or `status` says *Internet Sharing shares this
  Mac's connection to the phone*): run `splitnet fix-tether`.
- **The icon turns yellow and status says the phone *is connected, but its mobile data isn't getting
  through*:** the phone itself has lost its data (signal, or the plan's daily limit): open a page on
  the phone to check. Restarting SplitNet won't bring it back; turning Airplane mode on and off on
  the phone usually does. Steam waits for it, and SplitNet picks the phone up again when its data
  returns.
- **Status shows the phone's network and its last day.** *Phone Network* is 5G or LTE and the signal,
  as the iPhone advertises them for Instant Hotspot (Bluetooth on, same Apple Account). *Phone Link*
  lists each time Steam couldn't use the phone, why, and the network the phone was on. If the drops
  come on 5G, set *Settings → Mobile Service → Mobile Data Options → Voice & Data → 5G On* (not
  *5G Auto*) on the phone: it stays on 5G instead of switching to LTE and back.
- **Phone stuck on 5G:** if the phone says it's on 5G but its data hasn't got through for 2 minutes,
  SplitNet turns its network service (*iPhone USB*) off and on, at most every 10 minutes, and logs it.
  If the phone is on LTE or its network isn't known, it's left alone: toggle Airplane Mode on the phone.

### Steam and games

- **Steam or a game store won't connect:** they only use the phone, by design. Check that the phone
  is plugged in with Personal Hotspot (or USB tethering) on, and that `status` shows its data getting
  through. ***Steam blocked/unreachable even on Cellular*** means the phone's own network can't reach
  Steam either: try opening the Steam store on the phone.
- **A download stalls after the phone drops:** it should carry on by itself once the phone's data is
  back (SplitNet closes the dead connections, and any big download idle for 30 seconds). If it
  doesn't within a minute, pause and resume it in Steam.
- **Steam only on 5G:** turn on *Steam Only on 5G* in the menu bar (or `splitnet steam-5g-only on`)
  and Steam and games use the phone only while it says it's on 5G. On LTE they wait, offline, and
  come back by themselves within about 15 seconds of 5G returning; blocked sites and game engines use
  Proton or the Wi-Fi meanwhile. It needs the same Bluetooth report as *Phone Network*: with no report
  for 15 minutes, Steam isn't held back.
- **Steam downloads are slow on a good phone link:** Steam can hand out download servers far away,
  even for the nearest *Download Region*, and every extra 100 ms of round trip slows each download.
  The server names in Steam's `logs/content_log.txt` carry airport codes (`hkg`, `sgp`, `bom`...);
  if they're far from you, try a neighbouring region in *Steam → Settings → Downloads → Download Region*.
- **Steam pages (store, Community) are slow while a game downloads:** both share the phone. Set a
  limit in *Steam → Settings → Downloads → Limit bandwidth to* to leave room.
- **A game or launcher isn't on the phone:** check with `splitnet watch` while it runs. If it shows
  as WIFI, add it with `splitnet add-app /Applications/Game.app` (or its process name) and
  `splitnet restart`.

### Menu bar app

- **It shows old labels after an update:** quit it and open it again.
- **It doesn't open at login:** run `./install.sh` again, which rewrites its login item, or open
  `~/Applications/SplitNet.app` by hand.
- **It's missing from the menu bar** on a crowded screen: macOS hides icons that don't fit beside the
  notch. Quit some other menu bar apps, or use the `splitnet` commands.

### Reporting a problem

Include the output of `splitnet status`, and the lines from `/var/db/splitnet/events.log` (and
`splitnet.log`) around the time it went wrong. Look through them first: they contain the names of
sites you visited, and your Wi-Fi's and phone's IP addresses.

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
| Turn it off | **Stop** in the tray, or `.\splitnet.ps1 stop` (Administrator PowerShell) | **Stop** in the tray, or `splitnet stop` (`sudo systemctl stop splitnet`) |

Both build their sing-box config from `shared/config.template.json` and switch routes live through
sing-box's local API, so plugging the phone in or out, or connecting Proton, switches within a few
seconds without dropping other connections. Neither learns blocked sites yet: add them with
`add-domain`.

Setup, commands and notes: [windows/README.md](windows/README.md) and
[linux/README.md](linux/README.md).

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
