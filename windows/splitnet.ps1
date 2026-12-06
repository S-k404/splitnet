<#
.SYNOPSIS
  SplitNet for Windows: Wi-Fi for everyday traffic, a USB/Bluetooth-tethered phone for Steam and for
  sites the Wi-Fi blocks (games, gambling, streaming, torrents). If Proton VPN is connected, blocked
  sites go through Proton instead; Steam stays on the phone.

.EXAMPLE
  # From an Administrator PowerShell, in the folder that holds this script and sing-box.exe:
  .\splitnet.ps1 start -NextDnsId abc123
  .\splitnet.ps1 status
  .\splitnet.ps1 watch      # keeps routes right while you plug the phone in and out, or toggle Proton
  .\splitnet.ps1 stop
#>
[CmdletBinding()]
param(
  [Parameter(Position = 0)]
  [ValidateSet('start', 'stop', 'restart', 'status', 'watch', 'config')]
  [string]$Action = 'status',
  [string]$NextDnsId,
  [string]$WifiAdapter,
  [string]$PhoneAdapter,
  [string]$SingBox
)

$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$StateDir = Join-Path $env:ProgramData 'SplitNet'
$ConfigPath = Join-Path $StateDir 'config.json'
$PidPath = Join-Path $StateDir 'sing-box.pid'
$SettingsPath = Join-Path $StateDir 'settings.json'
$LogPath = Join-Path $StateDir 'sing-box.log'
$Template = Join-Path $Here 'config.template.json'

# Phones show up as one of these adapters when tethered over USB or Bluetooth.
$PhonePattern = 'Apple Mobile Device Ethernet|Remote NDIS|RNDIS|USB Ethernet/RNDIS|NCM|Android|Bluetooth Device \(Personal Area Network\)'
$ProtonPattern = 'ProtonVPN|Proton VPN|WireGuard'

function Test-Admin {
  $id = [Security.Principal.WindowsIdentity]::GetCurrent()
  return (New-Object Security.Principal.WindowsPrincipal $id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-Settings {
  $s = @{ nextdns_id = '' ; wifi_adapter = '' ; phone_adapter = '' }
  if (Test-Path $SettingsPath) {
    $j = Get-Content -Raw $SettingsPath | ConvertFrom-Json
    foreach ($k in @('nextdns_id', 'wifi_adapter', 'phone_adapter')) { if ($j.$k) { $s[$k] = [string]$j.$k } }
  }
  if ($NextDnsId) { $s.nextdns_id = $NextDnsId }
  if ($WifiAdapter) { $s.wifi_adapter = $WifiAdapter }
  if ($PhoneAdapter) { $s.phone_adapter = $PhoneAdapter }
  return $s
}

function Save-Settings($s) {
  New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
  Write-Utf8 $SettingsPath (($s | ConvertTo-Json))
}

function Write-Utf8($path, $text) {
  # sing-box rejects a UTF-8 byte-order mark, which Set-Content adds in Windows PowerShell 5.1.
  [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding $false))
}

function Test-HasIPv4($adapter) {
  $ip = Get-NetIPAddress -InterfaceIndex $adapter.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notlike '169.254.*' }
  return [bool]$ip
}

function Find-Links($s) {
  $up = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object { $_.Status -eq 'Up' -and $_.Name -ne 'SplitNet' }

  if ($s.wifi_adapter) { $wifi = $up | Where-Object { $_.Name -eq $s.wifi_adapter } | Select-Object -First 1 }
  else {
    $wifi = $up | Where-Object { $_.PhysicalMediaType -eq 'Native 802.11' -or $_.Name -match '^(Wi-?Fi|WLAN)' } |
      Select-Object -First 1
  }

  if ($s.phone_adapter) { $phone = $up | Where-Object { $_.Name -eq $s.phone_adapter } | Select-Object -First 1 }
  else { $phone = $up | Where-Object { $_.InterfaceDescription -match $PhonePattern } | Select-Object -First 1 }
  if ($phone -and -not (Test-HasIPv4 $phone)) { $phone = $null }

  $proton = $up | Where-Object { $_.InterfaceDescription -match $ProtonPattern -or $_.Name -match $ProtonPattern } |
    Select-Object -First 1
  if ($proton -and -not (Test-HasIPv4 $proton)) { $proton = $null }

  return @{ wifi = $wifi ; phone = $phone ; proton = $proton }
}

function Get-Plan($links) {
  $steam = 'wifi-out'; $blocked = 'wifi-out'
  if ($links.phone) { $steam = 'cellular-out'; $blocked = 'cellular-out' }
  elseif ($links.proton) { $steam = 'proton-out' }
  if ($links.proton) { $blocked = 'proton-out' }
  return @{ steam = $steam ; blocked = $blocked }
}

function Get-Signature($links) {
  $p = if ($links.phone) { $links.phone.Name } else { '-' }
  $v = if ($links.proton) { $links.proton.Name } else { '-' }
  return "phone=$p proton=$v"
}

function ConvertTo-JsonString([string]$v) { return $v.Replace('\', '\\').Replace('"', '\"') }

function New-Config($s, $links) {
  if (-not (Test-Path $Template)) { throw "Missing $Template (it ships next to this script)." }
  if (-not $links.wifi) { throw 'No Wi-Fi adapter is connected. Pass -WifiAdapter "<name>" if yours has another name.' }
  $wifi = $links.wifi.Name
  $cell = if ($links.phone) { $links.phone.Name } else { $wifi }
  $vpn = if ($links.proton) { $links.proton.Name } else { $wifi }
  $plan = Get-Plan $links
  $dohHost = 'cloudflare-dns.com'; $dohPath = '/dns-query'
  if ($s.nextdns_id) { $dohHost = 'dns.nextdns.io'; $dohPath = '/' + $s.nextdns_id }
  $secret = -join ((48..57) + (97..102) | Get-Random -Count 24 | ForEach-Object { [char]$_ })

  $text = Get-Content -Raw $Template
  $map = @{
    '__WIFI__' = $wifi ; '__CELL__' = $cell ; '__PROTON__' = $vpn
    '__STEAM_VIA__' = $plan.steam ; '__BLOCKED_VIA__' = $plan.blocked
    '__DOH_HOST__' = $dohHost ; '__DOH_PATH__' = $dohPath ; '__SECRET__' = $secret
  }
  foreach ($k in $map.Keys) { $text = $text.Replace($k, (ConvertTo-JsonString $map[$k])) }
  New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
  Write-Utf8 $ConfigPath $text
  return $plan
}

function Find-SingBox {
  if ($SingBox) { return $SingBox }
  $local = Join-Path $Here 'sing-box.exe'
  if (Test-Path $local) { return $local }
  $cmd = Get-Command sing-box.exe -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }
  throw 'sing-box.exe not found. Put it next to this script (https://github.com/SagerNet/sing-box/releases) or pass -SingBox <path>.'
}

function Get-Running {
  if (-not (Test-Path $PidPath)) { return $null }
  $p = Get-Process -Id ([int](Get-Content $PidPath)) -ErrorAction SilentlyContinue
  if ($p -and $p.ProcessName -like 'sing-box*') { return $p }
  return $null
}

function Stop-SplitNet {
  $p = Get-Running
  if ($p) { Stop-Process -Id $p.Id -Force; $p.WaitForExit(5000) | Out-Null }
  Remove-Item -Force -ErrorAction SilentlyContinue $PidPath
}

function Start-SplitNet($s) {
  $exe = Find-SingBox
  $links = Find-Links $s
  $plan = New-Config $s $links
  & $exe check -c $ConfigPath
  if ($LASTEXITCODE -ne 0) { throw 'sing-box rejected the generated config; nothing was started.' }
  Stop-SplitNet
  $p = Start-Process -FilePath $exe -ArgumentList @('run', '-c', "`"$ConfigPath`"", '-D', "`"$StateDir`"") `
    -WindowStyle Hidden -RedirectStandardError $LogPath -PassThru
  Set-Content -Path $PidPath -Value $p.Id
  Start-Sleep -Seconds 3
  if (-not (Get-Running)) { throw "sing-box exited right away. See $LogPath" }
  Show-Plan $links $plan
  return $links
}

function Show-Plan($links, $plan) {
  $name = @{ 'cellular-out' = 'phone' ; 'proton-out' = 'Proton VPN' ; 'wifi-out' = 'Wi-Fi' }
  $w = if ($links.wifi) { $links.wifi.Name } else { 'none' }
  $ph = if ($links.phone) { "$($links.phone.Name) ($($links.phone.InterfaceDescription))" } else { 'not connected' }
  $pr = if ($links.proton) { $links.proton.Name } else { 'not connected' }
  Write-Host "Wi-Fi:        $w"
  Write-Host "Phone:        $ph"
  Write-Host "Proton VPN:   $pr"
  Write-Host "Steam goes via:          $($name[$plan.steam])"
  Write-Host "Blocked sites go via:    $($name[$plan.blocked])"
  Write-Host 'Everything else:         Wi-Fi'
}

$s = Get-Settings
if ($Action -in @('start', 'restart', 'watch', 'stop', 'config') -and -not (Test-Admin)) {
  throw 'Run this from an Administrator PowerShell (sing-box needs it to create the SplitNet adapter).'
}
if ($NextDnsId -or $WifiAdapter -or $PhoneAdapter) { Save-Settings $s }

switch ($Action) {
  'config' {
    $links = Find-Links $s
    $plan = New-Config $s $links
    Show-Plan $links $plan
    Write-Host "Wrote $ConfigPath"
  }
  'start' { Start-SplitNet $s | Out-Null }
  'restart' { Start-SplitNet $s | Out-Null }
  'stop' { Stop-SplitNet; Write-Host 'SplitNet stopped. All traffic uses the normal Windows routes.' }
  'status' {
    $links = Find-Links $s
    if (Get-Running) { Write-Host 'SplitNet: running' } else { Write-Host 'SplitNet: stopped' }
    Show-Plan $links (Get-Plan $links)
  }
  'watch' {
    # Windows sing-box can't reload in place, so a change of links restarts it (about two seconds).
    $links = Start-SplitNet $s
    $sig = Get-Signature $links
    $seen = 0
    while ($true) {
      Start-Sleep -Seconds 5
      $now = Find-Links $s
      $nsig = Get-Signature $now
      if ($nsig -eq $sig) { $seen = 0; if (-not (Get-Running)) { $links = Start-SplitNet $s }; continue }
      $seen++
      if ($seen -lt 2) { continue }   # wait for two matching polls so a flapping cable doesn't cause restarts
      Write-Host "$(Get-Date -Format T) links changed: $nsig"
      $links = Start-SplitNet $s
      $sig = Get-Signature $links
      $seen = 0
    }
  }
}
