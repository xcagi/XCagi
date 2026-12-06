import Foundation
import XCTest
@testable import Runner

final class HostBackgroundRefreshTests: XCTestCase {
  let account: [String: Any] = ["user_id": 5, "session_id": "original", "auto_sync": true,
    "biometric_enabled": false, "legal_accepted_version": "v2", "access_token": "enc:v1:cipher",
    "server_mode": "lan", "local_base_url": "https://paired.example/fhd/"]

  func testScopeRequiresConsentAndProtectedAccountAndChangesWithPairing() {
    let identity = HostBackgroundRefresh.scope(account)
    XCTAssertNotNil(identity)
    let disabled: [(String, Any)] = [("auto_sync", false), ("biometric_enabled", true),
        ("session_id", ""), ("legal_accepted_version", ""), ("user_id", 0), ("access_token", "plaintext")]
    for (key, value) in disabled {
      var changed = account
      changed[key] = value
      XCTAssertNil(HostBackgroundRefresh.scope(changed))
    }
    for key in ["session_id", "local_base_url", "relay_desktop_id", "legal_accepted_version"] {
      var changed = account
      changed[key] = "different"
      XCTAssertNotEqual(identity, HostBackgroundRefresh.scope(changed))
    }
  }

  func testOnlyHTTPSHostPathsCarryCredentialsAndScopeMustMatchReturnedReceipt() throws {
    let target = try XCTUnwrap(HostBackgroundRefresh.endpoint("https://paired.example/fhd/"))
    XCTAssertEqual(target.absoluteString, "https://paired.example/fhd/api/mobile/v1/auth/session/validate")
    for bad in ["http://paired.example/fhd/", "https://user@paired.example/", "https://paired.example/?x=y"] {
      XCTAssertNil(HostBackgroundRefresh.endpoint(bad))
    }
    let http = try XCTUnwrap(HTTPURLResponse(url: target, statusCode: 200, httpVersion: nil, headerFields: nil))
    func receipt(_ id: Int, _ session: String, _ valid: Bool) throws -> Data {
      try JSONSerialization.data(withJSONObject: ["success": true, "data": [
        "valid": valid, "user": ["id": id], "session_id": session] as [String: Any]])
    }
    XCTAssertTrue(HostBackgroundRefresh.confirms(try receipt(5, "original", true), response: http, session: account))
    XCTAssertFalse(HostBackgroundRefresh.confirms(try receipt(6, "original", true), response: http, session: account))
    XCTAssertFalse(HostBackgroundRefresh.confirms(try receipt(5, "new", true), response: http, session: account))
    XCTAssertFalse(HostBackgroundRefresh.confirms(try receipt(5, "original", false), response: http, session: account))
  }
}
