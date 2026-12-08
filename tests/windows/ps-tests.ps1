<#
  windows/splitnet.ps1 without Windows: the networking cmdlets are stubbed, then the script's own
  functions are loaded and checked. Runs under PowerShell 7 (tests/windows/run-ps-tests.sh runs it in
  Docker). Writes plan.json and filled-*.json to -Out, which tests/test_portable.py compares with the
  Linux core, so both build the same routes and the same config.
#>
param([string]$Out = (Join-Path ([IO.Path]::GetTempPath()) 'splitnet-ps-out'))
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Script = Join-Path $Root 'windows/splitnet.ps1'
New-Item -ItemType Directory -Force -Path $Out | Out-Null
$work = Join-Path ([IO.Path]::GetTempPath()) "splitnet-ps-$PID"
New-Item -ItemType Directory -Force -Path $work | Out-Null
$env:SPLITNET_STATE = Join-Path $work 'state'
if (-not $env:ProgramData) { $env:ProgramData = Join-Path $work 'pd' }
if (-not $env:ProgramFiles) { $env:ProgramFiles = Join-Path $work 'pf' }

$script:Fails = 0
$script:Count = 0
function Check([string]$name, [bool]$ok, $detail = '') {
  $script:Count++
  if ($ok) { Write-Host "  ok    $name" } else { Write-Host "  FAIL  $name $detail"; $script:Fails++ }
}

# --- The script parses -------------------------------------------------------------------------
$tokens = $null; $errors = $null
[void][Management.Automation.Language.Parser]::ParseFile($Script, [ref]$tokens, [ref]$errors)
Check 'splitnet.ps1 parses' ($errors.Count -eq 0) ($errors | Out-String)

# --- Stubs for the Windows networking cmdlets ----------------------------------------------------
$global:FakeNet = @()
function global:Get-NetAdapter { param([string]$Name, $ErrorAction) $global:FakeNet | ForEach-Object {
    [pscustomobject]@{ Name = $_.Name; InterfaceDescription = $_.Desc; ifIndex = $_.Index; Status = $(if ($_.Up -eq $false) { 'Disconnected' } else { 'Up' })
      PhysicalMediaType = $_.Media; HardwareInterface = [bool]$_.Hw; InterfaceGuid = "{00000000-0000-0000-0000-00000000000$($_.Index)}" } } }
function global:Get-NetIPAddress { param($AddressFamily, $ErrorAction) $global:FakeNet | Where-Object { $_.IP } | ForEach-Object {
    [pscustomobject]@{ InterfaceIndex = $_.Index; IPAddress = $_.IP } } }
function global:Get-NetRoute { param($DestinationPrefix, $ErrorAction) $global:FakeNet | Where-Object { $_.Gw } | ForEach-Object {
    [pscustomobject]@{ InterfaceIndex = $_.Index; NextHop = $_.Gw; RouteMetric = $_.Index } } }
function global:Get-DnsClientServerAddress { param($InterfaceIndex, $AddressFamily, $ErrorAction)
  $a = $global:FakeNet | Where-Object { $_.Index -eq $InterfaceIndex }
  [pscustomobject]@{ ServerAddresses = @($a.Dns) } }

. $Script
function Test-Admin { $false }   # Windows-only API; here, never an administrator
Check 'dot-sourcing loads functions without running a command' ($null -ne (Get-Command Get-Plan -ErrorAction SilentlyContinue))

# --- Adapter kinds -----------------------------------------------------------------------------
$kinds = @(
  @{ Name = 'Ethernet 2'; Desc = 'Apple Mobile Device Ethernet'; Media = '802.3'; Hw = $true; Want = 'phone|iPhone (USB)' },
  @{ Name = 'Ethernet 3'; Desc = 'Remote NDIS based Internet Sharing Device'; Media = '802.3'; Hw = $true; Want = 'phone|Android (USB)' },
  @{ Name = 'Ethernet 4'; Desc = 'UsbNcm Host Device'; Media = '802.3'; Hw = $true; Want = 'phone|Phone (USB)' },
  @{ Name = 'Bluetooth Network Connection'; Desc = 'Bluetooth Device (Personal Area Network)'; Media = 'BlueTooth'; Hw = $true; Want = 'phone|Phone (Bluetooth)' },
  @{ Name = 'Wi-Fi'; Desc = 'Intel(R) Wi-Fi 6 AX201 160MHz'; Media = 'Native 802.11'; Hw = $true; Want = 'wifi|Wi-Fi' },
  @{ Name = 'Ethernet'; Desc = 'Realtek PCIe GbE Family Controller'; Media = '802.3'; Hw = $true; Want = 'ethernet|Ethernet' },
  @{ Name = 'ProtonVPN'; Desc = 'WireGuard Tunnel'; Media = 'Unspecified'; Hw = $false; Want = 'proton|Proton VPN' },
  @{ Name = 'vEthernet (WSL)'; Desc = 'Hyper-V Virtual Ethernet Adapter'; Media = '802.3'; Hw = $false; Want = 'virtual|Virtual' },
  @{ Name = 'SplitNet'; Desc = 'sing-box'; Media = 'Unspecified'; Hw = $false; Want = 'skip|' }
)
foreach ($k in $kinds) {
  $kind, $label = Get-AdapterKind ([pscustomobject]@{ Name = $k.Name; InterfaceDescription = $k.Desc; PhysicalMediaType = $k.Media; HardwareInterface = $k.Hw })
  Check "kind: $($k.Desc)" ("$kind|$label" -eq $k.Want) "got $kind|$label"
}

# --- Picking the links -------------------------------------------------------------------------
function Links($net, $settings = @{}) {
  $global:FakeNet = $net
  $s = Get-CleanSettings $settings
  return Select-Links $s @(Get-Adapters)
}
$wifi = @{ Name = 'Wi-Fi'; Desc = 'Intel Wi-Fi'; Media = 'Native 802.11'; Hw = $true; Index = 4; IP = '192.168.1.20'; Gw = '192.168.1.1'; Dns = '192.168.1.1' }
$eth = @{ Name = 'Ethernet'; Desc = 'Realtek PCIe GbE'; Media = '802.3'; Hw = $true; Index = 3; IP = '10.0.0.5'; Gw = '10.0.0.1' }
$iphone = @{ Name = 'Ethernet 2'; Desc = 'Apple Mobile Device Ethernet'; Media = '802.3'; Hw = $true; Index = 7; IP = '172.20.10.2'; Gw = '172.20.10.1' }
$android = @{ Name = 'Ethernet 5'; Desc = 'Remote NDIS based Internet Sharing Device #2'; Media = '802.3'; Hw = $true; Index = 8; IP = '192.168.42.129'; Gw = '192.168.42.1' }
$bt = @{ Name = 'Bluetooth Network Connection'; Desc = 'Bluetooth Device (Personal Area Network)'; Media = 'BlueTooth'; Hw = $true; Index = 9; IP = '172.20.10.3'; Gw = '172.20.10.1' }
$proton = @{ Name = 'ProtonVPN'; Desc = 'WireGuard Tunnel'; Media = 'Unspecified'; Hw = $false; Index = 12; IP = '10.2.0.2' }
$wsl = @{ Name = 'vEthernet (WSL)'; Desc = 'Hyper-V Virtual Ethernet Adapter'; Media = '802.3'; Hw = $false; Index = 20; IP = '172.29.0.1' }
$hotspotWifi = @{ Name = 'Wi-Fi'; Desc = 'Intel Wi-Fi'; Media = 'Native 802.11'; Hw = $true; Index = 4; IP = '172.20.10.4'; Gw = '172.20.10.1' }

$l = Links @($wifi, $iphone, $proton, $wsl)
Check 'Wi-Fi + iPhone USB + Proton' ($l.wifi.name -eq 'Wi-Fi' -and $l.phone.name -eq 'Ethernet 2' -and $l.proton.name -eq 'ProtonVPN' -and -not $l.wifi_phone)
$l = Links @($eth, $android)
Check 'Ethernet + Android USB' ($l.wifi.name -eq 'Ethernet' -and $l.phone.label -eq 'Android (USB)' -and $null -eq $l.proton)
$l = Links @($wifi, $eth)
Check 'Wi-Fi is preferred over Ethernet' ($l.wifi.name -eq 'Wi-Fi')
$l = Links @($wifi, $bt, $android)
Check 'USB phone is preferred over Bluetooth' ($l.phone.name -eq 'Ethernet 5')
$l = Links @($wifi, $bt)
Check 'Bluetooth phone' ($l.phone.label -eq 'Phone (Bluetooth)')
$l = Links @($hotspotWifi)
Check 'iPhone hotspot Wi-Fi is spotted by its router address' ($l.wifi_phone -and $null -eq $l.phone)
$l = Links @($hotspotWifi) @{ wifi_is_phone = 'no' }
Check 'hotspot=no overrides it' (-not $l.wifi_phone)
$l = Links @($wifi) @{ wifi_is_phone = 'yes' }
Check 'hotspot=yes marks any Wi-Fi' ($l.wifi_phone)
$l = Links @($wifi, $iphone, $proton) @{ proton = 'off' }
Check 'proton=off ignores Proton' ($null -eq $l.proton)
$l = Links @($wifi, $wsl) @{ phone_iface = 'vEthernet (WSL)' }
Check 'a picked phone adapter plays the phone' ($l.phone.name -eq 'vEthernet (WSL)' -and $l.phone.label -eq 'Phone (picked)')
$l = Links @($wifi, $iphone) @{ phone_iface = 'Missing 9' }
Check 'a picked phone that is absent means no phone' ($null -eq $l.phone)
$l = Links @($eth, $wifi) @{ wifi_iface = 'Ethernet' }
Check 'a picked Wi-Fi adapter' ($l.wifi.name -eq 'Ethernet')
$disc = $iphone.Clone(); $disc.Up = $false
$l = Links @($wifi, $disc)
Check 'a disconnected phone is not used' ($null -eq $l.phone)
$global:FakeNet = @($wifi)
Check 'link DNS comes from the adapter' ((Get-LinkDns (@(Get-Adapters) | Select-Object -First 1)) -eq '192.168.1.1')

# --- Routes: every combination, and Steam never leaks -------------------------------------------
$matrix = @()
$leak = @()
foreach ($phoneOk in $false, $true) { foreach ($wifiPhone in $false, $true) { foreach ($protonUp in $false, $true) {
      foreach ($general in 'wifi', 'proton', 'phone') {
        $sel = Get-Plan $phoneOk $wifiPhone $protonUp $general
        $matrix += [ordered]@{ phone_ok = $phoneOk; wifi_phone = $wifiPhone; proton_up = $protonUp; general = $general; plan = $sel }
        if ($sel['steam-via'] -eq 'proton-out' -or ($sel['steam-via'] -eq 'wifi-out' -and -not (-not $phoneOk -and $wifiPhone))) { $leak += "$phoneOk/$wifiPhone/$protonUp/$general" }
      } } } }
Check 'Steam is never on the Wi-Fi or Proton (unless the Wi-Fi is the hotspot)' ($leak.Count -eq 0) ($leak -join ', ')
[IO.File]::WriteAllText((Join-Path $Out 'plan.json'), ($matrix | ConvertTo-Json -Depth 5))
$lbl = Get-RouteLabels (Get-Plan $false $false $true 'wifi') $false $false
Check 'without a phone, Steam waits offline' ($lbl.steam -like 'offline*' -and $lbl.blocked -eq 'Proton VPN')

# --- Settings ----------------------------------------------------------------------------------
$c = Get-CleanSettings @{ general = 'everything'; proton = 'off'; nextdns_id = '/abc123'; phone_iface = 'bad"name'; extra_domain_suffixes = @('.My-Game.test', 'bad domain', 5) }
Check 'settings are cleaned' ($c.general -eq 'wifi' -and $c.proton -eq 'off' -and $c.nextdns_id -eq 'abc123' -and $c.phone_iface -eq 'auto' -and ($c.extra_domain_suffixes -join ',') -eq 'my-game.test')
Set-QuickSetting 'everyday' 'phone' *> $null
Check 'set everyday phone' ((Get-Settings).general -eq 'phone')
$threw = $false; try { Set-QuickSetting 'general' 'everything' *> $null } catch { $threw = $true }
Check 'a bad value is refused' ($threw -and (Get-Settings).general -eq 'phone')
Set-QuickSetting 'hotspot' 'yes' *> $null
Set-QuickSetting 'phone' 'Ethernet 2' *> $null
$s = Get-Settings
Check 'hotspot and phone picks saved' ($s.wifi_is_phone -eq 'yes' -and $s.phone_iface -eq 'Ethernet 2')
Edit-List 'extra_domain_suffixes' 'my-game.test' $true $DomainRe *> $null
Check 'add-domain' ((Get-Settings).extra_domain_suffixes -contains 'my-game.test')
[IO.File]::WriteAllText($SettingsPath, '{"wifi_adapter": "Wi-Fi 2", "phone_adapter": "Ethernet 9"}')
$s = Get-Settings
Check 'the first Windows version''s settings still load' ($s.wifi_iface -eq 'Wi-Fi 2' -and $s.phone_iface -eq 'Ethernet 9')
Check 'settings file has no byte-order mark' ([IO.File]::ReadAllBytes($SettingsPath)[0] -ne 0xEF)

# --- Config from the shared template -----------------------------------------------------------
$template = Get-Content -Raw (Find-Template)
$settings = Get-CleanSettings @{ extra_domain_suffixes = @('my-game.test'); extra_process_names = @('MyGame.exe'); wifi_domain_suffixes = @('intranet.example') }
$values = [ordered]@{ '__TUN__' = 'SplitNet'; '__WIFI__' = 'Wi-Fi'; '__CELL__' = 'Ethernet 2'; '__PROTON__' = 'ProtonVPN'; '__WIFI_DNS__' = '192.168.1.1'
  '__DOH_HOST__' = 'dns.nextdns.io'; '__DOH_PATH__' = '/abc123'; '__RULES_DIR__' = 'C:\ProgramData\SplitNet\rules'
  '__LOG__' = 'C:\ProgramData\SplitNet\sing-box.log'; '__SECRET__' = '0123456789abcdef' }
$sel = Get-Plan $true $false $true 'proton'
$filled = Expand-Template $template $values $sel $settings
[IO.File]::WriteAllText((Join-Path $Out 'filled-windows.json'), $filled)
$j = $filled | ConvertFrom-Json
Check 'filled config is JSON with Windows paths intact' ($j.log.output -eq 'C:\ProgramData\SplitNet\sing-box.log')
Check 'the phone outbound binds the phone adapter' (($j.outbounds | Where-Object { $_.tag -eq 'cellular-out' }).bind_interface -eq 'Ethernet 2')
Check 'selectors start on the planned outbound' (($j.outbounds | Where-Object { $_.tag -eq 'blocked-via' }).default -eq 'proton-out')
$empty = Expand-Template $template $values (Get-Plan $false $false $false 'wifi') (Get-CleanSettings @{})
[IO.File]::WriteAllText((Join-Path $Out 'filled-empty.json'), $empty)
Check 'empty extra lists get a placeholder' ($empty -match 'splitnet\.invalid' -and $empty -match 'splitnet-none')
$threw = $false; try { [void](Expand-Template ($template + '"__NEW_TOKEN__"') $values $sel $settings) } catch { $threw = $true }
Check 'a token left unfilled is an error' $threw
$v2 = Get-ShapeValues (Get-CleanSettings @{}) @{ wifi = [pscustomobject]@{ name = 'Wi-Fi'; index = 4; gateway = '192.168.1.1' }; phone = $null; proton = $null } @{} 's'
Check 'no phone: the phone outbound points at an adapter that never exists' ($v2['__CELL__'] -eq 'sn-nophone' -and $v2['__PROTON__'] -eq 'sn-noproton')
$v3 = Get-ShapeValues (Get-CleanSettings @{}) @{ wifi = [pscustomobject]@{ name = 'Wi-Fi'; index = 4 }; phone = $null; proton = $null } @{ phone = 'Ethernet 2' } 's'
Check 'a phone seen before keeps its name (no restart when it comes back)' ($v3['__CELL__'] -eq 'Ethernet 2' -and $v3['__DOH_HOST__'] -eq 'cloudflare-dns.com')

Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
Write-Host ''
if ($script:Fails -eq 0) { Write-Host "ALL PASSED ($script:Count checks)" } else { Write-Host "$script:Fails of $script:Count FAILED" }
exit $script:Fails
