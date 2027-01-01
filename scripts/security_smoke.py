#!/usr/bin/env python3
import argparse
import http.client
import json
from pathlib import Path
import socket
import ssl
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
from sequanom import client_credentials

REF = "GATCTTCGGTAGTGCGCATCAACGCGGGACCGTGAGATCCTAATTGAACTGATGTCAGTGC"
ALT = REF[:30] + ("A" if REF[30] != "A" else "C") + REF[31:]
RC = ALT.translate(str.maketrans("ACGT", "TGCA"))[::-1]
HEAD = "variant_id\tref_context\talt_context\tvariant_offset\n"
BASE = "/api/v1/variants/"


def catalog(n=1):
    return (HEAD + "".join(f"variant{i}\t{REF}\t{ALT}\t30\n" for i in range(n))).encode()


def reads(sequences):
    return "".join(f"@r{i}\n{s}\n+\n{'I' * len(s)}\n" for i, s in enumerate(sequences)).encode()


def main():
    p = argparse.ArgumentParser(description='Verify access control and input guards against an isolated SequAnom instance.')
    p.add_argument("--url", default="http://127.0.0.1:18080")
    p.add_argument("--credentials-dir", type=Path, required=True)
    p.add_argument("--tls-ca", type=Path)
    p.add_argument("--connect-host")
    p.add_argument("--limited", action="store_true")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--replace-catalog", action="store_true", required=True)
    args = p.parse_args()
    url = urlsplit(args.url)
    if url.scheme == "http" and url.hostname not in ("127.0.0.1", "localhost", "::1"):
        p.error("Plain HTTP only on loopback")
    researcher = client_credentials(args.credentials_dir / "researcher.json")
    admin = client_credentials(args.credentials_dir / "catalog-admin.json")
    checks = []

    def request(name, expected, route, body=None, token=None, extra=None, chunked=False):
        if url.scheme == "https":
            con = http.client.HTTPSConnection(url.hostname, url.port, timeout=60,
                                              context=ssl.create_default_context(
                                                  cafile=str(args.tls_ca) if args.tls_ca else None))
            if args.connect_host:
                con._create_connection = lambda addr, timeout=None, source_address=None: socket.create_connection(
                    (args.connect_host, addr[1]), timeout, source_address)
        else:
            con = http.client.HTTPConnection(url.hostname, url.port, timeout=60)
        headers = {"Content-Type": "application/octet-stream"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if extra:
            headers.update(extra)
        try:
            con.request("GET" if body is None else "POST", route, body=iter([body]) if chunked else body,
                        headers=headers, encode_chunked=chunked)
            response = con.getresponse()
            raw = response.read()
            actual = response.status
        finally:
            con.close()
        checks.append({"check": name, "expected": expected, "actual": actual, "pass": actual == expected})
        print(name, actual, "PASS" if actual == expected else "FAIL", flush=True)
        args.out.write_text(json.dumps(checks, indent=2) + "\n", encoding="utf-8")
        if actual != expected:
            raise SystemExit(f"{name}: expected {expected}, got {actual}")
        try:
            return json.loads(raw)
        except (ValueError, UnicodeError):
            return {}

    fq = reads([ALT, RC, ALT, REF])
    request("health" if url.scheme == "http" else "ingress hides actuator", 200 if url.scheme == "http" else 404,
            "/actuator/health")
    request("anonymous scan", 401, BASE + "screen", fq)
    request("anonymous catalog", 401, BASE + "index", catalog())
    request("malformed JWT", 401, BASE + "screen", fq, "bad.jwt.value")
    request("researcher cannot publish", 403, BASE + "index", catalog(), researcher)
    built = request("admin publication", 200, BASE + "index", catalog(), admin)
    first = request("researcher scan", 200, BASE + "screen", fq, researcher)
    second = request("admin scan", 200, BASE + "screen", fq, admin)
    assert first["evidence"] == second["evidence"]
    e = first["evidence"][0]
    assert (e["refReads"], e["altReads"], e["ambiguousReads"]) == (1, 3, 0), e
    checks.append({"check": "exact REF/ALT evidence", "pass": True, "refReads": 1, "altReads": 3, "ambiguousReads": 0})
    request("bad FASTQ", 400, BASE + "screen", b"@bad\nACGT\n+\nI\n", researcher)
    request("compressed HTTP rejected", 400, BASE + "screen", fq, researcher, {"Content-Encoding": "gzip"})
    request("bad catalog", 400, BASE + "index", b"invalid\n", admin)
    if args.limited:
        request("fixed size cap", 413, BASE + "screen", b"x" * 4097, researcher)
        request("chunked size cap", 413, BASE + "screen", b"@" + b"x" * 5000 + b"\n" + fq, researcher, chunked=True)
        request("read count cap", 413, BASE + "screen", reads([ALT] * 9), researcher)
        request("read length cap", 413, BASE + "screen", reads(["A" * 129]), researcher)
        request("target count cap", 413, BASE + "index", catalog(5), admin)
    final = request("catalog retained after rejected writes", 200, BASE + "screen", fq, researcher)
    assert final["databaseGeneration"] == built["databaseGeneration"] == first["databaseGeneration"]
    assert final["evidence"] == first["evidence"]
    checks.append({"check": "same generation and evidence", "pass": True})
    args.out.write_text(json.dumps(checks, indent=2) + "\n", encoding="utf-8")
    print(f"{len(checks)}/{len(checks)} checks passed")


if __name__ == "__main__":
    main()
