import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {existsSync, readFileSync, writeFileSync, mkdirSync, readdirSync} from "node:fs";
import path from "node:path";
import {setTimeout as delay} from "node:timers/promises";

const [chrome, dirRaw, reportRaw] = process.argv.slice(2);
if (!chrome || !dirRaw || !reportRaw) throw Error("usage: node tests/ui_browser_smoke.mjs CHROME PRIVATE_TEST_DIR REPORT_JSON");
const dir = path.resolve(dirRaw), report = path.resolve(reportRaw);
if (!existsSync(path.join(dir, "test_users.json"))) throw Error("Use generated private fixtures.");
const users = JSON.parse(readFileSync(path.join(dir, "test_users.json"), "utf8"));
const profile = path.join(dir, "headless-profile"), downloads = path.join(dir, "downloads");
if (existsSync(profile) || existsSync(downloads)) throw Error("Choose a fresh isolated fixture directory.");
mkdirSync(downloads);
const base = "http://127.0.0.1:18080/ui/";
const browser = spawn(chrome, ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        "--remote-debugging-port=0", "--user-data-dir=" + profile, "--window-size=1440,1000", "about:blank"],
    {windowsHide: true, stdio: "ignore"});
const checks = [];
let ws, sessionId = 0;
const pending = new Map();
const tokenResponses = new Set();

function checkpoint(name, info = {}) {
    checks.push({name, pass: true, ...info});
    writeFileSync(report, JSON.stringify(checks, null, 2) + "\n");
    console.log("PASS", name);
}

async function waitFor(fn, label, ms = 90000) {
    const deadline = Date.now() + ms;
    while (Date.now() < deadline) {
        try {
            const value = await fn();
            if (value) return value;
        } catch {
        }
        await delay(250);
    }
    throw Error("Timed out: " + label);
}

function command(method, params = {}) {
    const id = ++sessionId;
    return new Promise((resolve, reject) => {
        pending.set(id, {resolve, reject});
        ws.send(JSON.stringify({id, method, params}));
    });
}

async function evaluate(expression) {
    const response = await command("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
    if (response.exceptionDetails) throw Error("Browser evaluation failed");
    return response.result?.value;
}

async function check(expression, label, ms = 90000) {
    return waitFor(() => evaluate(expression), label, ms);
}

async function click(id) {
    assert.equal(await evaluate("document.getElementById(" + JSON.stringify(id) + ").click(); true"), true);
}

async function inputFiles(id, files) {
    const document = await command("DOM.getDocument");
    const input = await command("DOM.querySelector", {nodeId: document.root.nodeId, selector: "#" + id});
    await command("DOM.setFileInputFiles", {nodeId: input.nodeId, files});
}

async function navigate(url) {
    await command("Page.navigate", {url});
}

async function startLogin(role) {
    await click("auth");
    await check("!!document.querySelector('#username') && !!document.querySelector('#password')", "Keycloak login form");
    const user = users.find(u => u.role === role);
    assert.ok(user);
    await evaluate("document.querySelector('#username').value=" + JSON.stringify(user.username) + "; document.querySelector('#password').value=" + JSON.stringify(user.password) + "; true");
    await evaluate("document.querySelector('#kc-login').click(); true");
    await check("location.origin === 'http://127.0.0.1:18080' && document.getElementById('auth')?.textContent === 'Sign out'", "PKCE exchange and return");
}

async function setSelect(id, value) {
    await evaluate("document.getElementById(" + JSON.stringify(id) + ").value=" + JSON.stringify(value) + ";true");
}

async function download(kind, ext) {
    await setSelect(kind === "analysis" ? "scan-export-format" : "catalog-export-format", ext);
    await click(kind === "analysis" ? "export-scan" : "export-catalog");
    return waitFor(() => {
        const file = readdirSync(downloads).find(f => f.startsWith("sequanom-" + kind + "-") && f.endsWith("." + ext));
        return file && readFileSync(path.join(downloads, file), "utf8");
    }, kind + " " + ext + " download", 30000);
}

async function screenshot(file, width = 1440, height = 1000, full = true) {
    await command("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor: 1, mobile: width < 600});
    await delay(300);
    const metrics = await command("Page.getLayoutMetrics");
    const size = metrics.cssContentSize;
    const shot = await command("Page.captureScreenshot", {
        format: "png", captureBeyondViewport: full,
        clip: {x: 0, y: 0, width, height: full ? Math.ceil(size.height) : height, scale: 1}
    });
    writeFileSync(path.join(dir, file), Buffer.from(shot.data, "base64"));
}

try {
    const portFile = path.join(profile, "DevToolsActivePort");
    await waitFor(() => existsSync(portFile), "headless browser start", 25000);
    const port = Number(readFileSync(portFile, "utf8").split(/\r?\n/)[0]);
    const targets = await (await fetch("http://127.0.0.1:" + port + "/json/list")).json();
    const target = targets.find(t => t.type === "page");
    ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
        ws.addEventListener("open", resolve, {once: true});
        ws.addEventListener("error", reject, {once: true});
    });
    ws.addEventListener("message", event => {
        const data = JSON.parse(event.data);
        if (data.method === "Network.responseReceived") {
            const response = data.params.response;
            if (response.url.endsWith("/protocol/openid-connect/token") && response.status === 200) tokenResponses.add(data.params.requestId);
            if (response.url.includes("/api/v1/variants/") && response.status >= 400) {
                const header = Object.entries(response.headers).find(([name]) => name.toLowerCase() === "www-authenticate");
                console.log("API status", response.status, header?.[1] ?? "");
            }
        }
        if (data.method === "Network.loadingFinished" && tokenResponses.delete(data.params.requestId)) {
            command("Network.getResponseBody", {requestId: data.params.requestId}).then(({body, base64Encoded}) => {
                const token = JSON.parse(base64Encoded ? Buffer.from(body, "base64").toString("utf8") : body).access_token;
                const claims = JSON.parse(Buffer.from(token.split(".")[1], "base64url").toString("utf8"));
                console.log("Token claims (sanitized):", JSON.stringify({
                    issuer: claims.iss,
                    audience: claims.aud,
                    subjectPresent: !!claims.sub,
                    type: claims.typ,
                    roles: claims.realm_access?.roles?.filter(r => ["researcher", "catalog-admin"].includes(r))
                }));
            }).catch(() => {
            });
        }
        const item = pending.get(data.id);
        if (item) {
            pending.delete(data.id);
            if (data.error) item.reject(Error(data.error.message)); else item.resolve(data.result);
        }
    });
    await command("Page.enable");
    await command("Runtime.enable");
    await command("DOM.enable");
    await command("Network.enable");
    await command("Browser.setDownloadBehavior", {behavior: "allow", downloadPath: downloads});
    await command("Emulation.setDeviceMetricsOverride", {
        width: 1440,
        height: 1000,
        deviceScaleFactor: 1,
        mobile: false
    });
    await navigate(base);
    await check("document.getElementById('identity')?.textContent === 'Not signed in' && !document.getElementById('auth').disabled", "UI loads anonymously");
    assert.equal(await evaluate("document.getElementById('run-analysis').disabled"), true);
    assert.equal(await evaluate("document.getElementById('tab-catalog').hidden"), true);
    checkpoint("Unauthenticated UI has no operation permissions");
    await startLogin("catalog-admin");
    await check("!document.getElementById('tab-catalog').hidden", "admin catalog tab");
    checkpoint("Interactive Keycloak Authorization Code + PKCE admin login");
    await click("tab-catalog");
    await inputFiles("tsv", [path.join(dir, "catalog.tsv")]);
    await check("document.getElementById('tsv-list').children.length===1", "catalog file");
    assert.equal(await evaluate("document.getElementById('run-catalog').disabled"), true);
    await click("confirm-catalog");
    await click("run-catalog");
    await check("!document.getElementById('catalog-summary').hidden || !document.getElementById('catalog-error').hidden", "catalog published");
    assert.equal(await evaluate("document.getElementById('catalog-error').hidden"), true, await evaluate("document.getElementById('catalog-error').textContent"));
    assert.equal(await evaluate("document.getElementById('catalog-targets').textContent"), "1");
    const published = JSON.parse(await download("publication", "json"));
    assert.equal(published.targets, 1);
    for (const format of ["csv", "tsv"]) {
        const table = await download("publication", format);
        assert.ok(table.includes("databaseGeneration") && table.includes("metadata"));
    }
    checkpoint("Admin publication, JSON/CSV/TSV downloads", {
        targets: published.targets,
        generation: published.databaseGeneration
    });
    if (await evaluate("document.documentElement.dataset.theme") !== "light") await click("theme");
    await screenshot("catalog-light.png");
    await click("tab-analysis");
    await inputFiles("fastq", [path.join(dir, "reads_R1.fastq"), path.join(dir, "reads_R2.fastq.gz")]);
    await check("document.getElementById('fastq-list').children.length===2 && !document.getElementById('run-analysis').disabled", "both files selected");
    await click("run-analysis");
    await check("!document.getElementById('analysis-results').hidden", "analysis completed");
    const answer = JSON.parse(await download("analysis", "json"));
    assert.equal(answer.databaseGeneration, published.databaseGeneration);
    assert.equal(answer.readsProcessed, 4);
    assert.deepEqual(answer.evidence.map(e => [e.variantId, e.refReads, e.altReads, e.ambiguousReads]), [["known_variant", 1, 3, 0]]);
    checkpoint("Browser mixed raw/gzip FASTQ streaming, exact counts", {reads: 4, ref: 1, alt: 3, ambiguous: 0});
    for (const format of ["csv", "tsv"]) {
        const table = await download("analysis", format);
        assert.ok(table.includes("known_variant") && table.includes("ALT_EVIDENCE") && table.includes("databaseGeneration"));
    }
    checkpoint("Analysis downloads full JSON, CSV and TSV");
    assert.equal(await evaluate("document.querySelectorAll('.chart svg rect.bar').length>0 && [...document.querySelectorAll('.chart svg rect.bar')].every(x=>getComputedStyle(x).fill==='none')"), true);
    await evaluate("document.getElementById('variant-search').value='missing'; document.getElementById('variant-search').dispatchEvent(new Event('input',{bubbles:true}));true");
    assert.match(await evaluate("document.getElementById('evidence-body').textContent"), /No matching/);
    await evaluate("document.getElementById('variant-search').value='known'; document.getElementById('variant-search').dispatchEvent(new Event('input',{bubbles:true}));true");
    assert.match(await evaluate("document.getElementById('evidence-body').textContent"), /known_variant/);
    checkpoint("Outlined bar charts and variant table search");
    if (await evaluate("document.documentElement.dataset.theme") !== "light") await click("theme");
    await screenshot("analysis-light.png");
    await click("theme");
    assert.equal(await evaluate("document.documentElement.dataset.theme"), "dark");
    assert.equal(await evaluate("[...document.querySelectorAll('.chart svg rect.bar')].every(x=>getComputedStyle(x).fill==='none')"), true);
    await screenshot("analysis-dark.png");
    await screenshot("analysis-mobile.png", 390, 844, true);
    assert.equal(await evaluate("document.documentElement.scrollWidth <= window.innerWidth+2"), true);
    checkpoint("Light/dark and responsive mobile viewport");
    await command("Emulation.setDeviceMetricsOverride", {
        width: 1440,
        height: 1000,
        deviceScaleFactor: 1,
        mobile: false
    });
    await click("auth");
    await waitFor(async () => {
        const done = await evaluate("location.origin === 'http://127.0.0.1:18080' && document.getElementById('auth')?.textContent === 'Sign in'");
        if (done) return true;
        await evaluate("(()=>{const b=document.querySelector('#kc-logout'); if(b)b.click(); return true;})()").catch(() => {
        });
        return false;
    }, "sign-out returned to UI", 45000);
    checkpoint("Logout clears result and session");
    await command("Network.clearBrowserCookies");
    await navigate(base);
    await check("document.getElementById('identity')?.textContent === 'Not signed in' && !document.getElementById('auth').disabled", "fresh login screen");
    await startLogin("researcher");
    assert.equal(await evaluate("document.getElementById('tab-catalog').hidden"), true);
    await inputFiles("fastq", [path.join(dir, "reads_R1.fastq"), path.join(dir, "reads_R2.fastq.gz")]);
    await check("!document.getElementById('run-analysis').disabled", "researcher can run analysis");
    await click("run-analysis");
    await check("!document.getElementById('analysis-results').hidden", "researcher analysis succeeded");
    assert.equal(await evaluate("document.getElementById('metric-reads').textContent"), "4");
    checkpoint("Interactive researcher login and analysis; no management UI");
    console.log(checks.length + "/" + checks.length + " checks passed");
} finally {
    if (ws) ws.close();
    browser.kill();
}

