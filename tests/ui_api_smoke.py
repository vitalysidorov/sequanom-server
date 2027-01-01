#!/usr/bin/env python3
import argparse
import csv
import gzip
import http.client
import json
from pathlib import Path
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "client"))
from sequanom import client_credentials


def main():
    parser = argparse.ArgumentParser(description='Verify authenticated CLI exports and framed-upload rejection on isolated fixtures.')
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("browser_report", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    files = [args.fixtures / "reads_R1.fastq", args.fixtures / "reads_R2.fastq.gz"]
    researcher = args.fixtures / "researcher.json"
    token = client_credentials(researcher)
    checks = []

    def record(name, **info):
        checks.append(dict(name=name, passed=True, **info))
        print("PASS", name)

    expected = json.loads(args.browser_report.read_text(encoding="utf-8"))
    for name in ("json", "csv", "tsv"):
        cmd = [sys.executable, str(ROOT / "client/sequanom.py"), "--client-credentials-file", str(researcher),
               "--format", name, "screen", *map(str, files)]
        answer = subprocess.check_output(cmd, text=True, encoding="utf-8")
        if name == "json":
            result = json.loads(answer)
            assert result["evidence"] == expected["evidence"] and result["readsProcessed"] == expected[
                "readsProcessed"] and result["databaseGeneration"] == expected["databaseGeneration"]
        else:
            rows = list(csv.DictReader(answer.splitlines(), delimiter="," if name == "csv" else "\t"))
            row = next(row for row in rows if row["recordType"] == "evidence")
            assert (row["variantId"], row["refReads"], row["altReads"], row["ambiguousReads"]) == (
            "known_variant", "1", "3", "0")
            assert any(
                r["field"] == "databaseGeneration" and r["value"] == str(expected["databaseGeneration"]) for r in rows)
        record("CLI " + name + " matches browser")

    def request(route, body, token=None):
        con = http.client.HTTPConnection("127.0.0.1", 18080, timeout=30)
        headers = {"Content-Type": "application/octet-stream"}
        if token:
            headers["Authorization"] = "Bearer " + token
        try:
            con.request("POST", "/api/v1/variants/" + route, body=body, headers=headers)
            response = con.getresponse()
            response.read()
            return response.status
        finally:
            con.close()

    raw = files[0].read_bytes()
    frame = b"SQF1" + b"\x00" + struct.pack(">Q", len(raw)) + raw + b"\xff"
    damaged_gzip = bytearray(files[1].read_bytes())
    damaged_gzip[-8] ^= 0x80
    bad = b"SQF1" + b"\x01" + struct.pack(">Q", len(damaged_gzip)) + damaged_gzip + b"\xff"
    for label, route, body, auth, expected_code in [
        ("anonymous framed analysis blocked", "screen-files", frame, None, 401),
        ("researcher cannot publish", "index", (args.fixtures / "catalog.tsv").read_bytes(), token, 403),
        ("invalid frame signature", "screen-files", b"INVALID", token, 400),
        ("trailing bytes after framed upload", "screen-files", frame + b"x", token, 400),
        ("damaged gzip CRC", "screen-files", bad, token, 400)
    ]:
        got = request(route, body, auth)
        assert got == expected_code, (label, got, expected_code)
        record(label, status=got)
    args.out.write_text(json.dumps(checks, indent=2) + "\n", encoding="utf-8")
    print(f"{len(checks)}/{len(checks)} checks passed")


if __name__ == "__main__":
    main()
