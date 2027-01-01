#!/usr/bin/env python3
from gzip_input import gzip_input
import csv, gzip, pathlib, json, hashlib, heapq, collections, sys

old = pathlib.Path(sys.argv[1])
d = pathlib.Path(sys.argv[2])
fields = ['variant_id', 'ref_context', 'alt_context', 'variant_offset']
chroms = ['chr17', 'chr19', 'chr22']
limits = dict(zip(chroms, [33325, 33325, 33324]))
medium = dict(zip(chroms, [3325, 3325, 3324]))
small = dict(zip(chroms, [325, 325, 324]))
with (d / 'targets.tsv').open() as f:
    panel = list(csv.DictReader(f, delimiter='\t'))
assert len(panel) == 26
seen = set(x['variant_id'] for x in panel)

stats = {c: collections.Counter() for c in chroms}


def load_ref(path):
    with gzip_input(path, 'rt') as f:
        return ''.join(x.strip() for x in f if not x.startswith('>')).upper()


refseq = {c: load_ref(old / (c + '.fa.gz')) for c in chroms}
heaps = {c: [] for c in chroms}
vcf = old / 'clinvar_20261208.vcf.gz'
header = []
with gzip_input(vcf, 'rt') as f:
    for line in f:
        if line.startswith('#'):
            header.append(line)
            continue
        cols = line.split('\t', 5)
        c = 'chr' + cols[0].removeprefix('chr')
        if c not in refseq:
            continue
        p = int(cols[1])
        ref, alt = cols[3:5]
        st = stats[c]
        st['vcf_rows'] += 1
        if len(ref) != 1 or len(alt) != 1 or ref not in 'ACGT' or alt not in 'ACGT' or ref == alt:
            st['not_biallelic_snv'] += 1
            continue
        ident = f'{c}:{p}:{ref}>{alt}'
        if ident in seen:
            st['duplicate_identity'] += 1
            continue
        ctx = refseq[c][p - 31:p + 30]
        if len(ctx) != 61 or ctx[30] != ref or set(ctx) - set('ACGT'):
            st['invalid_context_or_ref'] += 1
            continue
        seen.add(ident)
        st['eligible'] += 1
        rank = int.from_bytes(hashlib.sha256(('lsh-validation-v1:' + ident).encode()).digest(), 'big')
        row = (ident, ctx, ctx[:30] + alt + ctx[31:], 30, cols[2])
        h = heaps[c]
        if len(h) < limits[c]:
            heapq.heappush(h, (-rank, row))
        elif -rank > h[0][0]:
            heapq.heapreplace(h, (-rank, row))
assert len(seen) >= 100000
(d / 'clinvar_header.txt').write_text(''.join(header))
rows = {c: [r for _, r in sorted(h, key=lambda a: -a[0])] for c, h in heaps.items()}
for size, cap in [(1000, small), (10000, medium), (100000, limits)]:
    selected = [r for c in chroms for r in rows[c][:cap[c]]]
    assert len(selected) == size - 26, (size, len(selected))
    with (d / f'catalog_{size}.tsv').open('w', newline='') as f:
        w = csv.writer(f, delimiter='\t', lineterminator='\n')
        w.writerow(fields)
        w.writerows([[r[k] for k in fields] for r in panel])
        w.writerows([r[:4] for r in selected])
    with (d / f'catalog_{size}_provenance.tsv').open('w', newline='') as f:
        w = csv.writer(f, delimiter='\t', lineterminator='\n')
        w.writerow(['variant_id', 'source', 'source_id', 'truth_status'])
        w.writerows([(r['variant_id'], 'SEQC2 orthogonal panel', r['variant_id'], 'labeled') for r in panel])
        w.writerows([(r[0], 'ClinVar 20261208', r[4], 'unlabeled') for r in selected])
    print('catalog', size, 'panel 26; unlabeled', len(selected), flush=True)
(d / 'catalog_selection.json').write_text(json.dumps({'source': 'ClinVar archived 20261208 GRCh38',
                                                      'rule': 'biallelic SNV ACGT, single substitution, checked REF and centered 61 nt ACGT context; exclude panel/duplicate IDs; SHA256 rank of lsh-validation-v1:<variant_id> within each chromosome',
                                                      'counts': stats, '1000': small, '10000': medium},
                                                     indent=2) + '\n')
(d / 'catalog_selection_100000.json').write_text(json.dumps({'source': 'ClinVar archived 20261208 GRCh38',
                                                             'rule': 'biallelic SNV ACGT, single substitution, checked REF and centered 61 nt ACGT context; exclude panel/duplicate IDs; SHA256 rank of lsh-validation-v1:<variant_id> within each chromosome',
                                                             'counts': stats, '100000': limits}, indent=2) + '\n')


def read_catalog(n):
    with (d / f'catalog_{n}.tsv').open() as f:
        a = list(csv.DictReader(f, delimiter='\t'))
    assert len(a) == n and len({r['variant_id'] for r in a}) == n
    return {r['variant_id']: r for r in a}


large = read_catalog(100000)
ten = read_catalog(10000)
one = read_catalog(1000)
assert all(large[k] == v for k, v in ten.items())
assert all(ten[k] == v for k, v in one.items())
assert all(large[x['variant_id']] == x for x in panel)
print('Exact nested IDs and contexts: 26 panel < 1000 < 10000 < 100000 verified', flush=True)
