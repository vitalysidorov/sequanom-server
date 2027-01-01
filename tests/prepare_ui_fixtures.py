#!/usr/bin/env python3
import argparse
import gzip
import json
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from init_local_auth import generate, private_write

REF = "GATCTTCGGTAGTGCGCATCAACGCGGGACCGTGAGATCCTAATTGAACTGATGTCAGTGC"
ALT = REF[:30] + ("A" if REF[30] != "A" else "C") + REF[31:]
RC = ALT.translate(str.maketrans("ACGT", "TGCA"))[::-1]


def fq(items, final=True):
    text = "\n".join(f"@r{i}\n{s}\n+\n{'I' * len(s)}" for i, s in enumerate(items))
    return (text + ("\n" if final else "")).encode("ascii")


def main():
    parser = argparse.ArgumentParser(description='Create private local credentials/fixtures only for the isolated UI smoke test.')
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    if not out.is_relative_to(ROOT / "dist"):
        parser.error("Use a fresh private directory inside dist")
    generate(out, include_catalog_admin=True)
    realm_path = out / "sequanom-realm.json"
    realm = json.loads(realm_path.read_text(encoding="utf-8"))
    test_users = []
    for role in ("researcher", "catalog-admin"):
        username = "ui-" + role + "-test"
        password = secrets.token_urlsafe(32)
        realm["users"].append({"username": username, "enabled": True, "emailVerified": True,
                               "email": username + "@example.invalid", "firstName": "Test", "lastName": "User",
                               "realmRoles": [role],
                               "credentials": [{"type": "password", "value": password, "temporary": False}]})
        test_users.append({"role": role, "username": username, "password": password})
    realm_path.write_text(json.dumps(realm, indent=2) + "\n", encoding="utf-8")
    private_write(out / "test_users.json", json.dumps(test_users, indent=2) + "\n")
    (out / "catalog.tsv").write_text(
        "variant_id\tref_context\talt_context\tvariant_offset\nknown_variant\t" + REF + "\t" + ALT + "\t30\n",
        encoding="utf-8")
    (out / "reads_R1.fastq").write_bytes(fq([ALT, RC], final=False))
    (out / "reads_R2.fastq.gz").write_bytes(gzip.compress(fq([ALT, REF]), mtime=0))
    print("Private local UI fixtures created.")


if __name__ == "__main__":
    main()
