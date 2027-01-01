import contextlib
import csv
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sequanom_client_export", ROOT / "client" / "sequanom.py")
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


def rows(raw, delimiter=","):
    result = list(csv.DictReader(io.StringIO(raw), delimiter=delimiter))
    assert all(None not in row for row in result)
    return result


class ClientExportTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_json_lossless_and_default_output(self):
        response = {"databaseGeneration": 7, "readsProcessed": 2, "evidence": [
            {"variantId": "=SUM(A1:A2)", "altReads": 2, "status": "BELOW_ALT_READ_THRESHOLD"}]}
        self.assertEqual(json.loads(client.format_result(response)), response)

    def test_csv_and_tsv_metadata_and_evidence(self):
        response = {"databaseSlot": "blue", "databaseGeneration": 7, "readsProcessed": 19,
                    "bucketPrecheckEnabled": True, "unknown": None, "more": {"items": [1, 2]},
                    "evidence": [{"variantId": "variant, \"x\".1", "refReads": 0, "altReads": 3,
                                  "ambiguousReads": 2, "status": "ALT_EVIDENCE", "futureField": 1}]}
        for kind, separator in [("csv", ","), ("tsv", "\t")]:
            with self.subTest(format=kind):
                records = rows(client.format_result(response, kind), separator)
                self.assertEqual(tuple(records[0]), client.TABLE_FIELDS)
                metadata = {r["field"]: r["value"] for r in records if r["recordType"] == "metadata"}
                self.assertEqual(metadata["databaseSlot"], "blue")
                self.assertEqual(metadata["databaseGeneration"], "7")
                self.assertEqual(metadata["bucketPrecheckEnabled"], "true")
                self.assertEqual(metadata["unknown"], "null")
                self.assertEqual(json.loads(metadata["more"]), {"items": [1, 2]})
                evidence = [r for r in records if r["recordType"] == "evidence"]
                self.assertEqual(len(evidence), 1)
                self.assertEqual(evidence[0]["variantId"], 'variant, "x".1')
                self.assertEqual(evidence[0]["altReads"], "3")
                self.assertEqual(evidence[0]["ambiguousReads"], "2")
                self.assertEqual(json.loads(evidence[0]["value"]), {"futureField": 1})

    def test_formula_injection_and_physical_rows(self):
        dangerous = ["=SUM(A1:A2)", "+cmd", "-2+3", "@FN", "  =1", "\t@x",
                     "\r=1", "\n+1", "\uff1d2", "\uff0b3", "\uff0d4", "\uff205"]
        response = {"=field": "=value", "evidence": [
            {"variantId": value, "altReads": 1, "status": "normal"} for value in dangerous]}
        for kind, sep in [("csv", ","), ("tsv", "\t")]:
            raw = client.format_result(response, kind)
            records = rows(raw, sep)
            self.assertEqual(len(raw.splitlines()), len(records) + 1)
            self.assertTrue(records[0]["field"].startswith("'"))
            self.assertTrue(records[0]["value"].startswith("'"))
            for line in records[1:]:
                self.assertTrue(line["variantId"].startswith("'"), line)
                self.assertNotIn("\t", line["variantId"])
        self.assertEqual(client.spreadsheet_text(-2), -2)
        self.assertEqual(client.spreadsheet_text("rs123"), "rs123")

    def test_empty_evidence_and_index(self):
        for response in [{"readsProcessed": 0, "evidence": []}, {"targets": 3, "buildMs": 12}]:
            records = rows(client.format_result(response, "csv"))
            self.assertTrue(records)
            self.assertEqual({row["recordType"] for row in records}, {"metadata"})

    def test_main_exports_matching_stdout_and_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "input.fastq"
            data.write_text("@r\nACGT\n+\nIIII\n")
            response = {"databaseGeneration": 8, "readsProcessed": 1, "evidence": []}
            for fmt in ("json", "csv", "tsv"):
                with self.subTest(format=fmt):
                    outfile = root / ("result." + fmt)
                    std = io.StringIO()
                    with contextlib.redirect_stdout(std), patch.object(client, "request",
                                                                       return_value=(response.copy(), 1.5)):
                        args = ["--output", str(outfile)]
                        if fmt != "json":
                            args += ["--format", fmt]
                        client.main(args + ["screen", str(data)])
                    self.assertEqual(outfile.read_text(encoding="utf-8"), std.getvalue())
                    if fmt == "json":
                        parsed = json.loads(std.getvalue())
                        self.assertEqual(parsed["clientWallSeconds"], 1.5)
                        self.assertEqual(parsed["inputFileBytes"], data.stat().st_size)
                    else:
                        metadata = {r["field"]: r["value"] for r in rows(std.getvalue(), "," if fmt == "csv" else "\t")}
                        self.assertEqual(metadata["clientWallSeconds"], "1.5")
                        self.assertEqual(metadata["inputFileBytes"], str(data.stat().st_size))

    def test_index_export_and_input_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog = Path(tmp) / "targets.tsv"
            catalog.write_text("test")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), patch.object(client, "request", return_value=({"targets": 1}, 0.1)):
                client.main(["--format", "csv", "index", str(catalog)])
            self.assertEqual(rows(out.getvalue())[0]["recordType"], "metadata")
            with patch.object(client, "request") as request, contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as exc:
                    client.main(["--output", str(catalog), "index", str(catalog)])
                self.assertEqual(exc.exception.code, 1)
                request.assert_not_called()
            self.assertEqual(catalog.read_text(), "test")

    def test_credential_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            credentials = root / "credentials.json"
            credentials.write_text("secret")
            data = root / "input.fastq"
            data.write_text("test")
            with patch.dict(os.environ, {"SEQUANOM_CLIENT_CREDENTIALS_FILE": str(credentials)}):
                with patch.object(client, "request") as request, contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        client.main(["--output", str(credentials), "screen", str(data)])
                    request.assert_not_called()
            self.assertEqual(credentials.read_text(), "secret")


if __name__ == "__main__":
    unittest.main()
