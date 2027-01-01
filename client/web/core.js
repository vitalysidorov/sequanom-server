export const TABLE_FIELDS = ["recordType", "field", "value", "variantId", "refReads", "altReads", "ambiguousReads", "status"];
export const EVIDENCE_FIELDS = TABLE_FIELDS.slice(3);
export const MAX_FILES = 32;

export function spreadsheetText(value) {
  if (value === null) return "null";
  if (typeof value === "number") return value;
  if (typeof value !== "string") value = JSON.stringify(value);
  const dangerous = /^[\p{Cc}\p{Cf}]/u.test(value) || /^[=+\-@＝＋－＠]/u.test(value.trimStart());
  const text = value.replace(/[\p{Cc}\p{Cf}\u2028\u2029]/gu, c => "\\u" + c.codePointAt(0).toString(16).padStart(4, "0"));
  return (dangerous ? "'" : "") + text;
}
export function formatResult(result, format = "json") {
  if (!result || typeof result !== "object" || Array.isArray(result)) throw new Error("Invalid response");
  if (format === "json") return JSON.stringify(result, null, 2) + "\n";
  if (!["csv", "tsv"].includes(format)) throw new Error("Unsupported export format");
  const separator = format === "csv" ? "," : "\t";
  const quote = value => typeof value === "number" ? String(value) : '"' + String(value).replaceAll('"','""') + '"';
  const lines = [TABLE_FIELDS.map(quote).join(separator)];
  const append = cells => lines.push(cells.map(quote).join(separator));
  for (const [field, value] of Object.entries(result)) {
    if (field !== "evidence") append(["metadata", spreadsheetText(field), spreadsheetText(value), "", "", "", "", ""]);
  }
  const evidence = result.evidence ?? [];
  if (!Array.isArray(evidence)) throw new Error("Invalid evidence list");
  for (const item of evidence) {
    if (!item || typeof item !== "object" || Array.isArray(item)) throw new Error("Invalid evidence record");
    const extra = Object.fromEntries(Object.entries(item).filter(([field]) => !EVIDENCE_FIELDS.includes(field)));
    append(["evidence", "", Object.keys(extra).length ? spreadsheetText(extra) : "",
      ...EVIDENCE_FIELDS.map(field => Object.hasOwn(item, field) ? spreadsheetText(item[field]) : "")]);
  }
  return lines.join("\n") + "\n";
}

export function makeFileBody(files, maxBytes) {
  if (!files.length || files.length > MAX_FILES) throw new Error("Choose 1-32 FASTQ files.");
  if (!Number.isSafeInteger(maxBytes) || maxBytes < 1) throw new Error("Invalid input limit.");
  const parts = [new Uint8Array([83, 81, 70, 49])];
  let total = 5;
  for (const file of files) {
    if (!(file instanceof Blob) || typeof file.name !== "string" ||
        !/\.(?:fastq|fq)(?:\.gz)?$/i.test(file.name)) throw new Error("Only FASTQ or FASTQ.gz files are supported.");
    if (!Number.isSafeInteger(file.size) || file.size < 1) throw new Error("Empty or invalid input file.");
    total += 9 + file.size;
    if (!Number.isSafeInteger(total) || total > maxBytes) throw new Error("Encoded upload exceeds the server byte limit.");
    const header = new Uint8Array(9);
    header[0] = /\.gz$/i.test(file.name) ? 1 : 0;
    new DataView(header.buffer).setBigUint64(1, BigInt(file.size), false);
    parts.push(header, file);
  }
  parts.push(new Uint8Array([255]));
  return new Blob(parts, {type:"application/octet-stream"});
}

export const STATUS_LABELS = {
  ALT_EVIDENCE: "ALT evidence",
  BELOW_ALT_READ_THRESHOLD: "Below threshold",
  REF_EVIDENCE_ONLY: "REF only",
  AMBIGUOUS_EVIDENCE_ONLY: "Ambiguous only",
  NO_EVIDENCE: "No evidence"
};

const number = n => Number.isSafeInteger(n) && n >= 0 ? n : 0;
export function statusCounts(result) {
  const keys = Object.keys(STATUS_LABELS);
  const counts = Object.fromEntries(keys.map(key => [key, 0]));
  const evidence = Array.isArray(result.evidence) ? result.evidence : [];
  for (const item of evidence) {
    if (Object.hasOwn(counts, item.status) && item.status !== "NO_EVIDENCE") counts[item.status]++;
  }
  counts.NO_EVIDENCE = Math.max(0, number(result.indexedTargets) - evidence.length);
  return keys.map(key => ({ key, label: STATUS_LABELS[key], value: counts[key] }));
}
export function topAlleles(evidence, limit = 6) {
  return [...evidence].sort((a,b) =>
    number(b.altReads) - number(a.altReads) ||
    number(b.refReads) + number(b.ambiguousReads) - number(a.refReads) - number(a.ambiguousReads) ||
    String(a.variantId).localeCompare(String(b.variantId))).slice(0,limit).map(item => ({
      label: String(item.variantId), values: [number(item.refReads), number(item.altReads), number(item.ambiguousReads)]
    }));
}
export function filterEvidence(items, query = "", status = "") {
  const needle = query.trim().toLowerCase();
  return items.filter(item => (!status || item.status === status) &&
    (!needle || String(item.variantId).toLowerCase().includes(needle)));
}

export function decodeClaims(token) {
  const pieces = String(token).split(".");
  if (pieces.length !== 3) throw new Error("Invalid access token.");
  const text = pieces[1].replaceAll("-","+").replaceAll("_","/");
  const raw = atob(text.padEnd(Math.ceil(text.length/4)*4,"="));
  const decoded = new TextDecoder("utf-8",{fatal:true}).decode(Uint8Array.from(raw, c => c.charCodeAt(0)));
  const claims = JSON.parse(decoded);
  if (!claims || typeof claims !== "object") throw new Error("Invalid token claims.");
  return claims;
}
export function rolesOf(claims) {
  const roles = claims?.realm_access?.roles;
  return Array.isArray(roles) ? roles.filter(role => ["researcher","catalog-admin"].includes(role)) : [];
}
export function safeIssuer(value) {
  const uri = new URL(value);
  if (uri.username || uri.password || uri.search || uri.hash ||
      !(uri.protocol === "https:" || (uri.protocol === "http:" && ["localhost","127.0.0.1","[::1]"].includes(uri.hostname)))) {
    throw new Error("Keycloak issuer must use HTTPS outside loopback.");
  }
  return uri.href.replace(/\/$/,"");
}
export function pkceBytes(bytes) {
  return btoa(String.fromCharCode(...bytes)).replaceAll("+","-").replaceAll("/","_").replace(/=+$/g,"");
}
export async function makePkce(crypto) {
  const verifier = pkceBytes(crypto.getRandomValues(new Uint8Array(32)));
  const state = pkceBytes(crypto.getRandomValues(new Uint8Array(32)));
  const challenge = pkceBytes(new Uint8Array(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(verifier))));
  return {verifier, state, challenge};
}

