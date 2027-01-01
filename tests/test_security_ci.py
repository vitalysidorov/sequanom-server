import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from scripts import security_ci as ci


class SecurityGateTests(unittest.TestCase):
    def test_inventory_maps_only_owned_images(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "compose").write_text("sequanom:local\nsequanom-redis:local\nquay.io/keycloak/keycloak:26.8.4\n")
            (root / "server").write_text("image: sequanom:secure-dev\nimage: sequanom-redis:secure-dev\n")
            ci.images(root / "compose", root / "server", root / "images.json")
            refs = [row["scanReference"] for row in ci.read(root / "images.json")["images"]]
            self.assertEqual(refs, ["sequanom:ci", "quay.io/keycloak/keycloak:26.8.4", "sequanom-redis:ci"])

    def test_secret_exception_is_specific(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "client/web/app.js"
            path.parent.mkdir(parents=True)
            public_name = 'const PKCE_' + 'KEY = "sequanom.pkce.' + 'v1";'
            path.write_text(public_name + "\n")
            entry = {"RuleID": "generic-api-key", "File": str(path), "Commit": "", "StartLine": 1,
                     "EndLine": 1, "StartColumn": 8, "EndColumn": 36}
            self.assertTrue(ci.reviewed_secret(entry, False, root))
            self.assertFalse(ci.reviewed_secret({**entry, "EndColumn": 35}, False, root))
            self.assertFalse(ci.reviewed_secret({**entry, "RuleID": "other"}, False, root))
            path.write_text(public_name + " unexpected\n")
            self.assertFalse(ci.reviewed_secret(entry, False, root))

    def test_missing_secret_reports_fail_closed(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(ci.secrets(root / "out", root / "missing", 0, root / "absent", 0, root), 1)
            self.assertFalse(ci.read(root / "out")["pass"])

    def test_trivy_preserves_unfixed_and_unknown(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            ci.write(path, {"Results": [{"Target": "os", "Vulnerabilities": [
                {"VulnerabilityID": "example", "Severity": "HIGH", "PkgName": "test"},
                {"VulnerabilityID": "example2", "Severity": "unrecognized", "PkgName": "test"},
                {"VulnerabilityID": "example3", "Severity": "MEDIUM", "PkgName": "test"}]}]})
            rows = ci.trivy_findings(path)
            self.assertEqual([x["severity"] for x in rows if x["severity"] in ci.BLOCK], ["HIGH", "UNKNOWN"])
            self.assertIsNone(rows[0]["fixedVersion"])
            ci.write(path, {"Results": []})
            with self.assertRaises(ValueError):
                ci.trivy_findings(path)

    def test_osv_missing_components_fail_closed(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            expected = {"components": [{"purl": "pkg:maven/example/test@1"}]}
            ci.write(path, {"bomFormat": "CycloneDX", "components": []})
            with self.assertRaises(ValueError):
                ci.osv_findings(path, expected, 0)


if __name__ == "__main__":
    unittest.main()
