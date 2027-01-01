#!/usr/bin/env python3

import argparse
import base64
import csv
import gzip
import http.client
import io
import json
import os
import re
import sys
import struct
from pathlib import Path
import time
import unicodedata
from urllib.parse import urlencode, urlsplit


def chunks(paths):
    if len(paths) != 1:
        raise ValueError("Expected one catalog file")
    name = Path(paths[0])
    opener = gzip.open if name.suffix.lower() == ".gz" else open
    last = b""
    with opener(name, "rb") as handle:
        while chunk := handle.read(1 << 20):
            last = chunk[-1:]
            yield chunk
    if last and last != b"\n":
        yield b"\n"


def framed_chunks(paths):
    if not 1 <= len(paths) <= 32:
        raise ValueError("Expected 1..32 FASTQ files")
    yield b"SQF1"
    for path in paths:
        name = Path(path)
        flag = int(name.suffix.lower() in (".gz", ".bgz", ".bgzf"))
        with name.open("rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            if not 1 <= size <= (1 << 63) - 1:
                raise ValueError("Input file size is outside the supported range")
            yield struct.pack(">BQ", flag, size)
            remaining = size
            while remaining:
                chunk = handle.read(min(1 << 20, remaining))
                if not chunk:
                    raise ValueError("Input file changed during upload")
                remaining -= len(chunk)
                yield chunk
            if handle.read(1):
                raise ValueError("Input file changed during upload")
    yield b"\xff"


def checked_url(value, authenticated=False):
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or not url.hostname or
            url.username is not None or url.password is not None or url.query or url.fragment):
        raise ValueError("URL must be HTTP(S), without userinfo, query or fragment")
    if authenticated and url.scheme == "http" and url.hostname not in ("127.0.0.1", "::1", "localhost"):
        raise ValueError("HTTPS is required outside loopback for credentials and input data")
    return url


def validate_token(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", value):
        raise ValueError("Invalid bearer token")
    return value


def client_credentials(path):
    try:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
        url = checked_url(config["token_url"], authenticated=True)
        client_id, secret = config["client_id"], config["client_secret"]
        if not isinstance(client_id, str) or not client_id or not isinstance(secret, str) or not secret:
            raise ValueError
        if not url.path:
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError):
        raise ValueError("Invalid client credentials file") from None
    cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    con = cls(url.hostname, url.port, timeout=30)
    encoded = urlencode({"client_id": client_id, "client_secret": secret})
    values = [part.split("=", 1)[1] for part in encoded.split("&")]
    basic = base64.b64encode(":".join(values).encode("ascii")).decode("ascii")
    try:
        con.request("POST", url.path, body="grant_type=client_credentials", headers={
            "Content-Type": "application/x-www-form-urlencoded", "Authorization": "Basic " + basic
        })
        resp = con.getresponse()
        if resp.status != 200:
            raise RuntimeError(f"Token request failed: HTTP {resp.status}")
        try:
            token = validate_token(json.loads(resp.read(65537))["access_token"])
        except (ValueError, KeyError, TypeError):
            raise RuntimeError("Invalid token response") from None
        return token
    finally:
        con.close()


def post_form(url_string, values):
    url = checked_url(url_string, authenticated=True)
    cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    con = cls(url.hostname, url.port, timeout=30)
    try:
        con.request("POST", url.path, body=urlencode(values),
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
        resp = con.getresponse()
        try:
            data = json.loads(resp.read(65537))
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            raise RuntimeError(f"Invalid authorization response: HTTP {resp.status}") from None
        return resp.status, data
    finally:
        con.close()


def device_login(issuer):
    issuer_url = checked_url(issuer, authenticated=True)
    endpoint = issuer.rstrip("/") + "/protocol/openid-connect"
    client_id = "sequanom-cli"
    status, data = post_form(endpoint + "/auth/device", {"client_id": client_id})
    if status != 200:
        raise RuntimeError(f"Device authorization request failed: HTTP {status}")
    try:
        code = validate_token(data["device_code"])
        user_code = validate_token(data["user_code"])
        verify = checked_url(data["verification_uri"], authenticated=True)
        if (verify.scheme, verify.hostname, verify.port) != (issuer_url.scheme, issuer_url.hostname, issuer_url.port):
            raise ValueError
        interval = int(data.get("interval", 5))
        expires = int(data["expires_in"])
        if not (1 <= interval <= 300 and 1 <= expires <= 3600):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("Invalid device authorization challenge") from None
    print(f"Open {verify.geturl()} and enter code {user_code}. Complete login in your browser.",
          file=sys.stderr)
    deadline = time.monotonic() + expires
    while time.monotonic() + interval < deadline:
        time.sleep(interval)
        status, data = post_form(endpoint + "/token", {
            "client_id": client_id,
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": code
        })
        if status == 200:
            try:
                return validate_token(data["access_token"])
            except (ValueError, KeyError, TypeError):
                raise RuntimeError("Invalid token response") from None
        if status == 400 and data.get("error") == "authorization_pending":
            continue
        if status == 400 and data.get("error") == "slow_down":
            interval += 5
            continue
        raise RuntimeError("Device authorization was denied or failed")
    raise RuntimeError("Device authorization expired")


def load_token(token_file=None, credentials_file=None):
    if token_file is not None and credentials_file is not None:
        raise ValueError("Choose only one authentication method")
    if token_file is None and credentials_file is None:
        token_env = os.environ.get("SEQUANOM_ACCESS_TOKEN")
        token_file = os.environ.get("SEQUANOM_ACCESS_TOKEN_FILE")
        credentials_file = os.environ.get("SEQUANOM_CLIENT_CREDENTIALS_FILE")
        if sum(bool(x) for x in (token_env, token_file, credentials_file)) > 1:
            raise ValueError("Choose only one authentication environment variable")
        if token_env:
            return validate_token(token_env)
    if token_file:
        return validate_token(Path(token_file).read_text(encoding="utf-8").strip())
    if credentials_file:
        return client_credentials(credentials_file)
    return None


def request(base_url, route, paths, timeout=3600, token=None):
    token = load_token() if token is None else validate_token(token)
    url = checked_url(base_url, authenticated=True)
    if not route.startswith("/") or route.startswith("//") or "\r" in route or "\n" in route:
        raise ValueError("Invalid request route")
    path, marker, query = route.partition("?")
    if path == "/api/v1/variants/screen":
        path = "/api/v1/variants/screen-files"
    route = path + marker + query
    paths = tuple(paths)
    body = framed_chunks(paths) if path == "/api/v1/variants/screen-files" else chunks(paths)
    cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    con = cls(url.hostname, url.port, timeout=timeout)
    headers = {"Content-Type": "application/octet-stream"}
    if token:
        headers["Authorization"] = "Bearer " + token
    start = time.perf_counter()
    try:
        con.request("POST", url.path.rstrip("/") + route, body=body,
                    headers=headers, encode_chunked=True)
        resp = con.getresponse()
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
        raw = resp.read()
        return json.loads(raw), time.perf_counter() - start
    finally:
        con.close()


TABLE_FIELDS = ("recordType", "field", "value", "variantId", "refReads",
                "altReads", "ambiguousReads", "status")
EVIDENCE_FIELDS = TABLE_FIELDS[3:]


def spreadsheet_text(value):
    """Make untrusted text inert when opening a delimited file in a spreadsheet."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return json.dumps(value)
    if isinstance(value, (int, float)):
        return value
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    first = value.lstrip()
    dangerous = (bool(value) and unicodedata.category(value[0]) in ("Cc", "Cf")
                 or first.startswith(("=", "+", "-", "@", "\uff1d", "\uff0b", "\uff0d", "\uff20")))
    text = "".join(f"\\u{ord(c):04x}" if unicodedata.category(c) in ("Cc", "Cf")
                                         or c in ("\u2028", "\u2029") else c for c in value)
    return "'" + text if dangerous else text


def format_result(result, output_format="json"):
    if not isinstance(result, dict):
        raise ValueError("Invalid response object")
    if output_format == "json":
        return json.dumps(result, indent=2) + "\n"
    if output_format not in ("csv", "tsv"):
        raise ValueError("Unsupported export format")
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter="," if output_format == "csv" else "\t",
                        lineterminator="\n", quoting=csv.QUOTE_NONNUMERIC)
    writer.writerow(TABLE_FIELDS)
    for field, value in result.items():
        if field != "evidence":
            writer.writerow(("metadata", spreadsheet_text(field), spreadsheet_text(value), "", "", "", "", ""))
    evidence = result.get("evidence", [])
    if not isinstance(evidence, list):
        raise ValueError("Invalid evidence list")
    for item in evidence:
        if not isinstance(item, dict):
            raise ValueError("Invalid evidence record")
        extra = {key: value for key, value in item.items() if key not in EVIDENCE_FIELDS}
        writer.writerow(("evidence", "", spreadsheet_text(extra) if extra else "",
                         *(spreadsheet_text(item[field]) if field in item else "" for field in EVIDENCE_FIELDS)))
    return out.getvalue()


def validate_output_path(output, sources):
    if output is None:
        return
    output = Path(output)
    if output.is_dir():
        raise ValueError("Output must be a file")
    for source in sources:
        if not source:
            continue
        source = Path(source)
        if output.resolve() == source.resolve() or (output.exists() and source.exists() and output.samefile(source)):
            raise ValueError("Output must not overwrite an input or credentials file")


def main(argv=None):
    p = argparse.ArgumentParser(description="SequAnom research-only FASTQ client")
    p.add_argument("--url", default="http://127.0.0.1:18080")
    p.add_argument("--output", type=Path, help="save the same response written to stdout")
    p.add_argument("--format", choices=("json", "csv", "tsv"), default="json",
                   help="response format (default: JSON; CSV/TSV contain metadata and evidence rows)")
    auth = p.add_mutually_exclusive_group()
    auth.add_argument("--token-file", type=Path,
                      help="path to a bearer token; alternatively set SEQUANOM_ACCESS_TOKEN_FILE")
    auth.add_argument("--client-credentials-file", type=Path,
                      help="OAuth service-account JSON; alternatively set SEQUANOM_CLIENT_CREDENTIALS_FILE")
    auth.add_argument("--device-login", action="store_true", help="sign in as an individual user via a browser")
    p.add_argument("--issuer", default="http://127.0.0.1:18090/realms/sequanom",
                   help="Keycloak realm URL for device login")
    sub = p.add_subparsers(dest="action", required=True)
    seed = sub.add_parser("index")
    seed.add_argument("catalog", type=Path)
    scan = sub.add_parser("screen")
    scan.add_argument("files", type=Path, nargs="+")
    scan.add_argument("--no-presence", action="store_true")
    a = p.parse_args(argv)
    route = "/api/v1/variants/"
    paths = [a.catalog] if a.action == "index" else a.files
    try:
        protected = paths + [a.token_file, a.client_credentials_file,
                             os.environ.get("SEQUANOM_ACCESS_TOKEN_FILE"),
                             os.environ.get("SEQUANOM_CLIENT_CREDENTIALS_FILE")]
        validate_output_path(a.output, protected)
        input_bytes = sum(os.path.getsize(path) for path in paths)
        if a.device_login:
            checked_url(a.url, authenticated=True)
            token = device_login(a.issuer)
        else:
            token = load_token(a.token_file, a.client_credentials_file)
        result, wall = request(a.url, route + ("screen-files" if a.action == "screen" else a.action) + (
            "?usePresence=false" if a.action == "screen" and a.no_presence else ""),
                               paths, token=token)
        if not isinstance(result, dict):
            raise ValueError("Invalid response object")
        result["clientWallSeconds"] = wall
        result["inputFileBytes"] = input_bytes
        raw = format_result(result, a.format)
        if a.output:
            with a.output.open("w", encoding="utf-8", newline="") as handle:
                handle.write(raw)
        if hasattr(sys.stdout, "buffer"):
            sys.stdout.buffer.write(raw.encode("utf-8"))
        else:
            sys.stdout.write(raw)
    except (RuntimeError, ValueError, OSError) as exc:
        p.exit(1, f"SequAnom: {exc}\n")


if __name__ == "__main__":
    main()
