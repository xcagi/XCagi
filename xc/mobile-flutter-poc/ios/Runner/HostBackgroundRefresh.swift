import BackgroundTasks
import CryptoKit
import Foundation
import UIKit

/// The foreground enrolls one host/session. Background work only validates that session.
final class HostBackgroundRefresh: NSObject, URLSessionTaskDelegate {
  static let taskId = "com.xcagi.mobile.sync"
  private let enrollmentKey = "xcagi.ios.refresh.enrollment"
  private let receiptKey = "xcagi.ios.refresh.receipt"
  private let defaults = UserDefaults.standard
  private let readSession: () -> [String: Any]?
  private let decrypt: (String) -> String
  private var registered = false
  private var running: BGTask?
  private var connection: URLSession?
  private var runningScope: String?

  init(readSession: @escaping () -> [String: Any]?, decrypt: @escaping (String) -> String) {
    self.readSession = readSession
    self.decrypt = decrypt
  }

  func register() {
    registered = BGTaskScheduler.shared.register(forTaskWithIdentifier: Self.taskId, using: .main) {
      [weak self] task in
      guard let self = self else { task.setTaskCompleted(success: false); return }
      self.run(task)
    }
  }

  // Inputs also identify the route selection, so a late Flutter message can never bind
  // a previous account's endpoint to the next account's credential.
  static func scope(_ session: [String: Any]) -> String? {
    guard let uid = session["user_id"] as? Int, uid > 0,
          let sid = session["session_id"] as? String, !sid.isEmpty,
          let consent = session["legal_accepted_version"] as? String, !consent.isEmpty,
          session["auto_sync"] as? Bool == true,
          session["biometric_enabled"] as? Bool == false,
          let token = session["access_token"] as? String, token.hasPrefix("enc:v1:"),
          token.count > "enc:v1:".count else { return nil }
    let keys = ["account_kind", "server_mode", "fhd_host", "local_base_url", "relay_desktop_id"]
    let parts = [String(uid), sid, consent] + keys.map { session[$0] as? String ?? "" }
    guard let bytes = try? JSONEncoder().encode(parts) else { return nil }
    return SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
  }

  static func endpoint(_ route: String) -> URL? {
    guard let parts = URLComponents(string: route), parts.scheme == "https",
          let host = parts.host, !host.isEmpty, parts.user == nil, parts.password == nil,
          parts.query == nil, parts.fragment == nil, let root = parts.url else { return nil }
    return root.appendingPathComponent("api/mobile/v1/auth/session/validate")
  }

  static func confirms(_ data: Data?, response: URLResponse?, session: [String: Any]) -> Bool {
    guard (response as? HTTPURLResponse)?.statusCode == 200, let data = data,
          let json = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
          json["success"] as? Bool == true, let body = json["data"] as? [String: Any],
          body["valid"] as? Bool == true, let sid = body["session_id"] as? String, !sid.isEmpty,
          sid == session["session_id"] as? String,
          let user = body["user"] as? [String: Any], let uid = user["id"] as? Int, uid > 0,
          uid == session["user_id"] as? Int else { return false }
    return true
  }

  func cancel() {
    defaults.removeObject(forKey: enrollmentKey)
    defaults.removeObject(forKey: receiptKey)
    BGTaskScheduler.shared.cancel(taskRequestWithIdentifier: Self.taskId)
    if let task = running { finish(task, outcome: "cancelled") }
  }

  private var enrollment: [String: String]? { defaults.dictionary(forKey: enrollmentKey) as? [String: String] }

  func reconcile(_ args: [String: Any], reply: @escaping ([String: Any]) -> Void) {
    guard registered, UIApplication.shared.backgroundRefreshStatus == .available,
          args["loggedIn"] as? Bool == true, args["autoSync"] as? Bool == true,
          let session = readSession(), let key = Self.scope(session),
          let expected = args["iosRefreshScope"] as? [String: Any],
          expected["user_id"] as? Int == session["user_id"] as? Int,
          ["session_id", "account_kind", "server_mode", "fhd_host", "local_base_url",
           "relay_desktop_id", "legal_accepted_version"].allSatisfy({
             expected[$0] as? String == session[$0] as? String
          }),
          let route = args["iosActiveRoute"] as? String,
          let url = Self.endpoint(route) else {
      cancel()
      reply(["platform": "ios", "available": false, "mode": "foreground_only"])
      return
    }
    let plan = ["scope": key, "url": url.absoluteString]
    if enrollment != plan {
      cancel()
      defaults.set(plan, forKey: enrollmentKey)
    }
    BGTaskScheduler.shared.getPendingTaskRequests { requests in
      DispatchQueue.main.async {
        guard self.enrollment == plan else { reply(["available": false, "mode": "cancelled"]); return }
        let pending = requests.contains { $0.identifier == Self.taskId } || self.schedule()
        var status: [String: Any] = ["platform": "ios", "available": pending,
          "mode": pending ? "scheduled" : "not_scheduled"]
        status["lastRun"] = self.defaults.dictionary(forKey: self.receiptKey) ??
          ["outcome": "never_run"]
        reply(status)
      }
    }
  }

  private func schedule() -> Bool {
    let request = BGAppRefreshTaskRequest(identifier: Self.taskId)
    request.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
    do { try BGTaskScheduler.shared.submit(request); return true } catch { return false }
  }

  private func run(_ task: BGTask) {
    guard running == nil, let plan = enrollment,
          let urlString = plan["url"], let url = URL(string: urlString),
          let expectedScope = plan["scope"] else { task.setTaskCompleted(success: false); return }
    running = task
    runningScope = expectedScope
    task.expirationHandler = { [weak self, weak task] in
      DispatchQueue.main.async { if let task = task { self?.finish(task, outcome: "expired") } }
    }
    guard UIApplication.shared.backgroundRefreshStatus == .available else {
      finish(task, outcome: "system_unavailable"); return
    }
    guard UIApplication.shared.isProtectedDataAvailable else {
      _ = schedule()
      finish(task, outcome: "protected_data_unavailable"); return
    }
    guard let session = readSession(), Self.scope(session) == expectedScope,
          let cipher = session["access_token"] as? String else {
      cancel(); return
    }
    _ = schedule()
    let token = decrypt(cipher)
    guard !token.isEmpty else { finish(task, outcome: "credential_unavailable"); return }
    var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 12)
    request.httpMethod = "GET"
    request.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
    request.setValue("ios", forHTTPHeaderField: "X-XCAGI-Client")
    request.setValue("application/json", forHTTPHeaderField: "Accept")
    let config = URLSessionConfiguration.ephemeral
    config.httpShouldSetCookies = false
    config.urlCache = nil
    config.urlCredentialStorage = nil
    config.timeoutIntervalForResource = 15
    let client = URLSession(configuration: config, delegate: self, delegateQueue: .main)
    connection = client
    client.dataTask(with: request) { [weak self, weak task] data, response, error in
      DispatchQueue.main.async {
        guard let self = self, let task = task, self.running === task else { return }
        guard let current = self.readSession(), Self.scope(current) == expectedScope,
              self.enrollment == plan else { self.finish(task, outcome: "scope_changed"); return }
        let confirmed = error == nil && Self.confirms(data, response: response, session: current)
        self.finish(task, outcome: confirmed ? "host_session_valid" : "host_unconfirmed")
      }
    }.resume()
  }

  private func finish(_ task: BGTask, outcome: String) {
    guard running === task else { return }
    if let identity = runningScope, let current = readSession(), Self.scope(current) == identity,
       enrollment?["scope"] == identity {
      defaults.set(["outcome": outcome, "at": Date().timeIntervalSince1970], forKey: receiptKey)
    }
    running = nil
    runningScope = nil
    task.expirationHandler = nil
    connection?.invalidateAndCancel()
    connection = nil
    task.setTaskCompleted(success: outcome == "host_session_valid")
  }

  func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                  newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
    completionHandler(nil)
  }
}
