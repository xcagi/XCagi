import Cocoa
import CoreGraphics
import ScreenCaptureKit
import Vision


func dialogAXFrame() -> CGRect? {
    guard let app = wechatApp() else { return nil }
    let axApp = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(axApp, 1.0)
    var ref: CFTypeRef?
    guard AXUIElementCopyAttributeValue(axApp, kAXWindowsAttribute as CFString, &ref) == .success,
          let wins = ref as? [AXUIElement] else { return nil }
    for w in wins {
        var sub: CFTypeRef?
        AXUIElementCopyAttributeValue(w, kAXSubroleAttribute as CFString, &sub)
        if ((sub as? String) ?? "") == "AXDialog" {
            let pos = axPoint(w, "AXPosition") ?? .zero
            let size = axSize(w, "AXSize") ?? .zero
            if size.width >= 180 && size.height >= 150 { return CGRect(origin: pos, size: size) }
        }
    }
    return nil
}

func locateDialog() async throws -> WinInfo {
    guard let app = wechatApp(), let frame = dialogAXFrame() else {
        throw NSError(domain: "wx", code: 3, userInfo: [NSLocalizedDescriptionKey: "未找到搜索窗口"])
    }
    let content = try await SCShareableContent.current
    let pid = app.processIdentifier
    let candidates = content.windows.filter { $0.owningApplication?.processID == pid && $0.frame.width >= 180 }
    let cx = frame.midX, cy = frame.midY
    guard let scw = candidates.min(by: {
        hypot($0.frame.midX - cx, $0.frame.midY - cy) < hypot($1.frame.midX - cx, $1.frame.midY - cy)
    }) else { throw NSError(domain: "wx", code: 4, userInfo: [NSLocalizedDescriptionKey: "未找到可捕获的搜索浮层"]) }
    return WinInfo(scw: scw, frame: frame)
}

func ocrBoxes(_ cg: CGImage, pointW: Double, pointH: Double = 9999) -> [BoxItem] {
    let req = VNRecognizeTextRequest()
    req.recognitionLanguages = ["zh-Hans", "en-US"]
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = true
    let handler = VNImageRequestHandler(cgImage: cg, options: [:])
    try? handler.perform([req])
    let scale = Double(cg.width) / pointW
    var items: [BoxItem] = []
    for obs in (req.results ?? []) {
        guard let cand = obs.topCandidates(1).first else { continue }
        let b = obs.boundingBox
        let ix = (b.origin.x * Double(cg.width)) / scale
        let iy = ((1.0 - b.origin.y - b.size.height) * Double(cg.height)) / scale
        let iw = (b.size.width * Double(cg.width)) / scale
        let ih = (b.size.height * Double(cg.height)) / scale
        let sx = (ix*10).rounded()/10, sy = (iy*10).rounded()/10, sw = (iw*10).rounded()/10, sh = (ih*10).rounded()/10
        let isSelf = sy > 50 && greenRatio(cg, x: ix, y: iy, w: iw, h: ih, scale: scale) > 0.12
        items.append(BoxItem(t: cand.string, x: sx, y: sy, w: sw, h: sh, selfMsg: isSelf))
    }
    return items
}

struct BoxItem: Encodable {
    let t: String
    let x: Double
    let y: Double
    let w: Double
    let h: Double
    let selfMsg: Bool
}

func greenRatio(_ cg: CGImage, x: Double, y: Double, w: Double, h: Double, scale: Double) -> Double {
    guard let data = cg.dataProvider?.data, let ptr = CFDataGetBytePtr(data) else { return 0 }
    let bpp = cg.bitsPerPixel / 8
    let bgra = cg.bitmapInfo.contains(.byteOrder32Little)
    let ri = bgra ? 2 : 0, bi = bgra ? 0 : 2
    let bpr = cg.bytesPerRow
    let x0 = max(0, Int((x - 3) * scale)), x1 = min(cg.width, Int((x + w + 3) * scale))
    let y0 = max(0, Int(y * scale)), y1 = min(cg.height, Int((y + h) * scale))
    var total = 0, green = 0
    let step = 3
    var yy = y0
    while yy < y1 {
        var xx = x0
        while xx < x1 {
            total += 1
            let off = yy * bpr + xx * bpp
            let r = Int(ptr[off + ri]), g = Int(ptr[off + 1]), b = Int(ptr[off + bi])
            if g > 95 && g > r + 50 && g > b + 25 { green += 1 }
            xx += step
        }
        yy += step
    }
    return total > 0 ? Double(green) / Double(total) : 0
}

struct Badge: Encodable {
    let x: Double
    let y: Double
    let count: Int
}

func emit(_ dict: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: dict),
       let line = String(data: data, encoding: .utf8) {
        print(line)
    } else {
        print("{\"ok\":false,\"error\":\"encode\"}")
    }
}

func axPoint(_ el: AXUIElement, _ key: String) -> CGPoint? {
    var ref: CFTypeRef?
    guard AXUIElementCopyAttributeValue(el, key as CFString, &ref) == .success,
          let value = ref, AXValueGetType(value as! AXValue) == .cgPoint else { return nil }
    var p = CGPoint.zero
    AXValueGetValue(value as! AXValue, .cgPoint, &p)
    return p
}

func axSize(_ el: AXUIElement, _ key: String) -> CGSize? {
    var ref: CFTypeRef?
    guard AXUIElementCopyAttributeValue(el, key as CFString, &ref) == .success,
          let value = ref, AXValueGetType(value as! AXValue) == .cgSize else { return nil }
    var s = CGSize.zero
    AXValueGetValue(value as! AXValue, .cgSize, &s)
    return s
}

func wechatApp() -> NSRunningApplication? {
    NSRunningApplication.runningApplications(withBundleIdentifier: "com.tencent.xinWeChat").first
}

func activateWeChat(pid: pid_t, axWin: AXUIElement?) {
    if let app = NSRunningApplication(processIdentifier: pid) {
        app.activate(options: [.activateAllWindows])
    }
    if let win = axWin { AXUIElementPerformAction(win, kAXRaiseAction as CFString) }
    usleep(320_000)
}

func findAXWindow(pid: pid_t) -> AXUIElement? {
    let axApp = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(axApp, 1.5)
    var ref: CFTypeRef?
    guard AXUIElementCopyAttributeValue(axApp, kAXWindowsAttribute as CFString, &ref) == .success,
          let wins = ref as? [AXUIElement] else { return nil }
    for w in wins {
        var t: CFTypeRef?
        AXUIElementCopyAttributeValue(w, kAXTitleAttribute as CFString, &t)
        if ((t as? String) ?? "").contains("微信") { return w }
    }
    return wins.first
}

struct WinInfo {
    let scw: SCWindow
    let frame: CGRect
}

func mainAXWindowFrame() -> CGRect? {
    guard let app = wechatApp() else { return nil }
    let axApp = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(axApp, 1.5)
    var ref: CFTypeRef?
    guard AXUIElementCopyAttributeValue(axApp, kAXWindowsAttribute as CFString, &ref) == .success,
          let wins = ref as? [AXUIElement] else { return nil }
    var fallback: CGRect? = nil
    for w in wins {
        var t: CFTypeRef?
        AXUIElementCopyAttributeValue(w, kAXTitleAttribute as CFString, &t)
        let title = (t as? String) ?? ""
        let pos = axPoint(w, "AXPosition") ?? .zero
        let size = axSize(w, "AXSize") ?? .zero
        guard size.width >= 400, size.height >= 300 else { continue }
        if title == "微信" { return CGRect(origin: pos, size: size) }
        if fallback == nil { fallback = CGRect(origin: pos, size: size) }
    }
    return fallback
}

func locateWindow() async throws -> WinInfo {
    guard let app = wechatApp() else { throw NSError(domain: "wx", code: 1, userInfo: [NSLocalizedDescriptionKey: "微信未运行"]) }
    guard let frame = mainAXWindowFrame() else { throw NSError(domain: "wx", code: 2, userInfo: [NSLocalizedDescriptionKey: "未找到微信主窗口，请先打开微信主窗口（勿最小化）"]) }
    let pid = app.processIdentifier
    let content = try await SCShareableContent.current
    let candidates = content.windows.filter {
        $0.owningApplication?.processID == pid && $0.windowLayer == 0 && $0.frame.width >= 400 && $0.frame.height >= 300
    }
    let cx = frame.midX, cy = frame.midY
    guard let scw = candidates.min(by: {
        hypot($0.frame.midX - cx, $0.frame.midY - cy) < hypot($1.frame.midX - cx, $1.frame.midY - cy)
    }) else {
        throw NSError(domain: "wx", code: 2, userInfo: [NSLocalizedDescriptionKey: "未找到可捕获的微信主窗口"])
    }
    return WinInfo(scw: scw, frame: frame)
}

func captureImage(win: SCWindow, scaleFactor: Double = 1.0) async throws -> CGImage {
    let filter = SCContentFilter(desktopIndependentWindow: win)
    let config = SCStreamConfiguration()
    config.showsCursor = false
    config.width = max(1, Int(win.frame.width * scaleFactor))
    config.height = max(1, Int(win.frame.height * scaleFactor))
    return try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
}

func findBadges(cg: CGImage, pointW: Double, pointH: Double, scale: Double) -> [Badge] {
    guard let data = cg.dataProvider?.data else { return [] }
    let ptr = CFDataGetBytePtr(data)
    let bpp = cg.bitsPerPixel / 8
    let bytesPerRow = cg.bytesPerRow
    let maxX = Int(min(pointW, 122.0) * scale)
    let minX = Int(78.0 * scale)
    let maxY = Int((pointH - 40.0) * scale)
    var buckets: [Int: Int] = [:]
    if let ptr {
        var y = Int(20.0 * scale)
        while y < min(maxY, cg.height) {
            var x = minX
            while x < min(maxX, cg.width) {
                let off = y * bytesPerRow + x * bpp
                let bgra = cg.bitmapInfo.contains(.byteOrder32Little)
                let r = Int(ptr[off + (bgra ? 2 : 0)])
                let g = Int(ptr[off + 1])
                let b = Int(ptr[off + (bgra ? 0 : 2)])
                if r > 195 && g < 105 && b < 105 {
                    let bucket = y / max(1, Int(4 * scale))
                    buckets[bucket, default: 0] += 1
                }
                x += 1
            }
            y += 1
        }
    }
    let keys = buckets.keys.sorted()
    var groups: [[Int]] = []
    for k in keys {
        if let last = groups.last, k - last.last! <= 1 {
            groups[groups.count - 1].append(k)
        } else {
            groups.append([k])
        }
    }
    let step = max(1, Int(4 * scale))
    var out: [Badge] = []
    for g in groups {
        let total = g.reduce(0) { $0 + buckets[$1, default: 0] }
        guard total >= 10 else { continue }
        let yStart = Double(g.first! * step) / scale
        let yEnd = Double((g.last! + 1) * step) / scale
        out.append(Badge(x: 100.0, y: (yStart + yEnd) / 2.0, count: total))
    }
    return out
}

func postClick(_ p: CGPoint) {
    let src = CGEventSource(stateID: .hidSystemState)
    let move = CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: p, mouseButton: .left)
    let down = CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: p, mouseButton: .left)
    let up = CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: p, mouseButton: .left)
    for e in [move, down, up] {
        e?.setIntegerValueField(.mouseEventClickState, value: 1)
        e?.setIntegerValueField(.mouseEventButtonNumber, value: 0)
        e?.post(tap: .cghidEventTap)
    }
    usleep(60_000)
}

func postKey(_ code: CGKeyCode, flags: CGEventFlags = []) {
    let src = CGEventSource(stateID: .hidSystemState)
    let down = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: true)
    down?.flags = flags
    let up = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: false)
    up?.flags = flags
    down?.post(tap: .cghidEventTap)
    usleep(30_000)
    up?.post(tap: .cghidEventTap)
}

func numberArg(_ idx: Int, args: [String], default def: Double = 0) -> Double {
    guard idx < args.count, let v = Double(args[idx]) else { return def }
    return v
}

@main
struct Main {
    static func main() async {
        _ = NSApplication.shared
        NSApp.setActivationPolicy(.accessory)
        let args = Array(CommandLine.arguments.dropFirst())
        let cmd = args.first ?? "status"

        do {
            if cmd == "request" {
                let screen = CGRequestScreenCaptureAccess()
                emit(["ok": true, "screenPreflight": screen, "axTrusted": AXIsProcessTrusted()])
                return
            }
            if cmd == "status" {
                var dict: [String: Any] = [
                    "ok": true,
                    "axTrusted": AXIsProcessTrusted(),
                    "screenPreflight": CGPreflightScreenCaptureAccess(),
                    "running": wechatApp() != nil,
                ]
                if let w = try? await locateWindow() {
                    dict["window"] = ["x": w.frame.origin.x, "y": w.frame.origin.y, "w": w.frame.width, "h": w.frame.height]
                }
                emit(dict)
                return
            }
            if cmd == "scan" {
                let info = try await locateWindow()
                let cg = try await captureImage(win: info.scw)
                let req = VNRecognizeTextRequest()
                req.recognitionLanguages = ["zh-Hans", "en-US"]
                req.recognitionLevel = .accurate
                req.usesLanguageCorrection = true
                let handler = VNImageRequestHandler(cgImage: cg, options: [:])
                try handler.perform([req])
                let scale = Double(cg.width) / Double(info.frame.width)
                var items: [BoxItem] = []
                for obs in (req.results ?? []) {
                    guard let cand = obs.topCandidates(1).first else { continue }
                    let b = obs.boundingBox
                    let x = b.origin.x / 1.0
                    let y = 1.0 - b.origin.y - b.size.height
                    let ix = x * Double(cg.width) / scale
                    let iy = y * Double(cg.height) / scale
                    let iw = b.size.width * Double(cg.width) / scale
                    let ih = b.size.height * Double(cg.height) / scale
                    let sx = (ix * 10).rounded() / 10, sy = (iy * 10).rounded() / 10, sw = (iw * 10).rounded() / 10, sh = (ih * 10).rounded() / 10
                    let isSelf = sy > 50 && greenRatio(cg, x: ix, y: iy, w: iw, h: ih, scale: scale) > 0.12
                    items.append(BoxItem(t: cand.string, x: sx, y: sy, w: sw, h: sh, selfMsg: isSelf))
                }
                if args.count >= 2 {
                    try NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:])?
                        .write(to: URL(fileURLWithPath: args[1]))
                }
                let badges = findBadges(cg: cg, pointW: info.frame.width, pointH: info.frame.height, scale: scale)
                let bdata = try JSONEncoder().encode(badges)
                let bobj = (try JSONSerialization.jsonObject(with: bdata)) as? [[String: Any]] ?? []
                emit([
                    "ok": true,
                    "width": Double(info.frame.width),
                    "height": Double(info.frame.height),
                    "items": (try JSONSerialization.jsonObject(with: JSONEncoder().encode(items))) as? [[String: Any]] ?? [],
                    "badges": bobj,
                ])
                return
            }
            if cmd == "click" {
                let info = try await locateWindow()
                activateWeChat(pid: info.scw.owningApplication?.processID ?? 0, axWin: findAXWindow(pid: info.scw.owningApplication?.processID ?? 0))
                let x = numberArg(1, args: args), y = numberArg(2, args: args)
                let screenP = CGPoint(x: info.frame.origin.x + x, y: info.frame.origin.y + y)
                postClick(screenP)
                emit(["ok": true])
                return
            }
            if cmd == "send" {
                guard args.count >= 3 else { emit(["ok": false, "error": "缺少文本"]); return }
                let info = try await locateWindow()
                let pid = info.scw.owningApplication?.processID ?? 0
                activateWeChat(pid: pid, axWin: findAXWindow(pid: pid))
                let x = numberArg(1, args: args), y = numberArg(2, args: args)
                let text = args[3...].joined(separator: " ")
                let pb = NSPasteboard.general
                let old = pb.string(forType: .string)
                let pt = CGPoint(x: info.frame.origin.x + x, y: info.frame.origin.y + y)
                postClick(pt)
                usleep(150_000)
                pb.clearContents()
                pb.setString(text, forType: .string)
                usleep(80_000)
                postKey(9, flags: .maskCommand)
                usleep(250_000)
                postKey(36)
                usleep(250_000)
                if let old { pb.clearContents(); pb.setString(old, forType: .string) }
                emit(["ok": true])
                return
            }
            if cmd == "search" {
                let text = args.dropFirst().joined(separator: " ")
                guard let app = wechatApp(), !text.isEmpty else { emit(["ok": false, "error": "微信未运行或关键词为空"]); return }
                activateWeChat(pid: app.processIdentifier, axWin: findAXWindow(pid: app.processIdentifier))
                if dialogAXFrame() == nil {
                    postKey(3, flags: .maskCommand)
                    usleep(500_000)
                }
                if dialogAXFrame() == nil {
                    emit(["ok": false, "error": "未打开搜索浮层"]); return
                }
                let pb = NSPasteboard.general
                let old = pb.string(forType: .string)
                postKey(0, flags: .maskCommand)
                usleep(60_000)
                pb.clearContents(); pb.setString(text, forType: .string)
                usleep(80_000)
                postKey(9, flags: .maskCommand)
                usleep(700_000)
                if let old { pb.clearContents(); pb.setString(old, forType: .string) }
                let dlg = try await locateDialog()
                let cg = try await captureImage(win: dlg.scw)
                let items = ocrBoxes(cg, pointW: dlg.frame.width)
                emit([
                    "ok": true,
                    "width": Double(dlg.frame.width),
                    "height": Double(dlg.frame.height),
                    "items": (try JSONSerialization.jsonObject(with: JSONEncoder().encode(items))) as? [[String: Any]] ?? [],
                ])
                return
            }
            if cmd == "clickDialog" {
                let dlg = try await locateDialog()
                let x = numberArg(1, args: args), y = numberArg(2, args: args)
                postClick(CGPoint(x: dlg.frame.origin.x + x, y: dlg.frame.origin.y + y))
                usleep(400_000)
                emit(["ok": true])
                return
            }
            if cmd == "paste" {
                guard args.count >= 3 else { emit(["ok": false, "error": "缺少文本"]); return }
                let info = try await locateWindow()
                let pid = info.scw.owningApplication?.processID ?? 0
                activateWeChat(pid: pid, axWin: findAXWindow(pid: pid))
                let x = numberArg(1, args: args), y = numberArg(2, args: args)
                let text = args[3...].joined(separator: " ")
                let pb = NSPasteboard.general
                let old = pb.string(forType: .string)
                let pt = CGPoint(x: info.frame.origin.x + x, y: info.frame.origin.y + y)
                postClick(pt)
                usleep(150_000)
                postKey(0, flags: .maskCommand)
                usleep(60_000)
                pb.clearContents()
                pb.setString(text, forType: .string)
                usleep(80_000)
                postKey(9, flags: .maskCommand)
                usleep(200_000)
                if let old { pb.clearContents(); pb.setString(old, forType: .string) }
                emit(["ok": true])
                return
            }
            if cmd == "key" {
                let name = args.count >= 2 ? args[1] : "esc"
                if name == "enter" { postKey(36) }
                else if name == "esc" { postKey(53) }
                emit(["ok": true])
                return
            }
            emit(["ok": false, "error": "unknown command"])
        } catch {
            emit(["ok": false, "error": error.localizedDescription])
        }
    }
}
