import CryptoKit
import Security
import XCTest
@testable import Runner

final class RunnerTests: XCTestCase {
  func testKeychainBackedCredentialRoundTrip() throws {
    let original = UUID().uuidString
    let sealed = try AppDelegate.encryptCredential(original)
    XCTAssertTrue(sealed.hasPrefix("enc:v1:"))
    XCTAssertEqual(try AppDelegate.decryptCredential(sealed), original)
  }

  func testCredentialEnvelopeUsesDeviceKeyAndAuthenticatesLegacyBytes() throws {
    let key = SymmetricKey(size: .bits256)
    let plain = "合成测试凭据"
    let sealed = try AppDelegate.encryptCredential(plain, key: { key })
    XCTAssertTrue(sealed.hasPrefix("enc:v1:"))
    XCTAssertNotEqual(sealed, try AppDelegate.encryptCredential(plain, key: { key }))
    XCTAssertEqual(try AppDelegate.decryptCredential(sealed, key: { key }), plain)
    let previousBytes = try XCTUnwrap(AES.GCM.seal(Data(plain.utf8), using: key).combined)
    let migrated = "enc:v1:" + previousBytes.base64EncodedString()
    XCTAssertEqual(try AppDelegate.decryptCredential(migrated, key: { key }), plain)
    var modified = previousBytes
    modified[modified.startIndex] ^= 1
    XCTAssertEqual(try AppDelegate.decryptCredential("enc:v1:" + modified.base64EncodedString(), key: { key }), "")
    XCTAssertEqual(try AppDelegate.decryptCredential(sealed, key: { SymmetricKey(size: .bits256) }), "")
    XCTAssertEqual(try AppDelegate.decryptCredential("enc:v1:bad", key: { key }), "")
  }

  func testUnavailableKeyDoesNotReturnPlaintextOrAnUnusableEnvelope() throws {
    let unavailable = NSError(domain: NSOSStatusErrorDomain, code: Int(errSecInteractionNotAllowed))
    XCTAssertThrowsError(try AppDelegate.encryptCredential("test-only", key: { throw unavailable }))
    let sealed = try AppDelegate.encryptCredential("test-only", key: { SymmetricKey(size: .bits256) })
    XCTAssertThrowsError(try AppDelegate.decryptCredential(sealed, key: { throw unavailable }))
    let missing = NSError(domain: NSOSStatusErrorDomain, code: Int(errSecItemNotFound))
    XCTAssertEqual(try AppDelegate.decryptCredential(sealed, key: { throw missing }), "")
  }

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
