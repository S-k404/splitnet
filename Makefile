SHELL := /bin/zsh
BUILD_DIR := build
SWIFTC := $(shell [ -d /Applications/Xcode.app/Contents/Developer ] && echo "DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer xcrun swiftc" || echo "swiftc")
PY := $(shell [ -x .venv/bin/python ] && echo .venv/bin/python || echo /opt/homebrew/bin/python3)

.PHONY: all build check test test-windows test-linux windows-tray install clean rules

all: check test build

build: $(BUILD_DIR)/splitnet-dns $(BUILD_DIR)/SplitNet.app

$(BUILD_DIR)/splitnet-dns: dns-keeper/SplitNetDNS.swift
	@mkdir -p $(BUILD_DIR)
	$(SWIFTC) -O -framework Foundation -framework SystemConfiguration $< -o $@
	codesign --force --sign - $@

$(BUILD_DIR)/SplitNet.app: menubar/SplitNetApp.swift menubar/Info.plist menubar/AppIcon.icns
	@mkdir -p $@/Contents/MacOS $@/Contents/Resources
	cp menubar/Info.plist $@/Contents/Info.plist
	cp menubar/AppIcon.icns $@/Contents/Resources/AppIcon.icns
	$(SWIFTC) -O -framework Cocoa -framework SwiftUI -framework UniformTypeIdentifiers menubar/SplitNetApp.swift -o $@/Contents/MacOS/SplitNet
	codesign --force --deep --sign - --identifier local.splitnet.menubar $@

# Static checks. The CLI must also parse under macOS's own /usr/bin/python3 (the root helper may run on it).
check:
	$(PY) -c 'import ast; ast.parse(open("cli/splitnet").read())'
	/usr/bin/python3 -c 'import ast; ast.parse(open("cli/splitnet").read())'
	plutil -lint menubar/Info.plist
	$(PY) -c 'import json; json.load(open("config/custom-apps.example.json")); json.load(open("shared/rules.json"))'
	$(PY) cli/splitnet export-rules | diff -q - shared/rules.json >/dev/null || (echo "shared/rules.json is stale: run 'make rules'" && exit 1)
	$(PY) cli/splitnet export-template | diff -q - shared/config.template.json >/dev/null || (echo "shared/config.template.json is stale: run 'make rules'" && exit 1)
	$(PY) -c 'import ast; ast.parse(open("linux/splitnet").read()); ast.parse(open("linux/splitnet-tray").read())'
	bash -n linux/install.sh

test:
	$(PY) -m unittest discover -s tests -v

# windows/splitnet.ps1 under PowerShell 7 (pwsh, or Docker), then compared with the Linux core.
test-windows:
	mkdir -p $(BUILD_DIR)/ps-out
	tests/windows/run-ps-tests.sh $(CURDIR)/$(BUILD_DIR)/ps-out
	SPLITNET_PS_OUT=$(CURDIR)/$(BUILD_DIR)/ps-out $(PY) -m unittest tests.test_portable -v
	$(PY) tests/windows/tray_cases.py > $(BUILD_DIR)/tray-cases.json
	dotnet run --project tests/windows/tray-model -c Release -- $(BUILD_DIR)/tray-cases.json
	dotnet build windows/tray -c Release -nologo

# The Windows tray app (needs the .NET SDK; builds on macOS and Linux too).
windows-tray:
	dotnet build windows/tray -c Release -nologo
	@echo "-> windows/tray/bin/Release/net48/SplitNetTray.exe"

# The Linux daemon routing real traffic, the tray in a virtual display, and the installer (Docker).
test-linux:
	tests/linux/run-e2e.sh
	docker build -q -t splitnet-tray-test -f tests/linux/Dockerfile.tray tests/linux >/dev/null
	docker run --rm -v "$(CURDIR):/src:ro" splitnet-tray-test bash /src/tests/linux/tray-test.sh

rules:
	$(PY) cli/splitnet export-rules > shared/rules.json
	$(PY) cli/splitnet export-template > shared/config.template.json

install:
	./install.sh

clean:
	rm -rf $(BUILD_DIR)
