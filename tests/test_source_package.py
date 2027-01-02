import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


class SourceArchiveTest(unittest.TestCase):
    def test_source_archive_contents_and_digests(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "source.zip"
            subprocess.run([sys.executable, str(ROOT / "scripts/package_source.py"),
                            "--out", str(out)], check=True, capture_output=True)
            with zipfile.ZipFile(out) as archive:
                self.assertIsNone(archive.testzip())
                names = archive.namelist()
                manifest_path = next(n for n in names if n.endswith("/RELEASE_MANIFEST.json"))
                prefix = manifest_path.rsplit("/", 1)[0] + "/"
                manifest = json.loads(archive.read(manifest_path))
                self.assertEqual(manifest["version"], "v1.0.1")
                self.assertEqual(prefix, "sequanom-server-v1.0.1/")
                self.assertEqual(manifest["internalMavenVersion"], "1.0.1")
                import xml.etree.ElementTree as ET
                pom = ET.fromstring(archive.read(prefix + "backend/pom.xml"))
                self.assertEqual(pom.find("{http://maven.apache.org/POM/4.0.0}version").text, "1.0.1")
                self.assertIn("version: 1.0.1", archive.read(prefix + "CITATION.cff").decode())
                self.assertIn("newTag: secure-dev", archive.read(prefix + "k8s/base/kustomization.yaml").decode())
                self.assertIn("newTag: local", archive.read(prefix + "k8s/local/kustomization.yaml").decode())
                self.assertIn("compose.benchmark.yaml", manifest["contents"])
                self.assertIn("auth/realm-template.json", manifest["contents"])
                realm = json.loads(archive.read(prefix + "auth/realm-template.json"))
                self.assertFalse(realm.get("users"))
                self.assertEqual(realm["loginTheme"], "sequanom")
                for name in ("theme.properties", "resources/css/sequanom.css", "resources/js/sequanom-theme.js"):
                    self.assertIn("auth/themes/sequanom/login/" + name, manifest["contents"])
                self.assertTrue(all(c.get("publicClient") and not c.get("secret") for c in realm.get("clients", [])))
                self.assertTrue(all("basic" in c.get("defaultClientScopes", []) for c in realm["clients"]))
                web = next(c for c in realm["clients"] if c["clientId"] == "sequanom-web")
                self.assertEqual(web["attributes"]["pkce.code.challenge.method"], "S256")
                self.assertIn("k8s/bootstrap-local-tls.sh", manifest["contents"])
                self.assertIn("LICENSE", manifest["contents"])
                self.assertIn("backend/pom.xml", manifest["contents"])
                self.assertIn("scripts/quickstart_demo.py", manifest["contents"])
                self.assertIn("client/sequanom.py", manifest["contents"])
                for name in ("index.html", "styles.css", "core.js", "app.js"):
                    self.assertIn("client/web/" + name, manifest["contents"])
                self.assertIn("tests/ui.test.mjs", manifest["contents"])
                self.assertIn("docs/GUIDE.md", manifest["contents"])
                self.assertIn("docs/GUIDE.ru.md", manifest["contents"])
                self.assertIn("data/manifest.json", manifest["contents"])
                self.assertIn("data/fixtures/synthetic_truth.json", manifest["contents"])
                self.assertFalse(any(
                    rel.startswith(("data/prepared/", "data/sources/", "data/reproduced/", "native/")) for rel in
                    manifest["contents"]))
                banned = (".fastq", ".fq", ".fasta", ".fa", ".vcf", ".gz", ".bam",
                          ".cram", ".jar", ".key", ".p12", ".pem")
                self.assertFalse(any(n.lower().endswith(banned) for n in names))
                self.assertEqual(len(names), len(manifest["contents"]) + 1)
                for rel, digest in manifest["contents"].items():
                    self.assertEqual(hashlib.sha256(archive.read(prefix + rel)).hexdigest(), digest)


if __name__ == "__main__":
    unittest.main()
