# SplitNet for Windows

The same routing as the Mac version:

- Steam goes over the phone.
- Blocked categories go over the phone, or through Proton VPN when it's connected.
- Everything else stays on Wi-Fi.

There's no menu bar app and no automatic learning of blocked sites yet. Add a site to the lists
instead (see below).

> Status: the config this script produces passes `sing-box check` in the test suite, but the script
> itself hasn't been run on a Windows machine yet. Please report problems.

## Setup

1. Download `sing-box-<version>-windows-amd64.zip` from
   [sing-box releases](https://github.com/SagerNet/sing-box/releases) (1.12 or newer). Put
   `sing-box.exe` in this folder.
2. Connect the phone:
   - **iPhone over USB:** install the **Apple Devices** app (or iTunes) for the driver, turn on Personal
     Hotspot, then plug in and trust the PC.
   - **Android over USB:** turn on USB tethering. Windows has the driver built in.
   - **Either phone over Bluetooth:** pair it, then *Join a Personal Area Network* → *Connect using → Access point*.
3. Open **PowerShell as Administrator** in this folder:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\splitnet.ps1 start -NextDnsId abc123   # your NextDNS profile ID; leave it out to use Cloudflare DNS
.\splitnet.ps1 status
```

Settings you pass (`-NextDnsId`, `-WifiAdapter`, `-PhoneAdapter`) are remembered in
`C:\ProgramData\SplitNet\settings.json`.

## Commands

| Command | What it does |
|---|---|
| `.\splitnet.ps1 start` | Turn routing on for the links connected right now |
| `.\splitnet.ps1 watch` | Turn routing on and keep it up to date as you plug the phone in or out or toggle Proton (leave the window open) |
| `.\splitnet.ps1 stop` | Turn routing off; Windows uses its normal routes again |
| `.\splitnet.ps1 status` | Which adapters were found and where Steam and blocked sites go |
| `.\splitnet.ps1 config` | Write the config without starting it |

If an adapter isn't found, list them with `Get-NetAdapter` and pass the name:
`.\splitnet.ps1 start -WifiAdapter "WLAN" -PhoneAdapter "Ethernet 4"`.

To run `watch` at sign-in, add a Task Scheduler task:

- *Run with highest privileges*.
- Program `powershell.exe`.
- Arguments `-ExecutionPolicy Bypass -File "C:\path\to\splitnet.ps1" watch`.

## Notes

- **Proton VPN:** use WireGuard. If Proton's *kill switch* or *Split tunneling* is on, it may block
  traffic that SplitNet sends over Wi-Fi or the phone. Turn those off when SplitNet is on.
- On Windows, a change of links restarts sing-box, which takes about two seconds. The Mac version
  switches without a restart.
- The lists come from `config.template.json`, which is generated on a Mac with
  `make rules` from the same lists the Mac uses. To add a site, add it to `CATEGORY_DOMAINS` in
  `cli/splitnet` and run `make rules`. Or edit the `curated` rule set in `config.template.json` directly.
