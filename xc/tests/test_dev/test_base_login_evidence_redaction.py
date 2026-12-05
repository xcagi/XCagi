"""Static evidence integrity checks; these do not repeat Windows acceptance."""

import hashlib
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EVIDENCE = ROOT / "xc/docs/evidence/e2e/feature-acceptance-20260922/base-login"


class EvidenceRedactionTests(unittest.TestCase):
    def test_public_case_catalog_keeps_withdrawn_customer_records_private(self):
        catalog = json.loads((ROOT / "xc/config/public_cases.json").read_text(encoding="utf-8"))
        self.assertEqual(catalog["cases"], [])

    def test_archived_account_run_preserves_the_public_site_receipt_identity(self):
        record = (
            ROOT
            / "xc/docs/evidence/e2e/feature-acceptance-webadmin-20260929/tools/runs"
            / "base-account-security/base-account-security-web-run.json"
        ).read_bytes()
        # The product migration renamed the FHD directory in ten recorded paths.
        # The original site receipt binds the original bytes, including those spellings.
        self.assertEqual(
            hashlib.sha256(record).hexdigest(),
            "a3394e9d2ad84017a4510d455a56fc9d1544680cf3bbf271fb8e516390c73ca0",
        )
        original, replacements = re.subn(rb'(?<=["/])xc(?=/)', b"FHD", record)
        self.assertEqual(replacements, 10)
        self.assertEqual(
            hashlib.sha256(original).hexdigest(),
            "e3c9782776a3268e47f5d9048e14af376ca9d1c466585cd5250159a927f41242",
        )

    def test_both_session_identifier_copies_are_redacted(self):
        record = json.loads((EVIDENCE / "base-login-windows-run.json").read_text())
        case = next(case for case in record["cases"] if case["id"] == "W3")
        result = case["facts"]["validate_after_restart"]
        self.assertEqual(result["data"]["session_id"], "[REDACTED_SESSION_ID]")
        observed = json.loads(case["observed"])
        self.assertEqual(
            observed["validate_after_restart"]["data"]["session_id"], "[REDACTED_SESSION_ID]"
        )
        self.assertTrue(result["valid"])
        self.assertEqual(len(record["cases"]), 9)
        self.assertTrue(all(case["verdict"] == "PASS" for case in record["cases"]))

    def test_redacted_windows_record_preserves_the_pinned_original_identity(self):
        record = (EVIDENCE / "base-login-windows-run.json").read_bytes()
        self.assertEqual(
            hashlib.sha256(record).hexdigest(),
            "11453099b9b27b9757e23f4dc8d0ca7c716eda58c3ca059ba838ca2e5fc64449",
        )
        original = re.sub(rb'(?<=["/])xc(?=/)', b"FHD", record)
        # The corporate catalog at migration commit 395bb8e pins these original bytes.
        self.assertEqual(
            hashlib.sha256(original).hexdigest(),
            "d906b7e979050a0028ac8dc3fd12a099c2f78a3404ed22fb4afb3de45aca63dc",
        )

    def test_collector_does_not_persist_full_validation_response(self):
        source = (EVIDENCE / "windows/accept-base-login.ps1").read_text()
        self.assertNotIn("validate_after_restart = $sv2.body", source)
        self.assertIn("validate_after_restart = [ordered]@{", source)
        self.assertIn("success = ((Get-BodyField $sv2.body 'success') -eq $true)", source)
        self.assertIn("valid = ($sv2Valid -eq $true)", source)


if __name__ == "__main__":
    unittest.main()
