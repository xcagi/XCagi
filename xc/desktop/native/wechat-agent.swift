import Cocoa
import CryptoKit
import CoreGraphics
import ScreenCaptureKit
import Vision

struct BoxItem: Encodable {
    let t: String
    let x: Double
    let y: Double
    let w: Double
    let h: Double
    var selfMsg: Bool
    var orange: Bool = false
}

struct Badge: Encodable {
    let x: Double
    let y: Double
    let count: Int
}

struct AgentError: Error, LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

func fail(_ message: String) -> AgentError { AgentError(message: message) }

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

func axBool(_ el: AXUIElement, _ key: String) -> Bool {
    var ref: CFTypeRef?
    guard AXUIElementCopyAttributeValue(el, key as CFString, &ref) == .success else { return false }
    return (ref as? Bool) ?? false
}

func axTitle(_ el: AXUIElement) -> String {
    var ref: CFTypeRef?
    guard AXUIElementCopyAttributeValue(el, kAXTitleAttribute as CFString, &ref) == .success else { return "" }
    return (ref as? String) ?? ""
}

func wechatApp() -> NSRunningApplication? {
    NSRunningApplication.runningApplications(withBundleIdentifier: "com.tencent.xinWeChat").first
}

func activateWeChat(pid: pid_t, axWin: AXUIElement?) {
    if let app = NSRunningApplication(processIdentifier: pid) {
        app.activate(options: [.activateAllWindows])
    }
    if let win = axWin { AXUIElementPerformAction(win, kAXRaiseAction as CFString) }
    usleep(280_000)
}

func findAXWindow(pid: pid_t) -> AXUIElement? {
    let axApp = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(axApp, 1.2)
    var ref: CFTypeRef?
    guard AXUIElementCopyAttributeValue(axApp, kAXWindowsAttribute as CFString, &ref) == .success,
          let wins = ref as? [AXUIElement] else { return nil }
    for w in wins where axTitle(w).contains("微信") { return w }
    return wins.first
}

func mainAXWindow() -> (AXUIElement, CGRect)? {
    guard let app = wechatApp() else { return nil }
    let axApp = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(axApp, 1.2)
    var ref: CFTypeRef?
    guard AXUIElementCopyAttributeValue(axApp, kAXWindowsAttribute as CFString, &ref) == .success,
          let wins = ref as? [AXUIElement] else { return nil }
    var fallback: (AXUIElement, CGRect)? = nil
    for w in wins {
        let pos = axPoint(w, "AXPosition") ?? .zero
        let size = axSize(w, "AXSize") ?? .zero
        guard size.width >= 360, size.height >= 260 else { continue }
        let frame = CGRect(origin: pos, size: size)
        if axTitle(w) == "微信" { return (w, frame) }
        if fallback == nil { fallback = (w, frame) }
    }
    return fallback
}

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

func withTimeout<T>(_ seconds: Double, _ op: @escaping () async throws -> T) async throws -> T {
    try await withThrowingTaskGroup(of: T.self) { group in
        group.addTask { try await op() }
        group.addTask {
            try await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
            throw fail("窗口响应超时，请保持微信窗口可见后重试")
        }
        guard let result = try await group.next() else { throw fail("窗口无响应") }
        group.cancelAll()
        return result
    }
}

final class WindowCache {
    static let shared = WindowCache()
    var scw: SCWindow?
    var frame: CGRect = .zero
    var pid: pid_t = 0
    var lastRefresh: TimeInterval = 0
}

func clampFrameToScreen(_ axWin: AXUIElement, _ frame: CGRect) -> CGRect {
    let primaryH = NSScreen.screens.first?.frame.height ?? 1080
    var target: NSScreen? = nil
    var bestArea: CGFloat = -1
    for screen in NSScreen.screens {
        let vf = screen.visibleFrame
        let tl = CGRect(x: vf.minX, y: primaryH - vf.maxY, width: vf.width, height: vf.height)
        let inter = tl.intersection(frame)
        let area = inter.isNull ? 0 : inter.width * inter.height
        if area > bestArea { bestArea = area; target = screen }
    }
    guard let screen = target else { return frame }
    let vf = screen.visibleFrame
    let safe = CGRect(x: vf.minX + 8, y: primaryH - vf.maxY + 8, width: vf.width - 16, height: vf.height - 16)
    if safe.contains(frame) { return frame }
    let w = min(frame.width, safe.width), h = min(frame.height, safe.height)
    let x = min(max(frame.minX, safe.minX), safe.maxX - w)
    let y = min(max(frame.minY, safe.minY), safe.maxY - h)
    if w != frame.width || h != frame.height {
        var size = CGSize(width: w, height: h)
        if let sv = AXValueCreate(.cgSize, &size) {
            AXUIElementSetAttributeValue(axWin, kAXSizeAttribute as CFString, sv)
            usleep(120_000)
        }
    }
    if x != frame.minX || y != frame.minY {
        var pos = CGPoint(x: x, y: y)
        if let pv = AXValueCreate(.cgPoint, &pos) {
            AXUIElementSetAttributeValue(axWin, kAXPositionAttribute as CFString, pv)
            usleep(120_000)
        }
    }
    let np = axPoint(axWin, "AXPosition") ?? CGPoint(x: x, y: y)
    let ns = axSize(axWin, "AXSize") ?? CGSize(width: w, height: h)
    return CGRect(origin: np, size: ns)
}

func resolveWindow(force: Bool = false) async throws -> (SCWindow, CGRect, pid_t) {
    guard let app = wechatApp() else { throw fail("微信未运行") }
    let pid = app.processIdentifier
    guard let (axWin, rawFrame) = mainAXWindow() else {
        throw fail("未找到微信主窗口，请先打开微信主窗口")
    }
    if axBool(axWin, kAXMinimizedAttribute as String) {
        throw fail("微信主窗口已最小化，请恢复窗口后重试")
    }
    // ScreenCaptureKit hangs on windows extending outside the display; pull it back on-screen first.
    let frame = clampFrameToScreen(axWin, rawFrame)
    let cache = WindowCache.shared
    let same = cache.scw != nil && cache.pid == pid
        && abs(cache.frame.minX - frame.minX) < 2 && abs(cache.frame.minY - frame.minY) < 2
        && abs(cache.frame.width - frame.width) < 2 && abs(cache.frame.height - frame.height) < 2
    if same && !force {
        return (cache.scw!, frame, pid)
    }
    let content = try await withTimeout(4) { try await SCShareableContent.current }
    let candidates = content.windows.filter {
        $0.owningApplication?.processID == pid && $0.windowLayer == 0 && $0.frame.width >= 300 && $0.frame.height >= 200
    }
    let cx = frame.midX, cy = frame.midY
    guard let scw = candidates.min(by: {
        let d0 = abs($0.frame.width - frame.width) + abs($0.frame.height - frame.height)
        let d1 = abs($1.frame.width - frame.width) + abs($1.frame.height - frame.height)
        if abs(d0 - d1) > 8 { return d0 < d1 }
        return hypot($0.frame.midX - cx, $0.frame.midY - cy) < hypot($1.frame.midX - cx, $1.frame.midY - cy)
    }) else {
        throw fail("未找到可捕获的微信主窗口")
    }
    cache.scw = scw
    cache.frame = frame
    cache.pid = pid
    cache.lastRefresh = Date().timeIntervalSince1970
    return (scw, frame, pid)
}

func resolveGeometry() throws -> (CGRect, pid_t) {
    guard let app = wechatApp() else { throw fail("微信未运行") }
    let pid = app.processIdentifier
    guard let (axWin, rawFrame) = mainAXWindow() else {
        throw fail("未找到微信主窗口，请先打开微信主窗口")
    }
    if axBool(axWin, kAXMinimizedAttribute as String) {
        throw fail("微信主窗口已最小化，请恢复窗口后重试")
    }
    return (clampFrameToScreen(axWin, rawFrame), pid)
}

func pixelRGB(_ cg: CGImage, _ x: Int, _ y: Int) -> (Int, Int, Int) {
    guard let data = cg.dataProvider?.data else { return (0, 0, 0) }
    let ptr = CFDataGetBytePtr(data)!
    let bpp = cg.bitsPerPixel / 8
    guard bpp >= 3, x >= 0, y >= 0, x < cg.width, y < cg.height else { return (0, 0, 0) }
    let bgra = cg.bitmapInfo.contains(.byteOrder32Little)
    let off = y * cg.bytesPerRow + x * bpp
    return (Int(ptr[off + (bgra ? 2 : 0)]), Int(ptr[off + 1]), Int(ptr[off + (bgra ? 0 : 2)]))
}

/// 输入框顶边（点坐标）：从工具栏行上方沿水平边框线亮度（约34-75）向上扫描，兼容多行草稿向上扩展。
func inputTopPoints(_ cg: CGImage, pointW: Double, pointH: Double, paneLeft: Double, paneRight: Double) -> Double {
    let sx = Double(cg.width) / max(1.0, pointW)
    let sy = Double(cg.height) / max(1.0, pointH)
    var y = pointH - 85.0
    let limit = pointH * 0.35
    let xEnd = min(paneLeft + 320.0, paneRight - 40.0)
    while y > limit {
        var hits = 0
        var total = 0
        var x = paneLeft + 70.0
        while x < xEnd {
            let (r, g, b) = pixelRGB(cg, Int(x * sx), Int(y * sy))
            let br = (r + g + b) / 3
            if br >= 34 && br <= 75 { hits += 1 }
            total += 1
            x += 3.0
        }
        if total > 10 && Double(hits) / Double(total) > 0.65 {
            return y
        }
        y -= 1.0
    }
    return pointH - 148.0
}

/// 绿色「发送」按钮中心（窗口相对点坐标）；输入框为空时按钮置灰返回 nil。
func greenSendButtonRel(_ cg: CGImage, pointW: Double, pointH: Double, paneLeft: Double, paneRight: Double) -> CGPoint? {
    let sx = Double(cg.width) / max(1.0, pointW)
    let sy = Double(cg.height) / max(1.0, pointH)
    var sumX = 0.0, sumY = 0.0, cnt = 0.0
    var y = pointH * 0.80
    let yMax = pointH * 0.96
    let xStart = paneLeft + (paneRight - paneLeft) * 0.5
    while y < yMax {
        var x = xStart
        while x < paneRight {
            let (r, g, b) = pixelRGB(cg, Int(x * sx), Int(y * sy))
            if g > 130 && r < 80 && (g - r) > 80 && g > b + 30 {
                sumX += x
                sumY += y
                cnt += 1.0
            }
            x += 2.0
        }
        y += 2.0
    }
    guard cnt >= 12 else { return nil }
    return CGPoint(x: sumX / cnt, y: sumY / cnt)
}

func moveMouseAway(_ frame: CGRect) {
    let away = CGPoint(x: frame.origin.x + frame.width * 0.5, y: frame.origin.y + frame.height * 0.32)
    CGEvent(mouseEventSource: CGEventSource(stateID: .hidSystemState), mouseType: .mouseMoved, mouseCursorPosition: away, mouseButton: .left)?.post(tap: .cghidEventTap)
}

func locateDialog() async throws -> (SCWindow, CGRect) {
    guard let app = wechatApp(), let frame = dialogAXFrame() else { throw fail("未找到搜索窗口") }
    let content = try await withTimeout(4) { try await SCShareableContent.current }
    let pid = app.processIdentifier
    let candidates = content.windows.filter { $0.owningApplication?.processID == pid && $0.frame.width >= 180 }
    let cx = frame.midX, cy = frame.midY
    guard let scw = candidates.min(by: {
        hypot($0.frame.midX - cx, $0.frame.midY - cy) < hypot($1.frame.midX - cx, $1.frame.midY - cy)
    }) else { throw fail("未找到可捕获的搜索浮层") }
    return (scw, frame)
}

func capture(_ win: SCWindow, frame: CGRect, rect: CGRect?) async throws -> CGImage {
    let filter = SCContentFilter(desktopIndependentWindow: win)
    let config = SCStreamConfiguration()
    config.showsCursor = false
    if let rect, rect.width >= 20, rect.height >= 20 {
        config.sourceRect = rect
        config.width = max(1, Int(rect.width))
        config.height = max(1, Int(rect.height))
    } else {
        config.width = max(1, Int(frame.width))
        config.height = max(1, Int(frame.height))
    }
    do {
        return try await withTimeout(4) { try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config) }
    } catch {
        // Window may have moved or resized between AX lookup and capture; refresh once and retry.
        let (fresh, _, _) = try await resolveWindow(force: true)
        let retryFilter = SCContentFilter(desktopIndependentWindow: fresh)
        return try await withTimeout(4) { try await SCScreenshotManager.captureImage(contentFilter: retryFilter, configuration: config) }
    }
}

func findBadges(cg: CGImage, pointW: Double, pointH: Double, scale: Double) -> [Badge] {
    guard let data = cg.dataProvider?.data, let ptr = CFDataGetBytePtr(data) else { return [] }
    let bpp = cg.bitsPerPixel / 8
    let bgra = cg.bitmapInfo.contains(.byteOrder32Little)
    let ri = bgra ? 2 : 0, bi = bgra ? 0 : 2
    let bytesPerRow = cg.bytesPerRow
    let minX = Int(78.0 * scale)
    let maxX = min(Int(min(pointW, 122.0) * scale), cg.width)
    let minY = Int(20.0 * scale)
    let maxY = min(Int((pointH - 40.0) * scale), cg.height)
    var buckets: [Int: Int] = [:]
    var y = max(0, minY)
    while y < maxY {
        var x = max(0, minX)
        while x < maxX {
            let off = y * bytesPerRow + x * bpp
            let r = Int(ptr[off + ri]), g = Int(ptr[off + 1]), b = Int(ptr[off + bi])
            if r > 190 && g < 110 && b < 110 {
                buckets[y / max(1, Int(4 * scale)), default: 0] += 1
            }
            x += 1
        }
        y += 1
    }
    let keys = buckets.keys.sorted()
    var groups: [[Int]] = []
    for k in keys {
        if let last = groups.last, k - last.last! <= 1 { groups[groups.count - 1].append(k) } else { groups.append([k]) }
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

func isOrangePixel(_ r: Int, _ g: Int, _ b: Int) -> Bool {
    // 微信转账/红包橙色卡片（深色底约 176,96,46；浅色底为亮橙或浅杏橙），排除白/灰气泡与米色背景
    return r >= 150 && (r - b) >= 45 && (r - g) >= 20 && (g - b) >= 10
}

func orangeRatio(_ cg: CGImage, x: Double, y: Double, w: Double, h: Double, scale: Double) -> Double {
    guard let data = cg.dataProvider?.data, let ptr = CFDataGetBytePtr(data) else { return 0 }
    let bpp = cg.bitsPerPixel / 8
    let bgra = cg.bitmapInfo.contains(.byteOrder32Little)
    let ri = bgra ? 2 : 0, bi = bgra ? 0 : 2
    let bpr = cg.bytesPerRow
    let x0 = max(0, Int(x * scale)), x1 = min(cg.width, Int((x + w) * scale))
    let y0 = max(0, Int(y * scale)), y1 = min(cg.height, Int((y + h) * scale))
    var total = 0, hit = 0
    var yy = y0
    while yy < y1 {
        var xx = x0
        while xx < x1 {
            total += 1
            let off = yy * bpr + xx * bpp
            if isOrangePixel(Int(ptr[off + ri]), Int(ptr[off + 1]), Int(ptr[off + bi])) { hit += 1 }
            xx += 2
        }
        yy += 2
    }
    return total > 0 ? Double(hit) / Double(total) : 0
}

/// 沿文字框中线向左右扩展橙色卡片底色边界（允许字形造成的窄间断，遇宽间断停止），还原完整卡片左右边缘。
func orangeCardEdges(_ cg: CGImage, pointW: Double, x: Double, y: Double, w: Double, h: Double) -> (Double, Double) {
    let scale = Double(cg.width) / max(1, pointW)
    let yc = (y + h / 2)
    func isBg(_ px: Int) -> Bool {
        var hits = 0
        for dy in [-3.0, 0.0, 3.0] {
            for dx in [-1.0, 0.0, 1.0] {
                let (r, g, b) = pixelRGB(cg, Int((Double(px) + dx) * scale), Int((yc + dy) * scale))
                if isOrangePixel(r, g, b) { hits += 1 }
            }
        }
        return hits >= 5
    }
    var xl = x
    var gap = 0.0
    while xl > 0 {
        if isBg(Int(xl)) { gap = 0 } else { gap += 1; if gap > 12 { break } }
        xl -= 1
    }
    var xr = x + w
    gap = 0
    while xr < pointW {
        if isBg(Int(xr)) { gap = 0 } else { gap += 1; if gap > 12 { break } }
        xr += 1
    }
    return (xl + gap, xr - gap)
}

/// 聊天输入框左右边界（点坐标）：优先沿 inputTop 水平边框线取主覆盖区间，取不到时按 pane 内缩估算。
func chatInputSpan(_ cg: CGImage, pointW: Double, pointH: Double, inputTop: Double, paneLeft: Double, paneRight: Double) -> (Double, Double) {
    let scale = Double(cg.width) / max(1, pointW)
    var xs: [Double] = []
    for dy in [-1.0, 0.0, 1.0] {
        var x = max(0, min(pointW - 2, paneLeft + 20))
        let xEnd = min(pointW - 2, min(paneRight, paneLeft + 620))
        while x < xEnd {
            let (r, g, b) = pixelRGB(cg, Int(x * scale), Int((inputTop + dy) * scale))
            let br = (r + g + b) / 3
            if br >= 34 && br <= 75 { xs.append(x) }
            x += 1
        }
    }
    if xs.count >= 150, let lo = xs.min(), let hi = xs.max(), hi - lo >= 180 {
        return (lo, hi)
    }
    return (min(pointW - 2, paneLeft + 56), max(0, min(pointW - 1, min(paneRight, paneLeft + 470))))
}

func ocrItems(_ cg: CGImage, pointW: Double, offsetX: Double = 0, offsetY: Double = 0, withSelf: Bool = true) -> [BoxItem] {
    let req = VNRecognizeTextRequest()
    req.recognitionLanguages = ["zh-Hans", "en-US"]
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = true
    let handler = VNImageRequestHandler(cgImage: cg, options: [:])
    try? handler.perform([req])
    let scale = Double(cg.width) / max(1, pointW)
    var items: [BoxItem] = []
    for obs in (req.results ?? []) {
        guard let cand = obs.topCandidates(1).first else { continue }
        let b = obs.boundingBox
        let ix = (b.origin.x * Double(cg.width)) / scale
        let iy = ((1.0 - b.origin.y - b.size.height) * Double(cg.height)) / scale
        let iw = (b.size.width * Double(cg.width)) / scale
        let ih = (b.size.height * Double(cg.height)) / scale
        let sx = ((ix + offsetX) * 10).rounded() / 10
        let sy = ((iy + offsetY) * 10).rounded() / 10
        let sw = (iw * 10).rounded() / 10
        let sh = (ih * 10).rounded() / 10
        let isSelf = withSelf && sy > 50 && greenRatio(cg, x: ix, y: iy, w: iw, h: ih, scale: scale) > 0.12
        let isOrange = withSelf && sy > 50 && orangeRatio(cg, x: ix, y: iy, w: iw, h: ih, scale: scale) > 0.35
        items.append(BoxItem(t: cand.string, x: sx, y: sy, w: sw, h: sh, selfMsg: isSelf, orange: isOrange))
    }
    return items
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
    usleep(25_000)
    up?.post(tap: .cghidEventTap)
}

func windowDict(_ frame: CGRect) -> [String: Any] {
    ["x": frame.origin.x, "y": frame.origin.y, "w": frame.width, "h": frame.height]
}

// MARK: - 朋友圈（Moments）自动化：复用微信原生 AX/SCWindow/剪贴板，全程窗口相对坐标与权限核验

func axAttr(_ el: AXUIElement, _ key: String) -> Any? {
    var ref: CFTypeRef?
    guard AXUIElementCopyAttributeValue(el, key as CFString, &ref) == .success else { return nil }
    return ref
}

func axRole(_ el: AXUIElement) -> String { (axAttr(el, "AXRole") as? String) ?? "" }
func axId(_ el: AXUIElement) -> String { (axAttr(el, "AXIdentifier") as? String) ?? "" }

func axFindById(_ el: AXUIElement, _ id: String, _ depth: Int = 0) -> AXUIElement? {
    if depth > 14 { return nil }
    if axId(el) == id { return el }
    for k in (axAttr(el, "AXChildren") as? [AXUIElement]) ?? [] {
        if let r = axFindById(k, id, depth + 1) { return r }
    }
    return nil
}

func axFrame(_ el: AXUIElement) -> CGRect {
    CGRect(origin: axPoint(el, "AXPosition") ?? .zero, size: axSize(el, "AXSize") ?? .zero)
}

func wechatAXWindows(_ pid: pid_t) -> [AXUIElement] {
    let axApp = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(axApp, 2.0)
    return (axAttr(axApp, "AXWindows") as? [AXUIElement]) ?? []
}

func openPanelAX(_ pid: pid_t) -> AXUIElement? {
    for w in wechatAXWindows(pid) where axRole(w) == "AXWindow" {
        if let s = axFindById(w, "open-panel") { return s }
        if axId(w) == "open-panel" { return w }
    }
    return nil
}

/// 独立朋友圈主窗口（排除同名 360x400/478 的发表 sheet 窗口）。
func momentsMainAX() -> (AXUIElement, CGRect)? {
    guard let app = wechatApp() else { return nil }
    for w in wechatAXWindows(app.processIdentifier) where axTitle(w) == "朋友圈" && axRole(w) == "AXWindow" {
        let f = axFrame(w)
        if f.width >= 380 && f.height >= 450 { return (w, f) }
    }
    return nil
}

func composerSheetAX(in moments: AXUIElement) -> AXUIElement? {
    for k in (axAttr(moments, "AXChildren") as? [AXUIElement]) ?? [] {
        guard axRole(k) == "AXSheet", axId(k) != "open-panel" else { continue }
        let f = axFrame(k)
        if f.width >= 300 && f.width < 500 && f.height >= 300 { return k }
    }
    return nil
}

func cleanClick(_ p: CGPoint) {
    let src = CGEventSource(stateID: .combinedSessionState)
    for t in [CGEventType.mouseMoved, .leftMouseDown, .leftMouseUp] {
        let e = CGEvent(mouseEventSource: src, mouseType: t, mouseCursorPosition: p, mouseButton: .left)
        e?.flags = []
        e?.post(tap: .cghidEventTap)
        usleep(45_000)
    }
}

func cleanKey(_ code: CGKeyCode, _ flags: CGEventFlags = []) {
    let src = CGEventSource(stateID: .combinedSessionState)
    for down in [true, false] {
        let e = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: down)
        e?.flags = flags
        e?.post(tap: .cghidEventTap)
        usleep(40_000)
    }
}

@discardableResult
func raiseMoments(_ axWin: AXUIElement) -> pid_t {
    guard let app = wechatApp() else { return 0 }
    app.activate(options: NSApplication.ActivationOptions.activateAllWindows)
    AXUIElementPerformAction(axWin, kAXRaiseAction as CFString)
    usleep(380_000)
    return app.processIdentifier
}

func captureMomentsFullCG(_ pid: pid_t, _ frame: CGRect) async throws -> CGImage {
    var lastErr: Error = fail("未找到可捕获的朋友圈主窗口")
    for attempt in 0..<3 {
        do {
            let content = try await withTimeout(4) { try await SCShareableContent.current }
            guard let scw = content.windows.first(where: {
                $0.owningApplication?.processID == pid && $0.windowLayer == 0
                    && abs($0.frame.minX - frame.minX) < 6 && abs($0.frame.minY - frame.minY) < 6
                    && abs($0.frame.width - frame.width) < 6 && abs($0.frame.height - frame.height) < 6
            }) else { throw fail("未找到可捕获的朋友圈主窗口") }
            let config = SCStreamConfiguration()
            config.showsCursor = false
            config.width = max(1, Int(frame.width))
            config.height = max(1, Int(frame.height))
            let filter = SCContentFilter(desktopIndependentWindow: scw)
            return try await withTimeout(5) { try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config) }
        } catch {
            lastErr = error
            usleep(useconds_t(500_000 * (attempt + 1)))
        }
    }
    throw lastErr
}

struct MomScan {
    let cg: CGImage
    let ox: Double
    let oy: Double
    let pw: Double
    let ph: Double
    let items: [BoxItem]

    func globalCenter(_ b: BoxItem, winOrigin: CGPoint) -> CGPoint {
        CGPoint(x: winOrigin.x + b.x + b.w / 2, y: winOrigin.y + b.y + b.h / 2)
    }

    func greenButtonRatio(_ b: BoxItem) -> Double {
        let sx = Double(cg.width) / max(1, pw), sy = Double(cg.height) / max(1, ph)
        let x0 = max(0, Int(((b.x - 14 - ox) * sx).rounded())), x1 = min(cg.width, Int(((b.x + b.w + 14 - ox) * sx).rounded()))
        let y0 = max(0, Int(((b.y - 10 - oy) * sy).rounded())), y1 = min(cg.height, Int(((b.y + b.h + 10 - oy) * sy).rounded()))
        var tot = 0, grn = 0
        var y = y0
        while y < y1 {
            var x = x0
            while x < x1 {
                let (r, g, _) = pixelRGB(cg, x, y)
                tot += 1
                if g > 120 && r < 90 && (g - r) > 40 { grn += 1 }
                x += 2
            }
            y += 2
        }
        return tot > 0 ? Double(grn) / Double(tot) : 0
    }

    func hasBackArrow() -> Bool {
        let sx = Double(cg.width) / max(1, pw), sy = Double(cg.height) / max(1, ph)
        let (br, bg, bb) = pixelRGB(cg, Int((83 - ox) * sx), Int((15 - oy) * sy))
        var cnt = 0
        for y in 15..<31 {
            for x in 83..<94 {
                let (r, g, b) = pixelRGB(cg, Int((Double(x) - ox) * sx), Int((Double(y) - oy) * sy))
                if r + g + b - (br + bg + bb) > 80 { cnt += 1 }
            }
        }
        return cnt >= 12
    }
}

func scanMoments(_ pid: pid_t, _ frame: CGRect, _ relRect: CGRect?) async throws -> MomScan {
    let full = try await captureMomentsFullCG(pid, frame)
    let all = ocrItems(full, pointW: frame.width, offsetX: 0, offsetY: 0, withSelf: false)
    let items: [BoxItem]
    if let rel = relRect, rel.width >= 20, rel.height >= 20 {
        items = all.filter {
            let cx = $0.x + $0.w / 2, cy = $0.y + $0.h / 2
            return cx >= rel.minX && cx <= rel.maxX && cy >= rel.minY && cy <= rel.maxY
        }
    } else {
        items = all
    }
    // 所有坐标统一为朋友圈窗口左上角原点的点坐标；cg 为对应整窗截图。
    return MomScan(cg: full, ox: 0, oy: 0, pw: frame.width, ph: frame.height, items: items)
}

func toolbarIconCenters(_ cg: CGImage, pointW: Double, pointH: Double, xMin: Double) -> [CGPoint] {
    let sx = Double(cg.width) / max(1.0, pointW), sy = Double(cg.height) / max(1.0, pointH)
    var cols: [Int] = []
    let startX = Int(max(0, xMin)), endX = Int(max(0, pointW - 10))
    if startX >= endX { return [] }
    for x in startX..<endX {
        var bright = 0
        for y in stride(from: 11.0, through: 31.0, by: 1.0) {
            let (r, g, b) = pixelRGB(cg, Int(Double(x) * sx), Int(y * sy))
            if r > 205 && g > 205 && b > 205 { bright += 1 }
        }
        if bright >= 2 { cols.append(x) }
    }
    var groups: [[Int]] = []
    for x in cols {
        if let last = groups.last?.last, x - last <= 4 { groups[groups.count - 1].append(x) }
        else { groups.append([x]) }
    }
    return groups.compactMap { g in
        guard (g.last ?? 0) - (g.first ?? 0) >= 2, let f = g.first, let l = g.last else { return nil }
        return CGPoint(x: Double(f + l) / 2.0, y: 21.0)
    }
}

func openMomentsWindow() async throws -> (AXUIElement, CGRect) {
    if let m = momentsMainAX() { return m }
    guard let app = wechatApp(), let (mainAX, mainFrame) = mainAXWindow() else {
        throw fail("微信未运行或未找到微信主窗口")
    }
    let pid = app.processIdentifier
    activateWeChat(pid: pid, axWin: mainAX)

    var menuItem: BoxItem? = nil
    for railY in [265.0, 223.0, 307.0, 185.0] {
        cleanClick(CGPoint(x: mainFrame.minX + 22, y: mainFrame.minY + railY))
        usleep(1_200_000)
        let (mwin, mframe, _) = try await resolveWindow(force: true)
        let strip = CGRect(x: 40, y: 40, width: 300, height: min(330, mframe.height - 40))
        let cg = try await capture(mwin, frame: mframe, rect: strip)
        let items = ocrItems(cg, pointW: strip.width, offsetX: strip.minX, offsetY: strip.minY, withSelf: false)
        if let hit = items.first(where: { $0.t.contains("朋友圈") && $0.w < 120 }) {
            menuItem = hit
            break
        }
        _ = menuItem
    }
    guard let menu = menuItem else { throw fail("在「发现」菜单中未找到「朋友圈」入口") }
    activateWeChat(pid: pid, axWin: mainAX)
    cleanClick(CGPoint(x: mainFrame.minX + menu.x + menu.w / 2, y: mainFrame.minY + menu.y + menu.h / 2))
    usleep(2_500_000)
    if let m = momentsMainAX() { return m }

    // Moments opened inline in main window: click rightmost toolbar icon (独立窗口显示) of the 4-icon group.
    activateWeChat(pid: pid, axWin: mainAX)
    let (mwin, mframe, _) = try await resolveWindow(force: true)
    let cg = try await capture(mwin, frame: mframe, rect: nil)
    let icons = toolbarIconCenters(cg, pointW: mframe.width, pointH: mframe.height, xMin: 380)
    var pop: CGPoint? = nil
    if icons.count >= 3 {
        for i in 2..<icons.count {
            let d1 = icons[i].x - icons[i - 1].x, d2 = icons[i - 1].x - icons[i - 2].x
            if d1 >= 30 && d1 <= 60 && d2 >= 30 && d2 <= 60 { pop = icons[i] }
        }
    }
    guard let popPt = pop else { throw fail("未找到朋友圈「独立窗口显示」按钮") }
    cleanClick(CGPoint(x: mframe.minX + popPt.x, y: mframe.minY + popPt.y))
    usleep(2_500_000)
    if let m = momentsMainAX() { return m }
    throw fail("未能打开独立朋友圈窗口")
}

func normOCRText(_ s: String) -> String {
    String(s.unicodeScalars.filter { CharacterSet.alphanumerics.contains($0) || ($0.value >= 0x4E00 && $0.value <= 0x9FFF) })
}

func fuzzyOCRHit(_ needle: String, _ hay: String) -> Bool {
    let n = Array(normOCRText(needle)), h = normOCRText(hay)
    guard !n.isEmpty else { return true }
    if n.count < 2 { return h.contains(String(n)) }
    if h.contains(String(n)) { return true }
    var hits = 0, total = 0
    for i in stride(from: 0, to: n.count - 1, by: 2) where i + 2 <= n.count {
        total += 1
        if h.contains(String(n[i..<(i + 2)])) { hits += 1 }
    }
    return total > 0 && Double(hits) / Double(total) >= 0.6
}

func discardComposerIfOpen(_ momAX: AXUIElement, _ frame: CGRect, pid: pid_t) async {
    guard let sheet = composerSheetAX(in: momAX) else { return }
    raiseMoments(momAX)
    let sf = axFrame(sheet)
    let strip = CGRect(x: sf.minX - frame.minX, y: sf.maxY - frame.minY - 90, width: sf.width, height: 90)
    if let sc = try? await scanMoments(pid, frame, strip),
       let cancel = sc.items.first(where: { $0.t.contains("取消") }) {
        cleanClick(sc.globalCenter(cancel, winOrigin: frame.origin))
    } else {
        cleanClick(CGPoint(x: sf.minX + 119, y: sf.maxY - 46))
    }
    usleep(1_000_000)
    if let shStill = composerSheetAX(in: momAX),
       let confirmSheet = ((axAttr(shStill, "AXChildren") as? [AXUIElement]) ?? []).first(where: {
           axRole($0) == "AXSheet" && axFrame($0).height < 220
       }) {
        let cf = axFrame(confirmSheet)
        cleanClick(CGPoint(x: cf.minX + 80, y: cf.minY + cf.height * 0.7))
        usleep(800_000)
    }
    if let sc2 = try? await scanMoments(pid, frame, nil),
       let drop = sc2.items.first(where: { $0.t.contains("不保留") }) {
        cleanClick(sc2.globalCenter(drop, winOrigin: frame.origin))
        usleep(800_000)
    }
}

func findNestedVisibilitySheet(_ root: AXUIElement, _ depth: Int = 0) -> AXUIElement? {
    if depth > 5 { return nil }
    for k in (axAttr(root, "AXChildren") as? [AXUIElement]) ?? [] {
        if axRole(k) == "AXSheet", axId(k) != "open-panel" {
            let f = axFrame(k)
            // 可见性面板高 435（发表框为 400/478，确认弹窗仅 150 高）
            if f.width >= 330 && f.width < 400 && f.height >= 425 && f.height <= 445 { return k }
        }
        if let r = findNestedVisibilitySheet(k, depth + 1) { return r }
    }
    return nil
}

func applyVisibility(_ visibility: String, _ momAX: AXUIElement, _ frame: CGRect, pid: pid_t) async throws {
    let want = visibility == "private" ? "私密" : "公开"
    for _ in 0..<2 {
        guard let sheet = composerSheetAX(in: momAX) else { throw fail("发表窗口已关闭") }
        let sf = axFrame(sheet)
        let rel = CGRect(x: sf.minX - frame.minX, y: sf.minY - frame.minY, width: sf.width, height: sf.height)
        let sc = try await scanMoments(pid, frame, rel)
        guard let who = sc.items.first(where: { $0.t.contains("谁可以看") && $0.x < rel.minX + 200 }) else {
            throw fail("未找到「谁可以看」设置项")
        }
        let rowVals = sc.items.filter { abs(($0.y + $0.h / 2) - (who.y + who.h / 2)) < 16 && $0.x > rel.minX + rel.width * 0.5 }
        if rowVals.contains(where: { $0.t.contains(want) }) { return }

        raiseMoments(momAX)
        cleanClick(CGPoint(x: frame.minX + max(who.x + 24, rel.minX + 110), y: frame.minY + who.y + who.h / 2))
        var visFound: AXUIElement? = nil
        for _ in 0..<8 {
            usleep(500_000)
            visFound = findNestedVisibilitySheet(momAX)
            if visFound != nil { break }
        }
        guard let visSheet = visFound else { throw fail("可见性选择面板未打开") }
        let vf = axFrame(visSheet)
        let vrel = CGRect(x: vf.minX - frame.minX, y: vf.minY - frame.minY, width: vf.width, height: vf.height)
        let vsc = try await scanMoments(pid, frame, vrel)
        guard let opt = vsc.items.first(where: { $0.t == want || ($0.t.count <= 4 && $0.t.contains(want)) }) else {
            throw fail("可见性面板未找到选项「\(want)」")
        }
        cleanClick(sc.globalCenter(opt, winOrigin: frame.origin))
        usleep(700_000)
        let bottomHalf = CGRect(x: vrel.minX, y: vrel.midY, width: vrel.width, height: vrel.height / 2)
        if let vsc2 = try? await scanMoments(pid, frame, bottomHalf),
           let ok = vsc2.items.first(where: { $0.t.contains("确定") }) {
            cleanClick(sc.globalCenter(ok, winOrigin: frame.origin))
        }
        usleep(1_400_000)
    }
    throw fail("未能将可见范围确认为「\(want)」，已停止发表")
}

func selectImagesInOpenPanel(_ paths: [String], pid: pid_t) async throws {
    var panel: AXUIElement? = nil
    for _ in 0..<8 {
        if let p = openPanelAX(pid) { panel = p; break }
        usleep(500_000)
    }
    guard let p0 = panel else { throw fail("未打开系统「选择文件」面板") }
    if axFindById(p0, "GoToWindow") != nil {
        cleanKey(53)
        usleep(500_000)
    }
    guard openPanelAX(pid) != nil else { return }
    let pb = NSPasteboard.general
    let old = pb.string(forType: .string)
    pb.clearContents()
    let urls = paths.map { NSURL(fileURLWithPath: $0) } as [NSPasteboardWriting]
    pb.writeObjects(urls)
    usleep(150_000)
    cleanKey(9, [.maskCommand])
    usleep(1_200_000)
    pb.clearContents()
    if let old { pb.setString(old, forType: .string) }

    if let cur = openPanelAX(pid), let ok = axFindById(cur, "OKButton") {
        let enabled = (axAttr(ok, "AXEnabled") as? Bool) ?? false
        guard enabled else {
            if let cancel = axFindById(cur, "CancelButton") { AXUIElementPerformAction(cancel, kAXPressAction as CFString) }
            throw fail("所选图片在文件面板中未选中（OK 按钮不可用），已取消")
        }
        AXUIElementPerformAction(ok, kAXPressAction as CFString)
    }
    for _ in 0..<8 {
        if openPanelAX(pid) == nil { return }
        usleep(500_000)
    }
    if let cur = openPanelAX(pid), let cancel = axFindById(cur, "CancelButton") {
        AXUIElementPerformAction(cancel, kAXPressAction as CFString)
    }
    throw fail("文件面板未能正常关闭，已取消发表")
}

func scrollMomentsTop(_ frame: CGRect) {
    let src = CGEventSource(stateID: .combinedSessionState)
    let pt = CGPoint(x: frame.minX + min(150, frame.width / 3), y: frame.minY + min(350, frame.height - 120))
    CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left)?.post(tap: .cghidEventTap)
    usleep(80_000)
    for _ in 0..<10 {
        let e = CGEvent(scrollWheelEvent2Source: src, units: .pixel, wheelCount: 1, wheel1: 800, wheel2: 0, wheel3: 0)
        e?.post(tap: .cghidEventTap)
        usleep(50_000)
    }
}

func readBackMomentsInAlbum(text: String, _ momAX: AXUIElement, _ pid: pid_t) async -> (Bool, String, String) {
    raiseMoments(momAX)
    var frame = axFrame(momAX)
    if let sc = try? await scanMoments(pid, frame, nil), !sc.hasBackArrow() {
        // 点击封面右下角本人头像，弹出本人名片，再双击第一张朋友圈缩略图进入「我的相册」
        cleanClick(CGPoint(x: frame.minX + frame.width - 30, y: frame.minY + 236))
        usleep(2_200_000)
        var cardRect: CGRect? = nil
        if let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] {
            for w in list {
                guard let owner = w[kCGWindowOwnerPID as String] as? Int32, owner == pid else { continue }
                guard (w[kCGWindowLayer as String] as? Int) == 0 else { continue }
                let name = (w[kCGWindowName as String] as? String) ?? ""
                if name == "微信" || name == "朋友圈" { continue }
                guard let bd = w[kCGWindowBounds as String] as? [String: Any],
                      let r = CGRect(dictionaryRepresentation: bd as CFDictionary) else { continue }
                if r.width >= 280 && r.width <= 380 && r.height >= 350 && r.height <= 450 {
                    cardRect = r
                    break
                }
            }
        }
        guard let cr = cardRect else { return (false, "", "未找到本人名片弹窗，未做相册回读") }
        let thumb = CGPoint(x: cr.minX + 146, y: cr.minY + 158)
        cleanClick(thumb)
        usleep(400_000)
        cleanClick(thumb)
        usleep(4_200_000)
    }
    if let fresh = momentsMainAX() { frame = fresh.1 }
    scrollMomentsTop(frame)
    usleep(1_200_000)
    let shotPath = "/tmp/xcagi-moments-readback-\(Int(Date().timeIntervalSince1970)).png"
    if let sc = try? await scanMoments(pid, frame, nil) {
        if let data = NSBitmapImageRep(cgImage: sc.cg).representation(using: .png, properties: [:]) {
            try? data.write(to: URL(fileURLWithPath: shotPath))
        }
        let joined = sc.items.map { $0.t }.joined(separator: " ")
        let hit = text.isEmpty ? joined.contains("今天") : fuzzyOCRHit(text, joined)
        // 返回主 feed，便于下次发布与日常使用
        if sc.hasBackArrow() {
            cleanClick(CGPoint(x: frame.minX + 88, y: frame.minY + 23))
            usleep(800_000)
        }
        return (hit, shotPath, hit ? "已在「我的相册-今天」回读到本条动态" : "发表框已关闭，但相册 OCR 未完全匹配文案（截图已留存）")
    }
    return (false, "", "发表框已关闭，回读截图失败")
}

func handlePostMoment(_ args: [String]) async -> [String: Any] {
    do {
        guard let raw = args.first, let data = raw.data(using: .utf8),
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            return ["ok": false, "error": "postMoment 需要 JSON 参数 {text, images, visibility}"]
        }
        let text = String(obj["text"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let visibility = String(obj["visibility"] as? String ?? "public")
        guard visibility == "private" || visibility == "public" else {
            return ["ok": false, "error": "visibility 仅支持 private（仅自己可见）或 public（公开）"]
        }
        let images = (obj["images"] as? [Any] ?? []).map { "\($0)" }.filter { !$0.isEmpty }
        guard !text.isEmpty || !images.isEmpty else { return ["ok": false, "error": "朋友圈文案与图片不能同时为空"] }
        guard text.count <= 1800 else { return ["ok": false, "error": "朋友圈文案过长（上限 1800 字）"] }
        guard images.count <= 9 else { return ["ok": false, "error": "朋友圈图片最多 9 张"] }
        let imgExts: Set<String> = ["png", "jpg", "jpeg", "webp", "heic", "gif", "bmp", "tiff"]
        for p in images {
            guard FileManager.default.fileExists(atPath: p), imgExts.contains((p as NSString).pathExtension.lowercased()) else {
                return ["ok": false, "error": "图片不存在或格式不支持：\(p)"]
            }
        }

        let (momAX, frame) = try await openMomentsWindow()
        let pid = raiseMoments(momAX)
        guard composerSheetAX(in: momAX) == nil, openPanelAX(pid) == nil else {
            return ["ok": false, "error": "朋友圈已有未关闭的发表框或选文件面板，为避免误操作请先人工处理"]
        }

        var cgFull = try await scanMoments(pid, frame, nil)
        if cgFull.hasBackArrow() {
            cleanClick(CGPoint(x: frame.minX + 88, y: frame.minY + 23))
            usleep(1_500_000)
            cgFull = try await scanMoments(pid, frame, nil)
        }
        let icons = toolbarIconCenters(cgFull.cg, pointW: frame.width, pointH: frame.height, xMin: frame.width * 0.45)
        let camX = icons.count >= 4 ? icons[icons.count - 2].x : frame.width - 74
        let camPt = CGPoint(x: frame.minX + camX, y: frame.minY + 21)
        if images.isEmpty {
            let src = CGEventSource(stateID: .combinedSessionState)
            CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: camPt, mouseButton: .left)?.post(tap: .cghidEventTap)
            usleep(80_000)
            let down = CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: camPt, mouseButton: .left)
            down?.flags = []
            down?.post(tap: .cghidEventTap)
            usleep(1_400_000)
            let up = CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: camPt, mouseButton: .left)
            up?.flags = []
            up?.post(tap: .cghidEventTap)
            usleep(1_600_000)
        } else {
            cleanClick(camPt)
            try await selectImagesInOpenPanel(images, pid: pid)
        }

        guard composerSheetAX(in: momAX) != nil else { throw fail("未弹出朋友圈发表窗口") }
        do {
            try await applyVisibility(visibility, momAX, frame, pid: pid)
            if !text.isEmpty {
                let pb = NSPasteboard.general
                let old = pb.string(forType: .string)
                var textOK = false
                for _ in 0..<2 where !textOK {
                    if let sh = composerSheetAX(in: momAX) {
                        let sf = axFrame(sh)
                        cleanClick(CGPoint(x: sf.minX + 100, y: sf.minY + 55))
                        usleep(350_000)
                        pb.clearContents()
                        pb.setString(text, forType: .string)
                        usleep(80_000)
                        cleanKey(9, [.maskCommand])
                        usleep(1_000_000)
                        let rel = CGRect(x: sf.minX - frame.minX, y: sf.minY - frame.minY, width: sf.width, height: sf.height)
                        if let sc = try? await scanMoments(pid, frame, rel),
                           let who = sc.items.first(where: { $0.t.contains("谁可以看") && $0.x < rel.minX + 200 }) {
                            let inputText = sc.items.filter {
                                $0.y > rel.minY + 25 && $0.y + $0.h < who.y - 18 && !$0.t.contains("这一刻的想法")
                            }.map { $0.t }.joined(separator: " ")
                            textOK = fuzzyOCRHit(text, inputText)
                        }
                    }
                }
                pb.clearContents()
                if let old { pb.setString(old, forType: .string) }
                guard textOK else { throw fail("文案粘贴后 OCR 校验未通过，已取消发表") }
            }

            // 发表前最后一次核验权限行（安全红线：权限不符绝不点击发表）
            let want = visibility == "private" ? "私密" : "公开"
            guard let shPre = composerSheetAX(in: momAX) else { throw fail("发表窗口已消失") }
            let sfPre = axFrame(shPre)
            let preRel = CGRect(x: sfPre.minX - frame.minX, y: sfPre.minY - frame.minY, width: sfPre.width, height: sfPre.height)
            let preSc = try await scanMoments(pid, frame, preRel)
            guard let whoPre = preSc.items.first(where: { $0.t.contains("谁可以看") && $0.x < preRel.minX + 200 }) else {
                throw fail("发表前未找到「谁可以看」权限行，已拦截")
            }
            let visVals = preSc.items.filter { abs(($0.y + $0.h / 2) - (whoPre.y + whoPre.h / 2)) < 16 && $0.x > preRel.minX + preRel.width * 0.5 }
            guard visVals.contains(where: { $0.t.contains(want) }) else {
                throw fail("发表前权限行非「\(want)」，已拦截发布")
            }

            let btnStrip = CGRect(x: preRel.minX, y: preRel.maxY - 95, width: preRel.width, height: 95)
            let bsc = try await scanMoments(pid, frame, btnStrip)
            guard let pubBtn = bsc.items.first(where: { $0.t.contains("发表") && $0.x > preRel.minX + preRel.width * 0.4 }),
                  bsc.greenButtonRatio(pubBtn) >= 0.2 else {
                throw fail("「发表」按钮未处于绿色可点状态，已取消")
            }
            cleanClick(bsc.globalCenter(pubBtn, winOrigin: frame.origin))
            var closed = false
            for _ in 0..<16 {
                usleep(500_000)
                if composerSheetAX(in: momAX) == nil { closed = true; break }
            }
            guard closed else {
                return ["ok": false, "error": "点击发表后窗口未关闭，已停止且未自动重试（请人工核对避免重复发布）"]
            }
            let (hit, shot, msg) = await readBackMomentsInAlbum(text: text, momAX, pid)
            return ["ok": true, "visibility": visibility, "readBack": hit, "screenshot": shot, "detail": msg]
        } catch {
            await discardComposerIfOpen(momAX, frame, pid: pid)
            throw error
        }
    } catch {
        return ["ok": false, "error": error.localizedDescription]
    }
}

// Only continue in the input that sent the verified header. Never search again for private text.
private var ownerWindow: (pid_t, CGRect, UInt32, UInt32, TimeInterval)?
private func ownerCount(_ type: CGEventType) -> UInt32 {
    CGEventSource.counterForEventType(.combinedSessionState, eventType: type)
}

// Active delivery uses accessibility identities. No search results, OCR titles or list previews.
private func outboxHash(_ value: String) -> String {
    SHA256.hash(data: Data(value.utf8)).map { String(format: "%02x", $0) }.joined()
}

private func uniquePeer(_ entries: [(String, String)], _ target: String) throws -> Int {
    func key(_ name: String) -> String {
        name.trimmingCharacters(in: .whitespacesAndNewlines).precomposedStringWithCompatibilityMapping
            .folding(options: [.caseInsensitive, .widthInsensitive], locale: nil)
    }
    let hits = entries.indices.filter { key(entries[$0].0) == key(target) }
    for (name, _) in entries {
        let label = key(name)
        if let cut = label.range(of: "..."), key(target).hasPrefix(String(label[..<cut.lowerBound])) {
            throw fail("会话名称被截断")
        }
    }
    guard !target.isEmpty, !target.contains("…"), !target.contains("..."), hits.count == 1,
          let i = hits.first, entries[i].0.utf8.elementsEqual(target.utf8),
          entries.allSatisfy({ !$0.0.isEmpty && !$0.1.isEmpty && $0.0 != $0.1 }),
          Set(entries.map { $0.1 }).count == entries.count else { throw fail("无法唯一核实接收人") }
    return i
}

private struct OutboxView: Equatable {
    let target: String, peer: String, window: String, rows: [String]
    var json: [String: Any] { ["target": target, "peer": peer, "window": window, "rows": rows] }
    func appended(to old: Self) -> Bool {
        peer == old.peer && window == old.window && target == old.target &&
            rows.count == old.rows.count + 1 && rows.starts(with: old.rows) && Set(rows).count == rows.count
    }
}

private func outboxNodes(_ root: AXUIElement, _ depth: Int = 0) throws -> [AXUIElement] {
    guard depth < 15 else { throw fail("无法核实界面层次") }
    if axAttr(root, "AXRows") != nil { return [root] }
    let children = axAttr(root, "AXChildren") as? [AXUIElement] ?? []
    return [root] + (try children.flatMap { try outboxNodes($0, depth + 1) })
}

private func fileURLs(_ root: AXUIElement) throws -> [String] {
    try outboxNodes(root).compactMap { node in
        guard let url = axAttr(node, "AXURL") as? URL, url.isFileURL else { return nil }
        return url.path
    }
}

private struct ChatSurface {
    let pid: pid_t, window: AXUIElement, input: AXUIElement, pane: CGRect
    let view: OutboxView, messages: [AXUIElement]
    let clicks: UInt32, keys: UInt32

    init(_ target: String, select: Bool = false) throws {
        let apps = NSRunningApplication.runningApplications(withBundleIdentifier: "com.tencent.xinWeChat")
        guard apps.count == 1, let app = apps.first, app.isActive,
              let (win, frame) = mainAXWindow(), axBool(win, "AXMain"), axBool(win, "AXFocused"),
              wechatAXWindows(app.processIdentifier).filter({ axTitle($0) == "微信" }).count == 1,
              axTitle(win) == "微信" else { throw fail("微信前台窗口不唯一") }
        let nodes = try outboxNodes(win)
        let lists = nodes.filter { axAttr($0, "AXRows") != nil }.sorted { axFrame($0).minX < axFrame($1).minX }
        guard lists.count == 2, axFrame(lists[0]).maxX <= axFrame(lists[1]).minX,
              let contacts = axAttr(lists[0], "AXRows") as? [AXUIElement],
              let rows = axAttr(lists[1], "AXRows") as? [AXUIElement],
              contacts.count == axAttr(lists[0], "AXRowCount") as? Int,
              rows.count == axAttr(lists[1], "AXRowCount") as? Int else { throw fail("无法核实完整会话列表") }
        let entries = contacts.map { (axTitle($0), axId($0)) }
        let index = try uniquePeer(entries, target)
        let peer = contacts[index]
        let selected = axAttr(lists[0], "AXSelectedRows") as? [AXUIElement] ?? []
        if select && (selected.count != 1 || !CFEqual(selected[0], peer)) {
            let expected = outboxHash(axId(peer))
            guard AXUIElementPerformAction(peer, kAXPressAction as CFString) == .success else { throw fail("无法定位目标") }
            usleep(400_000)
            let opened = try ChatSurface(target)
            guard CFEqual(opened.window, win), opened.view.peer == expected else { throw fail("目标已切换") }
            self = opened
            return
        }
        let area = axFrame(lists[1])
        let titles = nodes.filter {
            let rect = axFrame($0)
            return axRole($0) == "AXStaticText" && rect.minX >= area.minX && rect.maxY <= area.minY &&
                frame.contains(rect) && (axAttr($0, "AXValue") as? String) == target
        }
        let fields = nodes.filter { axRole($0) == "AXTextArea" && axFrame($0).minY >= area.maxY }
        let ids = rows.map(axId)
        guard selected.count == 1, CFEqual(selected[0], peer), titles.count == 1, fields.count == 1,
              !area.isEmpty, !ids.contains(""), Set(ids).count == ids.count else { throw fail("未核实目标或消息标识") }
        clicks = ownerCount(.leftMouseDown)
        keys = ownerCount(.keyDown)
        pid = app.processIdentifier
        window = win
        input = fields[0]
        pane = area
        messages = rows
        view = OutboxView(target: target, peer: outboxHash(axId(peer)),
                          window: outboxHash("\(pid):\(CFHash(win)):\(CFHash(lists[1]))"), rows: ids.map(outboxHash))
    }

    func unchanged(_ next: Self, focus: Bool = false) -> Bool {
        CFEqual(window, next.window) && CFEqual(input, next.input) && pid == next.pid &&
            pane == next.pane && view == next.view && clicks == ownerCount(.leftMouseDown) &&
            keys == ownerCount(.keyDown) && (!focus || axBool(input, "AXFocused"))
    }

    func trigger(_ kind: String, _ value: String) throws {
        guard unchanged(try ChatSurface(view.target)), (axAttr(input, "AXValue") as? String) == "",
              try fileURLs(input).isEmpty,
              AXUIElementSetAttributeValue(input, kAXFocusedAttribute as CFString, kCFBooleanTrue) == .success,
              unchanged(try ChatSurface(view.target), focus: true) else { throw fail("输入区或会话已变更") }
        func key(_ code: CGKeyCode, _ flags: CGEventFlags = []) throws {
            guard let down = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: true),
                  let up = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: false) else { throw fail("无法操作") }
            down.flags = flags
            up.flags = flags
            down.postToPid(pid)
            up.postToPid(pid)
        }
        if kind == "text" {
            guard AXUIElementSetAttributeValue(input, kAXValueAttribute as CFString, value as CFString) == .success,
                  (axAttr(input, "AXValue") as? String)?.utf8.elementsEqual(value.utf8) == true else { throw fail("正文无法核实") }
        } else {
            let pb = NSPasteboard.general
            guard kind == "file", FileManager.default.fileExists(atPath: value) else { throw fail("附件无效") }
            let saved = pb.pasteboardItems ?? []
            pb.clearContents()
            guard pb.writeObjects([NSURL(fileURLWithPath: value)]) else { throw fail("附件无法放入输入区") }
            let stamp = pb.changeCount
            defer { if pb.changeCount == stamp { pb.clearContents(); pb.writeObjects(saved) } }
            try key(9, .maskCommand)
            usleep(500_000)
            guard pb.changeCount == stamp, try fileURLs(input) == [value] else { throw fail("未核实附件草稿") }
        }
        guard unchanged(try ChatSurface(view.target), focus: true),
              try kind == "text" ? (axAttr(input, "AXValue") as? String)?.utf8.elementsEqual(value.utf8) == true
                                 : fileURLs(input) == [value] else { throw fail("发送前会话或草稿已变更") }
        try key(36)
    }

    func observed(_ original: Self, kind: String, value: String) throws -> String {
        guard CFEqual(original.window, window), CFEqual(original.input, input), pane == original.pane,
              original.clicks == clicks, view.appended(to: original.view), let row = messages.last else {
            throw fail("未发现本次新增消息")
        }
        let nodes = try outboxNodes(row)
        let avatars = nodes.filter { axRole($0) == "AXImage" && axFrame($0).midX > pane.maxX - pane.width * 0.12 }
        let matches = nodes.filter {
            if kind == "text" { return axRole($0) == "AXStaticText" && axAttr($0, "AXValue") as? String == value }
            return (axAttr($0, "AXURL") as? URL)?.isFileURL == true && (axAttr($0, "AXURL") as? URL)?.path == value
        }
        guard !nodes.contains(where: { ["AXProgressIndicator", "AXButton", "AXBusyIndicator"].contains(axRole($0)) }),
              avatars.count == 1, matches.count == 1, pane.contains(axFrame(avatars[0])), pane.contains(axFrame(matches[0])),
              axFrame(matches[0]).midX > pane.midX, axFrame(matches[0]).maxX <= axFrame(avatars[0]).minX,
              let observed = kind == "text" ? axAttr(matches[0], "AXValue") as? String : (axAttr(matches[0], "AXURL") as? URL)?.path
              else { throw fail("无法核实己方新增结果") }
        return observed
    }
}

private struct OutboxRun {
    let scope: [String: String], surface: ChatSurface, index: Int, expires: TimeInterval
}
private var outboxRun: OutboxRun?

private func outboxCommand(_ command: String, _ args: [String]) throws -> [String: Any] {
    let previous = outboxRun
    outboxRun = nil  // consume before any UI effect, including on timeout or mismatch
    guard let json = args.first, let scope = try JSONSerialization.jsonObject(with: Data(json.utf8)) as? [String: String],
          let claim = scope["claim_id"], !claim.isEmpty else { throw fail("缺少领取标识") }
    let now = ProcessInfo.processInfo.systemUptime
    if command == "outboxInspect", args.count == 2 {
        let surface = try ChatSurface(args[1], select: true)
        outboxRun = OutboxRun(scope: scope, surface: surface, index: 0, expires: now + 90)
        return ["ok": true, "status": "identified", "claim_id": claim, "before": surface.view.json]
    }
    guard let run = previous, args.count == 4, now < run.expires, Int(args[1]) == run.index,
          let dispatch = scope["dispatch_id"], !dispatch.isEmpty,
          run.scope.merging(["dispatch_id": dispatch], uniquingKeysWith: { old, _ in old }) == scope
          else { throw fail("发送授权已失效") }
    let kind = args[2], value = args[3], chat = run.surface
    try chat.trigger(kind, value)
    usleep(900_000)
    let next = try ChatSurface(chat.view.target)
    let observed = try next.observed(chat, kind: kind, value: value)
    usleep(400_000)
    let final = try ChatSurface(chat.view.target)
    guard next.unchanged(final), try final.observed(chat, kind: kind, value: value) == observed else {
        throw fail("无法确认稳定结果")
    }
    outboxRun = OutboxRun(scope: scope, surface: final, index: run.index + 1, expires: run.expires)
    return ["ok": true, "status": "observed", "direction": "outbound", "kind": kind, "value": observed,
            "claim_id": claim, "dispatch_id": dispatch, "after": final.view.json, "row": final.view.rows.last!]
}

func runCommand(_ cmd: String, _ args: [String]) async -> [String: Any] {
    do {
        switch cmd {
        case "outboxInspect", "outboxSend":
            return try outboxCommand(cmd, args)
        case "request":
            let screen = CGRequestScreenCaptureAccess()
            return ["ok": true, "screenPreflight": screen, "axTrusted": AXIsProcessTrusted()]
        case "status":
            var dict: [String: Any] = [
                "ok": true,
                "axTrusted": AXIsProcessTrusted(),
                "screenPreflight": CGPreflightScreenCaptureAccess(),
                "running": wechatApp() != nil,
            ]
            if let (_, frame) = mainAXWindow() { dict["window"] = windowDict(frame) }
            return dict
        case "watch":
            let (win, frame, _) = try await resolveWindow()
            let strip = CGRect(x: 0, y: 0, width: min(240, frame.width), height: frame.height)
            let cg = try await capture(win, frame: frame, rect: strip)
            let scale = Double(cg.width) / max(1, strip.width)
            let badges = findBadges(cg: cg, pointW: strip.width, pointH: strip.height, scale: scale)
            let bdata = try JSONEncoder().encode(badges)
            let bobj = (try JSONSerialization.jsonObject(with: bdata)) as? [[String: Any]] ?? []
            let chatTabGreen = greenRatio(cg, x: 10, y: 100, w: 45, h: 50, scale: scale)
            return ["ok": true, "window": windowDict(frame), "width": frame.width, "height": frame.height, "badges": bobj, "chatTabActive": chatTabGreen > 0.02]
        case "scan":
            let (win, frame, _) = try await resolveWindow()
            let cropX = args.count >= 1 ? max(0, Double(args[0]) ?? 0) : 0
            let rect: CGRect? = cropX > 1 ? CGRect(x: cropX, y: 0, width: max(20, frame.width - cropX), height: frame.height) : nil
            let cg = try await capture(win, frame: frame, rect: rect)
            if args.count >= 2 && !args[1].isEmpty {
                try? NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:])?
                    .write(to: URL(fileURLWithPath: args[1]))
            }
            let pointW = rect?.width ?? frame.width
            var items = ocrItems(cg, pointW: pointW, offsetX: cropX, offsetY: 0, withSelf: true)
            var dict: [String: Any] = ["ok": true, "window": windowDict(frame), "width": frame.width, "height": frame.height]
            if cropX <= 1 {
                let pl = args.count >= 3 ? (Double(args[2]) ?? 430) : 430.0
                let pr = args.count >= 4 ? (Double(args[3]) ?? min(frame.width - 20, pl + 420)) : min(frame.width - 20, 845)
                let top = inputTopPoints(cg, pointW: frame.width, pointH: frame.height, paneLeft: pl, paneRight: pr)
                dict["inputTop"] = top
                // 橙色转账/红包卡片不靠绿色判方向：按卡片在输入框内的左右留白判定（靠左=对方发来，靠右=我方发出）
                let (inputL, inputR) = chatInputSpan(cg, pointW: frame.width, pointH: frame.height, inputTop: top, paneLeft: pl, paneRight: pr)
                for i in items.indices where items[i].orange {
                    let (cl, cr) = orangeCardEdges(cg, pointW: pointW, x: items[i].x, y: items[i].y, w: items[i].w, h: items[i].h)
                    items[i].selfMsg = (cl - inputL) > (inputR - cr)
                }
            }
            let itemsObj = (try JSONSerialization.jsonObject(with: JSONEncoder().encode(items))) as? [[String: Any]] ?? []
            dict["items"] = itemsObj
            if cropX <= 1 {
                let badges = findBadges(cg: cg, pointW: frame.width, pointH: frame.height, scale: Double(cg.width) / max(1, frame.width))
                let bdata = try JSONEncoder().encode(badges)
                dict["badges"] = (try JSONSerialization.jsonObject(with: bdata)) as? [[String: Any]] ?? []
            }
            return dict
        case "click":
            let (_, frame, pid) = try await resolveWindow()
            activateWeChat(pid: pid, axWin: findAXWindow(pid: pid))
            let x = Double(args.count >= 1 ? args[0] : "0") ?? 0
            let y = Double(args.count >= 2 ? args[1] : "0") ?? 0
            postClick(CGPoint(x: frame.origin.x + x, y: frame.origin.y + y))
            return ["ok": true]
        case "scrollTop":
            let (_, frame, pid) = try await resolveWindow()
            activateWeChat(pid: pid, axWin: findAXWindow(pid: pid))
            let pt = CGPoint(x: frame.origin.x + 150, y: frame.origin.y + min(300, frame.height / 2))
            let src = CGEventSource(stateID: .hidSystemState)
            CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left)?.post(tap: .cghidEventTap)
            usleep(60_000)
            for _ in 0..<3 {
                CGEvent(scrollWheelEvent2Source: src, units: .pixel, wheelCount: 1, wheel1: 800, wheel2: 0, wheel3: 0)?.post(tap: .cghidEventTap)
                usleep(60_000)
            }
            return ["ok": true]
        case "clickDialog":
            let (_, frame) = try await locateDialog()
            let x = Double(args.count >= 1 ? args[0] : "0") ?? 0
            let y = Double(args.count >= 2 ? args[1] : "0") ?? 0
            postClick(CGPoint(x: frame.origin.x + x, y: frame.origin.y + y))
            usleep(350_000)
            return ["ok": true]
        case "search":
            let text = args.joined(separator: " ")
            guard let app = wechatApp(), !text.isEmpty else { return ["ok": false, "error": "微信未运行或关键词为空"] }
            activateWeChat(pid: app.processIdentifier, axWin: findAXWindow(pid: app.processIdentifier))
            if dialogAXFrame() == nil {
                postKey(3, flags: .maskCommand)
                usleep(420_000)
            }
            if dialogAXFrame() == nil { return ["ok": false, "error": "未打开搜索浮层"] }
            let pb = NSPasteboard.general
            let old = pb.string(forType: .string)
            postKey(0, flags: .maskCommand)
            usleep(50_000)
            pb.clearContents(); pb.setString(text, forType: .string)
            usleep(60_000)
            postKey(9, flags: .maskCommand)
            usleep(550_000)
            if let old { pb.clearContents(); pb.setString(old, forType: .string) }
            let (dlg, dlgFrame) = try await locateDialog()
            let cg = try await capture(dlg, frame: dlgFrame, rect: nil)
            let items = ocrItems(cg, pointW: dlgFrame.width, offsetX: 0, offsetY: 0, withSelf: false)
            let itemsObj = (try JSONSerialization.jsonObject(with: JSONEncoder().encode(items))) as? [[String: Any]] ?? []
            return ["ok": true, "width": dlgFrame.width, "height": dlgFrame.height, "items": itemsObj]
        case "paste":
            guard args.count >= 3 else { return ["ok": false, "error": "缺少文本"] }
            let (_, frame, pid) = try await resolveWindow()
            activateWeChat(pid: pid, axWin: findAXWindow(pid: pid))
            let x = Double(args[0]) ?? 0, y = Double(args[1]) ?? 0
            let text = args[2...].joined(separator: " ")
            let pb = NSPasteboard.general
            let old = pb.string(forType: .string)
            postClick(CGPoint(x: frame.origin.x + x, y: frame.origin.y + y))
            usleep(140_000)
            postKey(0, flags: .maskCommand)
            usleep(50_000)
            pb.clearContents(); pb.setString(text, forType: .string)
            usleep(70_000)
            postKey(9, flags: .maskCommand)
            usleep(200_000)
            if let old { pb.clearContents(); pb.setString(old, forType: .string) }
            return ["ok": true]
        case "clearInput":
            let (frame, pid) = try await resolveGeometry()
            activateWeChat(pid: pid, axWin: findAXWindow(pid: pid))
            let x = Double(args.count > 0 ? args[0] : "637") ?? 637
            let y = Double(args.count > 1 ? args[1] : "505") ?? 505
            postClick(CGPoint(x: frame.origin.x + x, y: frame.origin.y + y))
            usleep(200_000)
            postKey(0, flags: .maskCommand)
            usleep(80_000)
            postKey(51)
            usleep(120_000)
            moveMouseAway(frame)
            return ["ok": true]
        case "openChat":
            guard let target = args.first, !target.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                return ["ok": false, "error": "缺少目标联系人"]
            }
            guard wechatApp() != nil else { return ["ok": false, "error": "微信未运行"] }
            let (frame, pid) = try await resolveGeometry()
            activateWeChat(pid: pid, axWin: findAXWindow(pid: pid))
            let pb = NSPasteboard.general
            let old = pb.string(forType: .string)
            postKey(53)
            usleep(250_000)
            postClick(CGPoint(x: frame.origin.x + 150, y: frame.origin.y + 27))
            usleep(750_000)
            postKey(0, flags: .maskCommand)
            usleep(80_000)
            pb.clearContents(); pb.setString(target, forType: .string)
            usleep(60_000)
            postKey(9, flags: .maskCommand)
            usleep(1_600_000)
            var popFrame: CGRect? = nil
            if let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] {
                for w in list {
                    guard let owner = w[kCGWindowOwnerPID as String] as? Int32, owner == pid else { continue }
                    guard let bdict = w[kCGWindowBounds as String] as? [String: Any] else { continue }
                    guard let r = CGRect(dictionaryRepresentation: bdict as CFDictionary) else { continue }
                    if r.width > 250 && r.width < 480 && r.height > 100 && abs(r.width - frame.width) > 5 && r.minY >= 0 {
                        popFrame = r
                        break
                    }
                }
            }
            if let pf = popFrame {
                postClick(CGPoint(x: pf.minX + 140, y: pf.minY + 68))
                usleep(1_400_000)
            }
            postKey(53)
            usleep(450_000)
            moveMouseAway(frame)
            if let old { pb.clearContents(); pb.setString(old, forType: .string) }
            return ["ok": true, "openedViaPopup": popFrame != nil]
        case "ownerPart":
            let (frame, pid) = try await resolveGeometry()
            guard let prev = ownerWindow, prev.0 == pid, prev.1 == frame,
                  ownerCount(.leftMouseDown) == prev.2, ownerCount(.keyDown) == prev.3,
                  ProcessInfo.processInfo.systemUptime - prev.4 < 18,
                  NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
                  let text = args.first, !text.isEmpty else {
                ownerWindow = nil
                return ["ok": false, "error": "微信会话焦点已变化"]
            }
            ownerWindow = nil
            let pb = NSPasteboard.general
            let old = pb.string(forType: .string)
            pb.clearContents(); pb.setString(text, forType: .string)
            let change = pb.changeCount
            defer {
                if pb.changeCount == change {
                    pb.clearContents()
                    if let old { pb.setString(old, forType: .string) }
                }
            }
            postKey(9, flags: .maskCommand)
            usleep(useconds_t(min(1_500_000, 450_000 + text.count * 2500)))
            guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
                  ownerCount(.leftMouseDown) == prev.2, pb.changeCount == change else {
                return ["ok": false, "error": "微信焦点或粘贴板发生变化"]
            }
            postKey(36)
            usleep(700_000)
            ownerWindow = (pid, frame, ownerCount(.leftMouseDown), ownerCount(.keyDown), ProcessInfo.processInfo.systemUptime)
            return ["ok": true]
        case "sendEnter", "ownerHeader":
            guard args.count >= 3 else { return ["ok": false, "error": "sendEnter 需要 x y text"] }
            let (frame, pid) = try await resolveGeometry()
            activateWeChat(pid: pid, axWin: findAXWindow(pid: pid))
            let x = Double(args[0]) ?? 0, y = Double(args[1]) ?? 0
            let text = args[2...].joined(separator: " ")
            guard !text.isEmpty else { return ["ok": false, "error": "文本为空"] }
            let pb = NSPasteboard.general
            let old = pb.string(forType: .string)
            postClick(CGPoint(x: frame.origin.x + x, y: frame.origin.y + y))
            usleep(180_000)
            postKey(0, flags: .maskCommand)
            usleep(60_000)
            postKey(51)
            usleep(80_000)
            pb.clearContents(); pb.setString(text, forType: .string)
            usleep(80_000)
            postKey(9, flags: .maskCommand)
            let pasteWait = useconds_t(min(1_200_000, max(380_000, 350_000 + text.count * 2_500)))
            usleep(pasteWait)
            postKey(36)
            usleep(900_000)
            moveMouseAway(frame)
            if let old { pb.clearContents(); pb.setString(old, forType: .string) }
            if cmd == "ownerHeader" {
                ownerWindow = (pid, frame, ownerCount(.leftMouseDown), ownerCount(.keyDown), ProcessInfo.processInfo.systemUptime)
            }
            return ["ok": true, "viaEnter": true]
        case "sendFile":
            guard args.count >= 5 else { return ["ok": false, "error": "sendFile 参数不足"] }
            let (frame, pid) = try await resolveGeometry()
            activateWeChat(pid: pid, axWin: findAXWindow(pid: pid))
            let x = Double(args[0]) ?? 637, y = Double(args[1]) ?? 505
            let pl = Double(args[2]) ?? 430
            let pr = Double(args[3]) ?? min(frame.width - 20, 845)
            let paths = Array(args[4...])
            for p in paths where !FileManager.default.fileExists(atPath: p) {
                return ["ok": false, "error": "文件不存在：\(p)"]
            }
            let pb = NSPasteboard.general
            let old = pb.string(forType: .string)
            postClick(CGPoint(x: frame.origin.x + x, y: frame.origin.y + y))
            usleep(200_000)
            postKey(0, flags: .maskCommand)
            usleep(60_000)
            postKey(51)
            usleep(80_000)
            pb.clearContents()
            let urls = paths.map { NSURL(fileURLWithPath: $0) } as [NSPasteboardWriting]
            pb.writeObjects(urls)
            pb.addTypes([NSPasteboard.PasteboardType("NSFilenamesPboardType")], owner: nil)
            pb.setPropertyList(paths, forType: NSPasteboard.PasteboardType("NSFilenamesPboardType"))
            usleep(120_000)
            postKey(9, flags: .maskCommand)
            usleep(1_800_000)
            postKey(36)
            usleep(1_800_000)
            moveMouseAway(frame)
            pb.clearContents()
            if let old { pb.setString(old, forType: .string) }
            _ = (pl, pr)
            return ["ok": true, "fileCount": paths.count, "viaEnter": true]
        case "send":
            guard args.count >= 5 else { return ["ok": false, "error": "send 需要 x y paneLeft paneRight text"] }
            let (win, frame, pid) = try await resolveWindow()
            activateWeChat(pid: pid, axWin: findAXWindow(pid: pid))
            let x = Double(args[0]) ?? 0, y = Double(args[1]) ?? 0
            let pl = Double(args[2]) ?? 430, pr = Double(args[3]) ?? min(frame.width - 20, 845)
            let text = args[4...].joined(separator: " ")
            guard !text.isEmpty else { return ["ok": false, "error": "文本为空"] }
            let pb = NSPasteboard.general
            let old = pb.string(forType: .string)
            postClick(CGPoint(x: frame.origin.x + x, y: frame.origin.y + y))
            usleep(180_000)
            postKey(0, flags: .maskCommand)
            usleep(60_000)
            postKey(51)
            usleep(80_000)
            pb.clearContents(); pb.setString(text, forType: .string)
            usleep(80_000)
            postKey(9, flags: .maskCommand)
            let pasteWait = useconds_t(min(1_200_000, max(380_000, 350_000 + text.count * 2_500)))
            usleep(pasteWait)
            var rel = CGPoint(x: pr - 40, y: frame.height - 45)
            if let cg = try? await capture(win, frame: frame, rect: nil) {
                if let btn = greenSendButtonRel(cg, pointW: frame.width, pointH: frame.height, paneLeft: pl, paneRight: pr) {
                    rel = btn
                } else {
                    usleep(450_000)
                    if let cg2 = try? await capture(win, frame: frame, rect: nil),
                       let btn2 = greenSendButtonRel(cg2, pointW: frame.width, pointH: frame.height, paneLeft: pl, paneRight: pr) {
                        rel = btn2
                    }
                }
            }
            postClick(CGPoint(x: frame.origin.x + rel.x, y: frame.origin.y + rel.y))
            usleep(1_000_000)
            moveMouseAway(frame)
            if let old { pb.clearContents(); pb.setString(old, forType: .string) }
            return ["ok": true, "viaButton": true]
        case "openMoments":
            let (momAX, frame) = try await openMomentsWindow()
            _ = raiseMoments(momAX)
            return ["ok": true, "window": windowDict(frame)]
        case "listMoments":
            let (momAX, frame) = try await openMomentsWindow()
            let pid = raiseMoments(momAX)
            let sc = try await scanMoments(pid, frame, nil)
            let itemsObj = (try JSONSerialization.jsonObject(with: JSONEncoder().encode(sc.items))) as? [[String: Any]] ?? []
            return ["ok": true, "window": windowDict(frame), "items": itemsObj]
        case "postMoment":
            return await handlePostMoment(args)
        case "key":
            let name = args.first ?? "esc"
            if name == "enter" { postKey(36) } else if name == "esc" { postKey(53) }
            return ["ok": true]
        default:
            return ["ok": false, "error": "unknown command"]
        }
    } catch {
        return ["ok": false, "error": error.localizedDescription]
    }
}

func writeLine(_ obj: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: obj),
       let line = String(data: data, encoding: .utf8) {
        FileHandle.standardOutput.write((line + "\n").data(using: .utf8)!)
    }
}

@main
struct Main {
    static func main() async {
        _ = NSApplication.shared
        NSApp.setActivationPolicy(.accessory)
        let args = Array(CommandLine.arguments.dropFirst())
        let cmd = args.first ?? "status"
        if cmd == "daemon" {
            // Persistent worker: one long-lived process avoids per-poll process start and window lookup.
            while let line = readLine(strippingNewline: true) {
                if line.isEmpty { continue }
                guard let data = line.data(using: .utf8),
                      let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { continue }
                let id = obj["id"] ?? 0
                let sub = obj["cmd"] as? String ?? "status"
                let subArgs = (obj["args"] as? [Any])?.map { "\($0)" } ?? []
                var out = await runCommand(sub, subArgs)
                out["id"] = id
                writeLine(out)
            }
            return
        }
        let out = await runCommand(cmd, Array(args.dropFirst()))
        writeLine(out)
    }
}
