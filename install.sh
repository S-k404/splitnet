#!/usr/bin/env bash
# Builds and installs SplitNet for the current user (macOS).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DEST="$HOME/Applications/SplitNet.app"
BIN_DEST="$HOME/.local/bin/splitnet"
LIBEXEC_DEST="$HOME/.local/libexec/splitnet-dns"
CFG_DIR="$HOME/.config/sing-box"
LABEL="local.splitnet.menubar"
LAUNCH_AGENT="$HOME/Library/LaunchAgents/$LABEL.plist"

if [[ "$(uname)" != "Darwin" ]]; then
  echo "This installer is for macOS. On Windows, see windows/README.md." >&2
  exit 1
fi
if ! command -v sing-box >/dev/null 2>&1 && [[ ! -x /opt/homebrew/bin/sing-box ]]; then
  echo "Missing sing-box. Install it with: brew install sing-box" >&2
  exit 1
fi

SDK_DEV="${DEVELOPER_DIR:-}"
if [[ -z "$SDK_DEV" && -d /Applications/Xcode.app/Contents/Developer ]]; then
  SDK_DEV="/Applications/Xcode.app/Contents/Developer"   # the Command Line Tools lack the SwiftUI macro plugin
fi
run_swiftc() {
  if [[ -n "$SDK_DEV" ]]; then DEVELOPER_DIR="$SDK_DEV" xcrun swiftc "$@"; else swiftc "$@"; fi
}

mkdir -p "$HOME/.local/bin" "$HOME/.local/libexec" "$HOME/Applications" "$CFG_DIR" "$HOME/Library/LaunchAgents"

echo "[1/5] CLI -> $BIN_DEST"
cp "$ROOT_DIR/cli/splitnet" "$BIN_DEST"
chmod 755 "$BIN_DEST"

echo "[2/5] DNS keeper -> $LIBEXEC_DEST"
run_swiftc -O -framework Foundation -framework SystemConfiguration \
  "$ROOT_DIR/dns-keeper/SplitNetDNS.swift" -o "$LIBEXEC_DEST.new"
mv "$LIBEXEC_DEST.new" "$LIBEXEC_DEST"
chmod 755 "$LIBEXEC_DEST"
codesign --force --sign - "$LIBEXEC_DEST"

echo "[3/5] Menu bar app -> $APP_DEST"
mkdir -p "$APP_DEST/Contents/MacOS" "$APP_DEST/Contents/Resources"
cp "$ROOT_DIR/menubar/Info.plist" "$APP_DEST/Contents/Info.plist"
cp "$ROOT_DIR/menubar/AppIcon.icns" "$APP_DEST/Contents/Resources/AppIcon.icns"
run_swiftc -O -framework Cocoa -framework SwiftUI -framework UniformTypeIdentifiers \
  "$ROOT_DIR/menubar/SplitNetApp.swift" -o "$APP_DEST/Contents/MacOS/SplitNet.new"
mv "$APP_DEST/Contents/MacOS/SplitNet.new" "$APP_DEST/Contents/MacOS/SplitNet"
chmod 755 "$APP_DEST/Contents/MacOS/SplitNet"
codesign --force --deep --sign - --identifier "$LABEL" "$APP_DEST"

echo "[4/5] Settings"
if [[ ! -f "$CFG_DIR/custom-apps.json" ]]; then
  cp "$ROOT_DIR/config/custom-apps.example.json" "$CFG_DIR/custom-apps.json"
  echo "      Created $CFG_DIR/custom-apps.json. Put your NextDNS profile ID in \"nextdns_id\"."
fi
"$BIN_DEST" sync

echo "[5/5] Login item (menu bar only; SplitNet itself starts when you press Start)"
# Older builds used a different label; remove that login item so the app doesn't open twice.
for old in "$HOME"/Library/LaunchAgents/com.*.splitnet.menubar.plist; do
  [[ -e "$old" && "$old" != "$LAUNCH_AGENT" ]] || continue
  launchctl bootout "gui/$(id -u)" "$old" 2>/dev/null || true
  rm -f "$old"
done
cat > "$LAUNCH_AGENT" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$APP_DEST/Contents/MacOS/SplitNet</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>ProcessType</key>
    <string>Interactive</string>
</dict>
</plist>
PLIST
plutil -lint "$LAUNCH_AGENT" >/dev/null

echo ""
echo "Done. Next:"
echo "  1. One-time, so Start/Stop never asks for a password:  sudo \"$BIN_DEST\" install-helper"
echo "  2. Open the menu bar app:                               open \"$APP_DEST\""
echo "  3. Check everything:                                    splitnet status"
