import Foundation
import SystemConfiguration
import Darwin

func validIPv4(_ s: String) -> Bool {
    var addr = in_addr()
    return s.withCString { inet_pton(AF_INET, $0, &addr) == 1 }
}

guard CommandLine.arguments.count >= 3,
      let targetPid = pid_t(CommandLine.arguments[1]),
      targetPid > 1,
      validIPv4(CommandLine.arguments[2]) else {
    fputs("Usage: splitnet-dns <singbox-pid> <dns-ipv4>\n", stderr)
    exit(2)
}

let dnsIP = CommandLine.arguments[2]
let ifaceName = CommandLine.arguments.count >= 4 ? CommandLine.arguments[3] : "utun19"
let localIP = (CommandLine.arguments.count >= 5 && validIPv4(CommandLine.arguments[4])) ? CommandLine.arguments[4] : dnsIP

if kill(targetPid, 0) != 0 && errno == ESRCH {
    exit(0)
}

let options = [kSCDynamicStoreUseSessionKeys: kCFBooleanTrue!] as CFDictionary
guard let store = SCDynamicStoreCreateWithOptions(nil, "local.splitnet.dns" as CFString, options, nil, nil) else {
    fputs("Failed to open SCDynamicStore session\n", stderr)
    exit(1)
}

let svcKey = "State:/Network/Service/SplitNet" as CFString
let dnsKey = "State:/Network/Service/SplitNet/DNS" as CFString
let ipv4Key = "State:/Network/Service/SplitNet/IPv4" as CFString
let proxiesKey = "State:/Network/Service/SplitNet/Proxies" as CFString
let vpnKey = "State:/Network/Service/SplitNet/VPN" as CFString

let svcDict = [
    "PrimaryRank": "Never",
    "ServiceIndex": 50
] as CFDictionary

func dnsDict(order: Int) -> CFDictionary {
    return [
        "InterfaceName": ifaceName,
        "ServerAddresses": [dnsIP],
        "SupplementalMatchDomains": [""],
        // Without an explicit order, macOS ranks catch-all resolvers by service order, and a VPN that
        // marks itself PrimaryRank First (Proton) sorts ahead of SplitNet. Lower wins; services
        // default to 100000 and up.
        "SupplementalMatchOrders": [order]
    ] as CFDictionary
}
var dnsOrder = 1000

let ipv4Dict = [
    "Addresses": [localIP],
    "InterfaceName": ifaceName,
    "Router": localIP,
    "ServerAddress": "127.0.0.1"
] as CFDictionary

let proxiesDict = [
    "FTPPassive": 1
] as CFDictionary

let vpnDict = [
    "Status": 7
] as CFDictionary

guard SCDynamicStoreSetValue(store, svcKey, svcDict),
      SCDynamicStoreSetValue(store, ipv4Key, ipv4Dict),
      SCDynamicStoreSetValue(store, proxiesKey, proxiesDict),
      SCDynamicStoreSetValue(store, vpnKey, vpnDict),
      SCDynamicStoreSetValue(store, dnsKey, dnsDict(order: dnsOrder)) else {
    fputs("Failed to set \(dnsKey) in SCDynamicStore\n", stderr)
    exit(1)
}

let shutdown: () -> Void = {
    SCDynamicStoreRemoveValue(store, dnsKey)
    SCDynamicStoreRemoveValue(store, vpnKey)
    SCDynamicStoreRemoveValue(store, proxiesKey)
    SCDynamicStoreRemoveValue(store, ipv4Key)
    SCDynamicStoreRemoveValue(store, svcKey)
    exit(0)
}

signal(SIGTERM, SIG_IGN)
signal(SIGINT, SIG_IGN)
signal(SIGHUP, SIG_IGN)

// SIGHUP: publish the resolver again with a slightly different order (1000 <-> 1001, both still
// ahead of every other service). macOS's resolver only rebuilds its DNS sessions when the DNS
// configuration changes, and a session that once got no answer (a lookup sing-box cancelled while
// switching links) keeps retrying into nothing; every app asking for that name then waits ~30 s.
let sigHupSrc = DispatchSource.makeSignalSource(signal: SIGHUP, queue: .main)
sigHupSrc.setEventHandler {
    dnsOrder = dnsOrder == 1000 ? 1001 : 1000
    if !SCDynamicStoreSetValue(store, dnsKey, dnsDict(order: dnsOrder)) {
        fputs("Failed to refresh \(dnsKey)\n", stderr)
    }
}
sigHupSrc.resume()

let sigTermSrc = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
sigTermSrc.setEventHandler(handler: shutdown)
sigTermSrc.resume()

let sigIntSrc = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
sigIntSrc.setEventHandler(handler: shutdown)
sigIntSrc.resume()

let procSrc = DispatchSource.makeProcessSource(identifier: targetPid, eventMask: .exit, queue: .main)
procSrc.setEventHandler(handler: shutdown)
procSrc.resume()

let pollTimer = DispatchSource.makeTimerSource(queue: .main)
pollTimer.schedule(deadline: .now() + .seconds(2), repeating: .seconds(2))
pollTimer.setEventHandler {
    if kill(targetPid, 0) != 0 && errno == ESRCH {
        shutdown()
    }
}
pollTimer.resume()

// Re-check once after attaching process monitor to close any startup race
if kill(targetPid, 0) != 0 && errno == ESRCH {
    shutdown()
}

dispatchMain()
