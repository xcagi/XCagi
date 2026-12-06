import BackgroundTasks
import CryptoKit
import Flutter
import LocalAuthentication
import Security
import UIKit

@main
@objc class AppDelegate: FlutterAppDelegate, FlutterImplicitEngineDelegate {
  private var deepLinkChannel: FlutterMethodChannel?
  private var pendingDeepLinkRoute: String?
  private var deepLinkReady = false

  private lazy var hostRefresh = HostBackgroundRefresh(
    readSession: { [weak self] in
      guard let path = self?.sessionFilePath(),
            let data = try? Data(contentsOf: URL(fileURLWithPath: path)) else { return nil }
      return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    },
    decrypt: { (try? AppDelegate.decryptCredential($0)) ?? "" }
  )

  override func application(
    _ application: UIApplication,
    didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
  ) -> Bool {
    hostRefresh.register()
    if let url = launchOptions?[.url] as? URL {
      pendingDeepLinkRoute = Self.deepLinkRoute(for: url)
    }
    return super.application(application, didFinishLaunchingWithOptions: launchOptions)
  }

  func didInitializeImplicitFlutterEngine(_ engineBridge: FlutterImplicitEngineBridge) {
    GeneratedPluginRegistrant.register(with: engineBridge.pluginRegistry)
    registerXcagiChannels(messenger: engineBridge.applicationRegistrar.messenger())
  }

  func handleDeepLink(_ url: URL) {
    guard let route = Self.deepLinkRoute(for: url) else {
      return
    }
    if deepLinkReady, let channel = deepLinkChannel {
      channel.invokeMethod("onRoute", arguments: route)
    } else {
      pendingDeepLinkRoute = route
    }
  }

  private func registerXcagiChannels(messenger: FlutterBinaryMessenger) {
    FlutterMethodChannel(name: "xcagi/workspace_files", binaryMessenger: messenger)
      .setMethodCallHandler { [weak self] call, result in
        guard call.method == "share" else { result(FlutterMethodNotImplemented); return }
        guard let args = call.arguments as? [String: Any], let path = args["path"] as? String else {
          result(FlutterError(code: "file_export", message: "文件无效", details: nil)); return
        }
        let url = URL(fileURLWithPath: path).resolvingSymlinksInPath()
        let root = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0].appendingPathComponent("workspace_exports").resolvingSymlinksInPath()
        guard url.path.hasPrefix(root.path + "/"), FileManager.default.fileExists(atPath: url.path),
              var controller = self?.window?.rootViewController else {
          result(FlutterError(code: "file_export", message: "文件不可用", details: nil)); return
        }
        while let presented = controller.presentedViewController { controller = presented }
        let sheet = UIActivityViewController(activityItems: [url], applicationActivities: nil)
        sheet.popoverPresentationController?.sourceView = controller.view
        sheet.popoverPresentationController?.sourceRect = CGRect(x: controller.view.bounds.midX, y: controller.view.bounds.midY, width: 1, height: 1)
        controller.present(sheet, animated: true) { result(nil) }
      }
    deepLinkReady = false
    deepLinkChannel = FlutterMethodChannel(
      name: "xcagi/deep_link",
      binaryMessenger: messenger
    )
    deepLinkChannel?.setMethodCallHandler { [weak self] call, result in
      guard call.method == "getInitialRoute" else {
        result(FlutterMethodNotImplemented)
        return
      }
      self?.deepLinkReady = true
      result(self?.consumePendingDeepLinkRoute())
    }

    FlutterMethodChannel(
      name: "xcagi/session_store",
      binaryMessenger: messenger
    ).setMethodCallHandler { [weak self] call, result in
      switch call.method {
      case "sessionFilePath":
        result(self?.sessionFilePath())
      default:
        result(FlutterMethodNotImplemented)
      }
    }

    FlutterMethodChannel(
      name: "xcagi/credential_cipher",
      binaryMessenger: messenger
    ).setMethodCallHandler { call, result in
      switch call.method {
      case "encrypt":
        let args = call.arguments as? [String: Any]
        let plain = args?["plain"] as? String ?? ""
        do {
          result(try Self.encryptCredential(plain))
        } catch {
          result(FlutterError(code: "credential_unavailable", message: "无法安全保存凭据", details: nil))
        }
      case "decrypt":
        let args = call.arguments as? [String: Any]
        let stored = args?["stored"] as? String ?? ""
        do {
          result(try Self.decryptCredential(stored))
        } catch {
          result(FlutterError(code: "credential_unavailable", message: "无法读取设备密钥", details: nil))
        }
      default:
        result(FlutterMethodNotImplemented)
      }
    }

    FlutterMethodChannel(
      name: "xcagi/biometric",
      binaryMessenger: messenger
    ).setMethodCallHandler { call, result in
      switch call.method {
      case "canAuthenticate":
        result(Self.canAuthenticate())
      case "authenticate":
        Self.authenticate(result: result)
      case "finishApp":
        result(nil)
      default:
        result(FlutterMethodNotImplemented)
      }
    }

    FlutterMethodChannel(
      name: "xcagi/background_work",
      binaryMessenger: messenger
    ).setMethodCallHandler { [weak self] call, result in
      guard let self = self else { result(nil); return }
      switch call.method {
      case "reconcile": self.hostRefresh.reconcile(call.arguments as? [String: Any] ?? [:]) { result($0) }
      case "cancel": self.hostRefresh.cancel(); result(nil)
      default: result(FlutterMethodNotImplemented)
      }
    }

    FlutterMethodChannel(
      name: "xcagi/content_uri",
      binaryMessenger: messenger
    ).setMethodCallHandler { call, result in
      guard call.method == "readBytes" else {
        result(FlutterMethodNotImplemented)
        return
      }
      let args = call.arguments as? [String: Any]
      let uri = args?["uri"] as? String ?? ""
      Self.readBytes(uri: uri, result: result)
    }
  }

  private func consumePendingDeepLinkRoute() -> String? {
    let route = pendingDeepLinkRoute
    pendingDeepLinkRoute = nil
    return route
  }

  private func sessionFilePath() -> String {
    let manager = FileManager.default
    let base = manager.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
      ?? manager.temporaryDirectory
    let directory = base.appendingPathComponent("XCAGI", isDirectory: true)
    try? manager.createDirectory(at: directory, withIntermediateDirectories: true)
    return directory.appendingPathComponent("xcagi_session.json").path
  }

  static func deepLinkRoute(for url: URL) -> String? {
    guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
          parts.user == nil, parts.password == nil, parts.port == nil,
          let host = parts.host, !host.isEmpty else { return nil }
    let path = parts.percentEncodedPath
    let route: String
    switch parts.scheme?.lowercased() {
    case "xcagi":
      route = host + path
    case "https" where host.lowercased() == "xiu-ci.com" && (path == "/app" || path.hasPrefix("/app/")):
      route = path
    default:
      return nil
    }
    guard let query = parts.percentEncodedQuery, !query.isEmpty else { return route }
    return route + "?" + query
  }

  private static func canAuthenticate() -> Bool {
    var error: NSError?
    return LAContext().canEvaluatePolicy(.deviceOwnerAuthentication, error: &error)
  }

  private static func authenticate(result: @escaping FlutterResult) {
    let context = LAContext()
    var error: NSError?
    guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &error) else {
      result(false)
      return
    }
    context.evaluatePolicy(
      .deviceOwnerAuthentication,
      localizedReason: "Authenticate to unlock XCAGI"
    ) { success, _ in
      DispatchQueue.main.async {
        result(success)
      }
    }
  }

  private static func readBytes(uri: String, result: FlutterResult) {
    let text = uri.trimmingCharacters(in: .whitespacesAndNewlines)
    let url = URL(string: text) ?? URL(fileURLWithPath: text)
    do {
      let data = try Data(contentsOf: url)
      result(FlutterStandardTypedData(bytes: data))
    } catch {
      result(
        FlutterError(
          code: "CONTENT_URI_READ_FAILED",
          message: error.localizedDescription,
          details: nil
        )
      )
    }
  }

  // MARK: - Credential Cipher (AES-GCM + Keychain)

  private static let cipherKeychainService = "com.xcagi.credential"
  private static let cipherKeychainAccount = "xcagi-aes-key"

  private static let cipherPrefix = "enc:v1:"

  static func encryptCredential(_ plain: String) throws -> String {
    return try encryptCredential(plain, key: cipherKeyForEncryption)
  }

  static func decryptCredential(_ stored: String) throws -> String {
    return try decryptCredential(stored, key: readCipherKey)
  }

  static func encryptCredential(_ plain: String, key: () throws -> SymmetricKey) throws -> String {
    guard !plain.isEmpty else { return "" }
    let sealed = try AES.GCM.seal(Data(plain.utf8), using: key())
    guard let combined = sealed.combined else { throw CryptoKitError.incorrectParameterSize }
    return cipherPrefix + combined.base64EncodedString()
  }

  static func decryptCredential(_ stored: String, key: () throws -> SymmetricKey) throws -> String {
    guard stored.hasPrefix(cipherPrefix),
          let data = Data(base64Encoded: String(stored.dropFirst(cipherPrefix.count))),
          let box = try? AES.GCM.SealedBox(combined: data) else { return "" }
    let existingKey: SymmetricKey
    do {
      existingKey = try key()
    } catch let error as NSError where error.domain == NSOSStatusErrorDomain &&
      error.code == Int(errSecItemNotFound) {
      return ""
    }
    guard let plain = try? AES.GCM.open(box, using: existingKey) else { return "" }
    return String(data: plain, encoding: .utf8) ?? ""
  }

  private static var cipherKeyQuery: [String: Any] {
    return [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: cipherKeychainService,
      kSecAttrAccount as String: cipherKeychainAccount,
    ]
  }

  private static func readCipherKey() throws -> SymmetricKey {
    var query = cipherKeyQuery
    query[kSecReturnData as String] = true
    query[kSecMatchLimit as String] = kSecMatchLimitOne
    var item: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &item)
    guard status == errSecSuccess else {
      throw NSError(domain: NSOSStatusErrorDomain, code: Int(status))
    }
    guard let data = item as? Data, data.count == 32 else {
      throw NSError(domain: NSOSStatusErrorDomain, code: Int(errSecDecode))
    }
    return SymmetricKey(data: data)
  }

  private static func cipherKeyForEncryption() throws -> SymmetricKey {
    do {
      return try readCipherKey()
    } catch let error as NSError where error.domain == NSOSStatusErrorDomain &&
      error.code == Int(errSecItemNotFound) {
      let newKey = SymmetricKey(size: .bits256)
      var attrs = cipherKeyQuery
      attrs[kSecValueData as String] = newKey.withUnsafeBytes { Data($0) }
      attrs[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
      let status = SecItemAdd(attrs as CFDictionary, nil)
      if status == errSecDuplicateItem { return try readCipherKey() }
      guard status == errSecSuccess else {
        throw NSError(domain: NSOSStatusErrorDomain, code: Int(status))
      }
      return newKey
    }
  }
}
