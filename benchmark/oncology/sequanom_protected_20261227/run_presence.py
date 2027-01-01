import argparse
import json
import pathlib
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "client"))
from sequanom import request

p = argparse.ArgumentParser()
p.add_argument("--inputs", type=pathlib.Path, required=True)
p.add_argument("--out", type=pathlib.Path, required=True)
p.add_argument("--url", default="http://127.0.0.1:18083")
a = p.parse_args()
a.out.mkdir(parents=True, exist_ok=False)


def write(name, x):
    (a.out / name).write_text(json.dumps(x, indent=2) + "\n")


b, t = request(a.url, "/api/v1/variants/index", [a.inputs / "synthetic_targets.tsv"])
write("build.json", dict(b, clientWallSeconds=t))
truth = json.loads((a.inputs / "synthetic_truth.json").read_text())
rows = []
baseline = {}

for sample, n in (("synthetic_2000", 2000), ("synthetic_10000", 10000)):
    for enabled in (True, False):
        for repeat in range(1, 4):
            r, w = request(a.url, "/api/v1/variants/screen" + ("" if enabled else "?usePresence=false"),
                           [a.inputs / f"{sample}.fastq"])
            assert r["readsProcessed"] == n and r["bucketPrecheckEnabled"] == enabled
            ev = {v["variantId"]: (v["refReads"], v["altReads"], v["ambiguousReads"]) for v in r["evidence"]}
            calls = {v["variantId"] for v in r["evidence"] if v["status"] == "ALT_EVIDENCE"}
            tp = sum(v == 1 and i in calls for i, v in truth.items())
            fp = sum(v == 0 and i in calls for i, v in truth.items())
            fn = sum(v == 1 and i not in calls for i, v in truth.items())
            tn = sum(v == 0 and i not in calls for i, v in truth.items())
            assert (tp, fp, fn, tn) == (8, 0, 0, 12) and ev == baseline.setdefault(sample, ev)
            row = dict(sample=sample, reads=n, repeat=repeat, presenceEnabled=enabled, wallSeconds=w,
                       serverScanMs=r["scanMs"], redisBucketLookups=r["redisBucketLookups"], tp=tp, fp=fp, fn=fn, tn=tn)
            rows.append(row)
            write(f"raw_{sample}_{enabled}_{repeat}.json", r)
            write("runs.json", rows)
            print(row, flush=True)
summary = []

for sample, n in (("synthetic_2000", 2000), ("synthetic_10000", 10000)):
    for enabled in (True, False):
        g = [r for r in rows if r["sample"] == sample and r["presenceEnabled"] == enabled]
        med = statistics.median(r["wallSeconds"] for r in g)
        summary.append(dict(sample=sample, reads=n, presenceEnabled=enabled, repeats=len(g), medianWallSeconds=med,
                            readsPerSecond=n / med,
                            medianRedisLookups=statistics.median(r["redisBucketLookups"] for r in g),
                            allWallSeconds=[r["wallSeconds"] for r in g]))

write("summary.json", summary)
