# SplitNet for Linux

The same routes as the Mac version, from the same lists:

- Steam and the other game stores and launchers (and Proton/Wine games run from Steam) go over the
  phone, and only the phone. Without it they wait, offline. They never use the Wi-Fi or Proton VPN.
- Sites and apps the Wi-Fi blocks, and game engines, go through Proton VPN while it's connected,
  then the phone, then the Wi-Fi.
- Everything else stays on the Wi-Fi (or Ethernet).

A root service (`splitnet run`, under systemd) does the routing, and a tray icon shows the state and
has the quick picks. It doesn't learn blocked sites yet: add them with `splitnet add-domain`.

> Status: tested end to end in Docker (`make test-linux`). Network namespaces stand in for the
> Wi-Fi, the phone and Proton, the tray runs in a virtual display, and the installer is run as root
> for a normal user. It hasn't been tried with a real phone yet. Please report problems.

## Setup

Needs Python 3.8 or newer, [sing-box](https://sing-box.sagernet.org/installation/package-manager/)
1.14 or newer, and systemd (without it, run `sudo splitnet run` yourself). For the tray icon you
also need GTK 3 and the AppIndicator library:

| Distribution | Tray packages |
|---|---|
| Debian, Ubuntu, Mint, Pop!_OS | `sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1` |
| Fedora | `sudo dnf install python3-gobject gtk3 libayatana-appindicator-gtk3` |
| Arch | `sudo pacman -S python-gobject gtk3 libayatana-appindicator` |

On GNOME, the icon also needs the *AppIndicator and KStatusNotifierItem Support* extension (Ubuntu
has it already). KDE, Xfce, Cinnamon, MATE and others show it as they are.

```bash
sudo linux/install.sh        # the commands, the service, the tray icon, and your account in the splitnet group
```

Log out and back in once, so your account's new `splitnet` group takes effect. Then press **Start
SplitNet** in the tray, or run `splitnet start`. Members of the `splitnet` group can start and stop
the service and change the quick settings without a password (through a polkit rule for this one
service). Like the Mac version, SplitNet stays off after a reboot until you start it;
`sudo systemctl enable splitnet` starts it at boot instead.

Connect the phone:

- **iPhone over USB:** turn on Personal Hotspot, plug the phone in and trust the computer. The
  kernel's `ipheth` driver and `usbmuxd` (most desktops install it) do the rest.
- **Android over USB:** turn on USB tethering. It shows up as `usb0` or `enx…` (`rndis_host` or
  `cdc_ncm`). An NCM adapter counts as the phone only when its USB maker is a phone maker, so a
  plain USB Ethernet dongle is never taken for the phone.
- **Either phone over Bluetooth:** connect to its network from NetworkManager or Blueman (`bnep0`).
- **The phone's hotspot as the computer's Wi-Fi:** this works too. SplitNet spots it by the iPhone
  hotspot's router address, or by NetworkManager marking the network metered (Android hotspots say
  so). Steam then uses the Wi-Fi, because it *is* the phone.

## Tray icon

- **The state:** where Steam and games, blocked sites and everyday traffic are going right now, and
  each link's adapter and live speed.
- **Start / Stop SplitNet** and **Restart**.
- **Everyday traffic:** Wi-Fi, Proton VPN (while it's connected), or the phone.
- **Blocked sites & engines:** Proton VPN first, then the phone; or the phone only.
- **Phone adapter** and **Wi-Fi adapter:** *Automatic*, or pick one when SplitNet guesses wrong.
- **Wi-Fi is the phone's hotspot:** *Detect*, *Yes* or *No*.
- **Status…**, **Open Log**, **Edit Settings File**, **Show This Icon at Login**.

The icon is green while it's running, blue while Steam waits for the phone, amber when something
needs a look (such as the phone's mobile data not getting through), and grey when it's off. A
notification tells you when Steam's route changes.

## Commands

| Command | What it does |
|---|---|
| `splitnet start` / `stop` / `restart` | Turn SplitNet on (it then follows the phone and Proton by itself) or off |
| `splitnet status` | Which adapters it uses, and where Steam, blocked sites and everyday traffic go (`--json` for scripts) |
| `splitnet links` | Every adapter and what SplitNet makes of it (`--all` adds virtual ones) |
| `splitnet set general wifi\|proton\|phone` | Everyday traffic |
| `splitnet set proton auto\|off` | Blocked sites and engines: Proton first, or the phone only |
| `splitnet set phone usb0` / `set wifi wlp2s0` | Pick an adapter (`auto` to go back) |
| `splitnet set hotspot auto\|yes\|no` | Whether the Wi-Fi is the phone's own hotspot |
| `splitnet set nextdns abc123` | Your NextDNS profile ID (Cloudflare DNS without one) |
| `splitnet add-domain example.com` / `remove-domain` | Send a site (and its subdomains) over the phone, with Steam |
| `splitnet add-app mygame` / `remove-app` | Send an app (by process name) over the phone, with Steam |
| `splitnet keep-on-wifi example.com` (`--undo`) | Always keep a site on the Wi-Fi |
| `splitnet refresh-rules` | Download the category lists now (they refresh every 3 days anyway) |

Settings changed with `set` and the lists take effect within 3 seconds while SplitNet runs.

| Path | What |
|---|---|
| `/etc/splitnet/settings.json` | Settings (root and the `splitnet` group can write them) |
| `/run/splitnet/state.json` | What the service is doing right now, for the tray and `status` |
| `/var/lib/splitnet/` | The generated sing-box config, its log, `events.log` and the category lists |

## Notes

- **Proton VPN:** use WireGuard. Its adapter is found by name (`proton…`) or by Proton's WireGuard
  address. If Proton's *kill switch* is on, it may block traffic that SplitNet sends over the Wi-Fi or
  the phone. Turn it off while SplitNet is on.
- **Plugging the phone in or out, or connecting Proton,** switches routes live, without dropping
  your other connections. A phone that comes back as a different adapter restarts sing-box, which
  drops open connections once.
- **The phone's mobile data stops** while it's plugged in: two failed checks about 15 seconds apart
  are counted as a stop. A phone busy with a Steam download is not counted as failing. The tray turns
  amber, blocked sites move to Proton or the Wi-Fi, and Steam waits on the phone.
- **Steam from Flatpak or Snap** is matched by its install path as well as its process names.
- **Uninstalling:** `sudo linux/install.sh --uninstall`. This keeps your settings in `/etc/splitnet`.
