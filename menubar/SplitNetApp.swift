import Cocoa
import SwiftUI
import UniformTypeIdentifiers

// MARK: - Models & Preferences

enum SpeedUnit: String, CaseIterable {
    case bytes = "B/s"
    case bits = "bps"

    var label: String { rawValue }
}

enum MenuBarStyle: String, CaseIterable {
    case iconOnly = "iconOnly"
    case stackedTotal = "stackedTotal"
    case stackedSplit = "stackedSplit"

    var title: String {
        switch self {
        case .iconOnly: return "Icon"
        case .stackedTotal: return "↓/↑ Speed"
        case .stackedSplit: return "Wi-Fi / Cell"
        }
    }
}

enum IconTheme: String, CaseIterable {
    case colour
    case mono

    var title: String {
        switch self {
        case .colour: return "Colour"
        case .mono: return "Monochrome"
        }
    }
}

enum ChartScope: String, CaseIterable {
    case combined = "All"
    case wifi = "Wi-Fi"
    case cellular = "Cellular"
}

enum PopoverTab {
    case overview
    case howItWorks
    case settings
}

struct AppTrafficItem: Identifiable {
    var id: String { "\(process)::\(outbound)" }
    let process: String
    let outbound: String
    let count: Int
    let rxBps: Double
    let txBps: Double
    let download: Int64
    let upload: Int64
    let hosts: [String]
}

struct CustomRulesConfig {
    var defaultProcesses: [String] = ["steam", "steam_osx", "steamwebhelper", "ipcserver", "wine64-preloader", "wine64", "wine", "wineserver"]
    var defaultDomainsCount: Int = 16
    var extraProcessNames: [String] = []
    var extraPathRegex: [String] = []
    var extraDomainSuffixes: [String] = []
}

// MARK: - The phone's mobile network

/// What the iPhone says about its mobile network (5G, LTE, ...). Over USB the Mac learns nothing of
/// it, but the phone's Instant Hotspot Bluetooth advertisement carries its network type and signal,
/// and sharingd logs each one (several a minute while the phone is busy). `log stream` hands them over
/// as they come; `log show` fills in the last hour once at start. Same source as `splitnet status`.
final class PhoneNetworkFeed: @unchecked Sendable {
    private static let predicate = #"process == "sharingd" AND eventMessage CONTAINS "network type:""#
    private static let reportRE = try! NSRegularExpression(
        pattern: #"network type: ([^,]+), signal strength: (\d+), group: \d+, model iPhone"#)
    private static let timeRE = try! NSRegularExpression(pattern: #"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)"#)

    private let queue = DispatchQueue(label: "splitnet.phone-network")
    private let onReport: @Sendable (_ type: String, _ signal: Int, _ at: Date) -> Void
    private var proc: Process?
    private var buffer = Data()
    private var stopped = false

    init(onReport: @escaping @Sendable (_ type: String, _ signal: Int, _ at: Date) -> Void) {
        self.onReport = onReport
    }

    func start() {
        queue.async { [self] in
            stopped = false
            startStream()
            let seed = SplitNetStore.runCmd(
                "/usr/bin/log", ["show", "--style", "compact", "--last", "1h", "--predicate", Self.predicate],
                timeout: 20)
            if let last = Self.lastReport(in: seed) {
                onReport(last.type, last.signal, last.at)
            }
        }
    }

    func stop() {
        queue.sync {
            stopped = true
            proc?.terminate()
            proc = nil
        }
    }

    /// The last report in `log` output: (type, signal 0-4, when sharingd logged it).
    static func lastReport(in text: String) -> (type: String, signal: Int, at: Date)? {
        let df = DateFormatter()
        df.locale = Locale(identifier: "en_US_POSIX")
        df.dateFormat = "yyyy-MM-dd HH:mm:ss"
        var at: Date?
        var last: (type: String, signal: Int, at: Date)?
        for line in text.split(separator: "\n", omittingEmptySubsequences: true) {
            let s = String(line)
            let ns = s as NSString
            let all = NSRange(location: 0, length: ns.length)
            if let t = timeRE.firstMatch(in: s, range: all) {
                at = df.date(from: ns.substring(with: t.range(at: 1)))
            }
            for m in reportRE.matches(in: s, range: all) {
                let type = ns.substring(with: m.range(at: 1)).trimmingCharacters(in: .whitespaces)
                last = (type, Int(ns.substring(with: m.range(at: 2))) ?? 0, at ?? Date())
            }
        }
        return last
    }

    private func startStream() {
        guard !stopped, proc == nil else { return }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/log")
        p.arguments = ["stream", "--style", "compact", "--predicate", Self.predicate]
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = FileHandle.nullDevice
        pipe.fileHandleForReading.readabilityHandler = { [weak self] fh in
            let chunk = fh.availableData
            guard let self else { return }
            self.queue.async { self.consume(chunk) }
        }
        p.terminationHandler = { [weak self] _ in
            pipe.fileHandleForReading.readabilityHandler = nil
            // `log stream` ended (it shouldn't): start another in a while.
            self?.queue.asyncAfter(deadline: .now() + 30) { [weak self] in
                guard let self else { return }
                self.proc = nil
                self.startStream()
            }
        }
        do {
            try p.run()
            proc = p
        } catch {
            queue.asyncAfter(deadline: .now() + 60) { [weak self] in self?.startStream() }
        }
    }

    private func consume(_ chunk: Data) {
        guard !chunk.isEmpty else { return }
        buffer.append(chunk)
        guard let nl = buffer.lastIndex(of: UInt8(ascii: "\n")) else {
            if buffer.count > 1 << 20 { buffer.removeAll() }
            return
        }
        let text = String(decoding: buffer[buffer.startIndex..<nl], as: UTF8.self)
        buffer = Data(buffer[(nl + 1)...])
        if let r = Self.lastReport(in: text) {
            onReport(r.type, r.signal, Date())
        }
    }
}

// MARK: - Central Reactive Store

@MainActor
final class SplitNetStore: ObservableObject {
    static let maxSamples = 60

    @Published var running: Bool = false
    @Published var isBusyAction: Bool = false
    @Published var isCheckingHealth: Bool = false
    @Published var statusMessage: String?

    @Published var wifiDev: String = "en0"
    @Published var wifiIP: String = "-"
    @Published var wifiPublicIP: String = "-"
    @Published var wifiActive: Bool = false
    @Published var wifiRxBps: Double = 0
    @Published var wifiTxBps: Double = 0
    @Published var wifiSessionDown: Int64 = 0
    @Published var wifiSessionUp: Int64 = 0
    @Published var wifiLatencyMs: Int?
    @Published var wifiPingMs: Double?
    @Published var wifiJitterMs: Double?
    @Published var wifiLossPct: Double?

    @Published var cellDev: String = "en7"
    @Published var cellLabel: String = "iPhone USB"
    @Published var cellIP: String = "-"
    @Published var cellPublicIP: String = "-"
    @Published var cellActive: Bool = false
    @Published var cellRxBps: Double = 0
    @Published var cellTxBps: Double = 0
    @Published var cellSessionDown: Int64 = 0
    @Published var cellSessionUp: Int64 = 0
    @Published var cellLatencyMs: Int?
    @Published var cellPingMs: Double?
    @Published var cellJitterMs: Double?
    @Published var cellLossPct: Double?

    @Published var peakRxBps: Double = 0
    @Published var peakTxBps: Double = 0
    @Published var nextdnsLatencyMs: Int?
    @Published var isPinging: Bool = false

    // Live 60s rolling chart buffers (in bytes/sec)
    @Published var wifiRxHistory: [Double] = Array(repeating: 0, count: maxSamples)
    @Published var wifiTxHistory: [Double] = Array(repeating: 0, count: maxSamples)
    @Published var cellRxHistory: [Double] = Array(repeating: 0, count: maxSamples)
    @Published var cellTxHistory: [Double] = Array(repeating: 0, count: maxSamples)

    @Published var routedSessionDown: Int64 = 0
    @Published var routedSessionUp: Int64 = 0
    @Published var apps: [AppTrafficItem] = []

    // Verification & DNS health
    @Published var nextdnsID: String = ""
    @Published var steam5GOnly: Bool = false
    /// Route Through: "auto" (Proton first, Cloudflare WARP standing in while it isn't connected),
    /// "warp" (WARP first for everything it can carry) or "splitnet" (SplitNet only, never WARP).
    @Published var routeVia: String = "auto"

    /// The phone's mobile network as it last reported it ("5G", "LTE", "None", ...), its signal (0-4)
    /// and when. phoneOnWifi: the Mac's Wi-Fi is the phone's hotspot (from the watcher's mode file).
    @Published var phoneNetType: String?
    @Published var phoneNetSignal: Int = 0
    @Published var phoneNetAt: Date?
    var phoneOnWifi = false
    private var phoneFeed: PhoneNetworkFeed?

    /// A report older than this doesn't count (Bluetooth off, phone gone), as in `splitnet` (PHONE_NET_FRESH).
    static let phoneNetFresh: TimeInterval = 15 * 60

    /// "5G" or "LTE" for the menu bar while the phone is connected and has said recently which network
    /// it is on; nil otherwise (including when it has no mobile network at all).
    var phoneNetBadge: String? {
        guard cellActive || phoneOnWifi, let t = phoneNetType, let at = phoneNetAt,
              Date().timeIntervalSince(at) < Self.phoneNetFresh else { return nil }
        return Self.phoneNetLabel(t)
    }

    nonisolated static func phoneNetLabel(_ type: String) -> String? {
        let t = type.trimmingCharacters(in: .whitespaces).uppercased()
        if t.isEmpty || t == "NONE" { return nil }
        if t.hasPrefix("5G") { return "5G" }
        if t == "LTE" || t.hasPrefix("4G") { return "LTE" }
        return String(t.prefix(3))
    }

    func startPhoneNetworkFeed() {
        guard phoneFeed == nil else { return }
        let feed = PhoneNetworkFeed { [weak self] type, signal, at in
            Task { @MainActor [weak self] in
                guard let self else { return }
                if let prev = self.phoneNetAt, at < prev { return }  // the seed arrived after a live report
                let changed = self.phoneNetType != type || self.phoneNetSignal != signal
                self.phoneNetType = type
                self.phoneNetSignal = signal
                self.phoneNetAt = at
                if changed { self.onMenuBarNeedsRedraw?() }
            }
        }
        phoneFeed = feed
        feed.start()
    }

    func stopPhoneNetworkFeed() {
        phoneFeed?.stop()
        phoneFeed = nil
    }

    /// Quick picks (right-click menu): everyday traffic "proton" or "wifi" (proton_scope all/blocked),
    /// blocked sites "auto" (Proton first) or "off" (phone only), and Proton kill-switch "auto"/"on"/"off".
    @Published var everydayVia: String = "proton"
    @Published var protonMode: String = "auto"
    @Published var protonKillswitch: String = "auto"
    @Published var nextdnsAppState: String = "Checking…"
    @Published var nextdnsOk: Bool? = nil
    @Published var nextdnsSummary: String = "Checking…"
    @Published var cellNextdnsOk: Bool? = nil
    @Published var cellNextdnsSummary: String = ""
    @Published var helperReady: Bool = false
    @Published var steamCellOk: Bool? = nil
    @Published var steamCellDetail: String = "Checking…"
    @Published var steamCellMs: Int?
    @Published var steamWifiBlocked: Bool? = nil
    @Published var issues: [String] = []
    @Published var lastCheckTime: Date?
    @Published var rules = CustomRulesConfig()
    @Published var needsRestartNotice: Bool = false
    @Published var protonConnected: Bool = false
    @Published var protonIface: String = ""
    @Published var protonNoData: Bool = false
    @Published var protonSlow: Bool = false
    @Published var protonHold: Bool = false
    @Published var steamRoute: String = ""
    /// Other game/app downloads (launchers, App Store, game patches) and game services/sign-in.
    @Published var downloadsRoute: String = ""
    @Published var gamesRoute: String = ""
    @Published var blockedRoute: String = ""
    @Published var generalRoute: String = "wifi"
    @Published var dnsRoute: String = "wifi"
    @Published var phoneNoData: Bool = false
    @Published var phoneNot5G: Bool = false
    @Published var learnedCount: Int = 0
    @Published var learnedRecent: [String] = []

    // UI Preferences & Navigation
    @Published var activeTab: PopoverTab = .overview
    @Published var chartScope: ChartScope = .combined
    @Published var domainInput: String = ""
    @Published var speedUnit: SpeedUnit {
        didSet {
            UserDefaults.standard.set(speedUnit.rawValue, forKey: "speedUnit")
            onMenuBarNeedsRedraw?()
        }
    }
    @Published var menuBarStyle: MenuBarStyle {
        didSet {
            UserDefaults.standard.set(menuBarStyle.rawValue, forKey: "menuBarStyle")
            onMenuBarNeedsRedraw?()
        }
    }
    @Published var iconTheme: IconTheme {
        didSet {
            UserDefaults.standard.set(iconTheme.rawValue, forKey: "iconTheme")
            onMenuBarNeedsRedraw?()
        }
    }
    @Published var launchAtLogin: Bool = false

    var onMenuBarNeedsRedraw: (() -> Void)?
    var onPopoverBehaviorLock: ((Bool) -> Void)?
    var onQuitRequested: (() -> Void)?

    // Internal polling state
    private let pollQueue = DispatchQueue(label: "local.splitnet.poll", qos: .utility)
    private let checkQueue = DispatchQueue(label: "local.splitnet.checks", qos: .utility)
    /// Warnings from the last health check, by `issueKey`. A warning shows only once two checks in a
    /// row report it: just after a start, a restart or the phone joining, macOS takes a few seconds to
    /// rank SplitNet's resolver first and give the phone its scoped default route, and a single check
    /// caught in that gap kept a false warning up until the next check, 30 s or more later.
    private var lastCheckIssueKeys: Set<String> = []
    private var scheduledHealthWork: DispatchWorkItem?
    private var healthRecheckQueued = false
    private var healthCheckGeneration: Int = 0
    private var hasFastStatsBaseline = false
    private var prevBytes: [String: (rx: Int64, tx: Int64, ts: Date)] = [:]
    private var sessionBaselines: [String: (rx: Int64, tx: Int64)] = [:]
    private var prevConnBytes: [String: (dl: Int64, ul: Int64, ts: Date)] = [:]
    private var cachedIfaces: (wifi: String, cell: String, cellLabel: String, fetchedAt: Date)?
    private var fastStatsInFlight = false
    private var fastStatsRedetectPending = false
    /// When the routes last came from the watcher's mode file (see readModeRoutes).
    private var routesFromModeAt: Date = .distantPast

    let homeDir = FileManager.default.homeDirectoryForCurrentUser.path
    var splitnetBin: String { "\(homeDir)/.local/bin/splitnet" }
    var helperCtlBin: String { "/usr/local/libexec/splitnet-ctl" }
    var configDir: String { "\(homeDir)/.config/sing-box" }
    var secretPath: String { "\(configDir)/api-secret" }
    var customAppsPath: String { "\(configDir)/custom-apps.json" }
    var logPath: String {
        let hlog = "/var/db/splitnet/splitnet.log"
        let ulog = "\(configDir)/splitnet.log"
        let fm = FileManager.default
        if fm.fileExists(atPath: hlog) {
            if !fm.fileExists(atPath: ulog) { return hlog }
            let d1 = (try? fm.attributesOfItem(atPath: hlog)[.modificationDate] as? Date) ?? .distantPast
            let d2 = (try? fm.attributesOfItem(atPath: ulog)[.modificationDate] as? Date) ?? .distantPast
            if d1 >= d2 { return hlog }
        }
        return ulog
    }
    var launchAgentPath: String { "\(homeDir)/Library/LaunchAgents/local.splitnet.menubar.plist" }

    init() {
        let savedUnit = UserDefaults.standard.string(forKey: "speedUnit").flatMap(SpeedUnit.init(rawValue:)) ?? .bytes
        self.speedUnit = savedUnit
        let savedStyle = UserDefaults.standard.string(forKey: "menuBarStyle").flatMap(MenuBarStyle.init(rawValue:)) ?? .iconOnly
        self.menuBarStyle = savedStyle
        self.iconTheme = UserDefaults.standard.string(forKey: "iconTheme").flatMap(IconTheme.init(rawValue:)) ?? .colour
        self.launchAtLogin = FileManager.default.fileExists(atPath: "\(homeDir)/Library/LaunchAgents/local.splitnet.menubar.plist")
        self.helperReady = Self.isHelperReady()
        reloadCustomAppsLocal()
    }

    nonisolated static func extractBuildTag(at path: String) -> String? {
        guard let fh = FileHandle(forReadingAtPath: path) else { return nil }
        defer { try? fh.close() }
        guard let data = try? fh.read(upToCount: 2048),
              let text = String(data: data, encoding: .utf8) else { return nil }
        for line in text.components(separatedBy: .newlines) {
            let s = line.trimmingCharacters(in: .whitespaces)
            if s.hasPrefix("SPLITNET_BUILD"), let eq = s.firstIndex(of: "=") {
                return s[s.index(after: eq)...]
                    .trimmingCharacters(in: CharacterSet.whitespaces.union(CharacterSet(charactersIn: "\"'")))
            }
        }
        return nil
    }

    nonisolated static func isHelperReady() -> Bool {
        let ctl = "/usr/local/libexec/splitnet-ctl"
        let dnsHelper = "/usr/local/libexec/splitnet-dns"
        let singBox = "/usr/local/libexec/splitnet/sing-box"  // root's own copy, made by install-helper
        guard FileManager.default.fileExists(atPath: ctl),
              FileManager.default.fileExists(atPath: dnsHelper),
              FileManager.default.fileExists(atPath: singBox) else { return false }
        let binPath = "\(NSHomeDirectory())/.local/bin/splitnet"
        if let expected = extractBuildTag(at: binPath),
           extractBuildTag(at: ctl) != expected {
            return false
        }
        let res = runCmdExit("/usr/bin/sudo", ["-n", "-l", ctl, "start"], timeout: 2.0)
        return res.code == 0
    }

    // MARK: - Computed View Metrics

    var displayDownloadBps: Double {
        switch chartScope {
        case .combined: return wifiRxBps + cellRxBps
        case .wifi: return wifiRxBps
        case .cellular: return cellRxBps
        }
    }

    var displayUploadBps: Double {
        switch chartScope {
        case .combined: return wifiTxBps + cellTxBps
        case .wifi: return wifiTxBps
        case .cellular: return cellTxBps
        }
    }

    var chartDownloadSeries: [Double] {
        switch chartScope {
        case .combined: return zip(wifiRxHistory, cellRxHistory).map(+)
        case .wifi: return wifiRxHistory
        case .cellular: return cellRxHistory
        }
    }

    var chartUploadSeries: [Double] {
        switch chartScope {
        case .combined: return zip(wifiTxHistory, cellTxHistory).map(+)
        case .wifi: return wifiTxHistory
        case .cellular: return cellTxHistory
        }
    }

    var totalSessionDown: Int64 { wifiSessionDown + cellSessionDown }
    var totalSessionUp: Int64 { wifiSessionUp + cellSessionUp }

    // MARK: - Formatting

    func formatRate(_ bytesPerSec: Double, compact: Bool = false) -> String {
        let clamped = max(0, bytesPerSec)
        switch speedUnit {
        case .bytes:
            if clamped < 1 {
                return compact ? "0B" : "0 B/s"
            }
            if compact {
                // At most 4 characters, so the menu bar item keeps a fixed, tight width.
                if clamped < 999.5 { return String(format: "%.0fB", clamped) }
                let k = clamped / 1024
                if k < 999.5 { return String(format: "%.0fK", max(1, k)) }
                let m = clamped / (1024 * 1024)
                if m < 9.95 { return String(format: "%.1fM", m) }
                if m < 999.5 { return String(format: "%.0fM", m) }
                return String(format: "%.1fG", clamped / (1024 * 1024 * 1024))
            }
            if clamped < 1024 {
                return String(format: "%.0f B/s", clamped)
            }
            if clamped < 1024 * 1024 {
                return String(format: "%.0f KB/s", clamped / 1024)
            }
            if clamped < 1024 * 1024 * 1024 {
                let m = clamped / (1024 * 1024)
                return m >= 100 ? String(format: "%.0f MB/s", m) : String(format: "%.1f MB/s", m)
            }
            return String(format: "%.2f GB/s", clamped / (1024 * 1024 * 1024))
        case .bits:
            let bps = clamped * 8.0
            if bps < 1 {
                return compact ? "0b" : "0 bps"
            }
            if compact {
                if bps < 999.5 { return String(format: "%.0fb", bps) }
                let k = bps / 1000
                if k < 999.5 { return String(format: "%.0fK", k) }
                let m = bps / 1_000_000
                if m < 9.95 { return String(format: "%.1fM", m) }
                if m < 999.5 { return String(format: "%.0fM", m) }
                return String(format: "%.1fG", bps / 1_000_000_000)
            }
            if bps < 1000 {
                return String(format: "%.0f bps", bps)
            }
            if bps < 1_000_000 {
                return String(format: "%.0f Kbps", bps / 1000)
            }
            if bps < 1_000_000_000 {
                let m = bps / 1_000_000
                return m >= 100 ? String(format: "%.0f Mbps", m) : String(format: "%.1f Mbps", m)
            }
            return String(format: "%.2f Gbps", bps / 1_000_000_000)
        }
    }

    func formatChartScale(_ bytesPerSec: Double) -> String {
        switch speedUnit {
        case .bytes:
            if bytesPerSec < 1024 * 1024 {
                return String(format: "%.0f KB/s", bytesPerSec / 1024)
            }
            if bytesPerSec < 1024 * 1024 * 1024 {
                let m = bytesPerSec / (1024 * 1024)
                return (abs(m - m.rounded()) < 0.05) ? String(format: "%.0f MB/s", m.rounded()) : String(format: "%.1f MB/s", m)
            }
            let g = bytesPerSec / (1024 * 1024 * 1024)
            return (abs(g - g.rounded()) < 0.05) ? String(format: "%.0f GB/s", g.rounded()) : String(format: "%.1f GB/s", g)
        case .bits:
            let bps = bytesPerSec * 8.0
            if bps < 1_000_000 {
                return String(format: "%.0f Kbps", bps / 1000)
            }
            let m = bps / 1_000_000
            return (abs(m - m.rounded()) < 0.05) ? String(format: "%.0f Mbps", m.rounded()) : String(format: "%.1f Mbps", m)
        }
    }

    func chartScaleCeilingBps(for maxVal: Double) -> Double {
        let stepsBytes: [Double] = [
            128 * 1024, 512 * 1024,
            1 * 1024 * 1024, 5 * 1024 * 1024, 10 * 1024 * 1024,
            25 * 1024 * 1024, 50 * 1024 * 1024, 100 * 1024 * 1024,
            250 * 1024 * 1024, 500 * 1024 * 1024, 1024 * 1024 * 1024
        ]
        let stepsBitsBytes: [Double] = [
            125_000, 625_000, 1_250_000, 3_125_000, 6_250_000,
            12_500_000, 31_250_000, 62_500_000, 125_000_000
        ]
        let steps = (speedUnit == .bytes) ? stepsBytes : stepsBitsBytes
        let padded = max(maxVal * 1.15, steps[0] * 0.5)
        for s in steps where padded <= s { return s }
        return max(padded, steps.last!)
    }

    static func fmtBytes(_ b: Int64) -> String {
        let units = ["B", "KB", "MB", "GB", "TB"]
        var val = Double(max(0, b))
        var idx = 0
        while val >= 1024 && idx < units.count - 1 {
            val /= 1024
            idx += 1
        }
        if idx == 0 { return "\(max(0, b)) B" }
        return val >= 100 ? String(format: "%.0f %@", val, units[idx]) : String(format: "%.1f %@", val, units[idx])
    }

    // MARK: - Polling & Checks

    func refreshFastStats(forceIfaceRedetect: Bool = false) {
        // One refresh at a time. The timer fires every second; when a refresh took longer, each tick
        // used to queue another behind it, and the backlog grew for as long as the app ran (the
        // popover ended up hours behind, and every late refresh still redrew it).
        if forceIfaceRedetect { fastStatsRedetectPending = true }
        if fastStatsInFlight { return }
        fastStatsInFlight = true
        let redetect = fastStatsRedetectPending
        fastStatsRedetectPending = false
        let secretPathCopy = secretPath
        let cached = cachedIfaces
        let prevConnSnap = prevConnBytes
        pollQueue.async { [weak self] in
            let running = Self.checkSingBoxRunning()
            let ifaces: (wifi: String, cell: String, cellLabel: String)
            if !redetect, let c = cached, Date().timeIntervalSince(c.fetchedAt) < 12 {
                ifaces = (c.wifi, c.cell, c.cellLabel)
            } else {
                let d = Self.detectInterfaces()
                ifaces = d
                Task { @MainActor [weak self] in
                    self?.cachedIfaces = (d.wifi, d.cell, d.cellLabel, Date())
                }
            }

            let wifiInfo = Self.readIfaceIPAndActive(ifaces.wifi)
            let cellInfo = Self.readIfaceIPAndActive(ifaces.cell)
            let protonDev = Self.protonTunnel()
            let modeRoutes = running ? Self.readModeRoutes() : nil
            let netMap = Self.readNetstatBytes()
            let now = Date()

            let clashData: (items: [(proc: String, out: String, count: Int, dl: Int64, ul: Int64, rxBps: Double, txBps: Double, hosts: [String])], downTot: Int64, upTot: Int64, nextPrev: [String: (dl: Int64, ul: Int64, ts: Date)])
            if running {
                clashData = Self.fetchClashConnections(secretPath: secretPathCopy, prevMap: prevConnSnap, now: now)
            } else {
                clashData = ([], 0, 0, [:])
            }

            Task { @MainActor [weak self] in
                guard let self = self else { return }
                self.fastStatsInFlight = false
                self.prevConnBytes = clashData.nextPrev

                let wRates = self.computeRatesAndSession(ifaces.wifi, netMap: netMap, now: now)
                let cRates = self.computeRatesAndSession(ifaces.cell, netMap: netMap, now: now)

                let wasRunning = self.running
                let wasWifiActive = self.wifiActive
                let wasCellActive = self.cellActive
                let wasProton = self.protonConnected
                let wasSteamRoute = self.steamRoute
                let wasGeneralRoute = self.generalRoute
                let wasDnsRoute = self.dnsRoute
                let wasPhoneNoData = self.phoneNoData
                let wasProtonNoData = self.protonNoData
                let wasProtonHold = self.protonHold
                let hadBaseline = self.hasFastStatsBaseline
                self.hasFastStatsBaseline = true

                // Proton and the routes, every second: the health check took 15-30 s and ran every 30 s,
                // so "Proton on" and "Blocked → Proton" stayed up to a minute after Proton disconnected,
                // and for good while a full phone link made the check overrun its timeout.
                if self.protonConnected != (protonDev != nil) { self.protonConnected = protonDev != nil }
                if self.protonIface != (protonDev ?? "") { self.protonIface = protonDev ?? "" }
                if let rt = modeRoutes {
                    let steam = rt["steam"] as? String ?? "", blocked = rt["blocked"] as? String ?? ""
                    let general = rt["general"] as? String ?? "wifi"
                    let dns = rt["dns"] as? String ?? "wifi"
                    if self.steamRoute != steam { self.steamRoute = steam }
                    let downloads = rt["downloads"] as? String ?? "", games = rt["games_online"] as? String ?? ""
                    if self.downloadsRoute != downloads { self.downloadsRoute = downloads }
                    if self.gamesRoute != games { self.gamesRoute = games }
                    if self.blockedRoute != blocked { self.blockedRoute = blocked }
                    if self.generalRoute != general { self.generalRoute = general }
                    if self.dnsRoute != dns { self.dnsRoute = dns }
                    self.phoneNoData = (rt["phone_no_data"] as? Bool) ?? false
                    self.phoneNot5G = (rt["phone_not_5g"] as? Bool) ?? false
                    self.protonNoData = (rt["proton_no_data"] as? Bool) ?? false
                    self.protonHold = (rt["proton_hold"] as? Bool) ?? false
                    self.protonSlow = (rt["proton_slow"] as? Bool) ?? false
                    self.routesFromModeAt = Date()
                } else if !running {
                    self.phoneNoData = false
                    self.phoneNot5G = false
                    self.protonNoData = false
                    self.protonHold = false
                    self.protonSlow = false
                    self.generalRoute = "wifi"
                }
                self.phoneOnWifi = (modeRoutes?["wifi_phone"] as? Bool) ?? false

                self.running = running
                if wasRunning != running {
                    self.needsRestartNotice = false
                }

                self.wifiDev = ifaces.wifi
                self.wifiActive = wifiInfo.active
                self.wifiIP = wifiInfo.ip ?? "-"
                self.wifiRxBps = wRates.0
                self.wifiTxBps = wRates.1
                self.wifiSessionDown = wRates.2
                self.wifiSessionUp = wRates.3

                self.cellDev = ifaces.cell
                self.cellLabel = ifaces.cellLabel
                self.cellActive = cellInfo.active
                self.cellIP = cellInfo.ip ?? "-"
                self.cellRxBps = cRates.0
                self.cellTxBps = cRates.1
                self.cellSessionDown = cRates.2
                self.cellSessionUp = cRates.3

                if !cellInfo.active {
                    self.cellPublicIP = "Inactive"
                    self.cellLatencyMs = nil
                    self.cellPingMs = nil
                    self.cellJitterMs = nil
                    self.cellLossPct = nil
                    self.steamCellOk = nil
                    self.steamCellDetail = "Hotspot inactive"
                    self.steamCellMs = nil
                    self.cellNextdnsOk = nil
                    self.cellNextdnsSummary = ""
                }

                if hadBaseline {
                    let runningChanged = wasRunning != running
                    let linkChanged = wasCellActive != cellInfo.active || wasWifiActive != wifiInfo.active || wasProton != self.protonConnected
                    let routeChanged = (wasSteamRoute != self.steamRoute || wasGeneralRoute != self.generalRoute
                                        || wasDnsRoute != self.dnsRoute || wasPhoneNoData != self.phoneNoData
                                        || wasProtonNoData != self.protonNoData || wasProtonHold != self.protonHold)
                    if runningChanged {
                        // External `splitnet start/stop/restart/update`: drop stale warnings at once
                        // and recheck after macOS settles DNS and scoped routes.
                        self.healthCheckGeneration &+= 1
                        self.issues = []
                        self.lastCheckIssueKeys = []
                        self.scheduleHealthCheck(after: running ? 2.0 : 0.5, force: true)
                    } else if linkChanged || routeChanged {
                        self.healthCheckGeneration &+= 1
                        self.scheduleHealthCheck(after: 1.5, force: true)
                    }
                }

                Self.appendSample(&self.wifiRxHistory, wRates.0)
                Self.appendSample(&self.wifiTxHistory, wRates.1)
                Self.appendSample(&self.cellRxHistory, cRates.0)
                Self.appendSample(&self.cellTxHistory, cRates.1)
                self.peakRxBps = max(self.peakRxBps, wRates.0 + cRates.0)
                self.peakTxBps = max(self.peakTxBps, wRates.1 + cRates.1)

                self.routedSessionDown = clashData.downTot
                self.routedSessionUp = clashData.upTot
                self.apps = clashData.items.map {
                    AppTrafficItem(process: $0.proc, outbound: $0.out, count: $0.count, rxBps: $0.rxBps, txBps: $0.txBps, download: $0.dl, upload: $0.ul, hosts: $0.hosts)
                }

                self.onMenuBarNeedsRedraw?()
            }
        }
    }

    private func computeRatesAndSession(
        _ dev: String,
        netMap: [String: (rx: Int64, tx: Int64)],
        now: Date
    ) -> (Double, Double, Int64, Int64) {
        guard let cur = netMap[dev] else { return (0, 0, 0, 0) }
        if sessionBaselines[dev] == nil {
            sessionBaselines[dev] = (cur.rx, cur.tx)
        }
        if let base = sessionBaselines[dev], cur.rx < base.rx || cur.tx < base.tx {
            sessionBaselines[dev] = (0, 0)
        }
        let base = sessionBaselines[dev] ?? (cur.rx, cur.tx)
        let sessDown = max(0, cur.rx - base.rx)
        let sessUp = max(0, cur.tx - base.tx)

        defer { prevBytes[dev] = (cur.rx, cur.tx, now) }
        guard let prev = prevBytes[dev] else {
            return (0, 0, sessDown, sessUp)
        }
        let dt = max(0.25, now.timeIntervalSince(prev.ts))
        let rxRate = cur.rx >= prev.rx ? Double(cur.rx - prev.rx) / dt : 0
        let txRate = cur.tx >= prev.tx ? Double(cur.tx - prev.tx) / dt : 0
        return (rxRate, txRate, sessDown, sessUp)
    }

    private static func appendSample(_ arr: inout [Double], _ value: Double) {
        arr.append(value)
        if arr.count > maxSamples {
            arr.removeFirst(arr.count - maxSamples)
        }
    }

    func refreshLivePingAsync() {
        if isPinging { return }
        let wDev = wifiDev
        let wOn = wifiActive
        let cDev = cellDev
        let cOn = cellActive
        guard wOn || cOn else { return }
        isPinging = true
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let group = DispatchGroup()
            var wRes: (avg: Double, jitter: Double, loss: Double)?
            var cRes: (avg: Double, jitter: Double, loss: Double)?

            if wOn {
                group.enter()
                DispatchQueue.global(qos: .utility).async {
                    wRes = Self.runPing(dev: wDev)
                    group.leave()
                }
            }
            if cOn {
                group.enter()
                DispatchQueue.global(qos: .utility).async {
                    cRes = Self.runPing(dev: cDev)
                    group.leave()
                }
            }
            group.wait()

            Task { @MainActor [weak self] in
                guard let self = self else { return }
                self.isPinging = false
                if wOn, let r = wRes {
                    self.wifiPingMs = r.avg
                    self.wifiJitterMs = r.jitter
                    self.wifiLossPct = r.loss
                } else if !wOn {
                    self.wifiPingMs = nil
                    self.wifiJitterMs = nil
                    self.wifiLossPct = nil
                }
                if cOn, let r = cRes {
                    self.cellPingMs = r.avg
                    self.cellJitterMs = r.jitter
                    self.cellLossPct = r.loss
                } else if !cOn {
                    self.cellPingMs = nil
                    self.cellJitterMs = nil
                    self.cellLossPct = nil
                }
            }
        }
    }

    nonisolated private static func runPing(dev: String, host: String = "1.1.1.1") -> (avg: Double, jitter: Double, loss: Double)? {
        let out = runCmd("/sbin/ping", ["-b", dev, "-c", "3", "-i", "0.2", "-W", "1000", "-q", host], timeout: 3.0)
        guard !out.isEmpty else { return nil }
        var lossPct = 100.0
        for line in out.components(separatedBy: .newlines) {
            if line.contains("packet loss"),
               let pctRange = line.range(of: #"[0-9]+(?:\.[0-9]+)?%"#, options: .regularExpression) {
                let s = line[pctRange].replacingOccurrences(of: "%", with: "")
                lossPct = Double(s) ?? 100.0
            }
            if line.contains("round-trip min/avg/max/stddev"),
               let eq = line.range(of: "=") {
                let rhs = line[eq.upperBound...].trimmingCharacters(in: .whitespaces)
                let clean = rhs.replacingOccurrences(of: " ms", with: "")
                let nums = clean.split(separator: "/").compactMap { Double($0) }
                if nums.count >= 4 {
                    return (nums[1], nums[3], lossPct)
                }
            }
        }
        return nil
    }

    func scheduleHealthCheck(after delay: TimeInterval, force: Bool = false) {
        scheduledHealthWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            Task { @MainActor [weak self] in
                guard let self = self else { return }
                self.scheduledHealthWork = nil
                self.runHealthCheckAsync(force: force)
            }
        }
        scheduledHealthWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    func runHealthCheckAsync(force: Bool = false) {
        if isCheckingHealth {
            if force { healthRecheckQueued = true }
            return
        }
        scheduledHealthWork?.cancel()
        scheduledHealthWork = nil
        isCheckingHealth = true
        let gen = healthCheckGeneration
        let bin = splitnetBin
        checkQueue.async { [weak self] in
            let out = Self.runCmd(bin, ["json", "--checks"], timeout: 30)
            Task { @MainActor [weak self] in
                guard let self = self else { return }
                self.isCheckingHealth = false
                let queued = self.healthRecheckQueued
                self.healthRecheckQueued = false
                if gen != self.healthCheckGeneration {
                    // Links or running state changed while this check was in flight; discard stale
                    // results and re-run against the current state.
                    self.runHealthCheckAsync()
                    return
                }
                guard let data = out.data(using: .utf8),
                      let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                    if queued {
                        self.runHealthCheckAsync()
                    } else if !self.issues.isEmpty {
                        self.scheduleHealthCheck(after: 10)
                    }
                    return
                }
                self.applyHealthJSON(obj)
                if queued {
                    self.runHealthCheckAsync()
                }
            }
        }
    }

    /// A warning without the details that change from check to check (addresses, timings, counts),
    /// so the same problem matches across two checks.
    nonisolated static func issueKey(_ issue: String) -> String {
        issue.replacingOccurrences(of: #"\([^)]*\)|\d+"#, with: "", options: .regularExpression)
    }

    private func applyHealthJSON(_ obj: [String: Any]) {
        if let hr = obj["helper_ready"] as? Bool { self.helperReady = hr }
        if let ndId = obj["nextdns_id"] as? String { self.nextdnsID = ndId }
        if let ndApp = obj["nextdns_app"] as? String { self.nextdnsAppState = ndApp }
        let checks = obj["checks"] as? [String: Any] ?? [:]
        let reported = obj["issues"] as? [String] ?? []
        let keys = reported.map(Self.issueKey)
        let confirmed = zip(reported, keys).filter { lastCheckIssueKeys.contains($0.1) }.map { $0.0 }
        lastCheckIssueKeys = Set(keys)
        if self.issues != confirmed { self.issues = confirmed }
        if confirmed.count < reported.count {
            // Something new: check again shortly instead of waiting for the 30 s timer.
            scheduleHealthCheck(after: 5)
        } else if !self.issues.isEmpty {
            // While an orange warning is showing, recheck sooner so recovery turns green promptly.
            scheduleHealthCheck(after: 10)
        }
        // Proton comes from refreshFastStats; routes too, while the mode file can be read. This JSON
        // was gathered over the last 15-30 s and would put back what has changed since.
        if Date().timeIntervalSince(routesFromModeAt) > 5, let rt = obj["routes"] as? [String: Any] {
            self.steamRoute = rt["steam"] as? String ?? ""
            self.downloadsRoute = rt["downloads"] as? String ?? ""
            self.gamesRoute = rt["games_online"] as? String ?? ""
            self.blockedRoute = rt["blocked"] as? String ?? ""
            self.generalRoute = rt["general"] as? String ?? "wifi"
            self.dnsRoute = rt["dns"] as? String ?? "wifi"
            self.protonNoData = (rt["proton_no_data"] as? Bool) ?? false
            self.protonHold = (rt["proton_hold"] as? Bool) ?? false
            self.protonSlow = (rt["proton_slow"] as? Bool) ?? false
        }
        if let ln = obj["learned"] as? [String: Any] {
            self.learnedCount = ln["count"] as? Int ?? 0
            self.learnedRecent = ln["recent"] as? [String] ?? []
        }

        if let wi = checks["wifi_ip"] as? [String: Any] {
            if (wi["ok"] as? Bool) == true, let ip = wi["detail"] as? String {
                self.wifiPublicIP = ip
                self.wifiLatencyMs = wi["latency_ms"] as? Int
            } else {
                self.wifiPublicIP = "Unreachable"
                self.wifiLatencyMs = nil
            }
        }

        if let ci = checks["cell_ip"] as? [String: Any] {
            if (ci["ok"] as? Bool) == true, let ip = ci["detail"] as? String {
                self.cellPublicIP = ip
                self.cellLatencyMs = ci["latency_ms"] as? Int
            } else {
                let busy = (ci["busy"] as? Bool) == true
                self.cellPublicIP = busy ? "Busy" : (ci["detail"] as? String) == "inactive" ? "Inactive" : "Unreachable"
                self.cellLatencyMs = nil
            }
        }

        if let sn = checks["system_nextdns"] as? [String: Any] {
            let ok = (sn["ok"] as? Bool) == true
            self.nextdnsOk = ok
            self.nextdnsLatencyMs = ok ? (sn["latency_ms"] as? Int) : nil
            if ok, let d = sn["data"] as? [String: Any] {
                let proto = d["protocol"] as? String ?? "DOH"
                let srv = d["server"] as? String ?? ""
                self.nextdnsSummary = srv.isEmpty ? "\(proto) OK" : "\(proto) · \(srv)"
            } else {
                self.nextdnsSummary = sn["error"] as? String ?? "Check failed"
            }
        }

        if let wp = checks["wifi_ping"] as? [String: Any], (wp["ok"] as? Bool) == true {
            self.wifiPingMs = wp["avg_ms"] as? Double
            self.wifiJitterMs = wp["jitter_ms"] as? Double
            self.wifiLossPct = wp["loss_pct"] as? Double
        }

        if let cp = checks["cell_ping"] as? [String: Any], (cp["ok"] as? Bool) == true {
            self.cellPingMs = cp["avg_ms"] as? Double
            self.cellJitterMs = cp["jitter_ms"] as? Double
            self.cellLossPct = cp["loss_pct"] as? Double
        }

        if let cnd = checks["cell_nextdns_live"] as? [String: Any] {
            // "busy": a download fills the phone. "standby": DNS isn't using the phone (it goes over
            // Wi-Fi), so the phone failing it isn't a DNS problem. Neither turns the row red.
            let ok = (cnd["ok"] as? Bool) == true
            let busy = (cnd["busy"] as? Bool) == true
            let standby = (cnd["standby"] as? Bool) == true
            self.cellNextdnsOk = (busy || standby) ? nil : ok
            self.cellNextdnsSummary = ok ? "Cell ✓" : busy ? "Cell busy" : standby ? "Cell ✗, not in use" : "Cell ✗"
        } else {
            self.cellNextdnsOk = nil
            self.cellNextdnsSummary = ""
        }

        if let sc = checks["steam_cell"] as? [String: Any] {
            let ok = (sc["ok"] as? Bool) == true
            self.steamCellOk = (sc["busy"] as? Bool) == true ? nil : ok
            self.steamCellDetail = sc["detail"] as? String ?? (ok ? "HTTP 200" : "Fail")
            self.steamCellMs = ok ? (sc["latency_ms"] as? Int) : nil
        } else if !self.cellActive {
            self.steamCellOk = nil
            self.steamCellDetail = "Hotspot inactive"
            self.steamCellMs = nil
        }

        // Only present after `splitnet status --steam-wifi`: the periodic checks don't ask Steam over
        // Wi-Fi, since that shows the name to the Wi-Fi's firewall. Absent means unknown.
        self.steamWifiBlocked = (checks["steam_wifi"] as? [String: Any])?["blocked"] as? Bool

        if let r = obj["rules"] as? [String: Any] {
            var updated = CustomRulesConfig()
            if let dp = r["default_processes"] as? [String] { updated.defaultProcesses = dp }
            if let dd = r["default_domains"] as? [String] { updated.defaultDomainsCount = dd.count }
            updated.extraProcessNames = r["extra_process_names"] as? [String] ?? []
            updated.extraPathRegex = r["extra_process_path_regex"] as? [String] ?? []
            updated.extraDomainSuffixes = r["extra_domain_suffixes"] as? [String] ?? []
            self.rules = updated
        }

        self.lastCheckTime = Date()
        self.onMenuBarNeedsRedraw?()
    }

    func reloadCustomAppsLocal() {
        guard let data = try? Data(contentsOf: URL(fileURLWithPath: customAppsPath)),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
        var updated = rules
        if let nd = obj["nextdns_id"] as? String { nextdnsID = nd }
        steam5GOnly = obj["steam_5g_only"] as? Bool ?? false
        let via = obj["route_via"] as? String ?? "auto"
        routeVia = (via == "warp" || via == "splitnet") ? via : "auto"
        everydayVia = (obj["proton_scope"] as? String) == "blocked" ? "wifi" : "proton"
        protonMode = (obj["proton"] as? String) == "off" ? "off" : "auto"
        let ks = obj["proton_killswitch"] as? String ?? "auto"
        protonKillswitch = (ks == "on" || ks == "off") ? ks : "auto"
        updated.extraProcessNames = obj["extra_process_names"] as? [String] ?? []
        updated.extraPathRegex = obj["extra_process_path_regex"] as? [String] ?? []
        updated.extraDomainSuffixes = obj["extra_domain_suffixes"] as? [String] ?? []
        rules = updated
    }

    // MARK: - Actions

    func startSplitNet() { runPrivilegedSplitNet("start") }
    func stopSplitNet() { runPrivilegedSplitNet("stop") }
    func restartSplitNet() { runPrivilegedSplitNet("restart") }

    private func runPrivilegedSplitNet(_ subcommand: String) {
        if isBusyAction { return }
        statusMessage = nil

        if Self.isHelperReady() {
            executePasswordlessHelper(subcommand)
            return
        }

        let isUpdate = FileManager.default.fileExists(atPath: helperCtlBin)
        onPopoverBehaviorLock?(true)
        activateForeground()
        let alert = NSAlert()
        alert.messageText = isUpdate ? "Update SplitNet Helper?" : "Remove Future Admin Prompts?"
        alert.informativeText = isUpdate
            ? "SplitNet fixed Wi-Fi routing in /usr/local/libexec/splitnet-ctl. Authorize once to update the root helper so Start & Stop work without future password prompts."
            : "SplitNet creates macOS route utun19. Authorizing once installs a root-owned helper (/usr/local/libexec/splitnet-ctl) so Start & Stop never ask for a password again."
        alert.addButton(withTitle: isUpdate ? "Update Once & Continue" : "Authorize Once & Continue")
        alert.addButton(withTitle: "Ask This Time Only")
        alert.addButton(withTitle: "Cancel")
        let choice = alert.runModal()
        onPopoverBehaviorLock?(false)

        if choice == .alertThirdButtonReturn { return }
        if choice == .alertFirstButtonReturn {
            executeAppleScriptAdmin("\(splitnetBin) install-helper && \(helperCtlBin) \(subcommand)", subcommand: subcommand)
        } else {
            executeAppleScriptAdmin("\(splitnetBin) \(subcommand)", subcommand: subcommand)
        }
    }

    func installPasswordlessHelperOnly() {
        if isBusyAction { return }
        executeAppleScriptAdmin("\(splitnetBin) install-helper", subcommand: "install-helper")
    }

    func removePasswordlessHelper() {
        if isBusyAction { return }
        executeAppleScriptAdmin("\(splitnetBin) uninstall-helper", subcommand: "uninstall-helper")
    }

    private func executePasswordlessHelper(_ subcommand: String) {
        isBusyAction = true
        onMenuBarNeedsRedraw?()
        let ctl = helperCtlBin
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let res = Self.runCmdExit("/usr/bin/sudo", ["-n", ctl, subcommand], timeout: 25)
            Task { @MainActor [weak self] in
                guard let self = self else { return }
                self.isBusyAction = false
                self.helperReady = Self.isHelperReady()
                if res.code != 0 {
                    let line = res.output.trimmingCharacters(in: .whitespacesAndNewlines)
                    self.statusMessage = line.isEmpty ? "SplitNet \(subcommand) failed (exit \(res.code))." : line
                } else {
                    self.needsRestartNotice = false
                    if subcommand == "start" { self.sessionBaselines.removeAll() }
                }
                self.healthCheckGeneration &+= 1
                self.issues = []
                self.lastCheckIssueKeys = []
                self.refreshFastStats(forceIfaceRedetect: true)
                self.scheduleHealthCheck(after: subcommand == "stop" ? 0.5 : 2.0, force: true)
            }
        }
    }

    private func executeAppleScriptAdmin(_ shellCmd: String, subcommand: String) {
        isBusyAction = true
        onMenuBarNeedsRedraw?()
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let escaped = shellCmd.replacingOccurrences(of: "\"", with: "\\\"")
            let source = "do shell script \"\(escaped)\" with administrator privileges"
            var errDict: NSDictionary?
            let script = NSAppleScript(source: source)
            _ = script?.executeAndReturnError(&errDict)
            let errCode = errDict?[NSAppleScript.errorNumber] as? Int ?? 0
            let errMsg = errDict?[NSAppleScript.errorMessage] as? String

            Task { @MainActor [weak self] in
                guard let self = self else { return }
                self.isBusyAction = false
                self.helperReady = Self.isHelperReady()
                if errDict != nil {
                    if errCode != -128 {
                        self.statusMessage = errMsg ?? "Command failed"
                    }
                } else {
                    self.needsRestartNotice = false
                    if subcommand == "start" {
                        self.sessionBaselines.removeAll()
                    }
                }
                self.healthCheckGeneration &+= 1
                self.issues = []
                self.lastCheckIssueKeys = []
                self.refreshFastStats(forceIfaceRedetect: true)
                self.scheduleHealthCheck(after: subcommand == "stop" ? 0.5 : 2.0, force: true)
            }
        }
    }

    func chooseAndAddApp() {
        onPopoverBehaviorLock?(true)
        activateForeground()
        let panel = NSOpenPanel()
        panel.title = "Choose an App to Route via Cellular"
        panel.allowedContentTypes = [.application]
        panel.allowsMultipleSelection = false
        panel.directoryURL = URL(fileURLWithPath: "/Applications")
        let response = panel.runModal()
        onPopoverBehaviorLock?(false)

        guard response == .OK, let url = panel.url else { return }
        let out = Self.runCmd(splitnetBin, ["add-app", url.path], timeout: 10)
        reloadCustomAppsLocal()
        statusMessage = out.trimmingCharacters(in: .whitespacesAndNewlines)
        if running { needsRestartNotice = true }
    }

    /// The watcher re-reads the setting every few seconds, so no restart is needed.
    func setSteam5GOnly(_ on: Bool) {
        let out = Self.runCmd(splitnetBin, ["steam-5g-only", on ? "on" : "off"], timeout: 10)
        reloadCustomAppsLocal()
        statusMessage = out.trimmingCharacters(in: .whitespacesAndNewlines)
        refreshFastStats()
        scheduleHealthCheck(after: 2.0)
    }

    /// `splitnet route-via auto|warp|splitnet`. Choosing WARP also gets WARP connected (in its local
    /// proxy mode), which can take a few seconds, so it runs off the main thread. The watcher picks
    /// the change up within a few seconds, so no restart is needed. The command refuses (WARP not
    /// installed, or switched off in SplitNet's settings) without changing anything, and the setting
    /// is read back from the file either way.
    func setRouteVia(_ mode: String) {
        guard mode != routeVia else { return }
        let bin = splitnetBin
        statusMessage = mode == "warp" ? "Switching to Cloudflare WARP…" : nil
        Task.detached {
            let out = Self.runCmd(bin, ["route-via", mode], timeout: 40)
            await MainActor.run {
                self.reloadCustomAppsLocal()
                self.statusMessage = out.trimmingCharacters(in: .whitespacesAndNewlines)
                self.refreshFastStats()
                self.scheduleHealthCheck(after: 2.0)
            }
        }
    }

    /// `splitnet set KEY VALUE` (general wifi|proton, proton auto|off). The watcher re-reads the
    /// settings every few seconds, so no restart is needed.
    func setQuickSetting(_ key: String, _ value: String) {
        let out = Self.runCmd(splitnetBin, ["set", key, value], timeout: 10)
        reloadCustomAppsLocal()
        statusMessage = out.trimmingCharacters(in: .whitespacesAndNewlines)
        refreshFastStats()
        scheduleHealthCheck(after: 2.0)
    }

    func removeCustomApp(_ target: String) {
        let out = Self.runCmd(splitnetBin, ["remove-app", target], timeout: 10)
        reloadCustomAppsLocal()
        statusMessage = out.trimmingCharacters(in: .whitespacesAndNewlines)
        if running { needsRestartNotice = true }
    }

    func addCustomDomain(_ domain: String) {
        let clean = domain.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        let out = Self.runCmd(splitnetBin, ["add-domain", clean], timeout: 10)
        reloadCustomAppsLocal()
        statusMessage = out.trimmingCharacters(in: .whitespacesAndNewlines)
        if running { needsRestartNotice = true }
    }

    func removeCustomDomain(_ domain: String) {
        let out = Self.runCmd(splitnetBin, ["remove-domain", domain], timeout: 10)
        reloadCustomAppsLocal()
        statusMessage = out.trimmingCharacters(in: .whitespacesAndNewlines)
        if running { needsRestartNotice = true }
    }

    func setLaunchAtLogin(_ enabled: Bool) {
        let fm = FileManager.default
        if !enabled {
            try? fm.removeItem(atPath: launchAgentPath)
        } else {
            let appExec = Bundle.main.executablePath ?? "\(homeDir)/Applications/SplitNet.app/Contents/MacOS/SplitNet"
            let plist: [String: Any] = [
                "Label": "local.splitnet.menubar",
                "ProgramArguments": [appExec],
                "RunAtLoad": true,
                "ProcessType": "Interactive",
            ]
            let dir = (launchAgentPath as NSString).deletingLastPathComponent
            try? fm.createDirectory(atPath: dir, withIntermediateDirectories: true)
            (plist as NSDictionary).write(toFile: launchAgentPath, atomically: true)
        }
        launchAtLogin = fm.fileExists(atPath: launchAgentPath)
    }

    func openWatchInTerminal() { openInTerminal("\(splitnetBin) watch") }
    func openStatusInTerminal() { openInTerminal("\(splitnetBin) status") }
    func openCustomAppsJSON() { NSWorkspace.shared.open(URL(fileURLWithPath: customAppsPath)) }
    func openLogFile() {
        if FileManager.default.fileExists(atPath: logPath) {
            NSWorkspace.shared.open(URL(fileURLWithPath: logPath))
        } else {
            statusMessage = "No log yet — start SplitNet once to create \(logPath)."
        }
    }

    private func openInTerminal(_ cmd: String) {
        let escaped = cmd.replacingOccurrences(of: "\"", with: "\\\"")
        let source = """
        tell application "Terminal"
            activate
            do script "\(escaped)"
        end tell
        """
        var err: NSDictionary?
        NSAppleScript(source: source)?.executeAndReturnError(&err)
    }

    func activateForeground() {
        if #available(macOS 14.0, *) {
            NSApp.activate()
        } else {
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    // MARK: - Low-Level System Probes (non-blocking thread safe)

    nonisolated private static func checkSingBoxRunning() -> Bool {
        let out = runCmd("/usr/bin/pgrep", ["-x", "sing-box"], timeout: 2)
        return !out.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    nonisolated private static func detectInterfaces() -> (wifi: String, cell: String, cellLabel: String) {
        let out = runCmd("/usr/sbin/networksetup", ["-listallhardwareports"], timeout: 3)
        var ports: [(String, String)] = []
        var curPort: String?
        for raw in out.components(separatedBy: .newlines) {
            let line = raw.trimmingCharacters(in: .whitespaces)
            if line.hasPrefix("Hardware Port:") {
                curPort = line.replacingOccurrences(of: "Hardware Port:", with: "").trimmingCharacters(in: .whitespaces)
            } else if line.hasPrefix("Device:"), let p = curPort {
                let dev = line.replacingOccurrences(of: "Device:", with: "").trimmingCharacters(in: .whitespaces)
                ports.append((p, dev))
                curPort = nil
            }
        }
        let wifi = ports.first(where: { $0.0 == "Wi-Fi" })?.1 ?? "en0"
        if let usb = ports.first(where: { $0.0 == "iPhone USB" }) {
            let info = readIfaceIPAndActive(usb.1)
            if info.active && info.ip != nil {
                return (wifi, usb.1, "iPhone USB")
            }
        }
        if let bt = ports.first(where: { $0.0.contains("Bluetooth PAN") }) {
            let info = readIfaceIPAndActive(bt.1)
            if info.active && info.ip != nil {
                return (wifi, bt.1, "Bluetooth PAN")
            }
        }
        if let usb = ports.first(where: { $0.0 == "iPhone USB" }) {
            return (wifi, usb.1, "iPhone USB")
        }
        return (wifi, "en7", "iPhone USB")
    }

    nonisolated private static func readIfaceIPAndActive(_ dev: String) -> (active: Bool, ip: String?) {
        let out = runCmd("/sbin/ifconfig", [dev], timeout: 2)
        let active = out.contains("status: active")
        var ip: String?
        for raw in out.components(separatedBy: .newlines) {
            let s = raw.trimmingCharacters(in: .whitespaces)
            if s.hasPrefix("inet ") {
                let parts = s.split(separator: " ")
                if parts.count >= 2 { ip = String(parts[1]) }
                break
            }
        }
        return (active, ip)
    }

    /// Proton VPN's tunnel, if it is up: the utun with Proton's address (10.2.0.2 on every Proton
    /// server), or the only utun with a 10.x address, as `splitnet`'s detect_proton decides. Read from
    /// the interface list, so it costs nothing to ask every second.
    nonisolated static func protonTunnel() -> String? {
        var head: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&head) == 0 else { return nil }
        defer { freeifaddrs(head) }
        var tenish: [String] = []
        var cur = head
        while let ifa = cur {
            cur = ifa.pointee.ifa_next
            guard let sa = ifa.pointee.ifa_addr, sa.pointee.sa_family == UInt8(AF_INET) else { continue }
            let name = String(cString: ifa.pointee.ifa_name)
            guard name.hasPrefix("utun") else { continue }
            var addr = sa.withMemoryRebound(to: sockaddr_in.self, capacity: 1) { $0.pointee.sin_addr }
            var buf = [CChar](repeating: 0, count: Int(INET_ADDRSTRLEN))
            guard inet_ntop(AF_INET, &addr, &buf, socklen_t(INET_ADDRSTRLEN)) != nil else { continue }
            let ip = String(cString: buf)
            if ip == "10.2.0.2" { return name }
            if ip.hasPrefix("10."), !tenish.contains(name) { tenish.append(name) }
        }
        return tenish.count == 1 ? tenish[0] : nil
    }

    /// The routes in use as the watcher last wrote them to its mode file (within seconds of Proton or
    /// the phone coming or going), from the same folders `splitnet` reads, root's first.
    nonisolated static func readModeRoutes() -> [String: Any]? {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        for path in ["/var/db/splitnet/mode", "\(home)/.config/sing-box/mode"] {
            guard let data = FileManager.default.contents(atPath: path), !data.isEmpty else { continue }
            return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        }
        return nil
    }

    nonisolated private static func readNetstatBytes() -> [String: (rx: Int64, tx: Int64)] {
        let out = runCmd("/usr/sbin/netstat", ["-ibn"], timeout: 2)
        var res: [String: (rx: Int64, tx: Int64)] = [:]
        for line in out.components(separatedBy: .newlines).dropFirst() {
            let cols = line.split(whereSeparator: { $0.isWhitespace })
            if cols.count >= 10 && cols[2].hasPrefix("<Link#") {
                let name = String(cols[0])
                if let ib = Int64(cols[cols.count - 5]), let ob = Int64(cols[cols.count - 2]) {
                    res[name] = (ib, ob)
                }
            }
        }
        return res
    }

    nonisolated private static func fetchClashConnections(
        secretPath: String,
        prevMap: [String: (dl: Int64, ul: Int64, ts: Date)],
        now: Date
    ) -> (items: [(proc: String, out: String, count: Int, dl: Int64, ul: Int64, rxBps: Double, txBps: Double, hosts: [String])], downTot: Int64, upTot: Int64, nextPrev: [String: (dl: Int64, ul: Int64, ts: Date)]) {
        guard let secret = try? String(contentsOfFile: secretPath, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines),
              let url = URL(string: "http://127.0.0.1:9090/connections") else {
            return ([], 0, 0, [:])
        }
        var req = URLRequest(url: url, timeoutInterval: 1.5)
        req.setValue("Bearer \(secret)", forHTTPHeaderField: "Authorization")

        let sem = DispatchSemaphore(value: 0)
        var result: ([(proc: String, out: String, count: Int, dl: Int64, ul: Int64, rxBps: Double, txBps: Double, hosts: [String])], Int64, Int64, [String: (dl: Int64, ul: Int64, ts: Date)]) = ([], 0, 0, [:])

        URLSession.shared.dataTask(with: req) { data, _, _ in
            defer { sem.signal() }
            guard let data = data,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
            let downTot = (obj["downloadTotal"] as? NSNumber)?.int64Value ?? 0
            let upTot = (obj["uploadTotal"] as? NSNumber)?.int64Value ?? 0
            let conns = obj["connections"] as? [[String: Any]] ?? []

            var nextPrev: [String: (dl: Int64, ul: Int64, ts: Date)] = [:]
            var grouped: [String: (proc: String, out: String, count: Int, dl: Int64, ul: Int64, rxBps: Double, txBps: Double, hosts: Set<String>)] = [:]

            for c in conns {
                let connId = (c["id"] as? String) ?? UUID().uuidString
                let meta = c["metadata"] as? [String: Any] ?? [:]
                let rawProc = (meta["process"] as? String).flatMap { $0.isEmpty ? nil : $0 }
                    ?? ((meta["processPath"] as? String).map { URL(fileURLWithPath: $0).lastPathComponent })
                    ?? "(system)"
                let cleanProc = rawProc.replacingOccurrences(of: #" \([^)]+\)$"#, with: "", options: .regularExpression)
                let chains = c["chains"] as? [String] ?? []
                let outbound = chains.first ?? "unknown"
                let dl = (c["download"] as? NSNumber)?.int64Value ?? 0
                let ul = (c["upload"] as? NSNumber)?.int64Value ?? 0
                nextPrev[connId] = (dl, ul, now)

                var connRxBps = 0.0
                var connTxBps = 0.0
                if let p = prevMap[connId] {
                    let dt = max(0.25, now.timeIntervalSince(p.ts))
                    connRxBps = Double(max(0, dl - p.dl)) / dt
                    connTxBps = Double(max(0, ul - p.ul)) / dt
                }

                let key = "\(cleanProc)::\(outbound)"
                var entry = grouped[key] ?? (cleanProc, outbound, 0, 0, 0, 0, 0, [])
                entry.count += 1
                entry.dl += dl
                entry.ul += ul
                entry.rxBps += connRxBps
                entry.txBps += connTxBps
                if let h = (meta["host"] as? String).flatMap({ $0.isEmpty ? nil : $0 }) ?? (meta["destinationIP"] as? String),
                   entry.hosts.count < 3 {
                    entry.hosts.insert(h)
                }
                grouped[key] = entry
            }

            let list = grouped.values.map {
                (proc: $0.proc, out: $0.out, count: $0.count, dl: $0.dl, ul: $0.ul, rxBps: $0.rxBps, txBps: $0.txBps, hosts: Array($0.hosts).sorted())
            }.sorted { a, b in
                let aLive = a.rxBps + a.txBps
                let bLive = b.rxBps + b.txBps
                if abs(aLive - bLive) > 512 {
                    return aLive > bLive
                }
                if (a.out != "wifi-out") != (b.out != "wifi-out") {
                    return a.out != "wifi-out"
                }
                return (a.dl + a.ul) > (b.dl + b.ul)
            }
            result = (list, downTot, upTot, nextPrev)
        }.resume()

        _ = sem.wait(timeout: .now() + 1.8)
        return result
    }

    /// Runs a command and returns its exit code and output. Waits on the exit itself rather than
    /// polling `isRunning` (which noticed a 3 ms command only after ~100 ms, ~1 s in a busy app), and
    /// reads the output while it runs, so output larger than the pipe's buffer can't stall it.
    nonisolated static func runCmdExit(_ path: String, _ args: [String], timeout: TimeInterval) -> (code: Int32, output: String) {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: path)
        proc.arguments = args
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        let exited = DispatchSemaphore(value: 0)
        proc.terminationHandler = { _ in exited.signal() }
        do {
            try proc.run()
        } catch {
            return (-1, "")
        }
        let output = OutputBox()
        let readDone = DispatchSemaphore(value: 0)
        DispatchQueue.global(qos: .utility).async {
            output.data = pipe.fileHandleForReading.readDataToEndOfFile()
            readDone.signal()
        }
        if exited.wait(timeout: .now() + timeout) == .timedOut {
            proc.terminate()
            if exited.wait(timeout: .now() + 1) == .timedOut {
                kill(proc.processIdentifier, SIGKILL)
                exited.wait()
            }
        }
        // A child the command left running could hold the pipe open; don't wait on it forever.
        _ = readDone.wait(timeout: .now() + 1)
        return (proc.terminationStatus, String(data: output.data, encoding: .utf8) ?? "")
    }

    private final class OutputBox: @unchecked Sendable {
        private let lock = NSLock()
        private var _data = Data()
        var data: Data {
            get { lock.lock(); defer { lock.unlock() }; return _data }
            set { lock.lock(); _data = newValue; lock.unlock() }
        }
    }

    nonisolated static func runCmd(_ path: String, _ args: [String], timeout: TimeInterval) -> String {
        runCmdExit(path, args, timeout: timeout).output
    }
}

// MARK: - Translucent Glass Helpers

struct VisualEffectBackdrop: NSViewRepresentable {
    var material: NSVisualEffectView.Material = .hudWindow
    var blendingMode: NSVisualEffectView.BlendingMode = .behindWindow

    func makeNSView(context: Context) -> NSVisualEffectView {
        let v = NSVisualEffectView()
        v.material = material
        v.blendingMode = blendingMode
        v.state = .active
        return v
    }

    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {
        nsView.material = material
        nsView.blendingMode = blendingMode
    }
}

private let cardFill = Color.white.opacity(0.065)
private let cardBorder = Color.white.opacity(0.10)
private let pillFill = Color.white.opacity(0.11)
private let hairLine = Color.white.opacity(0.09)
private let downloadColor = Color(red: 0.16, green: 0.56, blue: 1.0)
private let uploadColor = Color(red: 0.24, green: 0.84, blue: 0.44)
private let cellCyan = Color(red: 0.24, green: 0.85, blue: 0.96)

// MARK: - Smooth Live Bandwidth Graph & UI Micro-Interactions

/// A view's own on/off flag. Used instead of `@State`, which the macOS 27 SDK makes a macro whose
/// plugin only ships with Xcode, so the app still builds with just the Command Line Tools.
final class ViewFlag: ObservableObject {
    @Published var on = false
}

struct SplitButtonStyle: ButtonStyle {
    var pressScale: CGFloat = 0.97

    func makeBody(configuration: Configuration) -> some View {
        HoverLabel(configuration: configuration, pressScale: pressScale)
    }

    private struct HoverLabel: View {
        let configuration: Configuration
        let pressScale: CGFloat
        @StateObject private var hovered = ViewFlag()

        var body: some View {
            configuration.label
                .contentShape(Rectangle())
                .brightness(hovered.on ? 0.06 : 0.0)
                .scaleEffect(configuration.isPressed ? pressScale : 1.0)
                .animation(.spring(response: 0.20, dampingFraction: 0.78), value: configuration.isPressed)
                .animation(.easeOut(duration: 0.14), value: hovered.on)
                .onHover { hovering in
                    hovered.on = hovering
                }
        }
    }
}

struct LivePulseDot: View {
    let color: Color
    let active: Bool
    var size: CGFloat = 5.5

    var body: some View {
        ZStack {
            if active {
                PulseRing(color: color, size: size)
            }
            Circle()
                .fill(color)
                .frame(width: size, height: size)
        }
        .frame(width: size * 2.2, height: size * 2.2)
    }
}

/// Exists only while the dot is active, so it starts exactly one repeating animation and takes it
/// along when it goes. Restarting a repeatForever animation on one long-lived view (each time
/// `active` changed, or the popover reappeared) added another endless animation every time.
private struct PulseRing: View {
    let color: Color
    let size: CGFloat
    @StateObject private var expanded = ViewFlag()

    var body: some View {
        Circle()
            .fill(color.opacity(expanded.on ? 0.0 : 0.45))
            .frame(width: size, height: size)
            .scaleEffect(expanded.on ? 2.35 : 1.0)
            .onAppear {
                withAnimation(.easeOut(duration: 1.5).repeatForever(autoreverses: false)) {
                    expanded.on = true
                }
            }
    }
}

struct SmoothChartSeriesShape: Shape {
    let series: [Double]
    var ceilingBps: Double
    let topPad: CGFloat
    let isArea: Bool

    var animatableData: Double {
        get { ceilingBps }
        set { ceilingBps = newValue }
    }

    func path(in rect: CGRect) -> Path {
        let w = rect.width
        let h = rect.height
        let botY = h - 2
        let drawH = max(10, botY - topPad)
        let count = max(2, series.count)
        let denom = max(1.0, ceilingBps)

        var pts: [CGPoint] = []
        pts.reserveCapacity(series.count)
        for (i, val) in series.enumerated() {
            let x = w * CGFloat(i) / CGFloat(max(1, count - 1))
            let norm = min(1.0, max(0.0, val / denom))
            let rawY = botY - CGFloat(norm) * drawH
            let y = max(topPad, min(botY, rawY))
            pts.append(CGPoint(x: x, y: y))
        }

        var path = Path()
        guard let first = pts.first else { return path }

        if isArea {
            path.move(to: CGPoint(x: first.x, y: botY))
            path.addLine(to: first)
        } else {
            path.move(to: first)
        }

        if pts.count == 2 {
            path.addLine(to: pts[1])
        } else if pts.count > 2 {
            for i in 0..<(pts.count - 1) {
                let p0 = pts[max(0, i - 1)]
                let p1 = pts[i]
                let p2 = pts[i + 1]
                let p3 = pts[min(pts.count - 1, i + 2)]

                let c1x = p1.x + (p2.x - p0.x) / 6.0
                let c1y = max(topPad, min(botY, p1.y + (p2.y - p0.y) / 6.0))
                let c2x = p2.x - (p3.x - p1.x) / 6.0
                let c2y = max(topPad, min(botY, p2.y - (p3.y - p1.y) / 6.0))

                path.addCurve(
                    to: p2,
                    control1: CGPoint(x: c1x, y: c1y),
                    control2: CGPoint(x: c2x, y: c2y)
                )
            }
        }

        if isArea, let last = pts.last {
            path.addLine(to: CGPoint(x: last.x, y: botY))
            path.closeSubpath()
        }
        return path
    }
}

struct BandwidthChartView: View {
    let downSeries: [Double]
    let upSeries: [Double]
    let ceilingBps: Double
    let ceilingLabel: String

    var body: some View {
        ZStack(alignment: .topLeading) {
            GeometryReader { geo in
                let w = geo.size.width
                let h = geo.size.height
                let topPad: CGFloat = 14
                let botY = h - 2
                let drawH = max(10, botY - topPad)
                let midY = topPad + drawH * 0.5
                let latestDown = downSeries.last ?? 0
                let latestUp = upSeries.last ?? 0

                ZStack {
                    // Top ceiling dashed reference line
                    Path { p in
                        p.move(to: CGPoint(x: 0, y: topPad))
                        p.addLine(to: CGPoint(x: w, y: topPad))
                    }
                    .stroke(Color.white.opacity(0.20), style: StrokeStyle(lineWidth: 0.8, dash: [3, 3]))

                    // 50% mid-grid hairline
                    Path { p in
                        p.move(to: CGPoint(x: 0, y: midY))
                        p.addLine(to: CGPoint(x: w, y: midY))
                    }
                    .stroke(Color.white.opacity(0.08), style: StrokeStyle(lineWidth: 0.7, dash: [2, 4]))

                    // Bottom baseline
                    Path { p in
                        p.move(to: CGPoint(x: 0, y: botY))
                        p.addLine(to: CGPoint(x: w, y: botY))
                    }
                    .stroke(Color.white.opacity(0.12), lineWidth: 1)

                    // Download gradient fill & smooth curve
                    SmoothChartSeriesShape(series: downSeries, ceilingBps: ceilingBps, topPad: topPad, isArea: true)
                        .fill(
                            LinearGradient(
                                colors: [downloadColor.opacity(0.32), downloadColor.opacity(0.01)],
                                startPoint: .top,
                                endPoint: .bottom
                            )
                        )
                    SmoothChartSeriesShape(series: downSeries, ceilingBps: ceilingBps, topPad: topPad, isArea: false)
                        .stroke(downloadColor, style: StrokeStyle(lineWidth: 1.8, lineCap: .round, lineJoin: .round))

                    // Upload subtle fill & smooth curve
                    SmoothChartSeriesShape(series: upSeries, ceilingBps: ceilingBps, topPad: topPad, isArea: true)
                        .fill(
                            LinearGradient(
                                colors: [uploadColor.opacity(0.14), uploadColor.opacity(0.0)],
                                startPoint: .top,
                                endPoint: .bottom
                            )
                        )
                    SmoothChartSeriesShape(series: upSeries, ceilingBps: ceilingBps, topPad: topPad, isArea: false)
                        .stroke(uploadColor, style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round))

                    // Live endpoint dots at right edge
                    if latestUp > 64 {
                        let uy = endpointY(value: latestUp, botY: botY, topPad: topPad, drawH: drawH)
                        Circle()
                            .fill(uploadColor)
                            .frame(width: 4.5, height: 4.5)
                            .shadow(color: uploadColor.opacity(0.8), radius: 3)
                            .position(x: max(2, w - 1), y: uy)
                    }
                    if latestDown > 64 {
                        let dy = endpointY(value: latestDown, botY: botY, topPad: topPad, drawH: drawH)
                        Circle()
                            .fill(downloadColor)
                            .frame(width: 5, height: 5)
                            .shadow(color: downloadColor.opacity(0.85), radius: 3.5)
                            .position(x: max(2, w - 1), y: dy)
                    }
                }
            }

            // Top-left scale pill
            Text(ceilingLabel)
                .font(.system(size: 9.5, weight: .semibold, design: .rounded))
                .monospacedDigit()
                .contentTransition(.numericText(value: ceilingBps))
                .foregroundColor(.white.opacity(0.88))
                .padding(.horizontal, 6)
                .padding(.vertical, 2)
                .background(
                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                        .fill(Color(white: 0.20).opacity(0.92))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                        .stroke(Color.white.opacity(0.11), lineWidth: 0.5)
                )
                .offset(y: 3)
        }
        .frame(height: 54)
        .animation(.easeOut(duration: 0.28), value: ceilingBps)
        .animation(.easeOut(duration: 0.22), value: downSeries)
        .animation(.easeOut(duration: 0.22), value: upSeries)
    }

    private func endpointY(value: Double, botY: CGFloat, topPad: CGFloat, drawH: CGFloat) -> CGFloat {
        let norm = min(1.0, max(0.0, value / max(1.0, ceilingBps)))
        let rawY = botY - CGFloat(norm) * drawH
        return max(topPad, min(botY, rawY))
    }
}

// MARK: - Root Popover Container

/// Segmented choice that fills exactly the width it is given. The native segmented picker sizes
/// itself, which left the settings rows with uneven edges.
struct SegmentedChoice<Value: Hashable>: View {
    let options: [(value: Value, title: String)]
    @Binding var selection: Value

    var body: some View {
        HStack(spacing: 2) {
            ForEach(options, id: \.value) { option in
                let selected = selection == option.value
                Button {
                    selection = option.value
                } label: {
                    Text(option.title)
                        .font(.system(size: 10.5, weight: selected ? .semibold : .medium, design: .rounded))
                        .foregroundColor(selected ? .white : .white.opacity(0.62))
                        .lineLimit(1)
                        .frame(maxWidth: .infinity)
                        .frame(height: 20)
                        .background(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .fill(Color.white.opacity(selected ? 0.2 : 0))
                        )
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(selected ? .isSelected : [])
            }
        }
        .padding(2)
        .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Color.white.opacity(0.07)))
    }
}

struct SplitNetPopoverView: View {
    @ObservedObject var store: SplitNetStore
    @Namespace private var scopeNS

    var body: some View {
        ZStack {
            VisualEffectBackdrop(material: .hudWindow, blendingMode: .behindWindow)

            VStack(spacing: 8) {
                topBar

                Group {
                    switch store.activeTab {
                    case .overview:
                        overviewContent
                            .transition(.opacity.combined(with: .scale(scale: 0.985)))
                    case .howItWorks:
                        howItWorksContent
                            .transition(.opacity.combined(with: .scale(scale: 0.985)))
                    case .settings:
                        settingsContent
                            .transition(.opacity.combined(with: .scale(scale: 0.985)))
                    }
                }
                .animation(.spring(response: 0.28, dampingFraction: 0.86), value: store.activeTab)
            }
            .padding(10)
        }
        .frame(width: 326)
        .preferredColorScheme(.dark)
    }

    // MARK: - Top Header Bar

    private var topBar: some View {
        HStack(spacing: 6) {
            Text(store.activeTab == .overview ? "SPLITNET" : (store.activeTab == .howItWorks ? "HOW IT WORKS" : "SETTINGS"))
                .font(.system(size: 10, weight: .bold, design: .rounded))
                .tracking(1.0)
                .foregroundColor(.white.opacity(0.62))
                .contentTransition(.opacity)
                .animation(.easeInOut(duration: 0.18), value: store.activeTab)

            statusBadge

            Spacer()

            Button {
                withAnimation(.spring(response: 0.28, dampingFraction: 0.86)) {
                    store.activeTab = (store.activeTab == .howItWorks) ? .overview : .howItWorks
                }
            } label: {
                Image(systemName: store.activeTab == .howItWorks ? "xmark.circle.fill" : "questionmark.circle")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundColor(store.activeTab == .howItWorks ? .white : .white.opacity(0.64))
                    .frame(width: 20, height: 20)
            }
            .buttonStyle(SplitButtonStyle())
            .help("How SplitNet works")

            Button {
                withAnimation(.spring(response: 0.28, dampingFraction: 0.86)) {
                    store.activeTab = (store.activeTab == .settings) ? .overview : .settings
                }
            } label: {
                Image(systemName: store.activeTab == .settings ? "xmark.circle.fill" : "slider.horizontal.3")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundColor(store.activeTab == .settings ? .white : .white.opacity(0.70))
                    .frame(width: 20, height: 20)
            }
            .buttonStyle(SplitButtonStyle())
            .help("Configure rules & menu bar")
        }
        .padding(.horizontal, 2)
    }

    private var statusBadge: some View {
        let healthy = store.running && store.issues.isEmpty && !store.isBusyAction
        let dotColor: Color = store.isBusyAction ? .yellow : (store.running ? (!store.issues.isEmpty ? .orange : uploadColor) : .red.opacity(0.85))
        let text = store.isBusyAction ? "WORKING…" : (store.running ? "ON · SPLIT" : "OFF · WI-FI")
        let fillTint: Color = store.isBusyAction ? .yellow : (store.running ? .green : .red)
        return HStack(spacing: 3) {
            LivePulseDot(color: dotColor, active: healthy, size: 5.5)
            Text(text)
                .font(.system(size: 9, weight: .bold, design: .rounded))
                .foregroundColor(store.running ? .white.opacity(0.94) : .white.opacity(0.68))
                .contentTransition(.opacity)
        }
        .padding(.leading, 5)
        .padding(.trailing, 7)
        .padding(.vertical, 2)
        .background(
            Capsule().fill(fillTint.opacity(store.running ? 0.16 : 0.12))
        )
        .overlay(
            Capsule().stroke(fillTint.opacity(store.running ? 0.34 : 0.25), lineWidth: 0.7)
        )
        .animation(.easeInOut(duration: 0.22), value: store.running)
        .animation(.easeInOut(duration: 0.22), value: store.isBusyAction)
        .animation(.easeInOut(duration: 0.22), value: store.issues.isEmpty)
    }

    // MARK: - Overview Tab

    private var overviewContent: some View {
        VStack(spacing: 8) {
            // Area 1: Live Bandwidth & Smooth History Chart
            VStack(spacing: 7) {
                bandwidthHeader
                chartSection
                scopeSelectorRow
            }
            .padding(10)
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(cardFill))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(cardBorder, lineWidth: 1))

            // Area 2: Interfaces, Ping, Jitter, Packet Loss & DNS
            VStack(spacing: 6) {
                interfacesHeaderRow
                interfaceMetricCard(
                    title: "Wi-Fi",
                    dev: store.wifiDev,
                    accent: downloadColor,
                    active: store.wifiActive && store.wifiIP != "-",
                    ipText: store.wifiActive ? "\(store.wifiIP) → \(store.wifiPublicIP)" : "Disconnected",
                    rxBps: store.wifiRxBps,
                    txBps: store.wifiTxBps,
                    pingMs: store.wifiPingMs,
                    jitterMs: store.wifiJitterMs,
                    lossPct: store.wifiLossPct
                )
                interfaceMetricCard(
                    title: "Cell",
                    dev: store.cellDev,
                    accent: cellCyan,
                    active: store.cellActive && store.cellIP != "-",
                    ipText: store.cellActive
                        ? ((store.phoneNetBadge.map { "\($0) \(store.phoneNetSignal)/4 · " } ?? "")
                           + (store.phoneNoData ? "Hotspot on, no data" : "\(store.cellIP) → \(store.cellPublicIP)"))
                        : "Hotspot off",
                    rxBps: store.cellRxBps,
                    txBps: store.cellTxBps,
                    pingMs: store.cellPingMs,
                    jitterMs: store.cellJitterMs,
                    lossPct: store.cellLossPct
                )
                dnsRouteRow
                routesRow
                if store.running && (!store.downloadsRoute.isEmpty || !store.gamesRoute.isEmpty) {
                    downloadsRow
                }
            }
            .padding(10)
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(cardFill))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(cardBorder, lineWidth: 1))

            // Area 3: Active Apps, Session Totals & Routing Probes
            VStack(spacing: 7) {
                appsSection
                Divider().overlay(hairLine)
                sessionRow
                if !store.issues.isEmpty {
                    Divider().overlay(hairLine)
                    issuesBanner
                        .transition(.asymmetric(insertion: .opacity.combined(with: .move(edge: .top)), removal: .opacity))
                }
                if let msg = store.statusMessage, !msg.isEmpty {
                    statusNoticeBanner(msg)
                        .transition(.asymmetric(insertion: .opacity.combined(with: .move(edge: .top)), removal: .opacity))
                }
                Divider().overlay(hairLine)
                testAndLatencyRow
            }
            .padding(10)
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(cardFill))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(cardBorder, lineWidth: 1))
            .animation(.spring(response: 0.30, dampingFraction: 0.85), value: store.issues)
            .animation(.spring(response: 0.30, dampingFraction: 0.85), value: store.statusMessage)

            bottomButtons
        }
    }

    private var bandwidthHeader: some View {
        HStack(alignment: .center, spacing: 0) {
            rateColumn(icon: "arrow.down", color: downloadColor, title: "Down", peak: store.peakRxBps, value: store.displayDownloadBps)
                .frame(width: 106, alignment: .leading)

            Rectangle()
                .fill(hairLine)
                .frame(width: 1, height: 24)
                .padding(.horizontal, 8)

            rateColumn(icon: "arrow.up", color: uploadColor, title: "Up", peak: store.peakTxBps, value: store.displayUploadBps)
                .frame(width: 106, alignment: .leading)

            Spacer(minLength: 4)

            Button {
                withAnimation(.spring(response: 0.24, dampingFraction: 0.82)) {
                    store.speedUnit = (store.speedUnit == .bytes) ? .bits : .bytes
                }
            } label: {
                Text(store.speedUnit.label)
                    .font(.system(size: 10, weight: .semibold, design: .rounded))
                    .foregroundColor(.white.opacity(0.92))
                    .frame(width: 38, height: 22)
                    .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(pillFill))
                    .overlay(RoundedRectangle(cornerRadius: 6, style: .continuous).stroke(Color.white.opacity(0.11), lineWidth: 0.7))
            }
            .buttonStyle(SplitButtonStyle())
            .help("Toggle Bytes/s vs bits/s")
        }
    }

    private func rateColumn(icon: String, color: Color, title: String, peak: Double, value: Double) -> some View {
        HStack(spacing: 5) {
            Image(systemName: icon)
                .font(.system(size: 11, weight: .bold))
                .foregroundColor(color)
                .frame(width: 11)
            VStack(alignment: .leading, spacing: 0.5) {
                Text(store.formatRate(value))
                    .font(.system(size: 14.5, weight: .semibold, design: .rounded))
                    .monospacedDigit()
                    .contentTransition(.numericText(value: value))
                    .animation(.easeOut(duration: 0.22), value: value)
                    .foregroundColor(.white)
                    .lineLimit(1)
                    .minimumScaleFactor(0.85)
                Text(peak > 1024 ? "\(title) · Peak \(store.formatRate(peak, compact: true))" : title)
                    .font(.system(size: 9, design: .rounded))
                    .monospacedDigit()
                    .foregroundColor(.white.opacity(0.48))
                    .lineLimit(1)
            }
        }
    }

    private var chartSection: some View {
        let dSeries = store.chartDownloadSeries
        let uSeries = store.chartUploadSeries
        let peak = max(dSeries.max() ?? 0, uSeries.max() ?? 0)
        let ceilVal = store.chartScaleCeilingBps(for: peak)
        return BandwidthChartView(
            downSeries: dSeries,
            upSeries: uSeries,
            ceilingBps: ceilVal,
            ceilingLabel: store.formatChartScale(ceilVal)
        )
    }

    private var scopeSelectorRow: some View {
        HStack(spacing: 3) {
            scopePill(scope: .combined, title: "All", subValue: nil, subText: nil, accent: .white)
            scopePill(
                scope: .wifi,
                title: "Wi-Fi",
                subValue: store.wifiActive ? store.wifiRxBps : nil,
                subText: store.wifiActive ? "↓\(store.formatRate(store.wifiRxBps, compact: true))" : "Off",
                accent: downloadColor
            )
            scopePill(
                scope: .cellular,
                title: "Cell",
                subValue: store.cellActive ? store.cellRxBps : nil,
                subText: store.cellActive ? "↓\(store.formatRate(store.cellRxBps, compact: true))" : "Off",
                accent: cellCyan
            )
        }
        .padding(2)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color.white.opacity(0.045))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .stroke(Color.white.opacity(0.07), lineWidth: 0.7)
        )
    }

    private func scopePill(scope: ChartScope, title: String, subValue: Double?, subText: String?, accent: Color) -> some View {
        let selected = (store.chartScope == scope)
        return Button {
            withAnimation(.spring(response: 0.28, dampingFraction: 0.82)) {
                store.chartScope = scope
            }
        } label: {
            HStack(spacing: 3) {
                Text(title)
                    .font(.system(size: 10, weight: selected ? .semibold : .medium, design: .rounded))
                    .foregroundColor(selected ? .white : .white.opacity(0.62))
                if let s = subText {
                    Text(s)
                        .font(.system(size: 9.5, weight: .semibold, design: .rounded))
                        .monospacedDigit()
                        .contentTransition(.numericText(value: subValue ?? 0))
                        .animation(.easeOut(duration: 0.20), value: subValue ?? 0)
                        .foregroundColor(selected ? accent : .white.opacity(0.46))
                        .frame(minWidth: 34, alignment: .trailing)
                }
            }
            .frame(maxWidth: .infinity)
            .frame(height: 22)
            .background {
                if selected {
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(accent.opacity(0.18))
                        .overlay(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .stroke(accent.opacity(0.45), lineWidth: 0.75)
                        )
                        .matchedGeometryEffect(id: "scopeThumb", in: scopeNS)
                }
            }
        }
        .contentShape(Rectangle())
        .buttonStyle(.plain)
    }

    private var appsSection: some View {
        let visibleCount = min(store.apps.count, 3)
        let scrollHeight = CGFloat(visibleCount) * 19 + CGFloat(max(0, visibleCount - 1)) * 3
        return VStack(alignment: .leading, spacing: 5) {
            HStack {
                Text("Apps")
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundColor(.white.opacity(0.54))
                Spacer()
                if store.running {
                    Text("\(store.apps.count) active")
                        .font(.system(size: 10, design: .rounded))
                        .monospacedDigit()
                        .contentTransition(.numericText(value: Double(store.apps.count)))
                        .animation(.easeOut(duration: 0.20), value: store.apps.count)
                        .foregroundColor(.white.opacity(0.48))
                } else {
                    Text("Paused · Steam & Wine queued")
                        .font(.system(size: 10))
                        .foregroundColor(.white.opacity(0.58))
                }
            }

            if store.running {
                if store.apps.isEmpty {
                    Text("Waiting for app traffic…")
                        .font(.system(size: 10.5))
                        .foregroundColor(.white.opacity(0.55))
                        .frame(height: 19, alignment: .leading)
                } else {
                    ScrollView(.vertical, showsIndicators: store.apps.count > 3) {
                        VStack(spacing: 3) {
                            ForEach(store.apps.prefix(12)) { app in
                                appRow(app)
                                    .frame(height: 19)
                            }
                        }
                        .animation(.easeInOut(duration: 0.22), value: store.apps.map(\.id))
                    }
                    .frame(height: scrollHeight)
                }
            }
        }
    }

    private func appRow(_ app: AppTrafficItem) -> some View {
        let isProton = app.outbound == "proton-out"
        let isCell = app.outbound == "cellular-out"
        let isHold = app.outbound == "hold-out"
        let tag = isProton ? "VPN" : (isCell ? "CELL" : (isHold ? "HOLD" : "WI-FI"))
        let tagColor = isProton ? Color(red: 0.62, green: 0.48, blue: 1.0) : (isCell ? cellCyan : (isHold ? Color.orange : downloadColor))
        let liveRate = app.rxBps + app.txBps
        return HStack(spacing: 6) {
            Text(tag)
                .font(.system(size: 8, weight: .bold, design: .rounded))
                .foregroundColor(tagColor)
                .frame(width: 34, height: 14)
                .background(RoundedRectangle(cornerRadius: 3.5, style: .continuous).fill(tagColor.opacity(0.16)))

            Text(app.process)
                .font(.system(size: 10.5, weight: .medium))
                .foregroundColor(.white.opacity(0.92))
                .lineLimit(1)
                .truncationMode(.tail)

            if app.count > 1 {
                Text("×\(app.count)")
                    .font(.system(size: 9, weight: .medium, design: .rounded))
                    .monospacedDigit()
                    .foregroundColor(.white.opacity(0.38))
                    .fixedSize()
            }

            Spacer(minLength: 4)

            if liveRate > 128 {
                Text("↓\(store.formatRate(app.rxBps))")
                    .font(.system(size: 10, weight: .semibold, design: .rounded))
                    .monospacedDigit()
                    .contentTransition(.numericText(value: app.rxBps))
                    .animation(.easeOut(duration: 0.20), value: app.rxBps)
                    .foregroundColor(isCell ? cellCyan : .white.opacity(0.88))
                    .frame(width: 68, alignment: .trailing)
            } else {
                Text("↓\(SplitNetStore.fmtBytes(app.download))")
                    .font(.system(size: 10, design: .rounded))
                    .monospacedDigit()
                    .contentTransition(.numericText(value: Double(app.download)))
                    .animation(.easeOut(duration: 0.20), value: app.download)
                    .foregroundColor(.white.opacity(0.56))
                    .frame(width: 68, alignment: .trailing)
            }
        }
    }

    private var sessionRow: some View {
        HStack(alignment: .center) {
            HStack(spacing: 6) {
                Text("Session")
                    .font(.system(size: 10))
                    .foregroundColor(.white.opacity(0.52))
                if store.running {
                    Text("· Routed ↓\(SplitNetStore.fmtBytes(store.routedSessionDown))")
                        .font(.system(size: 9.5, design: .rounded))
                        .monospacedDigit()
                        .foregroundColor(cellCyan.opacity(0.75))
                }
            }
            Spacer()
            HStack(spacing: 8) {
                HStack(spacing: 2) {
                    Text("↓").foregroundColor(downloadColor.opacity(0.9))
                    Text(SplitNetStore.fmtBytes(store.totalSessionDown))
                        .contentTransition(.numericText(value: Double(store.totalSessionDown)))
                }
                .monospacedDigit()
                HStack(spacing: 2) {
                    Text("↑").foregroundColor(uploadColor.opacity(0.9))
                    Text(SplitNetStore.fmtBytes(store.totalSessionUp))
                        .contentTransition(.numericText(value: Double(store.totalSessionUp)))
                }
                .monospacedDigit()
            }
            .font(.system(size: 10, weight: .semibold, design: .rounded))
            .foregroundColor(.white.opacity(0.90))
            .animation(.easeOut(duration: 0.22), value: store.totalSessionDown)
            .animation(.easeOut(duration: 0.22), value: store.totalSessionUp)
        }
    }

    private var interfacesHeaderRow: some View {
        HStack {
            Text("Interfaces & Ping")
                .font(.system(size: 10, weight: .semibold, design: .rounded))
                .foregroundColor(.white.opacity(0.56))
            Spacer()
            Text("1.1.1.1 ICMP")
                .font(.system(size: 9, weight: .medium, design: .rounded))
                .foregroundColor(.white.opacity(0.38))
        }
    }

    private func interfaceMetricCard(
        title: String,
        dev: String,
        accent: Color,
        active: Bool,
        ipText: String,
        rxBps: Double,
        txBps: Double,
        pingMs: Double?,
        jitterMs: Double?,
        lossPct: Double?
    ) -> some View {
        let lossVal = lossPct ?? 0
        let pingColor: Color = {
            guard active, let p = pingMs else { return .white.opacity(0.45) }
            if lossVal > 5 || p >= 140 { return .red.opacity(0.9) }
            if p >= 70 { return .orange }
            return uploadColor
        }()

        return VStack(spacing: 4) {
            HStack(alignment: .center, spacing: 5) {
                Text("\(title) (\(dev))")
                    .font(.system(size: 10, weight: .semibold, design: .rounded))
                    .foregroundColor(active ? accent : .white.opacity(0.48))
                    .frame(width: 66, alignment: .leading)
                Spacer(minLength: 4)
                interfaceLine(ok: active, detail: ipText)
            }

            HStack(spacing: 6) {
                HStack(spacing: 6) {
                    HStack(spacing: 2) {
                        Text("↓").foregroundColor(downloadColor.opacity(0.85))
                        Text(active ? store.formatRate(rxBps, compact: true) : "—")
                            .contentTransition(.numericText(value: rxBps))
                    }
                    .frame(width: 48, alignment: .leading)

                    HStack(spacing: 2) {
                        Text("↑").foregroundColor(uploadColor.opacity(0.85))
                        Text(active ? store.formatRate(txBps, compact: true) : "—")
                            .contentTransition(.numericText(value: txBps))
                    }
                    .frame(width: 48, alignment: .leading)
                }
                .font(.system(size: 9.5, weight: .medium, design: .rounded))
                .monospacedDigit()
                .foregroundColor(.white.opacity(0.82))
                .animation(.easeOut(duration: 0.20), value: rxBps)
                .animation(.easeOut(duration: 0.20), value: txBps)

                Spacer()

                HStack(spacing: 6) {
                    Text(pingMs.map { String(format: "%.0fms", $0) } ?? "—")
                        .foregroundColor(pingColor)
                        .frame(width: 36, alignment: .trailing)
                    Text(jitterMs.map { String(format: "±%.0f", $0) } ?? "±—")
                        .foregroundColor(.white.opacity(0.54))
                        .frame(width: 26, alignment: .trailing)
                    Text(lossPct.map { String(format: "%.0f%%", $0) } ?? "—%")
                        .foregroundColor(lossVal > 0 ? .orange : .white.opacity(0.48))
                        .frame(width: 26, alignment: .trailing)
                }
                .font(.system(size: 9.5, weight: .semibold, design: .rounded))
                .monospacedDigit()
                .contentTransition(.numericText())
                .animation(.easeOut(duration: 0.20), value: pingMs ?? -1)
            }
        }
        .padding(.horizontal, 7)
        .padding(.vertical, 5)
        .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(Color.white.opacity(0.035)))
        .overlay(RoundedRectangle(cornerRadius: 7, style: .continuous).stroke(Color.white.opacity(0.06), lineWidth: 0.6))
    }

    private var dnsRouteRow: some View {
        let ok = (store.nextdnsOk ?? (store.nextdnsAppState == "Connected")) && (store.cellNextdnsOk ?? true)
        let rtt = store.nextdnsLatencyMs.map { " (\($0)ms)" } ?? ""
        let detail = (store.cellActive && !store.cellNextdnsSummary.isEmpty)
            ? "\(store.nextdnsSummary)\(rtt) · \(store.cellNextdnsSummary)"
            : "\(store.nextdnsSummary)\(rtt)"
        return HStack(alignment: .center) {
            Text(store.nextdnsID.isEmpty ? "NextDNS" : "NextDNS (\(store.nextdnsID))")
                .font(.system(size: 10))
                .foregroundColor(.white.opacity(0.54))
                .lineLimit(1)
                .fixedSize()  // one line at its own width; a fixed 88 pt wrapped "NextDNS (829db5)"
            Spacer(minLength: 6)
            interfaceLine(ok: ok, detail: detail)
        }
        .padding(.horizontal, 2)
        .padding(.top, 1)
    }

    private func routeName(_ r: String) -> (String, Color) {
        switch r {
        // The phone: its network when it has said (5G/LTE), so a route reads "5G", not just "Cell".
        case "cellular": return (store.phoneNetBadge ?? "Cell", cellCyan)
        case "proton": return ("Proton", Color(red: 0.62, green: 0.48, blue: 1.0))
        case "wifi": return ("Wi-Fi", .orange)
        // Cloudflare WARP's proxy, Proton's stand-in. Its own tunnel to Cloudflare always runs over the
        // Mac's Wi-Fi (pinned there), so the chip says so: WARP · Wi-Fi vs the phone's 5G.
        case "warp": return (store.phoneOnWifi ? "WARP · Hotspot" : "WARP · Wi-Fi", Color(red: 0.96, green: 0.51, blue: 0.13))
        case "none": return ("Offline", .orange)  // Steam and games use the phone only, and it's gone
        default: return ("–", .white.opacity(0.4))
        }
    }

    private func routeChip(_ label: String, _ route: String) -> some View {
        let (name, color) = routeName(route)
        return HStack(spacing: 3) {
            Text(label)
                .foregroundColor(.white.opacity(0.54))
            Image(systemName: "arrow.right")
                .font(.system(size: 7, weight: .bold))
                .foregroundColor(.white.opacity(0.35))
            Text(name)
                .foregroundColor(color)
                .contentTransition(.opacity)
        }
        .font(.system(size: 9.5, weight: .semibold, design: .rounded))
        .animation(.easeInOut(duration: 0.22), value: route)
    }

    /// Where Steam, everyday traffic, and Wi-Fi-blocked sites go right now, and whether Proton is connected.
    private var routesRow: some View {
        let protonColor = Color(red: 0.62, green: 0.48, blue: 1.0)
        let protonStalled = store.protonConnected && store.protonNoData
        return HStack(spacing: 6) {
            routeChip("Steam", store.running ? store.steamRoute : "")
                .help("Steam game downloads (and custom cellular rules): over the phone or a hotspot router only; other game services use Proton, then WARP")
            if store.running && store.generalRoute == "proton" {
                routeChip("Other", "proton")
                    .help("Everyday traffic: Proton VPN while connected (right-click icon to switch)")
            } else if store.running && store.generalRoute == "warp" {
                routeChip("Other", "warp")
                    .help(store.protonSlow
                          ? "Everyday traffic: Cloudflare WARP, because Proton VPN is much slower right now; back to Proton once it speeds up"
                          : "Everyday traffic: Cloudflare WARP's local proxy while Proton VPN isn't connected (UDP skips WARP)")
            } else if store.running && store.generalRoute == "none" {
                routeChip("Other", "none")
                    .help("Everyday traffic held (kill-switch) until Proton VPN reconnects")
            } else {
                routeChip("Blocked", store.running ? store.blockedRoute : "")
                    .help(store.learnedRecent.isEmpty
                          ? "Gambling, streaming & torrent sites and apps"
                          : "Learned: " + store.learnedRecent.joined(separator: ", "))
                if store.learnedCount > 0 {
                    Text("+\(store.learnedCount)")
                        .font(.system(size: 9, weight: .semibold, design: .rounded))
                        .monospacedDigit()
                        .foregroundColor(.white.opacity(0.45))
                        .help("Sites learned as blocked on Wi-Fi")
                }
            }
            Spacer(minLength: 2)
            HStack(spacing: 3) {
                Circle()
                    .fill(protonStalled ? Color.orange : (store.protonConnected ? protonColor : Color.white.opacity(0.22)))
                    .frame(width: 5.5, height: 5.5)
                Text(protonStalled ? "Proton stalled" : (store.protonConnected ? "Proton on" : "Proton off"))
                    .font(.system(size: 9.5, weight: .semibold, design: .rounded))
                    .foregroundColor(protonStalled ? Color.orange : (store.protonConnected ? protonColor : .white.opacity(0.45)))
                    .contentTransition(.opacity)
            }
            .help(protonStalled
                  ? "Proton VPN (\(store.protonIface)) is connected but traffic isn't getting through"
                  : (store.protonConnected ? "Proton VPN connected on \(store.protonIface)" : "Proton VPN is not connected"))
            .animation(.easeInOut(duration: 0.22), value: store.protonConnected)
        }
        .padding(.horizontal, 2)
    }

    /// Big downloads (phone's 5G) against sign-in and play (WARP over the Wi-Fi), side by side.
    private var downloadsRow: some View {
        HStack(spacing: 6) {
            if !store.downloadsRoute.isEmpty {
                routeChip("Downloads", store.downloadsRoute)
                    .help("Big game and app downloads (Epic, GOG, Battle.net, App Store, game patches): the phone's 5G, WARP only while the phone has no data, never the campus Wi-Fi")
            }
            if !store.gamesRoute.isEmpty {
                routeChip("Games & sign-in", store.gamesRoute)
                    .help("Game services, sign-in and play (Steam login/store, AFK Journey, Reverse: 1999 and other game apps): Proton or WARP first, never the bare campus Wi-Fi")
            }
            Spacer(minLength: 2)
        }
        .padding(.horizontal, 2)
    }

    private func statusNoticeBanner(_ msg: String) -> some View {
        HStack(alignment: .top, spacing: 5) {
            Image(systemName: "info.circle.fill")
                .font(.system(size: 9.5))
                .foregroundColor(downloadColor)
                .padding(.top, 1)
            Text(msg)
                .font(.system(size: 9.5))
                .foregroundColor(.white.opacity(0.90))
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 4)
            Button {
                withAnimation(.easeOut(duration: 0.2)) {
                    store.statusMessage = nil
                }
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 8.5, weight: .bold))
                    .foregroundColor(.white.opacity(0.5))
            }
            .contentShape(Rectangle())
        .buttonStyle(.plain)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(6)
        .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(downloadColor.opacity(0.14)))
    }

    private func interfaceLine(ok: Bool, detail: String) -> some View {
        HStack(spacing: 5) {
            Text(detail)
                .font(.system(size: 10, weight: .medium, design: .rounded))
                .monospacedDigit()
                .foregroundColor(ok ? .white.opacity(0.88) : .orange.opacity(0.92))
                .lineLimit(1)
                .minimumScaleFactor(0.82)
                .allowsTightening(true)
                .contentTransition(.opacity)
            Circle()
                .fill(ok ? uploadColor : .orange)
                .frame(width: 5, height: 5)
                .animation(.easeInOut(duration: 0.22), value: ok)
        }
    }

    private var issuesBanner: some View {
        VStack(alignment: .leading, spacing: 2) {
            ForEach(Array(store.issues.prefix(2).enumerated()), id: \.offset) { _, issue in
                HStack(alignment: .top, spacing: 5) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.system(size: 9.5))
                        .foregroundColor(.orange)
                        .padding(.top, 1)
                    Text(issue)
                        .font(.system(size: 9.5))
                        .foregroundColor(.orange.opacity(0.95))
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(6)
        .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(Color.orange.opacity(0.12)))
    }

    private var testAndLatencyRow: some View {
        HStack(alignment: .center, spacing: 8) {
            Button {
                store.runHealthCheckAsync(force: true)
            } label: {
                HStack(spacing: 4) {
                    if store.isCheckingHealth {
                        ProgressView().controlSize(.mini).scaleEffect(0.68)
                    } else {
                        Image(systemName: "gauge.with.dots.needle.67percent")
                            .font(.system(size: 10.5))
                    }
                    Text(store.isCheckingHealth ? "Testing…" : "Test")
                        .font(.system(size: 10.5, weight: .semibold, design: .rounded))
                        .contentTransition(.opacity)
                }
                .foregroundColor(.white.opacity(0.92))
                .frame(width: 72, height: 24)
                .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(pillFill))
                .overlay(RoundedRectangle(cornerRadius: 7, style: .continuous).stroke(Color.white.opacity(0.10), lineWidth: 0.7))
            }
            .buttonStyle(SplitButtonStyle())
            .disabled(store.isCheckingHealth)
            .animation(.easeInOut(duration: 0.18), value: store.isCheckingHealth)

            Spacer()

            VStack(alignment: .trailing, spacing: 1.5) {
                HStack(spacing: 4) {
                    Text("Steam:")
                        .font(.system(size: 10))
                        .foregroundColor(.white.opacity(0.50))
                    Text(store.steamCellDetail)
                        .font(.system(size: 10, weight: .semibold, design: .rounded))
                        .monospacedDigit()
                        .contentTransition(.opacity)
                        .foregroundColor(store.steamCellOk == true ? uploadColor : (store.steamCellOk == false ? .red : .white.opacity(0.7)))
                }

                Text(latencySummaryText)
                    .font(.system(size: 9.5, design: .rounded))
                    .monospacedDigit()
                    .contentTransition(.numericText())
                    .animation(.easeOut(duration: 0.22), value: latencySummaryText)
                    .foregroundColor(.white.opacity(0.50))
            }
        }
    }

    private var latencySummaryText: String {
        let w = store.wifiLatencyMs.map { "W \($0)ms" } ?? "W —"
        let c = store.cellLatencyMs.map { "C \($0)ms" } ?? (store.cellPublicIP == "Busy" ? "C busy" : "C —")
        return "HTTP Probe: \(w) · \(c)"
    }

    private var bottomButtons: some View {
        HStack(spacing: 6) {
            Button {
                if store.running { store.stopSplitNet() } else { store.startSplitNet() }
            } label: {
                HStack(spacing: 5) {
                    if store.isBusyAction {
                        ProgressView().controlSize(.mini).scaleEffect(0.72)
                    } else {
                        Image(systemName: store.running ? "stop.fill" : "play.fill")
                            .font(.system(size: 10))
                            .contentTransition(.symbolEffect(.replace))
                    }
                    Text(store.isBusyAction ? "Working…" : (store.running ? "Stop Split" : "Start Split"))
                        .font(.system(size: 11, weight: .semibold, design: .rounded))
                        .contentTransition(.opacity)
                }
                .foregroundColor(.white)
                .frame(maxWidth: .infinity)
                .frame(height: 30)
                .background(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(store.running ? Color.red.opacity(0.24) : downloadColor.opacity(0.34))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .stroke(store.running ? Color.red.opacity(0.45) : downloadColor.opacity(0.55), lineWidth: 0.9)
                )
            }
            .buttonStyle(SplitButtonStyle())
            .disabled(store.isBusyAction)
            .animation(.easeInOut(duration: 0.20), value: store.running)
            .animation(.easeInOut(duration: 0.18), value: store.isBusyAction)

            if store.running {
                Button {
                    store.restartSplitNet()
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundColor(.white.opacity(0.9))
                        .frame(width: 32, height: 30)
                        .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(cardFill))
                        .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).stroke(cardBorder, lineWidth: 0.9))
                }
                .buttonStyle(SplitButtonStyle())
                .transition(.scale(scale: 0.85).combined(with: .opacity))
                .help("Restart & reload routing rules")
            }

            Button {
                withAnimation(.spring(response: 0.28, dampingFraction: 0.86)) { store.activeTab = .settings }
            } label: {
                Image(systemName: "gearshape")
                    .font(.system(size: 11))
                    .foregroundColor(.white.opacity(0.9))
                    .frame(width: 32, height: 30)
                    .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(cardFill))
                    .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).stroke(cardBorder, lineWidth: 0.9))
            }
            .buttonStyle(SplitButtonStyle())
            .help("Settings & Rules")

            Button {
                store.onQuitRequested?()
            } label: {
                Image(systemName: "power")
                    .font(.system(size: 11))
                    .foregroundColor(.white.opacity(0.9))
                    .frame(width: 32, height: 30)
                    .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(cardFill))
                    .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).stroke(cardBorder, lineWidth: 0.9))
            }
            .buttonStyle(SplitButtonStyle())
            .help("Quit SplitNet Menu")
        }
        .animation(.spring(response: 0.26, dampingFraction: 0.84), value: store.running)
    }

    // MARK: - How It Works Tab

    private var howItWorksContent: some View {
        VStack(spacing: 8) {
            ScrollView(.vertical, showsIndicators: true) {
                VStack(alignment: .leading, spacing: 8) {
                    infoCard(
                        icon: "antenna.radiowaves.left.and.right",
                        color: downloadColor,
                        title: "Dual-Network Split Routing (No VPN)",
                        body: "SplitNet runs a lightweight local router (sing-box on utun19) on your Mac. Because it connects directly through your real Wi-Fi and iPhone hardware without a VPN tunnel server, your Wi-Fi network cannot detect or shut off a VPN."
                    )

                    VStack(alignment: .leading, spacing: 6) {
                        Text("Where Each App Goes (when Active)")
                            .font(.system(size: 11, weight: .semibold, design: .rounded))
                            .foregroundColor(.white.opacity(0.88))

                        pathDiagramRow(left: "Steam, Games & Custom", right: "\(store.cellLabel) (\(store.cellDev)) only", accent: cellCyan)
                        pathDiagramRow(left: "Browsers, Code & LAN", right: "Wi-Fi (\(store.wifiDev))", accent: downloadColor)
                        pathDiagramRow(left: "All DNS Queries", right: "NextDNS (\(store.nextdnsID)) DoH", accent: uploadColor)
                    }
                    .padding(10)
                    .background(RoundedRectangle(cornerRadius: 10).fill(cardFill))
                    .overlay(RoundedRectangle(cornerRadius: 10).stroke(cardBorder, lineWidth: 0.9))

                    infoCard(
                        icon: "shield.checkered",
                        color: uploadColor,
                        title: "Paused vs Active & Rollback",
                        body: "At login, SplitNet stays Paused on normal Wi-Fi + NextDNS.app. When started, it registers 172.19.0.1 at resolver #1 alongside NextDNS.app (preserving iCloud Private Relay), verifies Wi-Fi & NextDNS pass, and rolls back automatically on error."
                    )

                    infoCard(
                        icon: "cable.connector",
                        color: cellCyan,
                        title: "USB Cable vs Wireless Tethering",
                        body: "Your Mac has one Wi-Fi radio, so it cannot use Wi-Fi (\(store.wifiDev)) and Wi-Fi Hotspot simultaneously. Use iPhone USB (\(store.cellDev)) for full speeds or Bluetooth PAN for slower wireless fallback."
                    )
                }
            }
            .frame(maxHeight: 280)

            Button {
                withAnimation(.spring(response: 0.28, dampingFraction: 0.86)) { store.activeTab = .overview }
            } label: {
                Text("Back")
                    .font(.system(size: 11.5, weight: .semibold, design: .rounded))
                    .foregroundColor(.white)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 6)
                    .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(pillFill))
            }
            .buttonStyle(SplitButtonStyle())
        }
    }

    private func infoCard(icon: String, color: Color, title: String, body: String) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                Image(systemName: icon)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundColor(color)
                Text(title)
                    .font(.system(size: 12, weight: .semibold, design: .rounded))
                    .foregroundColor(.white.opacity(0.95))
            }
            Text(body)
                .font(.system(size: 11))
                .foregroundColor(.white.opacity(0.72))
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 12).fill(cardFill))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(cardBorder, lineWidth: 0.9))
    }

    private func pathDiagramRow(left: String, right: String, accent: Color) -> some View {
        HStack(spacing: 6) {
            Text(left)
                .font(.system(size: 11, weight: .medium))
                .foregroundColor(.white.opacity(0.85))
            Spacer()
            Image(systemName: "arrow.right")
                .font(.system(size: 10, weight: .bold))
                .foregroundColor(accent)
            Text(right)
                .font(.system(size: 10.5, weight: .semibold, design: .rounded))
                .foregroundColor(accent)
                .padding(.horizontal, 7)
                .padding(.vertical, 2.5)
                .background(RoundedRectangle(cornerRadius: 6).fill(accent.opacity(0.14)))
        }
    }

    // MARK: - Settings & Rules Tab

    private var settingsContent: some View {
        VStack(spacing: 10) {
            ScrollView(.vertical, showsIndicators: true) {
                VStack(alignment: .leading, spacing: 10) {
                    // Display & Startup Card
                    VStack(alignment: .leading, spacing: 9) {
                        Text("Menu Bar & Startup")
                            .font(.system(size: 11.5, weight: .semibold, design: .rounded))
                            .foregroundColor(.white.opacity(0.88))

                        VStack(alignment: .leading, spacing: 5) {
                            Text("Menu bar readout")
                                .font(.system(size: 10.5))
                                .foregroundColor(.white.opacity(0.55))
                            SegmentedChoice(
                                options: MenuBarStyle.allCases.map { ($0, $0.title) },
                                selection: $store.menuBarStyle
                            )
                        }

                        HStack {
                            Text("Icon theme")
                                .font(.system(size: 11))
                                .foregroundColor(.white.opacity(0.85))
                            Spacer()
                            SegmentedChoice(
                                options: IconTheme.allCases.map { ($0, $0.title) },
                                selection: $store.iconTheme
                            )
                            .frame(width: 176)
                        }

                        HStack {
                            Text("Speed units")
                                .font(.system(size: 11))
                                .foregroundColor(.white.opacity(0.85))
                            Spacer()
                            SegmentedChoice(
                                options: [(SpeedUnit.bytes, "B/s"), (SpeedUnit.bits, "bps")],
                                selection: $store.speedUnit
                            )
                            .frame(width: 176)
                        }

                        VStack(alignment: .leading, spacing: 5) {
                            Text("Route through")
                                .font(.system(size: 10.5))
                                .foregroundColor(.white.opacity(0.55))
                            SegmentedChoice(
                                options: [("auto", "Auto"), ("warp", "WARP"), ("splitnet", "SplitNet")],
                                selection: Binding(get: { store.routeVia }, set: { store.setRouteVia($0) })
                            )
                            Text(store.routeVia == "warp"
                                 ? "Sign-in, play and everyday traffic (TCP) go through Cloudflare WARP; big game downloads stay on the phone's 5G"
                                 : store.routeVia == "splitnet"
                                 ? "SplitNet's own routes only: Proton, the phone and Wi-Fi, never WARP"
                                 : "Proton first; WARP stands in while Proton isn't connected")
                                .font(.system(size: 10))
                                .foregroundColor(.white.opacity(0.48))
                        }

                        Toggle(isOn: Binding(
                            get: { store.steam5GOnly },
                            set: { store.setSteam5GOnly($0) }
                        )) {
                            VStack(alignment: .leading, spacing: 1) {
                                Text("Steam Only on 5G")
                                    .font(.system(size: 11.5))
                                Text("Steam and games wait while the phone is on LTE")
                                    .font(.system(size: 10))
                                    .foregroundColor(.white.opacity(0.48))
                            }
                        }
                        .toggleStyle(.switch)
                        .controlSize(.small)

                        Toggle(isOn: Binding(
                            get: { store.launchAtLogin },
                            set: { store.setLaunchAtLogin($0) }
                        )) {
                            VStack(alignment: .leading, spacing: 1) {
                                Text("Open Menu Bar at Login")
                                    .font(.system(size: 11.5))
                                Text("Keeps SplitNet paused until you start it")
                                    .font(.system(size: 10))
                                    .foregroundColor(.white.opacity(0.48))
                            }
                        }
                        .toggleStyle(.switch)
                        .controlSize(.small)

                        Divider().overlay(hairLine)

                        HStack {
                            let helperInstalled = FileManager.default.fileExists(atPath: store.helperCtlBin)
                            VStack(alignment: .leading, spacing: 1) {
                                Text("No-Password Start/Stop")
                                    .font(.system(size: 11))
                                Text(store.helperReady
                                     ? "Root helper installed"
                                     : (helperInstalled ? "Helper update needed" : "Prompts for admin password"))
                                    .font(.system(size: 9.5))
                                    .foregroundColor(store.helperReady ? uploadColor : (helperInstalled ? Color.orange : .white.opacity(0.48)))
                            }
                            Spacer()
                            Button(store.helperReady ? "Remove" : (helperInstalled ? "Update Once" : "Setup Once")) {
                                if store.helperReady { store.removePasswordlessHelper() }
                                else { store.installPasswordlessHelperOnly() }
                            }
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundColor(store.helperReady ? .white.opacity(0.8) : cellCyan)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3.5)
                            .background(RoundedRectangle(cornerRadius: 6).fill((store.helperReady ? Color.white : cellCyan).opacity(0.14)))
                            .contentShape(Rectangle())
        .buttonStyle(.plain)
                        }
                    }
                    .padding(10)
                    .background(RoundedRectangle(cornerRadius: 10).fill(cardFill))
                    .overlay(RoundedRectangle(cornerRadius: 10).stroke(cardBorder, lineWidth: 0.9))

                    // Cellular Routing Rules Card
                    VStack(alignment: .leading, spacing: 7) {
                        HStack {
                            Text("Cellular Rules")
                                .font(.system(size: 11, weight: .semibold, design: .rounded))
                                .foregroundColor(.white.opacity(0.88))
                            Spacer()
                            Button {
                                store.chooseAndAddApp()
                            } label: {
                                Label("Add App", systemImage: "plus")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundColor(cellCyan)
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 3.5)
                                    .background(RoundedRectangle(cornerRadius: 6).fill(cellCyan.opacity(0.16)))
                            }
                            .contentShape(Rectangle())
        .buttonStyle(.plain)
                        }

                        Text("Built-in: Steam, Bridgeplay/Wine, and \(store.rules.defaultDomainsCount) Steam domains")
                            .font(.system(size: 10.5))
                            .foregroundColor(.white.opacity(0.55))

                        if !store.rules.extraProcessNames.isEmpty {
                            VStack(alignment: .leading, spacing: 4) {
                                Text("Custom Apps")
                                    .font(.system(size: 10, weight: .medium))
                                    .foregroundColor(.white.opacity(0.48))
                                ForEach(store.rules.extraProcessNames, id: \.self) { proc in
                                    HStack {
                                        Text(proc)
                                            .font(.system(size: 11, design: .monospaced))
                                            .foregroundColor(.white.opacity(0.9))
                                        Spacer()
                                        Button {
                                            store.removeCustomApp(proc)
                                        } label: {
                                            Image(systemName: "xmark.circle.fill")
                                                .foregroundColor(.white.opacity(0.42))
                                        }
                                        .contentShape(Rectangle())
        .buttonStyle(.plain)
                                    }
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 4)
                                    .background(RoundedRectangle(cornerRadius: 6).fill(Color.white.opacity(0.05)))
                                }
                            }
                        }

                        if !store.rules.extraDomainSuffixes.isEmpty {
                            VStack(alignment: .leading, spacing: 4) {
                                Text("Custom Domains")
                                    .font(.system(size: 10, weight: .medium))
                                    .foregroundColor(.white.opacity(0.48))
                                ForEach(store.rules.extraDomainSuffixes, id: \.self) { dom in
                                    HStack {
                                        Text(dom)
                                            .font(.system(size: 11, design: .monospaced))
                                            .foregroundColor(.white.opacity(0.9))
                                        Spacer()
                                        Button {
                                            store.removeCustomDomain(dom)
                                        } label: {
                                            Image(systemName: "xmark.circle.fill")
                                                .foregroundColor(.white.opacity(0.42))
                                        }
                                        .contentShape(Rectangle())
        .buttonStyle(.plain)
                                    }
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 4)
                                    .background(RoundedRectangle(cornerRadius: 6).fill(Color.white.opacity(0.05)))
                                }
                            }
                        }

                        // Inline add domain field
                        HStack(spacing: 6) {
                            TextField("Add domain (e.g. discord.com)", text: $store.domainInput)
                                .textFieldStyle(.plain)
                                .font(.system(size: 11.5))
                                .padding(.horizontal, 8)
                                .padding(.vertical, 5)
                                .background(RoundedRectangle(cornerRadius: 7).fill(Color.black.opacity(0.25)))
                                .overlay(RoundedRectangle(cornerRadius: 7).stroke(Color.white.opacity(0.12), lineWidth: 0.7))
                                .onSubmit { submitDomain() }

                            Button("Add") { submitDomain() }
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundColor(.white)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 5)
                                .background(RoundedRectangle(cornerRadius: 7).fill(pillFill))
                                .contentShape(Rectangle())
        .buttonStyle(.plain)
                                .disabled(store.domainInput.trimmingCharacters(in: .whitespaces).isEmpty)
                        }

                        if store.needsRestartNotice && store.running {
                            Button {
                                store.restartSplitNet()
                            } label: {
                                HStack {
                                    Image(systemName: "arrow.clockwise")
                                    Text("Restart SplitNet to apply rule changes")
                                }
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundColor(.orange)
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 6)
                                .background(RoundedRectangle(cornerRadius: 8).fill(Color.orange.opacity(0.14)))
                            }
                            .contentShape(Rectangle())
        .buttonStyle(.plain)
                        }
                    }
                    .padding(12)
                    .background(RoundedRectangle(cornerRadius: 12).fill(cardFill))
                    .overlay(RoundedRectangle(cornerRadius: 12).stroke(cardBorder, lineWidth: 0.9))

                    // CLI & Logs Card
                    VStack(alignment: .leading, spacing: 7) {
                        Text("Terminal Tools & Files")
                            .font(.system(size: 11.5, weight: .semibold, design: .rounded))
                            .foregroundColor(.white.opacity(0.88))

                        HStack(spacing: 6) {
                            smallActionBtn("Watch (`splitnet`)", icon: "terminal") { store.openWatchInTerminal() }
                            smallActionBtn("Full Check", icon: "stethoscope") { store.openStatusInTerminal() }
                        }
                        HStack(spacing: 6) {
                            smallActionBtn("Open Log", icon: "doc.text") { store.openLogFile() }
                            smallActionBtn("Edit JSON", icon: "curlybraces") { store.openCustomAppsJSON() }
                        }
                    }
                    .padding(12)
                    .background(RoundedRectangle(cornerRadius: 12).fill(cardFill))
                    .overlay(RoundedRectangle(cornerRadius: 12).stroke(cardBorder, lineWidth: 0.9))

                    if let msg = store.statusMessage, !msg.isEmpty {
                        Text(msg)
                            .font(.system(size: 10.5))
                            .foregroundColor(.white.opacity(0.75))
                            .padding(.horizontal, 4)
                    }
                }
            }
            .frame(maxHeight: 280)

            Button {
                withAnimation(.spring(response: 0.28, dampingFraction: 0.86)) { store.activeTab = .overview }
            } label: {
                Text("Back")
                    .font(.system(size: 11.5, weight: .semibold, design: .rounded))
                    .foregroundColor(.white)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 6)
                    .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(pillFill))
            }
            .buttonStyle(SplitButtonStyle())
        }
    }

    private func submitDomain() {
        let dom = store.domainInput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !dom.isEmpty else { return }
        store.addCustomDomain(dom)
        store.domainInput = ""
    }

    private func smallActionBtn(_ title: String, icon: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Image(systemName: icon).font(.system(size: 10.5))
                Text(title).font(.system(size: 10.5, weight: .medium))
            }
            .foregroundColor(.white.opacity(0.88))
            .frame(maxWidth: .infinity)
            .padding(.vertical, 6)
            .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(Color.white.opacity(0.08)))
        }
        .buttonStyle(SplitButtonStyle())
    }
}

// MARK: - AppDelegate & Custom Menu Bar Renderer

@MainActor
final class SplitNetAppDelegate: NSObject, NSApplicationDelegate, NSPopoverDelegate {
    private var statusItem: NSStatusItem!
    private var popover: NSPopover!
    private let store = SplitNetStore()
    private var pollTimer: Timer?
    private var pingTimer: Timer?
    private var healthTimer: Timer?
    private var outsideClickMonitor: Any?

    func applicationWillTerminate(_ notification: Notification) {
        store.stopPhoneNetworkFeed()  // or its `log stream` outlives the app
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.autosaveName = "local.splitnet.status"

        if let button = statusItem.button {
            button.toolTip = "SplitNet — Click for live speeds, split routing & checks (right-click for quick actions)"
            button.target = self
            button.action = #selector(statusBarClicked(_:))
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }

        let pop = NSPopover()
        pop.behavior = .transient
        pop.animates = true
        pop.delegate = self
        pop.appearance = NSAppearance(named: .darkAqua)
        // The SwiftUI content exists only while the popover is open: made in showPopover, dropped
        // in popoverDidClose. Kept alive while closed, it went on re-rendering on every update.
        popover = pop

        store.onMenuBarNeedsRedraw = { [weak self] in
            self?.redrawStatusItem()
        }
        store.onPopoverBehaviorLock = { [weak self] locked in
            self?.popover.behavior = locked ? .applicationDefined : .transient
        }
        store.onQuitRequested = { [weak self] in
            self?.quitApp()
        }

        redrawStatusItem()
        store.refreshFastStats(forceIfaceRedetect: true)
        store.refreshLivePingAsync()
        store.runHealthCheckAsync()
        store.startPhoneNetworkFeed()

        pollTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.store.refreshFastStats()
            }
        }
        pingTimer = Timer.scheduledTimer(withTimeInterval: 5.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self = self, self.popover.isShown else { return }
                self.store.refreshLivePingAsync()
            }
        }
        healthTimer = Timer.scheduledTimer(withTimeInterval: 30.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.store.runHealthCheckAsync()
            }
        }
    }

    @objc private func statusBarClicked(_ sender: NSStatusBarButton) {
        if let ev = NSApp.currentEvent, ev.type == .rightMouseUp {
            if popover.isShown { popover.performClose(sender) }
            showQuickContextMenu(sender: sender, event: ev)
            return
        }
        if popover.isShown {
            popover.performClose(sender)
        } else {
            store.activeTab = .overview
            store.refreshFastStats(forceIfaceRedetect: true)
            store.refreshLivePingAsync()
            if let last = store.lastCheckTime {
                if !store.issues.isEmpty || Date().timeIntervalSince(last) > 10 { store.runHealthCheckAsync() }
            } else {
                store.runHealthCheckAsync()
            }
            store.activateForeground()
            showPopover(from: sender)
            watchForOutsideClicks()
        }
    }

    /// `.transient` alone misses clicks in other apps when this menu-bar-only app never became active.
    private func watchForOutsideClicks() {
        stopWatchingOutsideClicks()
        outsideClickMonitor = NSEvent.addGlobalMonitorForEvents(
            matching: [.leftMouseDown, .rightMouseDown, .otherMouseDown]
        ) { [weak self] _ in
            Task { @MainActor in
                // `.applicationDefined` means an alert or file picker is open on the popover's behalf.
                guard let self = self, self.popover.isShown, self.popover.behavior == .transient else { return }
                // A click on the menu bar item belongs to its button; closing here would just reopen it.
                if let frame = self.statusItem.button?.window?.frame,
                   frame.insetBy(dx: 0, dy: -1).contains(NSEvent.mouseLocation) { return }
                self.popover.performClose(nil)
            }
        }
    }

    private func stopWatchingOutsideClicks() {
        if let monitor = outsideClickMonitor { NSEvent.removeMonitor(monitor) }
        outsideClickMonitor = nil
    }

    private func showPopover(from button: NSStatusBarButton) {
        if popover.contentViewController == nil {
            let hosting = NSHostingController(rootView: SplitNetPopoverView(store: store))
            hosting.sizingOptions = [.preferredContentSize]
            popover.contentViewController = hosting
        }
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
    }

    func popoverDidClose(_ notification: Notification) {
        stopWatchingOutsideClicks()
        // Nothing renders while closed: no view tree left to update or animate.
        popover.contentViewController = nil
    }

    private func showQuickContextMenu(sender: NSStatusBarButton, event: NSEvent) {
        let menu = NSMenu()
        let toggle = NSMenuItem(
            title: store.running ? "Stop SplitNet (Restore Wi-Fi)" : "Start SplitNet (Wi-Fi + Cellular)",
            action: #selector(menuToggleSplit),
            keyEquivalent: ""
        )
        menu.addItem(toggle)
        if store.running {
            menu.addItem(NSMenuItem(title: "Restart SplitNet", action: #selector(menuRestart), keyEquivalent: ""))
        }
        menu.addItem(.separator())
        store.reloadCustomAppsLocal()
        menu.addItem(quickPickMenu("Everyday Traffic", key: "general", current: store.everydayVia, choices: [
            ("proton", "Proton VPN, while it's connected"), ("wifi", "Wi-Fi"),
        ]))
        menu.addItem(quickPickMenu("Route Through", key: "route", current: store.routeVia, choices: [
            ("auto", "Automatic (Proton first, WARP stands in)"),
            ("warp", "Cloudflare WARP"),
            ("splitnet", "SplitNet only (never WARP)"),
        ]))
        menu.addItem(quickPickMenu("Proton Kill-Switch", key: "killswitch", current: store.protonKillswitch, choices: [
            ("auto", "Auto (hold on unexpected drop/stall)"),
            ("on", "Always On (hold whenever Proton is off)"),
            ("off", "Off (fall back to Wi-Fi)"),
        ]))
        menu.addItem(quickPickMenu("Blocked Sites & Games", key: "proton", current: store.protonMode, choices: [
            ("auto", "Proton VPN first, then the phone"), ("off", "Phone only (ignore Proton)"),
        ]))
        let fiveG = NSMenuItem(title: "Steam Only on 5G", action: #selector(menuToggle5G), keyEquivalent: "")
        fiveG.state = store.steam5GOnly ? .on : .off
        menu.addItem(fiveG)
        menu.addItem(.separator())
        menu.addItem(NSMenuItem(title: "Test Connections Now", action: #selector(menuTestNow), keyEquivalent: ""))
        menu.addItem(NSMenuItem(title: "Open Live Terminal Monitor", action: #selector(menuWatch), keyEquivalent: ""))
        menu.addItem(.separator())
        let themeItem = NSMenuItem(title: "Icon Theme", action: nil, keyEquivalent: "")
        let themeMenu = NSMenu()
        for theme in IconTheme.allCases {
            let item = NSMenuItem(title: theme.title, action: #selector(menuSetIconTheme(_:)), keyEquivalent: "")
            item.representedObject = theme.rawValue
            item.state = store.iconTheme == theme ? .on : .off
            themeMenu.addItem(item)
        }
        themeItem.submenu = themeMenu
        menu.addItem(themeItem)
        menu.addItem(.separator())
        menu.addItem(NSMenuItem(title: "Quit SplitNet Menu", action: #selector(quitApp), keyEquivalent: "q"))
        NSMenu.popUpContextMenu(menu, with: event, for: sender)
    }

    @objc private func menuToggleSplit() {
        if store.running { store.stopSplitNet() } else { store.startSplitNet() }
    }

    @objc private func menuRestart() { store.restartSplitNet() }
    @objc private func menuToggle5G() { store.setSteam5GOnly(!store.steam5GOnly) }

    private func quickPickMenu(_ title: String, key: String, current: String, choices: [(String, String)]) -> NSMenuItem {
        let parent = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        let sub = NSMenu()
        for (value, label) in choices {
            let item = NSMenuItem(title: label, action: #selector(menuQuickPick(_:)), keyEquivalent: "")
            item.representedObject = [key, value]
            item.state = current == value ? .on : .off
            sub.addItem(item)
        }
        parent.submenu = sub
        return parent
    }

    @objc private func menuQuickPick(_ sender: NSMenuItem) {
        guard let kv = sender.representedObject as? [String], kv.count == 2, sender.state != .on else { return }
        if kv[0] == "route" { store.setRouteVia(kv[1]) } else { store.setQuickSetting(kv[0], kv[1]) }
    }

    @objc private func menuSetIconTheme(_ sender: NSMenuItem) {
        if let theme = (sender.representedObject as? String).flatMap(IconTheme.init(rawValue:)) {
            store.iconTheme = theme
        }
    }

    @objc private func menuTestNow() { store.runHealthCheckAsync(force: true) }
    @objc private func menuWatch() { store.openWatchInTerminal() }

    @objc private func quitApp() {
        if popover.isShown { popover.performClose(nil) }
        if store.running {
            store.activateForeground()
            let alert = NSAlert()
            alert.messageText = "SplitNet is currently active"
            alert.informativeText = "Stop SplitNet (restoring normal Wi-Fi) before quitting the menu bar app?"
            alert.addButton(withTitle: "Stop SplitNet & Quit")
            alert.addButton(withTitle: "Quit Menu Only")
            alert.addButton(withTitle: "Cancel")
            let resp = alert.runModal()
            if resp == .alertThirdButtonReturn { return }
            if resp == .alertFirstButtonReturn {
                if SplitNetStore.isHelperReady() {
                    _ = SplitNetStore.runCmdExit("/usr/bin/sudo", ["-n", store.helperCtlBin, "stop"], timeout: 15)
                } else {
                    let source = "do shell script \"\(store.splitnetBin) stop\" with administrator privileges"
                    var err: NSDictionary?
                    NSAppleScript(source: source)?.executeAndReturnError(&err)
                }
            }
        }
        NSApp.terminate(nil)
    }

    // MARK: - Menu Bar Item Rendering

    /// Sizes for the menu bar image, in points. The status bar button adds its own outer padding, so the
    /// image only carries a hair of inset; everything inside is measured from the real text, not fixed slots.
    private enum MB {
        static let height: CGFloat = 22
        static let glyph: CGFloat = 16
        static let inset: CGFloat = 1
        static let glyphToText: CGFloat = 4
        static let prefixToValue: CGFloat = 2.5
        static let topLineY: CGFloat = 11.0
        static let bottomLineY: CGFloat = 0.5
        // The phone's network ("5G" / "LTE"): a small solid pill with the letters cut out of it.
        static let glyphToBadge: CGFloat = 3
        static let badgeHeight: CGFloat = 11
        static let badgePad: CGFloat = 2.5
        static let badgeRadius: CGFloat = 3
    }

    private func redrawStatusItem() {
        guard let button = statusItem.button else { return }
        let style = store.menuBarStyle
        let appearance = button.effectiveAppearance

        // Snapshot all UI state on MainActor before the drawing handler runs
        let isBusy = store.isBusyAction
        let isRunning = store.running
        let hasIssues = !store.issues.isEmpty

        let topPrefix: String
        let topVal: String
        let botPrefix: String
        let botVal: String
        if style == .stackedSplit {
            topPrefix = "W"
            topVal = store.wifiActive ? store.formatRate(store.wifiRxBps, compact: true) : "Off"
            botPrefix = "C"
            botVal = store.cellActive ? store.formatRate(store.cellRxBps, compact: true) : "Off"
        } else {
            let dl = store.wifiRxBps + store.cellRxBps
            let ul = store.wifiTxBps + store.cellTxBps
            topPrefix = "↓"
            topVal = store.formatRate(dl, compact: true)
            botPrefix = "↑"
            botVal = store.formatRate(ul, compact: true)
        }

        let prefixFont = NSFont.monospacedSystemFont(ofSize: 8.5, weight: .semibold)
        let valueFont = NSFont.monospacedDigitSystemFont(ofSize: 9.0, weight: .semibold)

        // Reserve the widest value the compact formatter can produce so the item doesn't jitter as speeds change.
        let valueColumn = ceil(["888K", "8.8M", "888M", "Off"].map {
            NSString(string: $0).size(withAttributes: [.font: valueFont]).width
        }.max() ?? 26)
        let prefixColumn = ceil(max(
            NSString(string: topPrefix).size(withAttributes: [.font: prefixFont]).width,
            NSString(string: botPrefix).size(withAttributes: [.font: prefixFont]).width
        ))

        // The phone's network. The pill is as wide as "LTE" either way, so the item doesn't shift as
        // the phone goes between 5G and LTE (several times an hour).
        let badge = store.phoneNetBadge
        let badgeFont = NSFont.systemFont(ofSize: 8.5, weight: .bold)
        let badgeWidth: CGFloat = badge.map { b in
            ceil(max(NSString(string: "LTE").size(withAttributes: [.font: badgeFont]).width,
                     NSString(string: b).size(withAttributes: [.font: badgeFont]).width)) + MB.badgePad * 2
        } ?? 0
        let badgeBlock = badge == nil ? 0 : MB.glyphToBadge + badgeWidth
        // Steam is held back while the phone isn't on 5G (Steam Only on 5G): the pill says so in orange.
        let badgeWarn = badge != nil && badge != "5G" && store.steam5GOnly

        let width: CGFloat
        if style == .iconOnly {
            width = MB.glyph + MB.inset * 2 + badgeBlock
        } else {
            width = MB.inset + MB.glyph + badgeBlock + MB.glyphToText + prefixColumn + MB.prefixToValue
                + valueColumn + MB.inset
        }
        let height = MB.height

        // Colour theme shows every state; monochrome never colours, so warnings are left to the popover.
        let isColour = store.iconTheme == .colour
        let needsAttention = isBusy || (isRunning && hasIssues)
        let isOff = !(isRunning || isBusy)
        let isTemplate = !isColour

        let img = NSImage(size: NSSize(width: width, height: height), flipped: false) { _ in
            appearance.performAsCurrentDrawingAppearance {
                // A template image is tinted by macOS, so only its alpha matters. A coloured one has to
                // pick black or white for the text itself.
                let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
                let ink = !isTemplate && isDark ? NSColor.white : NSColor.black

                let glyphRect = NSRect(x: MB.inset, y: (height - MB.glyph) / 2, width: MB.glyph, height: MB.glyph)
                let glyphColor: NSColor
                if !isColour {
                    glyphColor = ink
                } else if needsAttention {
                    glyphColor = .systemOrange
                } else if isRunning {
                    glyphColor = isDark
                        ? NSColor(srgbRed: 0.24, green: 0.90, blue: 0.48, alpha: 1.0)
                        : NSColor(srgbRed: 0.08, green: 0.65, blue: 0.30, alpha: 1.0)
                } else {
                    glyphColor = .systemRed
                }
                if let ctx = NSGraphicsContext.current?.cgContext {
                    ctx.saveGState()
                    ctx.setAlpha(isOff && !isColour ? 0.45 : 1.0)
                    ctx.beginTransparencyLayer(auxiliaryInfo: nil)
                    SplitGlyph.draw(in: glyphRect, color: glyphColor, cellularColor: glyphColor,
                                    cellularOff: isOff, lineWidth: 1.6)
                    ctx.endTransparencyLayer()
                    ctx.restoreGState()
                }

                if let badge, let ctx = NSGraphicsContext.current?.cgContext {
                    let pill = NSRect(x: MB.inset + MB.glyph + MB.glyphToBadge,
                                      y: ((height - MB.badgeHeight) / 2).rounded(),
                                      width: badgeWidth, height: MB.badgeHeight)
                    ctx.saveGState()
                    ctx.beginTransparencyLayer(auxiliaryInfo: nil)
                    (isColour && badgeWarn ? NSColor.systemOrange : ink).set()
                    NSBezierPath(roundedRect: pill, xRadius: MB.badgeRadius, yRadius: MB.badgeRadius).fill()
                    // Cut the letters out of the pill, so they show the menu bar through them.
                    ctx.setBlendMode(.destinationOut)
                    let attrs: [NSAttributedString.Key: Any] = [.font: badgeFont, .foregroundColor: NSColor.black]
                    let text = NSString(string: badge)
                    let textW = text.size(withAttributes: attrs).width
                    let baseline = pill.midY - badgeFont.capHeight / 2
                    text.draw(at: NSPoint(x: pill.midX - textW / 2, y: baseline + badgeFont.descender),
                              withAttributes: attrs)
                    ctx.endTransparencyLayer()
                    ctx.restoreGState()
                }

                guard style != .iconOnly else { return }

                let prefixX = MB.inset + MB.glyph + badgeBlock + MB.glyphToText
                let valueRight = prefixX + prefixColumn + MB.prefixToValue + valueColumn

                func drawLine(prefix: String, value: String, y: CGFloat) {
                    NSString(string: prefix).draw(
                        at: NSPoint(x: prefixX, y: y + 0.5),
                        withAttributes: [.font: prefixFont, .foregroundColor: ink.withAlphaComponent(0.55)]
                    )
                    let attrs: [NSAttributedString.Key: Any] = [.font: valueFont, .foregroundColor: ink]
                    let text = NSString(string: value)
                    text.draw(at: NSPoint(x: valueRight - text.size(withAttributes: attrs).width, y: y),
                              withAttributes: attrs)
                }

                drawLine(prefix: topPrefix, value: topVal, y: MB.topLineY)
                drawLine(prefix: botPrefix, value: botVal, y: MB.bottomLineY)
            }
            return true
        }
        img.isTemplate = isTemplate
        let phoneText = badge.map { "phone on \($0), signal \(store.phoneNetSignal)/4" }
        let issueText = store.issues.first
        img.accessibilityDescription = ([isOff ? "SplitNet, off" : "SplitNet"] + [phoneText].compactMap { $0 })
            .joined(separator: ", ")
        var tipParts: [String] = []
        if let pt = phoneText {
            tipParts.append("SplitNet: \(pt)" + (badgeWarn ? " (Steam waits for 5G)" : ""))
        } else {
            tipParts.append(isOff ? "SplitNet: Off" : "SplitNet: Active")
        }
        if let issue = issueText {
            tipParts.append("Warning: \(issue)")
        }
        button.toolTip = tipParts.joined(separator: "\n")
        button.imagePosition = .imageOnly
        button.imageScaling = .scaleNone
        button.image = img
        button.title = ""
    }
}

/// The SplitNet mark: one line that forks into two. Upper branch = Wi-Fi, lower branch = cellular.
/// Shared by the menu bar item; the app icon is drawn from the same geometry.
enum SplitGlyph {
    static func draw(in r: NSRect, color: NSColor, cellularColor: NSColor, cellularOff: Bool, lineWidth: CGFloat) {
        func pt(_ x: CGFloat, _ y: CGFloat) -> NSPoint { NSPoint(x: r.minX + x * r.width, y: r.minY + y * r.height) }
        let dotR = r.height * 0.115
        let start = pt(0.10, 0.5)
        let fork = pt(0.40, 0.5)
        let top = pt(0.885, 0.80)
        let bottom = pt(0.885, 0.20)

        func branch(to end: NSPoint) -> NSBezierPath {
            let p = NSBezierPath()
            p.move(to: fork)
            p.curve(to: end,
                     controlPoint1: NSPoint(x: fork.x + r.width * 0.22, y: fork.y),
                     controlPoint2: NSPoint(x: end.x - r.width * 0.26, y: end.y))
            p.lineWidth = lineWidth
            p.lineCapStyle = .round
            return p
        }
        func dot(_ c: NSPoint) -> NSBezierPath {
            NSBezierPath(ovalIn: NSRect(x: c.x - dotR, y: c.y - dotR, width: dotR * 2, height: dotR * 2))
        }

        color.set()
        let stem = NSBezierPath()
        stem.move(to: start)
        stem.line(to: fork)
        stem.lineWidth = lineWidth
        stem.lineCapStyle = .round
        stem.stroke()
        dot(start).fill()
        branch(to: top).stroke()
        dot(top).fill()

        let cell = branch(to: bottom)
        if cellularOff {
            color.withAlphaComponent(0.45).set()
            cell.setLineDash([lineWidth * 0.9, lineWidth * 1.3], count: 2, phase: 0)
            cell.lineCapStyle = .butt
            cell.stroke()
            dot(bottom).fill()
        } else {
            cellularColor.set()
            cell.stroke()
            dot(bottom).fill()
        }
    }
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    let delegate = SplitNetAppDelegate()
    app.delegate = delegate
    app.run()
}
