import test from "node:test";
import assert from "node:assert/strict";
import {createHash, webcrypto} from "node:crypto";
import {
    formatResult, makeFileBody, spreadsheetText, statusCounts, topAlleles, filterEvidence,
    rolesOf, safeIssuer, makePkce
} from "../client/web/core.js";

const result = {
    databaseSlot: "blue", databaseGeneration: 2, indexedTargets: 5, readsProcessed: 7,
    evidence: [{variantId: "v1", refReads: 2, altReads: 3, ambiguousReads: 0, status: "ALT_EVIDENCE"},
        {variantId: "=cmd()", refReads: 1, altReads: 0, ambiguousReads: 0, status: "REF_EVIDENCE_ONLY"},
        {variantId: "v3", refReads: 0, altReads: 1, ambiguousReads: 1, status: "BELOW_ALT_READ_THRESHOLD"}]
};
const rawFile = (name, body) => Object.assign(new Blob([body]), {name});
test("framing matches SQF1 and uses flags plus 64 bit lengths", async () => {
    const body = makeFileBody([rawFile("a.fastq", "abc"), rawFile("b.fastq.gz", new Uint8Array([0x1f, 0x8b]))], 100);
    const bytes = new Uint8Array(await body.arrayBuffer());
    assert.deepEqual([...bytes.slice(0, 4)], [83, 81, 70, 49]);
    assert.equal(bytes[4], 0);
    assert.equal(new DataView(bytes.buffer).getBigUint64(5), 3n);
    assert.deepEqual([...bytes.slice(13, 16)], [97, 98, 99]);
    assert.equal(bytes[16], 1);
    assert.equal(new DataView(bytes.buffer).getBigUint64(17), 2n);
    assert.deepEqual([...bytes.slice(25)], [31, 139, 255]);
    assert.equal(body.type, "application/octet-stream");
});
test("invalid files and oversized payload are rejected", () => {
    assert.throws(() => makeFileBody([], 100), /1-32/);
    assert.throws(() => makeFileBody([rawFile("a.txt", "abc")], 100), /FASTQ/);
    assert.throws(() => makeFileBody([rawFile("a.fastq", "")], 100), /Empty/);
    assert.throws(() => makeFileBody([rawFile("a.fastq", "abc")], 16), /limit/);
    assert.throws(() => makeFileBody(Array.from({length: 33}, () => rawFile("a.fq", "a")), 1000), /1-32/);
});
test("JSON exact and CSV/TSV complete plus inert cells", () => {
    assert.deepEqual(JSON.parse(formatResult(result, "json")), result);
    for (const kind of ["csv", "tsv"]) {
        const text = formatResult(result, kind);
        const lines = text.trimEnd().split("\n");
        assert.equal(lines.length, 8);
        assert.ok(lines[0].includes('"recordType"'));
        assert.ok(lines.some(line => line.includes('"databaseGeneration"')));
        assert.ok(lines.some(line => line.includes("'=cmd()")));
        assert.ok(lines.some(line => line.includes('"v1"')));
    }
    assert.equal(spreadsheetText("   +123"), "'   +123");
    assert.equal(spreadsheetText("\t@evil"), "'\\u0009@evil");
    assert.equal(spreadsheetText(3), 3);
    assert.equal(formatResult({targets: 5}, "csv").trimEnd().split("\n").length, 2);
});
test("chart and table preserve evidence distinction", () => {
    assert.deepEqual(statusCounts(result).map(x => x.value), [1, 1, 1, 0, 2]);
    assert.deepEqual(topAlleles(result.evidence)[0], {label: "v1", values: [2, 3, 0]});
    assert.equal(filterEvidence(result.evidence, " V3 ", "BELOW_ALT_READ_THRESHOLD").length, 1);
    assert.equal(filterEvidence(result.evidence, "v1", "REF_EVIDENCE_ONLY").length, 0);
});
test("PKCE S256 and roles/no insecure remote issuer", async () => {
    const flow = await makePkce(webcrypto);
    assert.match(flow.verifier, /^[A-Za-z0-9_-]{43}$/);
    assert.match(flow.state, /^[A-Za-z0-9_-]{43}$/);
    assert.equal(flow.challenge, createHash("sha256").update(flow.verifier).digest("base64url"));
    assert.deepEqual(rolesOf({realm_access: {roles: ["researcher", "other", "catalog-admin"]}}), ["researcher", "catalog-admin"]);
    assert.throws(() => safeIssuer("http://server.example/realms/sequanom"), /HTTPS/);
    assert.equal(safeIssuer("http://127.0.0.1:18090/realms/sequanom/"), "http://127.0.0.1:18090/realms/sequanom");
});

