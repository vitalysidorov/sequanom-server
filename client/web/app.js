import {
    formatResult, makeFileBody, statusCounts, topAlleles, filterEvidence,
    STATUS_LABELS, decodeClaims, rolesOf, safeIssuer, makePkce
} from "./core.js";

const el = id => document.getElementById(id);
const fmt = new Intl.NumberFormat("en-US");
const PAGE = 25;
const PKCE_KEY = "sequanom.pkce.v1";
const redirectUri = location.origin + "/ui/";
const base = "/api/v1/variants/";
const state = {
    config: null, session: null, roles: [], fastq: [], tsv: null,
    scan: null, publication: null, page: 0, filtered: [], tab: "analysis",
    busy: {scan: false, catalog: false}, xhr: {scan: null, catalog: null}, job: {scan: null, catalog: null}
};

function setText(id, value) {
    el(id).textContent = String(value);
}

function show(id, visible) {
    el(id).hidden = !visible;
}

function msg(id, text = "") {
    setText(id, text);
    show(id, !!text);
}

function byteLabel(n) {
    if (n < 1024) return fmt.format(n) + " B";
    const units = ["KiB", "MiB", "GiB", "TiB"];
    let value = n / 1024, i = 0;
    while (value >= 1024 && i < units.length - 1) {
        value /= 1024;
        i++;
    }
    return value.toLocaleString("en-US", {maximumFractionDigits: 2}) + " " + units[i];
}

const numberLabel = n => Number.isFinite(n) ? fmt.format(n) : "-";
const timeLabel = ms => Number.isFinite(ms) ? (ms / 1000).toFixed(2) + " s" : "-";

function theme(value) {
    document.documentElement.dataset.theme = value;
    setText("theme", value === "dark" ? "Light" : "Dark");
    el("theme").setAttribute("aria-label", value === "dark" ? "Switch to light theme" : "Switch to dark theme");
    try {
        localStorage.setItem("sequanom.theme", value);
    } catch {
    }
}

let initialTheme = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
try {
    const saved = localStorage.getItem("sequanom.theme");
    if (["light", "dark"].includes(saved)) initialTheme = saved;
} catch {
}
theme(initialTheme);
el("theme").addEventListener("click", () => theme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));

function allowed(role) {
    if (!state.config) return false;
    return !state.config.authEnabled || state.roles.includes("catalog-admin") ||
        (role === "scan" && state.roles.includes("researcher"));
}

function activeTab(tab) {
    if (tab === "catalog" && !allowed("catalog")) tab = "analysis";
    state.tab = tab;
    for (const name of ["analysis", "catalog"]) {
        show(name, name === tab);
        const button = el("tab-" + name);
        button.classList.toggle("active", name === tab);
        if (name === tab) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
    }
}

function controls() {
    const running = state.busy.scan || state.busy.catalog;
    const hasCatalog = allowed("catalog");
    show("tab-catalog", hasCatalog);
    if (!hasCatalog && state.tab === "catalog") activeTab("analysis");
    el("run-analysis").disabled = !allowed("scan") || !state.fastq.length || running;
    el("clear-fastq").disabled = !state.fastq.length || state.busy.scan;
    el("fastq").disabled = state.busy.scan;
    el("tsv").disabled = state.busy.catalog;
    el("run-catalog").disabled = !hasCatalog || !state.tsv || !el("confirm-catalog").checked || running;
    el("clear-tsv").disabled = !state.tsv || state.busy.catalog;
    el("confirm-catalog").disabled = state.busy.catalog;
    show("cancel-analysis", state.busy.scan);
    show("cancel-catalog", state.busy.catalog);
    el("auth").disabled = !state.config || running;
    renderFiles("fastq");
    renderFiles("tsv");
}

function accountDisplay() {
    if (!state.config.authEnabled) {
        setText("identity", "Isolated benchmark");
        show("auth", false);
        msg("notice", "Authentication is disabled in this isolated benchmark configuration. Do not send sensitive data.");
    } else {
        show("auth", true);
        if (state.session) {
            const account = state.session.claims.preferred_username || state.session.claims.sub || "User";
            setText("identity", account + " · " + (allowed("catalog") ? "Catalog admin" : allowed("scan") ? "Researcher" : "No access role"));
            setText("auth", "Sign out");
            msg("notice", allowed("scan") ? "" : "Signed in, but this account has no SequAnom access role. Ask your Keycloak administrator.");
        } else {
            setText("identity", "Not signed in");
            setText("auth", "Sign in");
            msg("notice", "Sign in with your Keycloak account to run analysis.");
        }
    }
    controls();
}

async function tokenRequest(params) {
    const res = await fetch(safeIssuer(state.config.issuer) + "/protocol/openid-connect/token", {
        method: "POST", headers: {"Content-Type": "application/x-www-form-urlencoded"},
        body: new URLSearchParams({client_id: state.config.clientId, ...params}),
        cache: "no-store", credentials: "omit", redirect: "error"
    });
    if (!res.ok) throw new Error("Keycloak could not complete authentication (HTTP " + res.status + ").");
    const token = await res.json();
    if (typeof token.access_token !== "string" || String(token.token_type).toLowerCase() !== "bearer") throw new Error("Invalid token response.");
    const claims = decodeClaims(token.access_token);

    if (claims.iss !== safeIssuer(state.config.issuer) || claims.typ !== "Bearer" || typeof claims.sub !== "string" || !claims.sub || typeof claims.exp !== "number" ||
        claims.exp * 1000 <= Date.now()) throw new Error("Unexpected or expired access token.");
    state.session = {
        access: token.access_token,
        refresh: typeof token.refresh_token === "string" ? token.refresh_token : null,
        claims
    };
    state.roles = rolesOf(claims);
    accountDisplay();
    return state.session.access;
}

async function signIn() {
    if (!isSecureContext || !crypto.subtle) throw new Error("Use HTTPS or a trusted loopback origin for sign-in.");
    const uri = safeIssuer(state.config.issuer);
    const {verifier, state: nonce, challenge} = await makePkce(crypto);
    sessionStorage.setItem(PKCE_KEY, JSON.stringify({verifier, state: nonce, at: Date.now(), issuer: uri}));
    const auth = new URL(uri + "/protocol/openid-connect/auth");
    auth.search = new URLSearchParams({
        client_id: state.config.clientId, redirect_uri: redirectUri, response_type: "code",
        scope: "openid", state: nonce, code_challenge: challenge, code_challenge_method: "S256"
    }).toString();
    location.assign(auth.href);
}

function signOut() {
    state.session = null;
    state.roles = [];
    state.fastq = [];
    state.tsv = null;
    state.scan = null;
    state.publication = null;
    state.filtered = [];
    show("analysis-results", false);
    show("scan-summary", false);
    show("scan-empty", true);
    show("catalog-summary", false);
    show("catalog-empty", true);
    el("fastq").value = "";
    el("tsv").value = "";
    el("confirm-catalog").checked = false;
    try {
        sessionStorage.removeItem(PKCE_KEY);
    } catch {
    }
    accountDisplay();
    const logout = new URL(safeIssuer(state.config.issuer) + "/protocol/openid-connect/logout");
    logout.search = new URLSearchParams({
        client_id: state.config.clientId,
        post_logout_redirect_uri: redirectUri
    }).toString();
    location.assign(logout.href);
}

async function finishSignIn() {
    const params = new URLSearchParams(location.search);
    if (!params.has("code") && !params.has("error")) return;
    const raw = sessionStorage.getItem(PKCE_KEY);
    sessionStorage.removeItem(PKCE_KEY);
    history.replaceState(null, "", redirectUri);
    if (params.has("error")) throw new Error("Sign-in was not completed. Try again.");
    let pkce;
    try {
        pkce = JSON.parse(raw);
    } catch {
    }
    if (!pkce || pkce.state !== params.get("state") || pkce.issuer !== safeIssuer(state.config.issuer) ||
        !Number.isFinite(pkce.at) || Date.now() - pkce.at > 600000 || pkce.at > Date.now() ||
        typeof pkce.verifier !== "string") throw new Error("Sign-in state did not match. Try again.");
    await tokenRequest({
        grant_type: "authorization_code",
        code: params.get("code"),
        redirect_uri: redirectUri,
        code_verifier: pkce.verifier
    });
}

async function accessToken() {
    if (!state.config.authEnabled) return null;
    if (!state.session) throw new Error("Sign in first.");
    if (state.session.claims.exp * 1000 > Date.now() + 60000) return state.session.access;
    try {
        if (!state.session.refresh) throw new Error("Sign in again.");
        return await tokenRequest({grant_type: "refresh_token", refresh_token: state.session.refresh});
    } catch {
        state.session = null;
        state.roles = [];
        accountDisplay();
        throw new Error("Your session expired. Sign in again.");
    }
}

function renderFiles(kind) {
    const list = el(kind + "-list");
    const files = kind === "fastq" ? state.fastq : state.tsv ? [state.tsv] : [];
    const busy = kind === "fastq" ? state.busy.scan : state.busy.catalog;
    list.replaceChildren();
    files.forEach((file, index) => {
        const row = document.createElement("li"), name = document.createElement("span"),
            size = document.createElement("span"), remove = document.createElement("button");
        name.className = "filename";
        name.textContent = file.name;
        size.className = "filesize";
        size.textContent = byteLabel(file.size);
        remove.type = "button";
        remove.textContent = "×";
        remove.setAttribute("aria-label", "Remove " + file.name);
        remove.disabled = busy;
        remove.addEventListener("click", () => {
            if (kind === "fastq") state.fastq.splice(index, 1);
            else {
                state.tsv = null;
                el("confirm-catalog").checked = false;
            }
            el(kind).value = "";
            controls();
        });
        row.append(name, size, remove);
        list.append(row);
    });
}

function setFiles(kind, chosen) {
    const files = Array.from(chosen);
    if (!files.length) return;
    if (kind === "fastq" && !state.busy.scan) {
        try {
            const next = [...state.fastq, ...files];
            makeFileBody(next, state.config?.limits?.scanBytes ?? 2147483648);
            state.fastq = next;
            msg("scan-error");
        } catch (e) {
            msg("scan-error", e.message);
        }
    } else if (kind === "tsv" && !state.busy.catalog) {
        const file = files[0];
        if (files.length !== 1 || !/\.tsv$/i.test(file.name) || !file.size) msg("catalog-error", "Choose one non-empty TSV file.");
        else if (file.size > (state.config?.limits?.catalogBytes ?? 268435456)) msg("catalog-error", "TSV exceeds the server byte limit.");
        else {
            state.tsv = file;
            el("confirm-catalog").checked = false;
            msg("catalog-error");
        }
    }
    el(kind).value = "";
    controls();
}

for (const kind of ["fastq", "tsv"]) {
    const input = el(kind), drop = el(kind + "-drop");
    input.addEventListener("change", () => setFiles(kind, input.files));
    input.addEventListener("focus", () => drop.classList.add("keyboard-focus"));
    input.addEventListener("blur", () => drop.classList.remove("keyboard-focus"));
    for (const event of ["dragover", "dragenter"]) drop.addEventListener(event, e => {
        e.preventDefault();
        drop.classList.add("drag");
    });
    drop.addEventListener("dragleave", () => drop.classList.remove("drag"));
    drop.addEventListener("drop", e => {
        e.preventDefault();
        drop.classList.remove("drag");
        setFiles(kind, e.dataTransfer.files);
    });
}
el("clear-fastq").addEventListener("click", () => {
    state.fastq = [];
    el("fastq").value = "";
    msg("scan-error");
    controls();
});
el("clear-tsv").addEventListener("click", () => {
    state.tsv = null;
    el("tsv").value = "";
    el("confirm-catalog").checked = false;
    msg("catalog-error");
    controls();
});
el("confirm-catalog").addEventListener("change", controls);
el("tab-analysis").addEventListener("click", () => activeTab("analysis"));
el("tab-catalog").addEventListener("click", () => activeTab("catalog"));
el("auth").addEventListener("click", async () => {
    try {
        if (state.session) signOut(); else await signIn();
    } catch (e) {
        msg("notice", e.message);
    }
});

const httpErrors = {
    400: "Invalid input format.",
    401: "Authentication required or expired.",
    403: "This account is not permitted to perform the operation.",
    409: "Catalog publication conflict or version unavailable. Verify the current version before retrying.",
    413: "Input exceeds a configured server quota.",
    429: "Server is busy. Retry later.",
    503: "Service temporarily unavailable.",
    504: "Request timed out. Verify the outcome before retrying."
};

function send(kind, path, body, token) {
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        state.xhr[kind] = xhr;
        xhr.open("POST", base + path, true);
        xhr.setRequestHeader("Content-Type", "application/octet-stream");
        if (token) xhr.setRequestHeader("Authorization", "Bearer " + token);
        xhr.responseType = "json";
        xhr.upload.onprogress = event => {
            if (event.lengthComputable && event.total > 0) {
                el(kind + "-bar").value = event.loaded / event.total;
                setText(kind + "-state", "Uploading " + Math.floor(event.loaded / event.total * 100) + "% · " + byteLabel(event.loaded));
            }
        };
        xhr.upload.onload = () => {
            el(kind + "-bar").removeAttribute("value");
            setText(kind + "-state", kind === "scan" ? "Analyzing reads…" : "Building and publishing catalog…");
        };
        xhr.onload = () => {
            const answer = xhr.response;
            if (xhr.status === 200 && answer && typeof answer === "object") resolve(answer);
            else {
                const detail = typeof answer?.message === "string" ? answer.message.slice(0, 400) : "";
                if (xhr.status === 401) {
                    state.session = null;
                    state.roles = [];
                    accountDisplay();
                }
                reject(new Error((httpErrors[xhr.status] ?? "Request failed (HTTP " + xhr.status + ").") + (detail ? " " + detail : "")));
            }
        };
        xhr.onerror = () => reject(new Error("Connection interrupted. Verify the outcome before retrying."));
        xhr.onabort = () => reject(new Error(kind === "catalog" ? "Upload cancelled. Verify whether the catalog was published." : "Analysis request cancelled."));
        xhr.send(body);
    });
}

async function run(kind) {
    if (state.busy.scan || state.busy.catalog || !allowed(kind)) return;
    let body, bytes;
    try {
        if (kind === "scan") {
            body = makeFileBody(state.fastq, state.config.limits.scanBytes);
            bytes = state.fastq.reduce((n, f) => n + f.size, 0);
        } else {
            if (!state.tsv || !el("confirm-catalog").checked) return;
            body = state.tsv.slice(0, state.tsv.size, "application/octet-stream");
            bytes = state.tsv.size;
        }
    } catch (e) {
        msg(kind + "-error", e.message);
        return;
    }
    const job = Symbol(kind);
    state.job[kind] = job;
    state.busy[kind] = true;
    msg(kind + "-error");
    show(kind + "-progress", true);
    el(kind + "-bar").removeAttribute("value");
    setText(kind + "-state", "Preparing authorization…");
    controls();
    try {
        const token = await accessToken();
        if (!allowed(kind)) throw new Error("The access role is no longer available.");
        if (state.job[kind] !== job) return;
        const began = performance.now();
        const result = await send(kind, kind === "scan" ? "screen-files" : "index", body, token);
        const complete = {...result, clientWallSeconds: (performance.now() - began) / 1000, inputFileBytes: bytes};
        if (kind === "scan") showScan(complete);
        else showCatalog(complete);
        el(kind + "-bar").value = 1;
        setText(kind + "-state", "Completed");
    } catch (e) {
        if (state.job[kind] === job) {
            msg(kind + "-error", e.message);
            show(kind + "-progress", false);
        }
    } finally {
        if (state.job[kind] === job) {
            state.job[kind] = null;
            state.busy[kind] = false;
            state.xhr[kind] = null;
            controls();
        }
    }
}

el("run-analysis").addEventListener("click", () => run("scan"));
el("run-catalog").addEventListener("click", () => run("catalog"));
el("cancel-analysis").addEventListener("click", () => {
    if (state.xhr.scan) state.xhr.scan.abort(); else {
        state.job.scan = null;
        state.busy.scan = false;
        show("scan-progress", false);
        controls();
    }
});
el("cancel-catalog").addEventListener("click", () => {
    if (state.xhr.catalog) state.xhr.catalog.abort(); else {
        state.job.catalog = null;
        state.busy.catalog = false;
        show("catalog-progress", false);
        controls();
    }
});

const SVG = "http://www.w3.org/2000/svg";

function sv(tag, attrs = {}, text) {
    const node = document.createElementNS(SVG, tag);
    Object.entries(attrs).forEach(([name, value]) => node.setAttribute(name, String(value)));
    if (text !== undefined) node.textContent = text;
    return node;
}

function niceMax(max) {
    if (max <= 4) return Math.max(1, max);
    const power = 10 ** Math.floor(Math.log10(max / 4));
    return Math.ceil(max / (Math.max(1, Math.ceil(max / (4 * power))) * power)) * (Math.max(1, Math.ceil(max / (4 * power))) * power);
}

function bars(target, groups, names, accessible) {
    const host = el(target);
    host.replaceChildren();
    if (!groups.length) {
        const p = document.createElement("p");
        p.className = "muted";
        p.textContent = "No reported evidence.";
        host.append(p);
        return;
    }
    const width = 530, height = 270, left = 62, right = 14, top = 15, bottom = 203;
    const svg = sv("svg", {viewBox: "0 0 " + width + " " + height, role: "img", "aria-label": accessible});
    const m = niceMax(Math.max(0, ...groups.flatMap(g => g.values)));
    const y = v => bottom - (Math.max(0, v) / m) * (bottom - top);
    const ticks = Math.min(4, m);
    for (let i = 0; i <= ticks; i++) {
        const value = Math.round(m * i / ticks), yy = y(value);
        svg.append(sv("line", {x1: left, y1: yy, x2: width - right, y2: yy, class: "grid"}));
        svg.append(sv("text", {x: left - 8, y: yy + 4, "text-anchor": "end"}, numberLabel(value)));
    }
    svg.append(sv("line", {x1: left, y1: top, x2: left, y2: bottom, class: "axis"}));
    const span = (width - right - left) / groups.length;
    groups.forEach((group, i) => {
        const x = left + span * (i + .5), n = group.values.length, bw = Math.min(31, (span - 12) / (n + 0.5));
        group.values.forEach((value, j) => {
            const xx = x + (j - (n - 1) / 2) * (bw + 3) - bw / 2;
            if (value > 0) {
                const rect = sv("rect", {
                    x: xx,
                    y: y(value),
                    height: bottom - y(value),
                    width: bw,
                    class: "bar bar-" + j
                });
                rect.append(sv("title", {}, group.label + (names.length ? " · " + names[j] : "") + ": " + numberLabel(value)));
                svg.append(rect);
            }
            if (n === 1) svg.append(sv("text", {
                x: xx + bw / 2,
                y: Math.max(top + 10, y(value) - 5),
                class: "value",
                "text-anchor": "middle"
            }, numberLabel(value)));
        });
        const label = group.label.length > 13 ? group.label.slice(0, 12) + "…" : group.label;
        const txt = sv("text", {x, y: bottom + 18, "text-anchor": "middle"}, label);
        txt.append(sv("title", {}, group.label));
        svg.append(txt);
    });
    if (names.length) {
        const legendX = left + (width - left - right - names.length * 117) / 2;
        names.forEach((name, i) => {
            const xx = legendX + i * 117;
            svg.append(sv("rect", {x: xx, y: height - 27, width: 15, height: 11, class: "bar bar-" + i}));
            svg.append(sv("text", {x: xx + 20, y: height - 17}, name));
        });
    }
    host.append(svg);
}

function showScan(result) {
    if (!Array.isArray(result.evidence) || !Number.isFinite(result.readsProcessed)) throw new Error("Unexpected scan response.");
    state.scan = result;
    state.page = 0;
    show("scan-empty", false);
    show("scan-summary", true);
    show("analysis-results", true);
    setText("overview-heading", "Last successful run");
    setText("metric-reads", numberLabel(result.readsProcessed));
    setText("metric-eligible", numberLabel(result.eligibleReads));
    const distribution = statusCounts(result);
    setText("metric-alt", numberLabel(distribution[0].value));
    setText("metric-time", timeLabel(result.scanMs));
    setText("metric-generation", "v" + result.databaseGeneration + " · " + result.databaseSlot);
    setText("metric-targets", numberLabel(result.indexedTargets));
    setText("metric-threshold", "Q" + result.minBasePhred + " · ALT ≥ " + result.minAltReads);
    bars("status-chart", distribution.map(group => ({
        label: group.label,
        values: [group.value]
    })), [], "Hollow columns showing catalog targets by evidence status");
    bars("allele-chart", topAlleles(result.evidence), ["REF", "ALT", "Ambiguous"], "Hollow grouped columns showing allele support for top six variants");
    el("variant-search").value = "";
    el("status-filter").value = "";
    applyFilters();
}

function applyFilters() {
    if (!state.scan) return;
    state.page = 0;
    state.filtered = filterEvidence(state.scan.evidence, el("variant-search").value, el("status-filter").value);
    renderTable();
}

function cell(value) {
    const node = document.createElement("td");
    node.textContent = String(value);
    return node;
}

function renderTable() {
    const body = el("evidence-body");
    body.replaceChildren();
    const start = state.page * PAGE, rows = state.filtered.slice(start, start + PAGE);
    if (!rows.length) {
        const row = document.createElement("tr"), td = cell("No matching evidence rows.");
        td.colSpan = 5;
        row.append(td);
        body.append(row);
    }
    for (const item of rows) {
        const row = document.createElement("tr");
        row.append(cell(item.variantId), cell(numberLabel(item.refReads)), cell(numberLabel(item.altReads)), cell(numberLabel(item.ambiguousReads)));
        const td = document.createElement("td"), badge = document.createElement("span");
        badge.className = "status" + (item.status === "ALT_EVIDENCE" ? " alt" : "");
        badge.textContent = STATUS_LABELS[item.status] ?? String(item.status);
        td.append(badge);
        row.append(td);
        body.append(row);
    }
    setText("table-count", (rows.length ? numberLabel(start + 1) + "-" + numberLabel(start + rows.length) : "0") + " of " + numberLabel(state.filtered.length) + " rows · " + numberLabel(state.scan.evidence.length) + " total");
    el("page-prev").disabled = state.page === 0;
    el("page-next").disabled = start + PAGE >= state.filtered.length;
}

el("variant-search").addEventListener("input", applyFilters);
el("status-filter").addEventListener("change", applyFilters);
el("page-prev").addEventListener("click", () => {
    if (state.page > 0) {
        state.page--;
        renderTable();
    }
});
el("page-next").addEventListener("click", () => {
    if ((state.page + 1) * PAGE < state.filtered.length) {
        state.page++;
        renderTable();
    }
});

function showCatalog(result) {
    if (!Number.isFinite(result.targets) || !Number.isFinite(result.databaseGeneration)) throw new Error("Unexpected catalog response.");
    state.publication = result;
    show("catalog-empty", false);
    show("catalog-summary", true);
    el("confirm-catalog").checked = false;
    setText("catalog-targets", numberLabel(result.targets));
    setText("catalog-time", timeLabel(result.buildMs));
    setText("catalog-generation", "v" + result.databaseGeneration);
    setText("catalog-slot", result.databaseSlot);
    const body = el("catalog-body");
    body.replaceChildren();
    for (const [key, value] of Object.entries(result)) {
        const row = document.createElement("tr");
        row.append(cell(key), cell(typeof value === "string" ? value : JSON.stringify(value)));
        body.append(row);
    }
}

function download(result, format, kind) {
    if (!result) return;
    const types = {csv: "text/csv", tsv: "text/tab-separated-values", json: "application/json"};
    const file = new Blob([formatResult(result, format)], {type: types[format] + ";charset=utf-8"});
    const url = URL.createObjectURL(file), link = document.createElement("a");
    link.href = url;
    link.download = "sequanom-" + kind + "-v" + Number(result.databaseGeneration) + "." + format;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
}

el("export-scan").addEventListener("click", () => {
    try {
        download(state.scan, el("scan-export-format").value, "analysis");
    } catch (e) {
        msg("scan-error", e.message);
    }
});
el("export-catalog").addEventListener("click", () => {
    try {
        download(state.publication, el("catalog-export-format").value, "publication");
    } catch (e) {
        msg("catalog-error", e.message);
    }
});

async function init() {
    try {
        if (!isSecureContext) throw new Error("Open SequAnom via HTTPS or loopback.");
        const response = await fetch("/ui/config.json", {
            cache: "no-store",
            credentials: "same-origin",
            redirect: "error"
        });
        if (!response.ok) throw new Error("Cannot load deployment configuration.");
        const config = await response.json();
        if (typeof config.authEnabled !== "boolean" || !config.limits || typeof config.clientId !== "string") throw new Error("Invalid deployment configuration.");
        if (config.authEnabled) safeIssuer(config.issuer);
        state.config = config;
        setText("scan-limit", "Up to 32 files · " + byteLabel(config.limits.scanBytes) + " encoded and expanded byte limit · " + numberLabel(config.limits.reads) + " reads");
        setText("catalog-limit", byteLabel(config.limits.catalogBytes) + " · " + numberLabel(config.limits.targets) + " targets");
        accountDisplay();
        if (config.authEnabled) await finishSignIn();
    } catch (e) {
        msg("notice", e.message);
        if (!state.config) setText("identity", "Unavailable");
        controls();
    }
}

init();

