#!/usr/bin/env python3
from gzip_input import gzip_input
import csv, gzip, pathlib, sys

sources = pathlib.Path(sys.argv[1])
d = pathlib.Path(sys.argv[2])
d.mkdir(parents=True, exist_ok=True)
chroms = ('chr17', 'chr19', 'chr22')


def vcf_truth():
    with gzip_input(sources / 'truth.vcf.gz', 'rt') as f:
        return {(c[0], int(c[1]), c[3], c[4]) for l in f if not l.startswith('#') for c in [l.rstrip().split('\t')]}


truth = vcf_truth()
out = []
with (sources / 'orthogonal_SNV.tsv').open() as f:
    rows = list(csv.DictReader(f, delimiter='\t'))
for chrom in chroms:
    with gzip_input(sources / f'{chrom}.fa.gz', 'rt') as f:
        next(f)
        seq = ''.join(s.strip() for s in f).upper()
    for r in rows:
        if r['CHROM'] != chrom or r['VALIDATED'] not in ('YES', 'NO'):
            continue
        pos = int(r['POS'])
        ref = r['REF']
        alt = r['ALT']
        if len(ref) != 1 or len(alt) != 1:
            continue

        tdp, ndp = int(r['TumorDP']), int(r['NormalDP'])
        tvdp, nvdp = int(r['TumorVDP']), int(r['NormalVDP'])
        if min(tdp, ndp) < 100 or nvdp / ndp > 0.005:
            continue
        key = (chrom, pos, ref, alt)
        if r['VALIDATED'] == 'YES':
            if key not in truth:
                continue
            if tvdp / tdp < 0.1:
                continue
            label = 1
        else:
            if key in truth or tvdp / tdp > 0.005:
                continue
            label = 0
        refctx = seq[pos - 31:pos + 30]
        if len(refctx) != 61 or refctx[30] != ref or set(refctx) - set('ACGT'):
            continue
        altctx = refctx[:30] + alt + refctx[31:]
        ident = f'{chrom}:{pos}:{ref}>{alt}'
        out.append(dict(variant_id=ident, ref_context=refctx, alt_context=altctx, variant_offset=30,
                        tumor=label, normal=0, validation=r['VALIDATED'], source_tumor_alt=tvdp, source_tumor_dp=tdp,
                        source_normal_alt=nvdp, source_normal_dp=ndp, truth_v1_2_1=int(key in truth)))
for name, keys in [('targets.tsv', ['variant_id', 'ref_context', 'alt_context', 'variant_offset']),
                   ('truth.tsv', ['variant_id', 'tumor', 'normal', 'validation', 'source_tumor_alt', 'source_tumor_dp',
                                  'source_normal_alt', 'source_normal_dp', 'truth_v1_2_1'])]:
    with (d / name).open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction='ignore', delimiter='\t', lineterminator='\n')
        w.writeheader()
        w.writerows(out)
print('panel:', len(out), 'tumor positive:', sum(r['tumor'] for r in out), 'tumor negative:',
      sum(not r['tumor'] for r in out))
