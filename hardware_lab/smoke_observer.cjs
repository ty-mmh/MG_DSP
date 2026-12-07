"use strict";
// Run the unpacked observer in a private Chromium profile. The renderer
// gets static fixture HTML via the debugging pipe, without loading the vendor app.
const {spawn} = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const {setTimeout: delay} = require("node:timers/promises");

async function run() {
  const localDir = path.join(__dirname, "..", ".lab-data", "exp-001");
  fs.mkdirSync(localDir, {recursive: true});
  const profile = fs.mkdtempSync(path.join(localDir, "observer-browser-test-"));
  const executable = process.env.EXP001_BROWSER_BINARY ||
    path.join(process.env.ProgramFiles, "Google", "Chrome", "Application", "chrome.exe");
  const extension = path.join(__dirname, "observer");
  const browser = spawn(executable, [
    "--headless=new", "--no-first-run", "--no-default-browser-check", "--disable-background-networking",
    "--disable-sync", "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND",
    "--remote-debugging-pipe", "--enable-unsafe-extension-debugging",
    "--user-data-dir=" + profile, "--load-extension=" + extension, "about:blank"
  ], {windowsHide: true, stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"]});
  const pending = new Map();
  let id = 0, buffer = "", fulfilled = 0, exited = false;
  const timer = setTimeout(() => browser.kill(), 35000);
  const closed = new Promise(resolve => browser.once("close", resolve));
  function fail(error) {
    for (const item of pending.values()) item.reject(error);
    pending.clear();
  }
  browser.on("error", error => { exited = true; fail(error); });
  browser.on("close", () => {
    exited = true;
    fail(new Error("Browser exited during observer smoke test"));
  });
  browser.stdio[3].on("error", fail);
  function cmd(method, params = {}, sessionId) {
    if (exited) return Promise.reject(new Error("Browser already closed"));
    return new Promise((resolve, reject) => {
      const message = {id: ++id, method, params, sessionId};
      pending.set(id, {resolve, reject});
      browser.stdio[3].write(JSON.stringify(message) + "\0");
    });
  }
  const url = "https://hub.moondroplab.tech/";
  const fixture = '<meta charset="utf-8"><title>EXP-001 offline fixture</title>' +
    '<script>window.earlyHook = !!window.HIDDevice && !HIDDevice.prototype.sendReport.toString().includes("[native code]")</script>';
  browser.stdio[4].setEncoding("utf8");
  browser.stdio[4].on("data", chunk => {
    buffer += chunk;
    let end;
    while ((end = buffer.indexOf("\0")) !== -1) {
      const msg = JSON.parse(buffer.slice(0, end));
      buffer = buffer.slice(end + 1);
      if (msg.id) {
        const p = pending.get(msg.id);
        pending.delete(msg.id);
        if (msg.error) p?.reject(new Error(msg.error.message));
        else p?.resolve(msg.result);
      } else if (msg.method === "Fetch.requestPaused") {
        const {requestId, request, resourceType} = msg.params;
        if (request.url === url && resourceType === "Document") {
          fulfilled++;
          cmd("Fetch.fulfillRequest", {requestId, responseCode: 200,
            responseHeaders: [{name: "Content-Type", value: "text/html; charset=utf-8"}],
            body: Buffer.from(fixture).toString("base64")}, msg.sessionId).catch(fail);
        } else {
          cmd("Fetch.failRequest", {requestId, errorReason: "BlockedByClient"}, msg.sessionId).catch(fail);
        }
      } else if (msg.method === "Runtime.exceptionThrown") {
        console.warn(msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text);
      }
    }
  });
  try {
    const {product} = await cmd("Browser.getVersion");
    // Some Chromium distributions ignore the command-line load switch.
    // A new profile contains no permissions. Ask its debug endpoint to load
    // only this exact unpacked test extension.
    try {
      await cmd("Extensions.loadUnpacked", {path: extension});
    } catch (error) {
      console.warn("Extensions.loadUnpacked:", error.message);
      // Older builds have no Extensions domain. The page assertions below
      // still check whether the CLI switch worked.
    }
    const {targetId} = await cmd("Target.createTarget", {url: "about:blank"});
    const {sessionId} = await cmd("Target.attachToTarget", {targetId, flatten: true});
    await cmd("Runtime.enable", {}, sessionId);
    await cmd("Fetch.enable", {patterns: [{urlPattern: "*"}]}, sessionId);
    await cmd("Page.navigate", {url}, sessionId);
    let strings = [];
    for (let attempt = 0; attempt < 30; attempt++) {
      const snapshot = await cmd("DOMSnapshot.captureSnapshot", {computedStyles: []}, sessionId);
      strings = snapshot.strings;
      if (strings.includes("EXP-001 受動記録")) break;
      await delay(100);
    }
    assert.equal(fulfilled, 1, "fixture must replace the official page");
    const early = await cmd("Runtime.evaluate", {expression:
      "({hook:window.earlyHook, secure:isSecureContext, hid:typeof HIDDevice, origin:location.origin, panel:!!document.querySelector('aside')})",
      returnByValue: true}, sessionId);
    assert.equal(early.result.value.hook, true, "observer must run before the fixture's first script: " +
      JSON.stringify(early.result.value) + " " + product);
    assert.ok(strings.includes("EXP-001 受動記録"), "missing observer panel");
    assert.ok(strings.some(x => x.includes("対象待ち") && x.includes("送 0 / 受 0")), "not idle");
    console.log(product + " — installed, observed before page code, panel idle (0 TX / 0 RX). Offline HTML.");
  } finally {
    if (!exited) await cmd("Browser.close").catch(() => {});
    await closed;
    clearTimeout(timer);
    const actual = fs.realpathSync(profile);
    if (path.dirname(actual) === fs.realpathSync(localDir) &&
        /^observer-browser-test-[A-Za-z0-9]{6}$/.test(path.basename(actual))) {
      fs.rmSync(actual, {recursive: true, maxRetries: 4, retryDelay: 100});
    }
  }
}
run().catch(error => { console.error(error.message); process.exitCode = 1; });
