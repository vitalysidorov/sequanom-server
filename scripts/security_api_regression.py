#!/usr/bin/env python3
import argparse
import gzip
import http.client
import json
from pathlib import Path
import socket
import struct
import sys
import time
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'client'))
from sequanom import client_credentials


def main():
    p = argparse.ArgumentParser(description='Bounded security regression probe against a disposable loopback Compose stack.')
    p.add_argument('fixtures', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('--replace-catalog', action='store_true', required=True,
                   help='Permit replacement of a disposable synthetic catalog only')
    args = p.parse_args()
    args.fixtures = args.fixtures.resolve()
    args.output = args.output.resolve()
    if not args.fixtures.is_relative_to(ROOT / 'dist') or not (args.fixtures / 'test_users.json').is_file():
        p.error('Only generated disposable UI fixtures inside dist are allowed')
    if not args.output.is_relative_to(ROOT / 'dist') or args.output.exists():
        p.error('Use a new report file inside dist')
    researcher = client_credentials(args.fixtures / 'researcher.json')
    admin = client_credentials(args.fixtures / 'catalog-admin.json')
    catalog = (args.fixtures / 'catalog.tsv').read_bytes()
    raw = (args.fixtures / 'reads_R1.fastq').read_bytes()
    records = []
    prefix = '/api/v1/variants/'

    def req(method, route, body=None, token=None, extra=None):
        c = http.client.HTTPConnection('127.0.0.1', 18080, timeout=30)
        headers = {'Content-Type': 'application/octet-stream'} if body is not None else {}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        headers.update(extra or {})
        try:
            c.request(method, route, body=body, headers=headers)
            res = c.getresponse()
            data = res.read()
            try:
                data = json.loads(data)
            except (ValueError, UnicodeError):
                pass
            return res.status, data, {k.lower(): v for k, v in res.getheaders()}
        finally:
            c.close()

    def check(name, wanted, got, category='control'):
        records.append(dict(name=name, expected=wanted, actual=got, passed=wanted == got, category=category))
        print(('PASS' if wanted == got else 'FAIL'), name, str(got), flush=True)

    def post(name, route, body, token, want, extra=None, category='control'):
        code, data, _ = req('POST', prefix + route, body, token, extra)
        check(name, want, code, category)
        return data

    def frame(*payloads):
        return b'SQF1' + b''.join(
            bytes([flag]) + struct.pack('>Q', len(data)) + data for flag, data in payloads) + b'\xff'

    try:
        post('anonymous catalog rejected', 'index', catalog, None, 401)
        post('anonymous raw scan rejected', 'screen', raw, None, 401)
        post('anonymous framed scan rejected', 'screen-files', frame((0, raw)), None, 401)
        post('researcher catalog rejected', 'index', catalog, researcher, 403)
        parts = researcher.split('.')
        parts[2] = ('A' if parts[2][0] != 'A' else 'B') + parts[2][1:]
        post('tampered JWT signature rejected', 'screen', raw, '.'.join(parts), 401)
        post('malformed token rejected', 'screen', raw, 'not.a.valid.jwt', 401)
        for path in (
        '/actuator/env', '/actuator/heapdump', '/actuator/configprops', '/actuator/prometheus', '/actuator/info',
        '/api/v1/variants/unknown'):
            code, _, _ = req('GET', path, token=researcher)
            check('protected ' + path, 403, code)
        code, _, headers = req('GET', '/ui/')
        check('public UI', 200, code)
        check('CSP frame ancestors none', True, "frame-ancestors 'none'" in headers.get('content-security-policy', ''))
        check('CSP no unsafe inline', False, "'unsafe-inline'" in headers.get('content-security-policy', ''))
        check('nosniff', 'nosniff', headers.get('x-content-type-options'))
        code, _, headers = req('GET', '/ui/config.json')
        check('configuration no-store', True, 'no-store' in headers.get('cache-control', ''))
        _, _, headers = req('OPTIONS', prefix + 'screen',
                            extra={'Origin': 'https://example.invalid', 'Access-Control-Request-Method': 'POST',
                                   'Access-Control-Request-Headers': 'authorization'})
        check('foreign CORS origin blocked', False, 'access-control-allow-origin' in headers)
        built = post('admin publish', 'index', catalog, admin, 200)
        normal = post('researcher scan', 'screen', raw, researcher, 200)
        generation = normal['databaseGeneration']
        _, _, headers = req('POST', prefix + 'screen', raw, researcher)
        check('analysis response no-store', True, 'no-store' in headers.get('cache-control', ''))
        post('reject unsupported content encoding', 'screen', raw, researcher, 400, {'Content-Encoding': 'gzip'})
        post('reject unknown query parameter', 'screen?unknown=1', raw, researcher, 400)
        post('reject invalid UTF-8/ASCII', 'screen', b'@x\n\xff\n+\nI\n', researcher, 400)
        post('reject long read', 'screen', b'@x\n' + b'A' * 10001 + b'\n+\n' + b'I' * 10001 + b'\n', researcher, 413)
        post('reject oversized metadata', 'screen', b'@' + b'x' * 8193 + b'\nA\n+\nI\n', researcher, 413)
        post('reject incomplete FASTQ', 'screen', b'@x\nACGT\n+\n', researcher, 400)
        post('reject frame declared size over cap', 'screen-files', b'SQF1\x00' + struct.pack('>Q', 2147483649),
             researcher, 413)
        post('reject 33 framed files', 'screen-files', frame(*[(0, raw)] * 33), researcher, 413)
        post('reject trailing bytes', 'screen-files', frame((0, raw)) + b'x', researcher, 400)
        post('reject raw truncated frame', 'screen-files', b'SQF1\x00' + struct.pack('>Q', len(raw) + 5) + raw,
             researcher, 400)
        gz = bytearray(gzip.compress(raw))
        gz[-8] ^= 0x40
        post('reject bad gzip CRC', 'screen-files', frame((1, gz)), researcher, 400)
        post('reject garbage after gzip member', 'screen-files', frame((1, gzip.compress(raw) + b'x')), researcher, 400)
        post('reject duplicate catalog IDs', 'index', catalog + catalog.splitlines(keepends=True)[1], admin, 400)
        after = post('catalog still usable after rejected update', 'screen', raw, researcher, 200)
        check('generation unchanged after rejected update', generation, after['databaseGeneration'])
        check('evidence unchanged after rejected update', normal['evidence'], after['evidence'])
        lines = raw.splitlines(keepends=True)
        left = b''.join(lines[:3])
        right = lines[3]
        post('reject FASTQ record split across two files', 'screen-files', frame((0, left), (0, right)), researcher,
             400, category='regression')
        clients = []
        try:
            for i in range(4):
                s = socket.create_connection(('127.0.0.1', 18080), timeout=4)
                clients.append(s)
                s.sendall((
                                      'POST ' + prefix + 'screen HTTP/1.1\r\nHost: 127.0.0.1:18080\r\nContent-Type: application/octet-stream\r\nAuthorization: Bearer ' + researcher + '\r\nContent-Length: 10000\r\n\r\n@x\n').encode())
            time.sleep(2)
            post('one user hits principal quota', 'screen', raw, researcher, 429)
            post('different principal served during four stalled uploads', 'screen', raw, admin, 200)
        finally:
            for s in clients:
                s.close()
        for i in range(12):
            code, _, _ = req('POST', prefix + 'screen', raw, researcher)
            if code == 200:
                break
            time.sleep(.5)
        check('scan capacity returns after stalled clients close', 200, code)
        head, row = catalog.splitlines()
        parts = row.split(b'\t')
        ref = parts[1]

        def shared_catalog(n):
            return head + b'\n' + b''.join(
                b'variant_' + str(i).encode() + b'\t' + b'\t'.join(parts[1:]) + b'\n' for i in range(n))

        dense_reads = b''.join(
            b'@r' + str(i).encode() + b'\n' + ref + b'\n+\n' + b'I' * len(ref) + b'\n' for i in range(128))
        post('bounded 1000-target catalogue accepted', 'index', shared_catalog(1000), admin, 200)
        post('candidate budget rejects heavy batch', 'screen', dense_reads, researcher, 413)
        post('fanout 5000 target catalog rejected', 'index', shared_catalog(5000), admin, 413)
        post('publish healthy original catalog after overload', 'index', catalog, admin, 200)
        final = post('healthy scan after workload rejection', 'screen', raw, researcher, 200)
        check('healthy scan evidence retained', normal['evidence'], final['evidence'])
        post('invalid boolean with encoded newline',
             'screen?usePresence=' + quote('invalid\nAUDIT_LOG_MARKER_20261227'), raw, researcher, 400)
    finally:
        args.output.write_text(json.dumps(records, indent=2) + '\n', encoding='utf-8')
        print('Checks:', len(records), 'passed:', sum(r['passed'] for r in records))
        if any(not r['passed'] for r in records):
            raise SystemExit(1)


if __name__ == '__main__':
    main()
