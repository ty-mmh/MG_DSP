(() => {
  "use strict";
  const VID = 0x35d8, PID = 0x011c, REPORT = 0x4b;
  const maxEvents = 8192, maxBytes = 1024 * 1024;

  function hasEqCollection(collection) {
    return (collection.inputReports?.some(r => r.reportId === REPORT) &&
      collection.outputReports?.some(r => r.reportId === REPORT)) ||
      (collection.children || []).some(hasEqCollection);
  }
  function isReadRequest(bytes) {
    if (bytes?.[0] !== 0x80) return false;
    let length;
    if (bytes[1] === 3) length = 2;
    else if (bytes[1] === 15 && bytes[2] === 0) length = 3;
    else if (bytes[1] === 9 && bytes[2] === 24 && bytes[3] === 0 &&
      bytes[4] <= 7 && bytes[5] === 0) length = 6;
    else return false;
    return bytes.length === length ||
      (bytes.length === 63 && bytes.slice(length).every(byte => byte === 0));
  }

  // Each wrapper forwards exactly the call the page already made. The recorder
  // never enumerates, opens, reads, sends, closes, or replays a report itself.
  function installRecorder(prototype, hid) {
    const events = [], warnings = new Set(), hooks = new Map();
    const startedAt = new Date().toISOString(), start = performance.now();
    let target = null, owner = 0, payloadBytes = 0, dropped = 0, pending = 0;
    let reportsOut = 0, reportsIn = 0, unclassifiedOut = 0, inputListener;
    function add(fields, data) {
      try {
        if (events.length >= maxEvents || payloadBytes + (data?.byteLength || 0) > maxBytes) {
          warnings.add("trace-limit");
          dropped++;
          return;
        }
        if (data != null) {
          const bytes = ArrayBuffer.isView(data)
            ? new Uint8Array(data.buffer, data.byteOffset, data.byteLength)
            : new Uint8Array(data);
          fields.bytes = Array.from(bytes);
          payloadBytes += bytes.length;
        }
        const event = {seq: events.length + 1, utc: new Date().toISOString(),
          elapsedMs: performance.now() - start, ...fields};
        events.push(event);
        return event;
      } catch {
        warnings.add("record-failed");
      }
    }
    function report(method, phase, direction, reportId, data, call) {
      if (reportId !== REPORT) {
        warnings.add("unexpected-report-id");
        add({method, phase, direction, reportId, call, byteLength: data?.byteLength ?? null,
          omitted: "outside-dsp-report"});
        return;
      }
      if (data != null) {
        if (direction === "host-to-device") reportsOut++;
        if (direction === "device-to-host") reportsIn++;
      }
      const event = add({method, phase, direction, reportId, call}, data);
      if (phase === "call" && direction === "host-to-device") {
        const known = method === "sendReport" && isReadRequest(event?.bytes);
        if (!known) unclassifiedOut++;
      }
    }
    function bind(device) {
      if (target === device) return true;
      if (device.vendorId !== VID || device.productId !== PID) return false;
      if (!device.collections?.some(hasEqCollection)) {
        warnings.add("unobserved-interface");
        return false;
      }
      if (target) {
        warnings.add("another-matching-handle");
        return false;
      }
      target = device;
      inputListener = event => report("inputreport", "event", "device-to-host",
        event.reportId, event.data, null);
      device.addEventListener("inputreport", inputListener);
      add({phase: "bound", product: device.productName, vendorId: VID, productId: PID});
      return true;
    }
    const methods = ["open", "close", "sendReport", "sendFeatureReport", "receiveFeatureReport"];
    for (const method of methods) {
      const descriptor = prototype && Object.getOwnPropertyDescriptor(prototype, method);
      if (typeof descriptor?.value !== "function") {
        warnings.add("missing-hook-" + method);
        continue;
      }
      const original = descriptor.value;
      function wrapped(...args) {
        let call = null;
        try {
          const alreadyBound = target === this;
          if (bind(this)) {
            if (!alreadyBound && method !== "open") warnings.add("missing-open");
            call = ++owner;
            pending++;
            if (method === "sendReport" || method === "sendFeatureReport") {
              report(method, "call", "host-to-device", args[0], args[1], call);
            } else {
              add({method, phase: "call", call, reportId: method === "receiveFeatureReport" ? args[0] : null});
            }
          }
        } catch { warnings.add("observer-error"); }
        function failed(error, phase) {
          if (call === null) return;
          pending--;
          warnings.add("api-failure");
          add({method, phase, call, error: String(error?.name || "Error")});
        }
        let result;
        try {
          result = Reflect.apply(original, this, args);
        } catch (error) {
          failed(error, "threw");
          throw error;
        }
        if (call !== null) {
          result.then(value => {
            pending--;
            if (method === "receiveFeatureReport") {
              report(method, "fulfilled", "device-to-host", args[0], value, call);
            } else {
              add({method, phase: "fulfilled", call});
            }
          }, error => failed(error, "rejected"));
        }
        return result;
      }
      try {
        Object.defineProperty(prototype, method, {...descriptor, value: wrapped});
        hooks.set(method, wrapped);
      } catch { warnings.add("failed-hook-" + method); }
    }
    hid?.addEventListener("disconnect", event => {
      if (event.device === target && target) {
        warnings.add("disconnected");
        add({phase: "disconnect"});
      }
    });
    function status() {
      for (const [method, installed] of hooks) {
        if (prototype[method] !== installed) warnings.add("replaced-hook-" + method);
      }
      return {bound: Boolean(target), reportsOut, reportsIn, unclassifiedOut,
        events: events.length, pending, dropped, warnings: Array.from(warnings)};
    }
    function mark(note) {
      const text = String(note).trim();
      if (!text || text.length > 300) throw new Error("1〜300文字で入力してください。");
      add({phase: "operator-mark", note: text});
    }
    return {status, mark, snapshot() {
      return {schema: "mg-dsp.official-webhid-trace.v1", observerVersion: "1.0.0",
        source: "https://hub.moondroplab.tech/", scope: "top-frame-webhid-api",
        startedAt, snapshotAt: new Date().toISOString(), status: status(), events: structuredClone(events)};
    }};
  }

  function mount(recorder) {
    const panel = document.createElement("aside");
    panel.style.cssText = "position:fixed;bottom:8px;right:8px;z-index:2147483647";
    const shadow = panel.attachShadow({mode:"closed"});
    shadow.innerHTML = `<style>
      details{max-width:26rem;background:#202428;color:white;padding:.65rem;font:14px/1.4 system-ui}
      summary,button{cursor:pointer} input{width:95%} button{margin:4px 4px 0 0}
    </style><details open><summary>EXP-001 受動記録</summary><output></output>
      <p><input maxlength="300" aria-label="区切り・操作の記録" placeholder="時点、公式ツールの版、予定操作など"></p>
      <button type="button">時点を記録</button><button type="button">ローカル保存</button>
      <div role="status"></div></details>`;
    const output = shadow.querySelector("output"), input = shadow.querySelector("input");
    const [mark, save] = shadow.querySelectorAll("button"), message = shadow.querySelector("[role=status]");
    function refresh() {
      const s = recorder.status();
      output.textContent = (s.bound ? "対象あり" : "対象待ち") +
        ` ｜ 4B 送 ${s.reportsOut} / 受 ${s.reportsIn} ｜ 未分類送信 ${s.unclassifiedOut} ｜ 未完了 ${s.pending}` +
        (s.warnings.length ? " ｜ 要確認 " + s.warnings.join(", ") : "");
    }
    mark.onclick = () => {
      try {
        recorder.mark(input.value);
        message.textContent = "時点を記録しました。";
        input.value = "";
      } catch (error) { message.textContent = error.message; }
    };
    save.onclick = () => {
      const trace = recorder.snapshot();
      const blob = new Blob([JSON.stringify(trace, null, 2)], {type: "application/json"});
      const url = URL.createObjectURL(blob), link = document.createElement("a");
      link.href = url;
      link.download = "marigold-official-webhid-" + trace.snapshotAt.replace(/[:.]/g, "-") + ".json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      message.textContent = "保存先を確認してください。";
    };
    refresh();
    setInterval(refresh, 500);
    document.body.appendChild(panel);
  }
  if (typeof document === "undefined" && typeof module !== "undefined") {
    module.exports = {installRecorder};
  } else if (location.origin === "https://hub.moondroplab.tech" && window === window.top) {
    const recorder = installRecorder(globalThis.HIDDevice?.prototype, navigator.hid);
    document.addEventListener("DOMContentLoaded", () => mount(recorder), {once: true});
  }
})();
