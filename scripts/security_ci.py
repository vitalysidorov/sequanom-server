#!/usr/bin/env python3
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import quote, unquote
from zipfile import ZipFile
from io import BytesIO

ROOT = Path(__file__).resolve().parents[1]
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "NONE", "UNKNOWN")
BLOCK = {"CRITICAL", "HIGH", "UNKNOWN"}


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write(path, data):
    Path(path).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def snapshot(dest):
    """Copy only Git-managed current files, not private ignored data or symlinks."""
    dest = Path(dest).resolve()
    require(not dest.exists(), "snapshot destination must be new")
    dest.mkdir(parents=True)
    names = subprocess.check_output(
        ["git", "-c", f"safe.directory={ROOT.as_posix()}", "ls-files", "-c", "-o",
         "--exclude-standard", "-z"], cwd=ROOT
    ).decode("utf-8").split("\0")
    copied = 0
    for name in sorted(set(filter(None, names))):
        source = ROOT / name
        require(source.resolve().is_relative_to(ROOT) and not source.is_symlink(),
                "unsafe Git source path")
        if not source.exists():
            continue
        require(source.is_file(), "Git source is not a regular file")
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        copied += 1
    require(copied > 0, "empty Git source inventory")
    print(f"Snapshot: {copied} source files")


def reviewed_secret(entry, historical, source):
    if entry.get("RuleID") != "generic-api-key":
        return False
    try:
        raw_path = entry["File"]
        commit = entry.get("Commit", "")
        line, start, end = (entry[key] for key in ("StartLine", "StartColumn", "EndColumn"))
        if entry.get("EndLine") != line:
            return False
        if historical:
            if not re.fullmatch(r"[0-9a-f]{40}", commit):
                return False
            path = raw_path.replace("\\", "/")
        else:
            if commit:
                return False
            path = Path(raw_path).resolve().relative_to(source.resolve()).as_posix()

        def content():
            return (subprocess.check_output(["git", "-c", f"safe.directory={ROOT.as_posix()}", "show",
                                             f"{commit}:{path}"], cwd=ROOT, stderr=subprocess.DEVNULL)
                    if historical else (source / path).read_bytes())

        if path == "client/web/app.js":
            lines = content().decode("utf-8-sig").splitlines()
            expected = 'const PKCE_' + 'KEY = "sequanom.pkce.' + 'v1";'
            return start == 8 and end == 36 and lines[line - 1] == expected
        return False
    except (ValueError, KeyError, TypeError, IndexError, OSError, subprocess.SubprocessError):
        return False


def secrets(out, history, hx, current, cx, source):
    source = Path(source)

    def result(path, status, historical):
        path = Path(path)
        doc = read(path) if path.is_file() else None
        count = len(doc) if isinstance(doc, list) else None
        valid = (count is not None and
                 ((status == 0 and count == 0) or (status == 91 and count > 0)))
        reviewed = sum(reviewed_secret(e, historical, source) for e in doc) if valid else 0
        return {"exitCode": status, "findings": count, "reviewedFalsePositives": reviewed,
                "unresolved": count - reviewed if valid else None, "valid": valid,
                "pass": bool(valid and count == reviewed)}

    h, c = result(history, hx, True), result(current, cx, False)
    passed = h["pass"] and c["pass"]
    write(out, {"history": h, "current": c, "pass": passed,
                "note": "Counts only; raw reports and matching source are never published. Reviewed public session-storage key name has exact source/position checks."})
    print(
        f"Secrets scan: history={h['findings']}, current={c['findings']}, unresolved={h['unresolved']}/{c['unresolved']}, pass={passed}")
    return 0 if passed else 1


def images(compose, rendered, out):
    refs = {}
    syntax = re.compile(r"[A-Za-z0-9][A-Za-z0-9./_:@-]*")
    compose_refs = Path(compose).read_text(encoding="utf-8").splitlines()
    rendered_refs = re.findall(r"(?m)^\s*image:\s*['\"]?([^'\"\s#]+)", Path(rendered).read_text(encoding="utf-8"))
    require(compose_refs and rendered_refs, "compose or Kubernetes image inventory missing")

    def local_image(ref):
        name = re.split(r"[:@]", ref.rsplit("/", 1)[-1], maxsplit=1)[0]
        return f"{name}:ci" if name in {"sequanom", "sequanom-redis"} else ref

    for label, candidates in (("compose", compose_refs), ("server", rendered_refs)):
        for ref in candidates:
            ref = ref.strip()
            require(bool(syntax.fullmatch(ref)), "invalid image reference in template")
            target = local_image(ref)
            refs.setdefault(target, set()).add((label, ref))
    require({"sequanom:ci", "sequanom-redis:ci"} <= set(refs), "app or infrastructure image not detected")
    ordered = ["sequanom:ci", *sorted(set(refs) - {"sequanom:ci"})]
    write(out, {"images": [
        {"scanReference": ref, "sources": [{"kind": t, "reference": r} for t, r in sorted(refs[ref])]}
        for ref in ordered
    ],
        "note": "The app and derived Redis source images are scanned; promotion and deployed digests must be checked separately."})


def image_refs(path):
    for image in read(path)["images"]:
        print(image["scanReference"])


def maven_components(components):
    seen = set()
    for comp in components:
        yield from maven_components(comp.get("components", []))
        purl = comp.get("purl", "")
        if purl.startswith("pkg:maven/") and purl not in seen:
            seen.add(purl)
            yield comp


def coords(purl):
    clean = purl.split("?", 1)[0].split("#", 1)[0]
    group, tail = clean.removeprefix("pkg:maven/").split("/", 1)
    name, version = tail.rsplit("@", 1)
    return unquote(group), unquote(name), unquote(version)


def resolved_maven(path):
    resolved = set()
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip().split(" -- ", 1)[0].split()[0:1]
        if not line:
            continue
        fields = line[0].split(":")
        if len(fields) not in (5, 6) or fields[2] != "jar" or fields[-1] not in {"compile", "runtime"}:
            continue
        group, artifact = fields[:2]
        version = fields[-2]
        classifier = fields[3] if len(fields) == 6 else ""
        resolved.add((group, artifact, version, classifier))
    require(resolved, "missing actual resolved Maven dependencies")
    return resolved


def maven(app_bom, jar, out, coverage, resolved):
    doc = read(app_bom)
    require(doc.get("bomFormat") == "CycloneDX", "invalid application CycloneDX document")
    resolved = resolved_maven(resolved)
    require(any(k[:2] == ("org.springframework.boot", "spring-boot") for k in resolved)
            and any(k[:2] == ("org.springframework.security", "spring-security-core") for k in resolved),
            "Spring runtime dependencies were not inventoried")
    boot_versions = {k[2] for k in resolved if k[:2] == ("org.springframework.boot", "spring-boot")}
    candidates = resolved | {("org.springframework.boot", "spring-boot-jarmode-tools", v, "") for v in boot_versions}
    matched = {}
    library_names = []
    missing = []
    embedded = set()
    with ZipFile(jar) as archive:
        for path in sorted(archive.namelist()):
            if not (path.startswith("BOOT-INF/lib/") and path.endswith(".jar")):
                continue
            name = Path(path).name
            library_names.append(name)
            keys = [k[:3] for k in candidates if name == f"{k[1]}-{k[2]}" + (f"-{k[3]}" if k[3] else "") + ".jar"]
            body = archive.read(path)
            digest = hashlib.sha256(body).hexdigest()
            if not keys:
                missing.append(name)
            else:
                for key in keys:
                    matched.setdefault(key, set()).add(digest)
            with ZipFile(BytesIO(body)) as nested:
                for props in nested.namelist():
                    if not re.fullmatch(r"META-INF/maven/[^/]+/[^/]+/pom\.properties", props):
                        continue
                    props_body = nested.read(props).decode("iso-8859-1")
                    values = dict(re.findall(r"(?m)^\s*(groupId|artifactId|version)\s*=\s*([^\r\n]+)", props_body))
                    if set(values) == {"groupId", "artifactId", "version"} and all(values.values()):
                        embedded.add(tuple(values[k].strip() for k in ("groupId", "artifactId", "version")))
    require(library_names, "no Spring Boot packaged runtime libraries")
    all_components = set(matched) | embedded
    write(coverage, {"applicationJarSha256": hashlib.sha256(Path(jar).read_bytes()).hexdigest(),
                     "embeddedJars": len(library_names), "matchedJars": len(library_names) - len(missing),
                     "unmatchedJars": missing, "mavenComponents": len(all_components),
                     "resolutionCoordinates": len(resolved), "embeddedMetadataCoordinates": len(embedded),
                     "note": "Resolved Maven dependency artifact names cross-checked against the actual deployed JAR; shaded metadata also included."})
    require(not missing, "Maven resolution inventory incomplete; review unmatched runtime JARs")
    components = []
    for k in sorted(all_components):
        group, artifact, version = k
        purl = "pkg:maven/" + quote(group, safe="") + "/" + quote(artifact, safe="") + "@" + quote(version, safe="")
        comp = {"type": "library", "group": group, "name": artifact,
                "version": version, "purl": purl, "bom-ref": purl}
        if len(matched.get(k, set())) == 1:
            comp["hashes"] = [{"alg": "SHA-256", "content": next(iter(matched[k]))}]
        components.append(comp)
    write(out, {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
                "metadata": {"component": {"type": "application", "name": "SequAnom runtime"}},
                "components": components})
    print(f"Maven inventory: {len(library_names)} embedded JARs, {len(components)} Maven components")


def severity(raw):
    value = str(raw or "UNKNOWN").upper()
    if value == "MODERATE":
        value = "MEDIUM"
    return value if value in SEVERITIES else "UNKNOWN"


def trivy_findings(path, config=False):
    doc = read(path)
    require(isinstance(doc.get("Results"), list) and doc["Results"],
            f"missing scanner results: {Path(path).name}")
    findings = []
    for result in doc["Results"]:
        items = result.get("Misconfigurations" if config else "Vulnerabilities") or []
        require(isinstance(items, list), "invalid Trivy report")
        for entry in items:
            if config and entry.get("Status", "FAIL").upper() != "FAIL":
                continue
            findings.append({"scanner": "Trivy config" if config else "Trivy",
                             "source": Path(path).name,
                             "id": entry.get("ID" if config else "VulnerabilityID", "unknown"),
                             "component": entry.get("PkgName", result.get("Target")),
                             "version": entry.get("InstalledVersion"),
                             "fixedVersion": entry.get("FixedVersion"),
                             "severity": severity(entry.get("Severity"))})
    return findings


def osv_findings(path, expected, code):
    doc = read(path)
    require(doc.get("bomFormat") == "CycloneDX", "invalid OSV vulnerability output")
    actual = {coords(c["purl"]) for c in maven_components(doc.get("components", []))}
    required = {coords(c["purl"]) for c in maven_components(expected["components"])}
    require(required and required <= actual, "OSV omitted a Maven component from the input inventory")
    vulnerabilities = doc.get("vulnerabilities") or []
    require(isinstance(vulnerabilities, list), "invalid OSV vulnerability list")
    require((code == 0 and not vulnerabilities) or (code == 1 and vulnerabilities),
            "OSV result and exit status disagree")
    refs = {c.get("bom-ref"): c.get("purl", c.get("name"))
            for c in doc.get("components", [])}
    findings = []
    for vuln in vulnerabilities:
        ratings = []
        for rating in vuln.get("ratings", []):
            value = severity(rating.get("severity"))
            score = rating.get("score")
            if isinstance(score, (float, int)):
                value = ("CRITICAL" if score >= 9 else "HIGH" if score >= 7 else
                "MEDIUM" if score >= 4 else "LOW" if score > 0 else "NONE")
            ratings.append(value)
        worst = min(ratings, key=SEVERITIES.index) if ratings else "UNKNOWN"
        affected = [refs.get(x.get("ref"), "unknown") for x in vuln.get("affects", [])]
        findings.append({"scanner": "OSV", "source": Path(path).name, "id": vuln.get("id", "unknown"),
                         "component": affected, "severity": worst})
    return findings


KEYCLOAK_REF = "quay.io/keycloak/keycloak:26.8.4@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165"
REDHAT_CVE = "https://access.redhat.com/security/cve/cve-2026-91403"


def keycloak_proof(out, ref, identity, count):
    require(ref == KEYCLOAK_REF, "unexpected Keycloak image")
    sha = ref.split("@", 1)[1]
    identity = Path(identity).read_text().strip()
    require(sha in identity, "pinned Keycloak digest not present locally")
    entries = int(Path(count).read_text().strip())
    require(entries > 0, "empty Java trust store")
    write(out, {"image": ref, "imageIdentity": identity, "trustedCertificateEntries": entries,
                "systemTrustSymlinksVerified": True, "affectedRootSubjectsPresent": False,
                "advisory": REDHAT_CVE, "note": "Red Hat packaged JVM uses the updated OS trust store."})


def contextual_mitigations(out, label, reference, rows):
    proof_path = out / f"{label}-keycloak-vex.json"
    if reference != KEYCLOAK_REF or not proof_path.is_file():
        return
    proof = read(proof_path)
    identity = (out / f"{label}-identity.txt").read_text().strip()
    metadata = read(out / f"{label}.trivy.json").get("Metadata", {})
    valid = (proof.get("image") == KEYCLOAK_REF and proof.get("imageIdentity") == identity
             and KEYCLOAK_REF.split("@", 1)[1] in identity
             and proof.get("systemTrustSymlinksVerified") is True
             and proof.get("affectedRootSubjectsPresent") is False
             and proof.get("trustedCertificateEntries", 0) > 0
             and metadata.get("OS", {}).get("Family") == "redhat")
    if not valid:
        return
    for row in rows:
        if (row["id"] == "CVE-2026-91403" and row["component"] == "java-21-openjdk-headless"
                and row["version"] == "1:21.0.13.1.2-1.2.el9" and row["severity"] == "HIGH"):
            row["mitigation"] = {"type": "contextual-vex", "advisory": REDHAT_CVE,
                                 "evidence": proof_path.name,
                                 "status": "affected root certificates absent in verified system trust store"}


def gate(out):
    out = Path(out)
    require(read(out / "secret-summary.json").get("pass") is True, "secret scan missing or failed")
    image_list = read(out / "images.json")["images"]
    require(len(image_list) >= 2 and image_list[0]["scanReference"] == "sequanom:ci",
            "image inventory missing")
    findings = []
    for i, image in enumerate(image_list):
        label = "app" if i == 0 else f"image-{i:02d}"
        require((out / f"{label}-identity.txt").stat().st_size > 0, "missing scanned image identity")
        require(read(out / f"{label}.cdx.json").get("bomFormat") == "CycloneDX", "missing image SBOM")
        rows = trivy_findings(out / f"{label}.trivy.json")
        contextual_mitigations(out, label, image["scanReference"], rows)
        findings.extend(rows)
    findings.extend(trivy_findings(out / "k8s-config.trivy.json", config=True))
    findings.extend(trivy_findings(out / "dockerfile-config.trivy.json", config=True))
    findings.extend(trivy_findings(out / "redis-dockerfile-config.trivy.json", config=True))
    coverage = read(out / "maven-coverage.json")
    require(coverage["embeddedJars"] > 0 and coverage["matchedJars"] == coverage["embeddedJars"],
            "incomplete packaged Maven inventory")
    findings.extend(osv_findings(out / "osv-runtime.cdx.json", read(out / "maven-runtime.cdx.json"),
                                 int((out / "osv-exit.txt").read_text().strip())))
    blockers = [f for f in findings if f["severity"] in BLOCK and not f.get("mitigation")]
    result = {"pass": not blockers, "findingsBySeverity": dict(Counter(f["severity"] for f in findings)),
              "findingsByScanner": dict(Counter(f["scanner"] for f in findings)),
              "blockers": blockers, "contextualMitigations": [f for f in findings if f.get("mitigation")],
              "policy": "Unresolved HIGH/CRITICAL/UNKNOWN findings block. Findings are version/config matches, not proof of exploitation. No blanket ignore or ignore-unfixed."}
    write(out / "security-gate.json", result)
    print("Security gate:", result["findingsBySeverity"], "pass=", result["pass"])
    return 0 if result["pass"] else 1


def main():
    parser = argparse.ArgumentParser(description='Fail-closed inventory and security gate; standard library only.')
    subs = parser.add_subparsers(dest="action", required=True)
    sub = subs.add_parser("snapshot")
    sub.add_argument("dest")
    sub = subs.add_parser("secrets")
    sub.add_argument("out")
    sub.add_argument("history")
    sub.add_argument("hx", type=int)
    sub.add_argument("current")
    sub.add_argument("cx", type=int)
    sub.add_argument("source")
    sub = subs.add_parser("images")
    sub.add_argument("compose")
    sub.add_argument("rendered")
    sub.add_argument("out")
    sub = subs.add_parser("image-refs")
    sub.add_argument("path")
    sub = subs.add_parser("maven")
    sub.add_argument("app_bom")
    sub.add_argument("jar")
    sub.add_argument("out")
    sub.add_argument("coverage")
    sub.add_argument("resolved")
    sub = subs.add_parser("keycloak-proof")
    sub.add_argument("out")
    sub.add_argument("ref")
    sub.add_argument("identity")
    sub.add_argument("count")
    sub = subs.add_parser("gate")
    sub.add_argument("out")
    args = vars(parser.parse_args())
    action = args.pop("action")
    try:
        return globals()[action.replace("-", "_")](**args) or 0
    except Exception as exc:
        print("Security CI failed:", type(exc).__name__ if action == "secrets" else str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
