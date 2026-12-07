# SplitNet for Windows

The same routes as the Mac version, from the same lists:

- Steam and the other game stores and launchers go over the phone, and only the phone. Without it
  they wait, offline. They never use the Wi-Fi or Proton.
- Sites and apps the Wi-Fi blocks, and game engines, go through Proton VPN while it's connected,
  then the phone, then the Wi-Fi.
- Everything else stays on the Wi-Fi (or Ethernet).

A tray icon shows the state at a glance and has the quick picks. It doesn't learn blocked sites yet:
add them with `add-domain` (see below).

> Status: tested with PowerShell 7 and stubbed network cmdlets (`make test-windows`), and the tray
> is built and checked against the Linux tray. Neither has run on a Windows PC yet. Please report
> problems.

## Setup

Needs Windows 10 or 11. Windows PowerShell 5.1 and .NET Framework 4.8 are built in.

1. Download `sing-box-<version>-windows-amd64.zip` (1.14 or newer) from
   [sing-box releases](https://github.com/SagerNet/sing-box/releases), and put `sing-box.exe` in this
   folder.
2. Build the tray app with the [.NET SDK](https://dotnet.microsoft.com/download) (on Windows, or on a
   Mac or Linux machine with `make windows-tray`, then copy it over):

   ```powershell
   dotnet build tray -c Release      # -> tray\bin\Release\net48\SplitNetTray.exe
   ```

   You can skip this and use only the commands.
3. Connect the phone:
   - **iPhone over USB:** install the **Apple Devices** app (or iTunes) for the driver, turn on
     Personal Hotspot, then plug the phone in and trust the PC.
   - **Android over USB:** turn on USB tethering. Windows has the driver built in.
   - **Either phone over Bluetooth:** pair it, then choose *Join a Personal Area Network* →
     *Connect using* → *Access point*.
   - **The phone's hotspot as the PC's Wi-Fi:** this works too. With no other network to split from,
     Steam uses the Wi-Fi, because it *is* the phone.
4. Open **PowerShell as Administrator** in this folder, and run:

   ```powershell
   Set-ExecutionPolicy -Scope Process Bypass
   .\splitnet.ps1 install                    # copies everything to C:\Program Files\SplitNet
   .\splitnet.ps1 set nextdns abc123         # optional: your NextDNS profile ID (Cloudflare DNS without one)
   Start-ScheduledTask 'SplitNet Tray'       # open the tray icon now; from now on it opens at sign-in
   ```

Press **Start SplitNet** in the tray. Like the Mac version, SplitNet stays off after a restart until
you press Start, so a reboot always leaves you on the normal Windows routes.

## Tray icon

Left- or right-click it:

- **The state:** where Steam and games, blocked sites and everyday traffic are going right now, and
  each link's adapter and live speed.
- **Start / Stop SplitNet** and **Restart**.
- **Everyday traffic:** Wi-Fi, Proton VPN (while it's connected), or the phone.
- **Blocked sites & engines:** Proton VPN first, then the phone; or the phone only.
- **Phone adapter** and **Wi-Fi adapter:** *Automatic*, or pick one when SplitNet guesses wrong.
- **Wi-Fi is the phone's hotspot:** *Detect*, *Yes* or *No*.
- **Status…**, **Open Log**, **Edit Settings File**, **Show This Icon at Sign-in**.

The icon is green while it's running, blue while Steam waits for the phone, amber when something
needs a look (such as the phone's mobile data not getting through), and grey when it's off. A
notification tells you when Steam's route changes.

The tray runs as administrator, like the commands it runs. The sign-in task opens it without a
prompt.

## Commands

From an Administrator PowerShell, in `C:\Program Files\SplitNet` (or this folder):

| Command | What it does |
|---|---|
| `.\splitnet.ps1 start` / `stop` / `restart` | Turn SplitNet on (it then follows the phone and Proton by itself) or off |
| `.\splitnet.ps1 status` | Which adapters it uses, and where Steam, blocked sites and everyday traffic go (`-Json` for scripts) |
| `.\splitnet.ps1 links` | Every adapter and what SplitNet makes of it |
| `.\splitnet.ps1 set general wifi\|proton\|phone` | Everyday traffic |
| `.\splitnet.ps1 set proton auto\|off` | Blocked sites and engines: Proton first, or the phone only |
| `.\splitnet.ps1 set phone "Ethernet 4"` / `set wifi "WLAN"` | Pick an adapter by its name in `links` (`auto` to go back) |
| `.\splitnet.ps1 set hotspot auto\|yes\|no` | Whether the Wi-Fi is the phone's own hotspot |
| `.\splitnet.ps1 add-domain example.com` / `remove-domain` | Send a site (and its subdomains) over the phone, with Steam |
| `.\splitnet.ps1 add-app MyGame.exe` / `remove-app` | Send an app over the phone, with Steam |
| `.\splitnet.ps1 keep-on-wifi example.com` (`-Undo`) | Always keep a site on the Wi-Fi |
| `.\splitnet.ps1 refresh-rules` | Download the category lists now (they refresh every 3 days anyway) |
| `.\splitnet.ps1 install` / `uninstall` | Install to Program Files with the sign-in task, or remove both |

Settings changed with `set` and the lists take effect within 3 seconds while SplitNet runs.
Settings, logs and the generated config live in `C:\ProgramData\SplitNet`. Only administrators can
change them.

## Notes

- **Proton VPN:** use WireGuard. If Proton's *kill switch* or *split tunneling* is on, it may block
  traffic that SplitNet sends over the Wi-Fi or the phone. Turn those off while SplitNet is on.
- **Plugging the phone in or out, or connecting Proton,** switches routes live, without dropping
  your other connections. A phone that comes back as a different adapter (USB, then Bluetooth)
  restarts sing-box, which drops open connections once.
- **The phone's mobile data stops** (no signal, or the plan's limit) while it's plugged in: two
  failed checks about 15 seconds apart are counted as a stop. A phone busy with a Steam download is
  not counted as failing. The tray turns amber, blocked sites move to Proton or the Wi-Fi, and Steam
  waits on the phone.
- **The lists** come from `shared\config.template.json`, which is generated from the Mac's lists
  with `make rules`. To add a site for good, add it in `cli/splitnet` and run `make rules`; for just
  this PC, use `add-domain`.
