#!/usr/bin/env python3
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
VERSION = "v1.0.0"
PREFIX = "sequanom-server-" + VERSION
TOP = ("LICENSE README.md README.ru.md CHANGELOG.md CITATION.cff CONTRIBUTING.md "
       "SECURITY.md THIRD_PARTY_NOTICES.md Dockerfile compose.yaml "
       "compose.laptop-tuned.yaml compose.benchmark.yaml auth/realm-template.json auth/redis-deny.acl docker/redis/Dockerfile mvnw mvnw.cmd .gitignore .gitattributes "
       ".dockerignore").split()
DIRS = {
    "backend/src": {".java", ".yaml", ".yml", ".properties"},
    "client": {".py", ".md", ".txt"},
    "client/web": {".html", ".css", ".js"},
    "scripts": {".py", ".sh"},
    "tests": {".py", ".mjs"},
    "k8s": {".yaml", ".yml", ".md", ".sh"},
    ".github": {".yaml", ".yml", ".md"},
    "third_party_notices": {".txt", ".md"},
    "auth/themes": {".properties", ".css", ".js"},
}
DENY = {".git", "__pycache__", ".env", ".venv", "target", "third_party", "build", "results"}


def collect():
    chosen = {ROOT / n for n in TOP}
    chosen |= set((ROOT / "docs").glob("*.md")) | set((ROOT / "docs").glob("*.json"))
    chosen |= set(ROOT.glob("*.ru.md"))
    chosen |= {ROOT / n for n in ("backend/pom.xml", ".mvn/wrapper/maven-wrapper.properties")}
    for name, ext in DIRS.items():
        for p in (ROOT / name).rglob("*"):
            if p.is_file() and p.suffix.lower() in ext:
                chosen.add(p)
    data = ROOT / "data"
    chosen |= set(data.glob("*.py")) | set(data.glob("*.md")) | set(data.glob("*.json")) | set(
        data.glob("*.txt")) | set(data.glob("*.sha256"))
    for p in (data / "fixtures").rglob("*"):
        if p.is_file() and p.suffix.lower() in {".json", ".txt", ".xml", ".tsv", ".csv", ".md"}:
            chosen.add(p)
    bench = ROOT / "benchmark"
    for p in bench.rglob("*"):
        if p.is_file() and p.stat().st_size <= 2 * 1024 * 1024 and (
                p.suffix.lower() in {".py", ".sh", ".md", ".yaml", ".yml", ".json", ".csv", ".txt", ".xml", ".log",
                                     ".tsv", ".sha256"} or p.name == "Dockerfile.test"):
            chosen.add(p)
    for p in sorted(chosen):
        rel = p.relative_to(ROOT)
        if not p.is_file() or p.is_symlink() or not p.resolve().is_relative_to(ROOT):
            raise RuntimeError(f"Missing or unsafe source: {rel}")
        if DENY.intersection(rel.parts):
            raise RuntimeError(f"Unsafe allowlisted file: {rel}")
        if p.stat().st_size > 2 * 1024 * 1024:
            raise RuntimeError(f"Unexpectedly large source: {rel}")
        if rel.as_posix() == "auth/realm-template.json":
            realm = json.loads(p.read_text(encoding="utf-8"))
            if realm.get("users") or any(
                    c.get("secret") or not c.get("publicClient") for c in realm.get("clients", [])):
                raise RuntimeError("Refusing to include generated Keycloak credentials")
        if rel.parts[0] == "k8s" and p.suffix.lower() in {".yaml", ".yml"}:
            import re
            if re.search(r"(?m)^\s*kind:\s*Secret\s*$", p.read_text(encoding="utf-8-sig")):
                raise RuntimeError("Refusing to include a Kubernetes Secret manifest")
        if p.name == "secret.yaml":
            import re
            values = re.findall(r"redis-gene-password:\s*[\x22\x27]?([^\x22\x27\s]+)", p.read_text())
            if sorted(values) != ["GENE_PASSWORD_HERE"]:
                raise RuntimeError("Refusing to include non-placeholder Kubernetes secret")
        yield p, rel.as_posix()


def main():
    p = argparse.ArgumentParser(description='Build a deterministic, local source-only release archive, by explicit allowlist.')
    p.add_argument("--out", type=Path, default=ROOT / "dist" / (PREFIX + "-source.zip"))
    a = p.parse_args()
    entries = [(rel, path.read_bytes()) for path, rel in collect()]
    manifest = {"version": VERSION, "internalMavenVersion": "1.0.0",
                "contents": {rel: hashlib.sha256(body).hexdigest() for rel, body in entries}}
    entries.append(("RELEASE_MANIFEST.json", (json.dumps(manifest, indent=2) + "\n").encode()))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(a.out, "x", compression=ZIP_DEFLATED) as z:
        for rel, body in entries:
            info = ZipInfo(PREFIX + "/" + rel, (2026, 12, 31, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.external_attr = (0o755 if rel.endswith(".sh") or rel == "mvnw" else 0o644) << 16
            z.writestr(info, body)
    with ZipFile(a.out) as z:
        assert z.testzip() is None
        for rel, digest in manifest["contents"].items():
            assert hashlib.sha256(z.read(PREFIX + "/" + rel)).hexdigest() == digest
    print(f"{a.out}: {len(entries)} files, SHA-256 {hashlib.sha256(a.out.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main()
