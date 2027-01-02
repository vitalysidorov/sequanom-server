# Benchmark reproduction tools

[Русский](README.ru.md) | [Latest results](oncology/sequanom_protected_20261227/README.md)

Version's 27 December 2026 speed and accuracy campaign is retained. The independent reference-check scripts, original inputs and raw measurement records are preserved. Run on a dedicated Linux/WSL host with Python 3, Docker Compose v2 and available dependencies. See [data preparation](../data/README.md). Use fresh output directories and an unused project name. If the pinned inputs already exist, verify them rather than overwrite them.

The retained 100,000-target SNV and mixed catalogs each contain five unlabeled SNVs whose signatures also occur in the opposite context. The stricter SNV validator rejects these catalogs. To reproduce the archived inputs and measurements unchanged, use the v1.0.0 source tag in an isolated environment. For new experiments, exclude indistinguishable targets, record the resulting catalog size and checksum, and report new measurements. The original measurements and checksums remain unchanged.

```bash
B=benchmark/oncology/sequanom_protected_20261227
S=dist/benchmark-inputs
I=data/reproduced/indel-inputs-20261227
P=data/reproduced/indel-panel-20261227
python3 data/prepare.py
python3 data/prepare.py --verify-only
python3 "$B/generate.py" --out "$S"
python3 "$B/run_real_mixed.py" prepare --inputs "$I"
python3 "$B/run_real_mixed.py" oracle --inputs "$I"
python3 "$B/run_indel_panel.py" prepare --mixed-inputs "$I" --inputs "$P"
python3 "$B/run_indel_panel.py" oracle --mixed-inputs "$I" --inputs "$P"
docker compose build app redis-gene
bash "$B/run_stack.sh" fresh-name "$S" dist/protected-new
# Optional: after stopping the isolated application, use the pinned MutScan environment.
conda create -p "$PWD/data/sources/tools/mutscan-env" --file data/fixtures/mutscan-conda-explicit.txt
bash "$B/run_mutscan.sh" "$PWD/data/sources/tools/mutscan-env/bin/mutscan" "$S" dist/mutscan-new
```

The runner uses loopback only, creates disposable identities under ignored dist, checks role separation, runs synthetic, Bloom on/off, both SNV replicates, mixed catalogs and the independent INDEL panel, and stops its own stack. Do not run against a real catalog. Compare original input and measurement checksums; do not overwrite archived results.
