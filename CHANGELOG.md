# Changelog

This file starts at 1.3.0. The menu bar app said 1.2.0 until now; earlier changes are in the Git history.

## 1.3.0 (24 December 2026)

These changes are in the Mac version. Windows and Linux are unchanged.

### New: NIKKE in an Android emulator
- SplitNet knows NIKKE by its server names, because the emulator runs every Android app as one process.
- Sign-in and play follow everyday traffic. With everyday traffic on Wi-Fi, they move to Proton, WARP or the
  phone on a network that keeps blocking them.
- Downloads use the phone. Without it the game can still start, and a bigger download waits for the phone.
- A download that had moved 30 MB or more over the phone also waits when the phone goes.

### Know this before relying on it
- Without the phone, the start of a NIKKE download follows the sign-in's way. That can be the Wi-Fi.
- The 30 MB limit is soft. More can get out before the hold takes. Another 30 MB is allowed once the game has
  stopped trying for three minutes. Less than 30 MB in 10 minutes is never held.
- Only downloads from `cloud.nikke-kr.com` are held this way.

### Fixed
- SplitNet's own restarts (a new phone adapter, a changed Wi-Fi address, DNS that stopped working) stopped it
  first. Nothing was routed for up to about 20 seconds, and Steam and games reconnecting then could go out over
  the Wi-Fi. The old one now keeps routing until the new one is ready.
- If such a restart fails its checks, the old one stays and SplitNet tries again later. If the new one fails
  only the last check, after it has taken over, it is kept instead of rolled back.
- If a new SplitNet does not cure broken DNS, it waits 15 minutes before replacing itself again.
- Stopping SplitNet while it was restarting itself could be undone by that restart.
- Learning which servers a game uses ignored a changed `clash_api_port`.

### Less background work
- SplitNet asks whether Proton is running only when there is a tunnel that could be Proton's.

### README
- Everyday traffic uses Proton, then WARP, by default. Parts of the README said Wi-Fi.
- Game downloads wait without the phone. They never fall back to WARP.
- Added `splitnet update` and `splitnet version` to the command list.

### Updating
Run `./cli/splitnet update` from the checkout. It asks for your password to replace the root helper, and
restarts SplitNet if it is running, so open connections reconnect once. Do it when no game or download is
running.
