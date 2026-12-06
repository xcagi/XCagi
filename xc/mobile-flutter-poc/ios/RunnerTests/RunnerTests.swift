import XCTest
@testable import Runner

final class RunnerTests: XCTestCase {
  func testSystemLinksKeepTheEncodedPairingAndPaymentArguments() throws {
    for (link, result) in [
      ("xcagi://pairing?code=123456", "pairing?code=123456"),
      ("xcagi://payment/complete?order_id=A%2FB", "payment/complete?order_id=A%2FB"),
      ("https://xiu-ci.com/app/approval/12", "/app/approval/12"),
    ] {
      XCTAssertEqual(AppDelegate.deepLinkRoute(for: try XCTUnwrap(URL(string: link))), result)
    }
  }

  func testOnlyRegisteredRoutesCanOpenTheApp() throws {
    let schemes = try XCTUnwrap(Bundle.main.object(forInfoDictionaryKey: "CFBundleURLTypes") as? [[String: Any]])
    XCTAssertTrue(schemes.contains { ($0["CFBundleURLSchemes"] as? [String])?.contains("xcagi") == true })
    for link in ["xcagi://user@pairing", "xcagi://payment:443/done", "https://example.com/app/settings"] {
      XCTAssertNil(AppDelegate.deepLinkRoute(for: try XCTUnwrap(URL(string: link))))
    }
  }
}
