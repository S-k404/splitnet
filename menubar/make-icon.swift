// Draws SplitNet's app icon (AppIcon.iconset → AppIcon.icns via iconutil).
// Usage: swift make-icon.swift <out-dir>
import AppKit

let outDir = URL(fileURLWithPath: CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : ".")
let iconset = outDir.appendingPathComponent("AppIcon.iconset")
try? FileManager.default.removeItem(at: iconset)
try FileManager.default.createDirectory(at: iconset, withIntermediateDirectories: true)

func srgb(_ hex: UInt32, _ a: CGFloat = 1) -> NSColor {
    NSColor(srgbRed: CGFloat((hex >> 16) & 0xff) / 255, green: CGFloat((hex >> 8) & 0xff) / 255,
            blue: CGFloat(hex & 0xff) / 255, alpha: a)
}

/// Same fork geometry as SplitGlyph in SplitNetApp.swift, in a 1024 canvas.
func drawIcon(size px: Int) -> NSBitmapImageRep {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    rep.size = NSSize(width: 1024, height: 1024)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    NSGraphicsContext.current?.imageInterpolation = .high

    // macOS icon grid: 824pt body inset 100pt, continuous-ish corner radius.
    let body = NSRect(x: 100, y: 100, width: 824, height: 824)
    let shape = NSBezierPath(roundedRect: body, xRadius: 186, yRadius: 186)

    // Drop shadow under the body
    NSGraphicsContext.saveGraphicsState()
    let sh = NSShadow()
    sh.shadowColor = NSColor.black.withAlphaComponent(0.32)
    sh.shadowOffset = NSSize(width: 0, height: -10)
    sh.shadowBlurRadius = 24
    sh.set()
    srgb(0x0E1626).setFill()
    shape.fill()
    NSGraphicsContext.restoreGraphicsState()

    // Background: deep navy with a cool glow from the upper left
    NSGraphicsContext.saveGraphicsState()
    shape.addClip()
    NSGradient(colors: [srgb(0x22325A), srgb(0x111A30), srgb(0x0A101E)],
               atLocations: [0, 0.55, 1], colorSpace: .sRGB)!.draw(in: body, angle: -60)
    NSGradient(colors: [srgb(0x3B7BFF, 0.30), srgb(0x3B7BFF, 0)])!
        .draw(fromCenter: NSPoint(x: 360, y: 700), radius: 0, toCenter: NSPoint(x: 360, y: 700), radius: 520, options: [])
    NSGradient(colors: [srgb(0x20E3A0, 0.20), srgb(0x20E3A0, 0)])!
        .draw(fromCenter: NSPoint(x: 760, y: 300), radius: 0, toCenter: NSPoint(x: 760, y: 300), radius: 420, options: [])
    // Top sheen
    NSGradient(colors: [NSColor.white.withAlphaComponent(0.10), NSColor.white.withAlphaComponent(0)])!
        .draw(in: NSRect(x: body.minX, y: body.midY, width: body.width, height: body.height / 2), angle: -90)
    NSGraphicsContext.restoreGraphicsState()

    // Inner hairline
    NSColor.white.withAlphaComponent(0.10).setStroke()
    let hair = NSBezierPath(roundedRect: body.insetBy(dx: 2, dy: 2), xRadius: 184, yRadius: 184)
    hair.lineWidth = 4
    hair.stroke()

    // Fork glyph
    let r = NSRect(x: 212, y: 212, width: 600, height: 600)
    func pt(_ x: CGFloat, _ y: CGFloat) -> NSPoint { NSPoint(x: r.minX + x * r.width, y: r.minY + y * r.height) }
    let lw: CGFloat = 58
    let dotR = r.height * 0.088
    let start = pt(0.10, 0.5), fork = pt(0.40, 0.5), top = pt(0.885, 0.80), bottom = pt(0.885, 0.20)
    func branch(to end: NSPoint) -> NSBezierPath {
        let p = NSBezierPath()
        p.move(to: fork)
        p.curve(to: end, controlPoint1: NSPoint(x: fork.x + r.width * 0.22, y: fork.y),
                controlPoint2: NSPoint(x: end.x - r.width * 0.26, y: end.y))
        p.lineWidth = lw; p.lineCapStyle = .round
        return p
    }
    func dot(_ c: NSPoint, _ k: CGFloat = 1) -> NSBezierPath {
        NSBezierPath(ovalIn: NSRect(x: c.x - dotR * k, y: c.y - dotR * k, width: dotR * 2 * k, height: dotR * 2 * k))
    }
    let wifi = srgb(0xEAF2FF)
    let cell = srgb(0x2EE6A6)

    // soft glow behind strokes
    NSGraphicsContext.saveGraphicsState()
    let glow = NSShadow()
    glow.shadowColor = srgb(0x2EE6A6, 0.45)
    glow.shadowBlurRadius = 36
    glow.shadowOffset = .zero
    glow.set()
    cell.set(); branch(to: bottom).stroke(); dot(bottom, 1.15).fill()
    NSGraphicsContext.restoreGraphicsState()

    NSGraphicsContext.saveGraphicsState()
    let glow2 = NSShadow()
    glow2.shadowColor = srgb(0x7FB2FF, 0.40)
    glow2.shadowBlurRadius = 30
    glow2.shadowOffset = .zero
    glow2.set()
    wifi.set()
    // stem + Wi-Fi branch as one path so the join has no seam
    let main = NSBezierPath()
    main.move(to: start); main.line(to: fork)
    main.curve(to: top, controlPoint1: NSPoint(x: fork.x + r.width * 0.22, y: fork.y),
               controlPoint2: NSPoint(x: top.x - r.width * 0.26, y: top.y))
    main.lineWidth = lw; main.lineCapStyle = .round; main.lineJoinStyle = .round
    main.stroke()
    dot(top, 1.15).fill()
    dot(start, 1.0).fill()
    NSGraphicsContext.restoreGraphicsState()

    // Hollow centers on the end dots read as "endpoints"
    srgb(0x111A30).setFill()
    dot(top, 0.45).fill()
    dot(bottom, 0.45).fill()

    NSGraphicsContext.restoreGraphicsState()
    return rep
}

let sizes: [(String, Int)] = [
    ("icon_16x16", 16), ("icon_16x16@2x", 32), ("icon_32x32", 32), ("icon_32x32@2x", 64),
    ("icon_128x128", 128), ("icon_128x128@2x", 256), ("icon_256x256", 256), ("icon_256x256@2x", 512),
    ("icon_512x512", 512), ("icon_512x512@2x", 1024),
]
for (name, px) in sizes {
    let data = drawIcon(size: px).representation(using: .png, properties: [:])!
    try data.write(to: iconset.appendingPathComponent("\(name).png"))
}
print(iconset.path)
