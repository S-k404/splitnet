<#
.SYNOPSIS
  SplitNet for Windows: everyday traffic on the Wi-Fi (or Ethernet), Steam and the game stores over a
  tethered phone only (iPhone or Android, USB or Bluetooth, or the phone's hotspot), and sites the
  network blocks through Proton VPN or the phone. The same routes as the Mac and Linux versions, from
  the same lists (config.template.json).

.EXAMPLE
  # From an Administrator PowerShell (the tray app, SplitNetTray.exe, runs these for you):
  .\splitnet.ps1 start                 # runs the watcher in the background
  .\splitnet.ps1 status
  .\splitnet.ps1 links                 # every adapter and what SplitNet makes of it
  .\splitnet.ps1 set general phone     # quick picks: general wifi|proton|phone, proton auto|off,
                                       #   phone auto|<adapter>, wifi auto|<adapter>, hotspot auto|yes|no, nextdns <id>
  .\splitnet.ps1 stop
  .\splitnet.ps1 install               # copy to Program Files; tray icon at sign-in
#>
[CmdletBinding()]
param(
  [Parameter(Position = 0)]
  [ValidateSet('start', 'stop', 'restart', 'status', 'watch', 'config', 'links', 'set', 'add-domain', 'remove-domain',
    'add-app', 'remove-app', 'keep-on-wifi', 'refresh-rules', 'install', 'uninstall', 'version')]
  [string]$Action = 'status',
  [Parameter(Position = 1)][string]$Key,
  [Parameter(Position = 2)][string]$Value,
  [string]$NextDnsId,
  [string]$WifiAdapter,
  [string]$PhoneAdapter,
  [string]$SingBox,
  [switch]$Json,
  [switch]$Undo
)

$ErrorActionPreference = 'Stop'
$Version = '2026-12-08-windows-2'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$StateDir = if ($env:SPLITNET_STATE) { $env:SPLITNET_STATE } else { Join-Path $env:ProgramData 'SplitNet' }
$ConfigPath = Join-Path $StateDir 'config.json'
$SettingsPath = Join-Path $StateDir 'settings.json'
$StatePath = Join-Path $StateDir 'state.json'
$SecretPath = Join-Path $StateDir 'api-secret'
$PidPath = Join-Path $StateDir 'sing-box.pid'
$WatchPidPath = Join-Path $StateDir 'watch.pid'
$StopFlag = Join-Path $StateDir 'stop-requested'
$LogPath = Join-Path $StateDir 'sing-box.log'
$ErrPath = Join-Path $StateDir 'sing-box.err'
$EventsPath = Join-Path $StateDir 'events.log'
$LinksPath = Join-Path $StateDir 'last-links.json'
$RulesDir = Join-Path $StateDir 'rules'
$InstallDir = Join-Path $env:ProgramFiles 'SplitNet'
$TaskName = 'SplitNet Tray'

$TunName = 'SplitNet'
# Adapter names that never exist: a route pointing at a missing phone or Proton fails at once, so
# Steam waits offline instead of leaking onto the Wi-Fi.
$NoPhone = 'sn-nophone'
$NoProton = 'sn-noproton'
$Api = 'http://127.0.0.1:9090'
$PhoneCheckEvery = 15
$BusyBytes = 1000000
$IPhoneHotspotRouter = '172.20.10.1'
$ProtonWgAddr = '10.2.0.2'
$RulesMaxAgeDays = 3
$RuleSets = [ordered]@{
  'geo-games'          = 'category-games'
  'geo-game-downloads' = 'category-game-platforms-download'
  'geo-twitch'         = 'twitch'
  'geo-trackers'       = 'category-public-tracker'
}
$SelectorTags = @('steam-via', 'engines-via', 'blocked-via', 'general-via', 'dns-via', 'steam-dns-via', 'blocked-dns-via')
$Choices = @{ general = @('wifi', 'proton', 'phone'); proton = @('auto', 'off'); wifi_is_phone = @('auto', 'yes', 'no') }
$SetKeys = [ordered]@{ general = 'general'; everyday = 'general'; proton = 'proton'; phone = 'phone_iface'; wifi = 'wifi_iface';
  hotspot = 'wifi_is_phone'; nextdns = 'nextdns_id' }

# The local API must never go through a system proxy.
[System.Net.WebRequest]::DefaultWebProxy = New-Object System.Net.WebProxy
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

# ------------------------------------------------------------------------------------------------
# Small helpers
# ------------------------------------------------------------------------------------------------

function Test-Admin {
  $id = [Security.Principal.WindowsIdentity]::GetCurrent()
  return (New-Object Security.Principal.WindowsPrincipal $id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Write-Utf8($path, $text) {
  # sing-box rejects a UTF-8 byte-order mark, which Set-Content adds in Windows PowerShell 5.1.
  $tmp = "$path.tmp"
  [IO.File]::WriteAllText($tmp, $text, (New-Object Text.UTF8Encoding $false))
  Move-Item -Force -LiteralPath $tmp -Destination $path
}

function Write-Event([string]$msg) {
  $line = "[splitnet] $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg"
  Write-Host $line
  try {
    [IO.File]::AppendAllText($EventsPath, "$line`r`n")
    if ((Get-Item $EventsPath).Length -gt 1MB) {
      $keep = Get-Content $EventsPath -Tail 2000
      [IO.File]::WriteAllLines($EventsPath, $keep)
    }
  } catch { }
}

function Initialize-StateDir {
  if (-not (Test-Path $StateDir)) { New-Item -ItemType Directory -Force -Path $StateDir | Out-Null }
  # Only administrators and SYSTEM may write here (ProgramData lets every user add files by default);
  # everyone may read, so the tray and `status` work.
  if ((Test-Admin) -and -not $env:SPLITNET_STATE) {
    & icacls.exe $StateDir /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' | Out-Null
  }
}

function ConvertTo-JsonString([string]$v) {
  $sb = New-Object Text.StringBuilder
  foreach ($ch in $v.ToCharArray()) {
    switch ($ch) {
      '\' { [void]$sb.Append('\\') }
      '"' { [void]$sb.Append('\"') }
      default {
        if ([int]$ch -lt 32) { [void]$sb.AppendFormat('\u{0:x4}', [int]$ch) } else { [void]$sb.Append($ch) }
      }
    }
  }
  return $sb.ToString()
}

function ConvertTo-JsonItems($items, [string]$placeholder) {
  $list = @($items | Where-Object { $_ })
  if ($list.Count -eq 0) { return '"' + $placeholder + '"' }
  return (($list | ForEach-Object { '"' + (ConvertTo-JsonString $_) + '"' }) -join ', ')
}

# ------------------------------------------------------------------------------------------------
# Settings
# ------------------------------------------------------------------------------------------------

$IfaceRe = '^[^"\\\x00-\x1f]{1,64}$'
$DomainRe = '^(?=.{1,253}$)[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*$'
$ProcRe = '^[^/\\"\x00-\x1f]{1,64}$'

function Get-RawSettings {
  if (-not (Test-Path $SettingsPath)) { return @{} }
  try { $j = Get-Content -Raw $SettingsPath | ConvertFrom-Json } catch { return @{} }
  $h = @{}
  if ($j) { foreach ($p in $j.PSObject.Properties) { $h[$p.Name] = $p.Value } }
  # The first Windows version's names.
  if ($h.ContainsKey('wifi_adapter') -and -not $h.ContainsKey('wifi_iface') -and $h.wifi_adapter) { $h.wifi_iface = $h.wifi_adapter }
  if ($h.ContainsKey('phone_adapter') -and -not $h.ContainsKey('phone_iface') -and $h.phone_adapter) { $h.phone_iface = $h.phone_adapter }
  return $h
}

function Get-CleanSettings($raw) {
  $s = @{ nextdns_id = ''; general = 'wifi'; proton = 'auto'; phone_iface = 'auto'; wifi_iface = 'auto'; wifi_is_phone = 'auto'
    extra_domain_suffixes = @(); extra_process_names = @(); wifi_domain_suffixes = @() }
  $nd = [string]$raw.nextdns_id
  if ($nd) { $nd = $nd.Trim().TrimStart('/') }
  if ($nd -match '^[A-Za-z0-9]{0,32}$') { $s.nextdns_id = $nd }
  foreach ($k in $Choices.Keys) { if ($raw.$k -and ($Choices[$k] -contains [string]$raw.$k)) { $s[$k] = [string]$raw.$k } }
  foreach ($k in @('phone_iface', 'wifi_iface')) {
    $v = [string]$raw.$k
    if ($v -and ($v -eq 'auto' -or $v -match $IfaceRe)) { $s[$k] = $v }
  }
  foreach ($pair in @(@('extra_domain_suffixes', $DomainRe), @('wifi_domain_suffixes', $DomainRe), @('extra_process_names', $ProcRe))) {
    $s[$pair[0]] = @(@($raw[$pair[0]]) | Where-Object { $_ -is [string] -and $_.Trim('.') -match $pair[1] } |
        ForEach-Object { if ($pair[1] -eq $DomainRe) { $_.Trim('.').ToLower() } else { $_ } } | Select-Object -Unique -First 200)
  }
  return $s
}

function Get-Settings { return Get-CleanSettings (Get-RawSettings) }

function Save-RawSettings($raw) {
  Initialize-StateDir
  $raw.Remove('wifi_adapter'); $raw.Remove('phone_adapter')
  Write-Utf8 $SettingsPath (($raw | ConvertTo-Json -Depth 5))
}

# ------------------------------------------------------------------------------------------------
# Adapters
# ------------------------------------------------------------------------------------------------

function Get-AdapterKind($a) {
  $d = [string]$a.InterfaceDescription
  $n = [string]$a.Name
  if ($n -eq $TunName) { return @('skip', '') }
  if ($d -match 'Proton|WireGuard' -or $n -match 'Proton') { return @('proton', 'Proton VPN') }
  if ($d -match 'Apple Mobile Device Ethernet') { return @('phone', 'iPhone (USB)') }
  if ($d -match 'Remote NDIS|RNDIS') { return @('phone', 'Android (USB)') }
  if ($d -match 'UsbNcm|USB NCM') { return @('phone', 'Phone (USB)') }
  if ($d -match 'Bluetooth Device \(Personal Area Network\)') { return @('phone', 'Phone (Bluetooth)') }
  if ([string]$a.PhysicalMediaType -eq 'Native 802.11' -or $n -match '^(Wi-?Fi|WLAN)') { return @('wifi', 'Wi-Fi') }
  if ($a.HardwareInterface -and [string]$a.PhysicalMediaType -eq '802.3') { return @('ethernet', 'Ethernet') }
  return @('virtual', 'Virtual')
}

function Get-Adapters {
  $ips = @{}
  foreach ($ip in @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue)) {
    if ($ip.IPAddress -notlike '169.254.*' -and -not $ips.ContainsKey([int]$ip.InterfaceIndex)) { $ips[[int]$ip.InterfaceIndex] = $ip.IPAddress }
  }
  $gws = @{}
  foreach ($r in @(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Sort-Object RouteMetric)) {
    if (-not $gws.ContainsKey([int]$r.InterfaceIndex)) { $gws[[int]$r.InterfaceIndex] = $r.NextHop }
  }
  $out = @()
  foreach ($a in @(Get-NetAdapter -ErrorAction SilentlyContinue)) {
    $kind, $label = Get-AdapterKind $a
    if ($kind -eq 'skip') { continue }
    $up = ([string]$a.Status -eq 'Up')
    $ip = if ($up) { $ips[[int]$a.ifIndex] } else { $null }
    if ($kind -eq 'virtual' -and $ip -eq $ProtonWgAddr) { $kind, $label = 'proton', 'Proton VPN' }
    $out += [pscustomobject]@{ name = [string]$a.Name; kind = $kind; label = $label; ipv4 = $ip; index = [int]$a.ifIndex
      guid = [string]$a.InterfaceGuid; gateway = $gws[[int]$a.ifIndex]; description = [string]$a.InterfaceDescription }
  }
  return $out
}

$script:MeteredCache = @{}
function Test-Metered($a) {
  # Windows marks a network metered when the phone's DHCP says so (Android hotspots do).
  $key = "$($a.guid)|$($a.ipv4)"
  if ($script:MeteredCache.ContainsKey($key)) { return $script:MeteredCache[$key] }
  $metered = $false
  try {
    [void][Windows.Networking.Connectivity.NetworkInformation, Windows.Networking.Connectivity, ContentType = WindowsRuntime]
    foreach ($p in [Windows.Networking.Connectivity.NetworkInformation]::GetConnectionProfiles()) {
      if ($p.NetworkAdapter -and $p.NetworkAdapter.NetworkAdapterId -eq [Guid]$a.guid) {
        $cost = [string]$p.GetConnectionCost().NetworkCostType
        $metered = ($cost -eq 'Fixed' -or $cost -eq 'Variable')
      }
    }
  } catch { }
  $script:MeteredCache[$key] = $metered
  return $metered
}

function Select-Links($s, $adapters) {
  $live = @($adapters | Where-Object { $_.ipv4 })
  $chosen = {
    param($key, $roleLabel, $fits)
    $name = $s[$key]
    $a = $adapters | Where-Object { $_.name -eq $name -and $_.ipv4 } | Select-Object -First 1
    if (-not $a) { return $null }
    if ($fits -contains $a.kind) { return $a }
    $copy = $a.PSObject.Copy(); $copy.label = $roleLabel
    return $copy
  }
  if ($s.wifi_iface -ne 'auto') { $wifi = & $chosen 'wifi_iface' 'Wi-Fi (picked)' @('wifi', 'ethernet') }
  else {
    $wifi = @($live | Where-Object { $_.kind -eq 'wifi' } | Sort-Object { -not $_.gateway }) | Select-Object -First 1
    if (-not $wifi) { $wifi = @($live | Where-Object { $_.kind -eq 'ethernet' } | Sort-Object { -not $_.gateway }) | Select-Object -First 1 }
  }
  if ($s.phone_iface -ne 'auto') { $phone = & $chosen 'phone_iface' 'Phone (picked)' @('phone') }
  else {
    $phone = @($live | Where-Object { $_.kind -eq 'phone' -and (-not $wifi -or $_.name -ne $wifi.name) } |
        Sort-Object { $_.label -eq 'Phone (Bluetooth)' }) | Select-Object -First 1
  }
  $proton = $null
  if ($s.proton -ne 'off') { $proton = $live | Where-Object { $_.kind -eq 'proton' } | Select-Object -First 1 }
  $wifiPhone = $false
  if ($wifi) {
    if ($s.wifi_is_phone -eq 'yes') { $wifiPhone = $true }
    elseif ($s.wifi_is_phone -eq 'auto') { $wifiPhone = ($wifi.gateway -eq $IPhoneHotspotRouter) -or (Test-Metered $wifi) }
  }
  return @{ wifi = $wifi; phone = $phone; proton = $proton; wifi_phone = $wifiPhone }
}

function Get-LinkDns($a) {
  try {
    $dns = (Get-DnsClientServerAddress -InterfaceIndex $a.index -AddressFamily IPv4 -ErrorAction Stop).ServerAddresses |
      Where-Object { $_ -and $_ -notlike '127.*' } | Select-Object -First 1
    if ($dns) { return $dns }
  } catch { }
  if ($a.gateway) { return $a.gateway }
  return '1.1.1.1'
}

# ------------------------------------------------------------------------------------------------
# Routes (the same plan as linux/splitnet's plan())
# ------------------------------------------------------------------------------------------------

function Get-Plan([bool]$phoneOk, [bool]$wifiPhone, [bool]$protonUp, [string]$general = 'wifi') {
  # Steam and the game stores use the phone only: without it they stay on cellular-out, bound to an
  # adapter that isn't there, and wait offline (never the Wi-Fi, or Proton, which runs over the Wi-Fi).
  # Blocked sites and engines use Proton while it's connected, then the phone, then the Wi-Fi.
  $phone = if ($phoneOk) { 'cellular-out' } elseif ($wifiPhone) { 'wifi-out' } else { $null }
  $proton = if ($protonUp) { 'proton-out' } else { $null }
  $blocked = if ($proton) { $proton } elseif ($phone) { $phone } else { 'wifi-out' }
  $generalOut = switch ($general) { 'proton' { $proton } 'phone' { $phone } default { 'wifi-out' } }
  if (-not $generalOut) { $generalOut = 'wifi-out' }
  $steam = if ($phone) { $phone } else { 'cellular-out' }
  $lookups = { param($out) if ($out -eq 'proton-out') { 'proton-out' } else { $generalOut } }
  return [ordered]@{
    'steam-via' = $steam; 'engines-via' = $blocked; 'blocked-via' = $blocked; 'general-via' = $generalOut
    'dns-via' = $generalOut; 'steam-dns-via' = (& $lookups $steam); 'blocked-dns-via' = (& $lookups $blocked)
  }
}

function Get-RouteLabels($sel, [bool]$phoneOk, [bool]$wifiPhone, [string]$wifiLabel = 'Wi-Fi') {
  $name = {
    param($out)
    switch ($out) {
      'cellular-out' { 'phone' }
      'proton-out' { 'Proton VPN' }
      default { if ($wifiPhone) { 'phone (hotspot Wi-Fi)' } else { $wifiLabel } }
    }
  }
  $steam = if ($phoneOk -or $wifiPhone) { & $name $sel['steam-via'] } else { 'offline (waiting for the phone)' }
  return [ordered]@{ steam = $steam; engines = (& $name $sel['engines-via']); blocked = (& $name $sel['blocked-via'])
    general = (& $name $sel['general-via']) }
}

function Find-Template {
  foreach ($p in @($env:SPLITNET_TEMPLATE, (Join-Path $Here 'config.template.json'), (Join-Path (Split-Path $Here) 'shared\config.template.json'),
      (Join-Path (Split-Path $Here) 'shared/config.template.json'))) {
    if ($p -and (Test-Path -LiteralPath $p)) { return $p }
  }
  throw "Missing config.template.json (it ships next to this script, or in ..\shared)."
}

function Get-DohTarget($s) {
  if ($s.nextdns_id) { return @('dns.nextdns.io', "/$($s.nextdns_id)") }
  return @('cloudflare-dns.com', '/dns-query')
}

function Get-ShapeValues($s, $links, $last, [string]$secret) {
  $dohHost, $dohPath = Get-DohTarget $s
  $cell = if ($links.phone) { $links.phone.name } elseif ($last.phone) { $last.phone } else { $NoPhone }
  $vpn = if ($links.proton) { $links.proton.name } elseif ($last.proton) { $last.proton } else { $NoProton }
  return [ordered]@{
    '__TUN__' = $TunName; '__WIFI__' = $links.wifi.name; '__CELL__' = $cell; '__PROTON__' = $vpn
    '__WIFI_DNS__' = (Get-LinkDns $links.wifi); '__DOH_HOST__' = $dohHost; '__DOH_PATH__' = $dohPath
    '__RULES_DIR__' = $RulesDir; '__LOG__' = $LogPath; '__SECRET__' = $secret
  }
}

function Expand-Template([string]$text, $values, $sel, $s) {
  # The same token swap linux/splitnet's fill_template() does.
  $text = $text.Replace('"__X_STEAM_DOMAINS__"', (ConvertTo-JsonItems $s.extra_domain_suffixes 'splitnet.invalid'))
  $text = $text.Replace('"__X_STEAM_PROCS__"', (ConvertTo-JsonItems $s.extra_process_names 'splitnet-none'))
  $text = $text.Replace('"__X_WIFI_DOMAINS__"', (ConvertTo-JsonItems $s.wifi_domain_suffixes 'splitnet.invalid'))
  foreach ($tag in $sel.Keys) { $text = $text.Replace('__' + $tag.Replace('-', '_').ToUpper() + '__', $sel[$tag]) }
  foreach ($k in $values.Keys) { $text = $text.Replace($k, (ConvertTo-JsonString ([string]$values[$k]))) }
  $left = [regex]::Matches($text, '__[A-Z_]+__') | ForEach-Object { $_.Value } | Select-Object -Unique
  if ($left) { throw "Template tokens left unfilled: $($left -join ', ')" }
  return $text
}

# ------------------------------------------------------------------------------------------------
# Category lists, sing-box and its API
# ------------------------------------------------------------------------------------------------

function Find-SingBox {
  if ($SingBox) { return $SingBox }
  foreach ($p in @((Join-Path $Here 'sing-box.exe'), (Join-Path $InstallDir 'sing-box.exe'))) { if (Test-Path $p) { return $p } }
  $cmd = Get-Command sing-box.exe -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }
  throw 'sing-box.exe not found. Put it next to this script (https://github.com/SagerNet/sing-box/releases) or pass -SingBox <path>.'
}

function Update-RuleSets([string]$exe, [switch]$Force) {
  # A list sing-box has to download itself stops it from starting when GitHub can't be reached, so
  # they're fetched here, every three days, keeping the last good copy. One never fetched is
  # written empty, so sing-box still starts.
  if (-not (Test-Path $RulesDir)) { New-Item -ItemType Directory -Force -Path $RulesDir | Out-Null }
  $problems = @()
  foreach ($tag in $RuleSets.Keys) {
    $dest = Join-Path $RulesDir "$tag.srs"
    if (-not $Force -and (Test-Path $dest) -and ((Get-Item $dest).LastWriteTime -gt (Get-Date).AddDays(-$RulesMaxAgeDays))) { continue }
    $url = "https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set/geosite-$($RuleSets[$tag]).srs"
    try {
      Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile "$dest.tmp" -TimeoutSec 20
      $head = [IO.File]::ReadAllBytes("$dest.tmp")[0..2]
      if ([Text.Encoding]::ASCII.GetString($head) -ne 'SRS') { throw 'not a sing-box rule set' }
      Move-Item -Force "$dest.tmp" $dest
    } catch {
      $problems += "${tag}: $($_.Exception.Message)"
      Remove-Item -Force -ErrorAction SilentlyContinue "$dest.tmp"
      if (-not (Test-Path $dest)) {
        $src = Join-Path $RulesDir 'empty.json'
        Write-Utf8 $src '{"version": 3, "rules": []}'
        & $exe rule-set compile -o $dest $src 2>$null | Out-Null
      }
    }
  }
  return $problems
}

function Get-Secret {
  if (Test-Path $SecretPath) { return (Get-Content -Raw $SecretPath).Trim() }
  return ''
}

function Invoke-Api([string]$method, [string]$path, $body = $null) {
  $h = @{ Authorization = "Bearer $(Get-Secret)" }
  $req = @{ Method = $method; Uri = "$Api$path"; Headers = $h; TimeoutSec = 2; UseBasicParsing = $true }
  if ($null -ne $body) { $req.Body = ($body | ConvertTo-Json -Compress); $req.ContentType = 'application/json' }
  try { $r = Invoke-WebRequest @req; return [int]$r.StatusCode } catch { return 0 }
}

function Set-Selectors($sel) {
  $ok = $true
  foreach ($tag in $sel.Keys) {
    $code = Invoke-Api 'PUT' "/proxies/$tag" @{ name = $sel[$tag] }
    if ($code -ne 200 -and $code -ne 204) { $ok = $false }
  }
  return $ok
}

function Get-RunningSingBox {
  if (-not (Test-Path $PidPath)) { return $null }
  $p = Get-Process -Id ([int](Get-Content $PidPath)) -ErrorAction SilentlyContinue
  if ($p -and $p.ProcessName -like 'sing-box*') { return $p }
  return $null
}

function Stop-SingBox {
  $p = Get-RunningSingBox
  if ($p) { Stop-Process -Id $p.Id -Force; $p.WaitForExit(5000) | Out-Null }
  Remove-Item -Force -ErrorAction SilentlyContinue $PidPath
}

function Start-SingBox([string]$exe) {
  Stop-SingBox
  if ((Test-Path $LogPath) -and (Get-Item $LogPath).Length -gt 10MB) { Remove-Item -Force $LogPath }
  # -NoNewWindow: sing-box shares the watcher's console, which is hidden when the tray or `start` runs it.
  $p = Start-Process -FilePath $exe -ArgumentList @('run', '-c', "`"$ConfigPath`"", '-D', "`"$StateDir`"") `
    -NoNewWindow -RedirectStandardError $ErrPath -PassThru
  Set-Content -Path $PidPath -Value $p.Id
  for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 200
    if ($p.HasExited) { return $false }
    if ((Invoke-Api 'GET' '/version') -eq 200) { return $true }
  }
  return -not $p.HasExited
}

function Test-TcpVia([int]$ifIndex, $hosts) {
  # IP_UNICAST_IF (31) sends this socket out of one adapter only, as sing-box's bind_interface does.
  foreach ($h in $hosts) {
    $sock = New-Object Net.Sockets.Socket([Net.Sockets.AddressFamily]::InterNetwork, [Net.Sockets.SocketType]::Stream, [Net.Sockets.ProtocolType]::Tcp)
    try {
      $idx = [BitConverter]::GetBytes([Net.IPAddress]::HostToNetworkOrder($ifIndex))
      $sock.SetSocketOption([Net.Sockets.SocketOptionLevel]::IP, [Net.Sockets.SocketOptionName]31, $idx)
      $ar = $sock.BeginConnect($h[0], $h[1], $null, $null)
      if ($ar.AsyncWaitHandle.WaitOne(4000) -and $sock.Connected) { return $true }
    } catch { } finally { $sock.Close() }
  }
  return $false
}

function Get-IfaceBytes([string]$name) {
  try {
    $st = Get-NetAdapterStatistics -Name $name -ErrorAction Stop
    return [int64]$st.ReceivedBytes + [int64]$st.SentBytes
  } catch { return [int64]0 }
}

$script:PhoneData = @{ ok = $true; bad = 0; good = 0; last = [datetime]::MinValue; bytes = 0; name = $null }
function Update-PhoneData($phone) {
  # Two failed connection checks in a row (about 15 s apart) mean the phone is plugged in but its
  # mobile data has stopped; two good ones bring it back. A phone busy with a download isn't counted.
  $pd = $script:PhoneData
  $name = if ($phone) { $phone.name } else { $null }
  if ($name -ne $pd.name) {
    $pd.name = $name; $pd.ok = $true; $pd.bad = 0; $pd.good = 0; $pd.last = [datetime]::MinValue
    $pd.bytes = if ($name) { Get-IfaceBytes $name } else { 0 }
  }
  if (-not $phone -or ((Get-Date) - $pd.last).TotalSeconds -lt $PhoneCheckEvery) { return $pd.ok }
  $now = Get-IfaceBytes $name
  $moved = $now - $pd.bytes
  $pd.bytes = $now; $pd.last = Get-Date
  if (Test-TcpVia $phone.index @(@('1.1.1.1', 443), @('8.8.8.8', 443))) {
    $pd.bad = 0; $pd.good++
    if (-not $pd.ok -and $pd.good -ge 2) { $pd.ok = $true; Write-Event "The phone's ($name) mobile data is getting through again" }
  } elseif ($moved -lt $BusyBytes) {
    $pd.good = 0; $pd.bad++
    if ($pd.ok -and $pd.bad -ge 2) {
      $pd.ok = $false
      Write-Event "The phone ($name) is connected, but its mobile data isn't getting through: Steam waits for it; turn Airplane mode on and off on the phone"
    }
  }
  return $pd.ok
}

function ConvertTo-LinkView($a) {
  if (-not $a) { return $null }
  return [ordered]@{ name = $a.name; label = $a.label; ipv4 = $a.ipv4 }
}

function Write-State($state) {
  $state.updated = [double]([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000)
  try { Write-Utf8 $StatePath ($state | ConvertTo-Json -Depth 6) } catch { }
}

function Read-State {
  if (-not (Test-Path $StatePath)) { return $null }
  try { return Get-Content -Raw $StatePath | ConvertFrom-Json } catch { return $null }
}

function Get-WatcherProcess {
  if (-not (Test-Path $WatchPidPath)) { return $null }
  $p = Get-Process -Id ([int](Get-Content $WatchPidPath)) -ErrorAction SilentlyContinue
  if ($p -and $p.ProcessName -match 'powershell|pwsh') { return $p }
  return $null
}

# ------------------------------------------------------------------------------------------------
# The watcher: re-checks the links every 3 seconds and switches routes live; a new adapter name
# restarts sing-box.
# ------------------------------------------------------------------------------------------------

function Invoke-Watch {
  Initialize-StateDir
  $exe = Find-SingBox
  $template = Get-Content -Raw (Find-Template)
  Set-Content -Path $WatchPidPath -Value $PID
  Remove-Item -Force -ErrorAction SilentlyContinue $StopFlag
  $bytes = New-Object byte[] 16
  [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  $secret = -join ($bytes | ForEach-Object { $_.ToString('x2') })
  Write-Utf8 $SecretPath $secret
  if (-not $env:SPLITNET_STATE) {
    # The API secret switches routes: administrators and SYSTEM only (the tray runs as administrator).
    & icacls.exe $SecretPath /inheritance:r /grant:r '*S-1-5-32-544:F' '*S-1-5-18:F' | Out-Null
  }
  $problems = Update-RuleSets $exe
  if ($problems) { Write-Event "Couldn't download some category lists (using the last copy, or none): $($problems -join '; ')" }
  $last = @{}
  if (Test-Path $LinksPath) { try { $j = Get-Content -Raw $LinksPath | ConvertFrom-Json; $last.phone = $j.phone; $last.proton = $j.proton } catch { } }
  $shape = $null; $applied = $null; $pending = $null; $message = ''
  Write-Event "SplitNet $Version started"
  try {
    while (-not (Test-Path $StopFlag)) {
      $s = Get-Settings
      $adapters = @(Get-Adapters)
      $links = Select-Links $s $adapters
      $phoneOk = (Update-PhoneData $links.phone) -and ($null -ne $links.phone)
      $running = [bool](Get-RunningSingBox)
      if (-not $links.wifi) {
        if ($running) { Stop-SingBox; $shape = $null; $applied = $null; Write-Event 'No Wi-Fi or Ethernet with an address: paused (Windows routes apply)' }
        $message = 'No Wi-Fi or Ethernet connected: paused until one is back'
      } else {
        foreach ($k in @('phone', 'proton')) {
          if ($links[$k] -and $last[$k] -ne $links[$k].name) {
            $last[$k] = $links[$k].name
            Write-Utf8 $LinksPath (([pscustomobject]$last) | ConvertTo-Json)
          }
        }
        $values = Get-ShapeValues $s $links $last $secret
        $wantShape = (($values | ConvertTo-Json -Compress) + '|' + (@($s.extra_domain_suffixes, $s.extra_process_names, $s.wifi_domain_suffixes) | ConvertTo-Json -Compress))
        $sel = Get-Plan $phoneOk $links.wifi_phone ($null -ne $links.proton) $s.general
        $selKey = $sel | ConvertTo-Json -Compress
        $key = "$wantShape#$selKey"
        $needRestart = ($wantShape -ne $shape) -or -not $running
        if (($needRestart -or $selKey -ne $applied) -and $running -and $pending -ne $key) {
          $pending = $key   # wait one more pass, so a flapping cable doesn't cause restarts
        } elseif ($needRestart) {
          $pending = $null
          try {
            Write-Utf8 $ConfigPath (Expand-Template $template $values $sel $s)
            $out = & $exe check -c $ConfigPath 2>&1
            $ok = ($LASTEXITCODE -eq 0)
          } catch { $ok = $false; $out = $_.Exception.Message }
          if (-not $ok) {
            $message = "sing-box rejected the config: $out"
            Write-Event $message
            Start-Sleep -Seconds 10
            continue
          }
          $why = if ($null -eq $shape) { 'starting' } elseif (-not $running) { 'sing-box stopped' } else { 'links changed' }
          Write-Event "Starting sing-box ($why): wifi=$($values['__WIFI__']) phone=$($values['__CELL__']) proton=$($values['__PROTON__']) dns=$($values['__WIFI_DNS__'])"
          if ((Start-SingBox $exe) -and (Set-Selectors $sel)) { $shape = $wantShape; $applied = $selKey; $message = '' }
          else { $shape = $null; $applied = $null; $message = "sing-box didn't start; see $ErrPath"; Write-Event $message; Start-Sleep -Seconds 5 }
        } elseif ($selKey -ne $applied) {
          $pending = $null
          if (Set-Selectors $sel) {
            $l = Get-RouteLabels $sel $phoneOk $links.wifi_phone
            Write-Event "Routes: Steam $($l.steam), blocked sites $($l.blocked), everyday $($l.general)"
            $applied = $selKey
          }
        } else { $pending = $null }
      }
      $routes = @{}
      $selNow = $null
      if ($applied) {
        $selNow = Get-Plan $phoneOk $links.wifi_phone ($null -ne $links.proton) $s.general
        $routes = Get-RouteLabels $selNow $phoneOk $links.wifi_phone $(if ($links.wifi) { $links.wifi.label } else { 'Wi-Fi' })
      }
      Write-State ([ordered]@{
          version = $Version; running = [bool](Get-RunningSingBox); pid = $PID
          links = [ordered]@{ wifi = (ConvertTo-LinkView $links.wifi); phone = (ConvertTo-LinkView $links.phone)
            proton = (ConvertTo-LinkView $links.proton); wifi_is_phone = [bool]$links.wifi_phone }
          phone_data = $(if ($links.phone) { if ($phoneOk) { 'ok' } else { 'no-data' } } else { 'none' })
          routes = $routes; selectors = $(if ($selNow) { $selNow } else { @{} })
          settings = [ordered]@{ general = $s.general; proton = $s.proton; phone_iface = $s.phone_iface; wifi_iface = $s.wifi_iface; wifi_is_phone = $s.wifi_is_phone }
          adapters = @($adapters | ForEach-Object { [ordered]@{ name = $_.name; kind = $_.kind; label = $_.label; ipv4 = $_.ipv4 } })
          message = $message; api = '127.0.0.1:9090'
        })
      Start-Sleep -Seconds 3
    }
  } finally {
    Stop-SingBox
    Remove-Item -Force -ErrorAction SilentlyContinue $WatchPidPath, $StopFlag
    Write-State ([ordered]@{ version = $Version; running = $false; message = 'stopped'; routes = @{}; links = @{} })
    Write-Event 'SplitNet stopped; Windows routes apply'
  }
}

function Start-Watcher {
  if (-not (Test-Admin)) { throw 'Run this from an Administrator PowerShell (sing-box needs it to create the SplitNet adapter).' }
  Initialize-StateDir
  [void](Find-SingBox)
  if (Get-WatcherProcess) { Write-Host 'SplitNet is already running.'; return }
  Remove-Item -Force -ErrorAction SilentlyContinue $StopFlag
  $ps = (Get-Process -Id $PID).Path
  Start-Process -FilePath $ps -WindowStyle Hidden -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden',
    '-File', "`"$PSCommandPath`"", 'watch') | Out-Null
  for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 500
    $st = Read-State
    if ($st -and $st.running -and (Get-WatcherProcess)) { break }
  }
  Show-Status
}

function Stop-Watcher {
  if (-not (Test-Admin)) { throw 'Run this from an Administrator PowerShell.' }
  $w = Get-WatcherProcess
  if ($w) {
    New-Item -ItemType File -Force -Path $StopFlag | Out-Null
    if (-not $w.WaitForExit(15000)) { Stop-Process -Id $w.Id -Force }
  }
  Stop-SingBox
  Remove-Item -Force -ErrorAction SilentlyContinue $WatchPidPath, $StopFlag
  Write-State ([ordered]@{ version = $Version; running = $false; message = 'stopped'; routes = @{}; links = @{} })
  Write-Host 'SplitNet stopped. All traffic uses the normal Windows routes.'
}

# ------------------------------------------------------------------------------------------------
# Commands
# ------------------------------------------------------------------------------------------------

function Show-Status {
  $st = Read-State
  $live = $st -and $st.running -and (Get-WatcherProcess)
  if (-not $live) {
    $s = Get-Settings
    $adapters = @(Get-Adapters)
    $links = Select-Links $s $adapters
    $st = [pscustomobject]@{ running = $false; message = $(if ($st) { $st.message } else { '' }); routes = $null; phone_data = 'none'
      links = [pscustomobject]@{ wifi = (ConvertTo-LinkView $links.wifi); phone = (ConvertTo-LinkView $links.phone)
        proton = (ConvertTo-LinkView $links.proton); wifi_is_phone = $links.wifi_phone }
      settings = [pscustomobject]@{ general = $s.general; proton = $s.proton; phone_iface = $s.phone_iface; wifi_iface = $s.wifi_iface; wifi_is_phone = $s.wifi_is_phone } }
  }
  if ($Json) { $st | ConvertTo-Json -Depth 6; return }
  Write-Host ('SplitNet: ' + $(if ($st.running) { 'on' } else { 'off' }))
  $show = { param($role, $a, $missing) if ($a) { Write-Host ("  {0,-13}{1} ({2}, {3})" -f $role, $a.name, $a.label, $a.ipv4) } else { Write-Host ("  {0,-13}{1}" -f $role, $missing) } }
  & $show 'Wi-Fi:' $st.links.wifi 'none connected'
  & $show 'Phone:' $st.links.phone $(if ($st.links.wifi_is_phone) { 'not connected (the Wi-Fi is its hotspot)' } else { 'not connected' })
  if ($st.links.phone -and $st.phone_data -eq 'no-data') { Write-Host "               connected, but its mobile data isn't getting through" -ForegroundColor Yellow }
  & $show 'Proton VPN:' $st.links.proton 'not connected'
  if ($st.routes -and $st.routes.steam) {
    Write-Host ("  {0,-13}{1}" -f 'Steam/games:', $st.routes.steam)
    Write-Host ("  {0,-13}{1}   engines: {2}" -f 'Blocked:', $st.routes.blocked, $st.routes.engines)
    Write-Host ("  {0,-13}{1}" -f 'Everyday:', $st.routes.general)
  }
  $q = $st.settings
  Write-Host "  quick picks: everyday=$($q.general) proton=$($q.proton) phone=$($q.phone_iface) wifi=$($q.wifi_iface) hotspot=$($q.wifi_is_phone)" -ForegroundColor DarkGray
  if ($st.message -and $st.message -ne 'stopped') { Write-Host "  $($st.message)" -ForegroundColor Yellow }
}

function Show-Links {
  $adapters = @(Get-Adapters)
  if ($Json) { $adapters | Select-Object name, kind, label, ipv4 | ConvertTo-Json; return }
  $links = Select-Links (Get-Settings) $adapters
  foreach ($a in $adapters) {
    $role = ''
    foreach ($k in @('wifi', 'phone', 'proton')) { if ($links[$k] -and $links[$k].name -eq $a.name) { $role = "<- $k" } }
    if ($a.kind -eq 'virtual' -and -not $a.ipv4) { continue }
    Write-Host ("  {0,-24}{1,-20}{2,-16}{3}" -f $a.name, $a.label, $(if ($a.ipv4) { $a.ipv4 } else { '-' }), $role)
  }
}

function Set-QuickSetting([string]$k, [string]$v) {
  $field = $SetKeys[$k]
  if (-not $field) { throw "Unknown setting '$k'. One of: $($SetKeys.Keys -join ', ')" }
  $raw = Get-RawSettings
  $test = $raw.Clone(); $test[$field] = $v
  if ((Get-CleanSettings $test)[$field] -ne $v) {
    $opts = if ($Choices[$field]) { $Choices[$field] -join ', ' } elseif ($field -like '*_iface') { 'auto, <adapter name>' } else { '<id>' }
    throw "$k can be: $opts"
  }
  $raw[$field] = $v
  Save-RawSettings $raw
  Write-Host "$field = $v$(if (Get-WatcherProcess) { '  (the running watcher picks this up within 3 seconds)' })"
}

function Edit-List([string]$field, [string]$item, [bool]$add, [string]$re) {
  $item = $item.Trim().Trim('.')
  if ($item -notmatch $re) { throw "Not a valid entry: $item" }
  $raw = Get-RawSettings
  $items = @(@($raw[$field]) | Where-Object { $_ -is [string] -and $_ -ne $item })
  if ($add) { $items += $item }
  $raw[$field] = $items
  Save-RawSettings $raw
  Write-Host $(if ($add) { "Added $item" } else { "Removed $item" })
}

function Install-SplitNet {
  if (-not (Test-Admin)) { throw 'Run this from an Administrator PowerShell.' }
  New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
  Copy-Item -Force (Join-Path $Here 'splitnet.ps1') $InstallDir
  Copy-Item -Force (Find-Template) (Join-Path $InstallDir 'config.template.json')
  $sb = Join-Path $Here 'sing-box.exe'
  if (Test-Path $sb) { Copy-Item -Force $sb $InstallDir }
  $tray = @((Join-Path $Here 'SplitNetTray.exe'), (Join-Path $Here 'tray\bin\Release\net48\SplitNetTray.exe')) | Where-Object { Test-Path $_ } | Select-Object -First 1
  if ($tray) { Copy-Item -Force $tray $InstallDir }
  # Program Files is admin-only already; the state folder gets the same treatment.
  Initialize-StateDir
  # Like the Mac version, SplitNet itself stays off after a restart until you press Start; only the
  # tray icon opens at sign-in. Task Scheduler's defaults would stop it on battery and after 3 days.
  $always = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew
  if ($tray) {
    $exe = Join-Path $InstallDir 'SplitNetTray.exe'
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    Register-ScheduledTask -Force -TaskName $TaskName -Action (New-ScheduledTaskAction -Execute $exe) `
      -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $user) -Settings $always `
      -Principal (New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest) `
      -Description 'The SplitNet tray icon, as administrator without a prompt.' | Out-Null
    Write-Host "Installed to $InstallDir. The tray icon opens at sign-in (task '$TaskName'); open it now with:"
    Write-Host "  Start-ScheduledTask '$TaskName'"
  } else {
    Write-Host "Installed to $InstallDir (no SplitNetTray.exe found next to this script: build windows\tray, or use the commands)."
  }
  if (-not (Test-Path (Join-Path $InstallDir 'sing-box.exe'))) { Write-Host "Put sing-box.exe in $InstallDir (https://github.com/SagerNet/sing-box/releases)." -ForegroundColor Yellow }
}

function Uninstall-SplitNet {
  if (-not (Test-Admin)) { throw 'Run this from an Administrator PowerShell.' }
  Stop-Watcher
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
  Get-Process SplitNetTray -ErrorAction SilentlyContinue | Stop-Process -Force
  if (Test-Path $InstallDir) { Remove-Item -Recurse -Force $InstallDir }
  Write-Host "SplitNet removed. Settings and logs are still in $StateDir (delete it if you won't reinstall)."
}

function Invoke-Main {
  if ($NextDnsId -or $WifiAdapter -or $PhoneAdapter) {
    $raw = Get-RawSettings
    if ($NextDnsId) { $raw.nextdns_id = $NextDnsId }
    if ($WifiAdapter) { $raw.wifi_iface = $WifiAdapter }
    if ($PhoneAdapter) { $raw.phone_iface = $PhoneAdapter }
    Save-RawSettings $raw
  }
  switch ($Action) {
    'start' { Start-Watcher }
    'restart' { Stop-Watcher; Start-Watcher }
    'stop' { Stop-Watcher }
    'watch' { if (-not (Test-Admin)) { throw 'Run this from an Administrator PowerShell.' }; Invoke-Watch }
    'status' { Show-Status }
    'links' { Show-Links }
    'set' { Set-QuickSetting $Key $Value }
    'add-domain' { Edit-List 'extra_domain_suffixes' $Key $true $DomainRe }
    'remove-domain' { Edit-List 'extra_domain_suffixes' $Key $false $DomainRe }
    'add-app' { Edit-List 'extra_process_names' $Key $true $ProcRe }
    'remove-app' { Edit-List 'extra_process_names' $Key $false $ProcRe }
    'keep-on-wifi' { Edit-List 'wifi_domain_suffixes' $Key (-not $Undo) $DomainRe }
    'refresh-rules' { Initialize-StateDir; $p = Update-RuleSets (Find-SingBox) -Force; if ($p) { $p } else { 'Category lists updated.' } }
    'config' {
      Initialize-StateDir
      $s = Get-Settings
      $links = Select-Links $s @(Get-Adapters)
      if (-not $links.wifi) { throw 'No Wi-Fi or Ethernet adapter is connected. Pick one: .\splitnet.ps1 set wifi "<name>"' }
      $sel = Get-Plan ($null -ne $links.phone) $links.wifi_phone ($null -ne $links.proton) $s.general
      Write-Utf8 $ConfigPath (Expand-Template (Get-Content -Raw (Find-Template)) (Get-ShapeValues $s $links @{} 'preview') $sel $s)
      Write-Host "Wrote $ConfigPath"
    }
    'install' { Install-SplitNet }
    'uninstall' { Uninstall-SplitNet }
    'version' { $Version }
  }
}

# Dot-sourcing (. .\splitnet.ps1) only loads the functions, for tests.
if ($MyInvocation.InvocationName -ne '.') { Invoke-Main }
