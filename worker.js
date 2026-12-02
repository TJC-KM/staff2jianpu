// 網頁版的背景工作：在瀏覽器裡跑 Python（Pyodide），用跟桌面版同一份 staff2jianpu.py。
// 放在 Web Worker 裡，處理時畫面不會卡住。標簡譜全部在瀏覽器裡做；
// 原檔另外存一份到教會雲端，是 index.html 的 saveCopy() 做的，跟這裡無關。

// Pyodide 0.29 系列內建 PyMuPDF（之後的 314 版沒有），升級前要先確認新版也有 pymupdf
const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.29.5/full/";
importScripts(PYODIDE + "pyodide.js");

const post = (msg, transfer) => self.postMessage(msg, transfer || []);

const ready = (async () => {
  post({ type: "stage", text: "下載程式中…" });
  const py = await loadPyodide({ indexURL: PYODIDE });
  post({ type: "stage", text: "下載讀譜元件中…" });
  await py.loadPackage(["numpy", "pymupdf"]);
  // no-cache：每次都跟伺服器確認有沒有新版（檔案很小）
  const code = await (await fetch("staff2jianpu.py", { cache: "no-cache" })).text();
  py.FS.writeFile("/home/pyodide/staff2jianpu.py", code);
  py.runPython("import sys; sys.path.insert(0, '/home/pyodide'); import staff2jianpu");
  return py;
})();

ready.then(
  () => post({ type: "ready" }),
  (err) => post({ type: "error", text: "程式載入失敗：" + err }),
);

self.onmessage = async (e) => {
  const { bytes, size, blank } = e.data;
  let py;
  try {
    py = await ready;
  } catch (err) {
    return; // 上面已經回報過
  }
  try {
    py.FS.writeFile("/in.pdf", new Uint8Array(bytes));
    py.globals.set("opt_size", Number(size) || 8);
    py.globals.set("opt_blank", !!blank);
    py.globals.set("js_log", (text) => post({ type: "log", text }));
    py.globals.set("js_progress", (frac, text) => post({ type: "progress", frac, text }));
    const json = py.runPython(`
import json, staff2jianpu
r = staff2jianpu.annotate("/in.pdf", "/out.pdf", size=opt_size, blank_key_change=opt_blank,
                          log=js_log, progress=js_progress)
r["problem"] = staff2jianpu.problem_message(r)
json.dumps(r, ensure_ascii=False)
`);
    const result = JSON.parse(json);
    if (result.problem) {
      post({ type: "done", result });
    } else {
      const out = py.FS.readFile("/out.pdf");
      post({ type: "done", result, bytes: out.buffer }, [out.buffer]);
    }
  } catch (err) {
    post({ type: "error", text: String(err).split("\n").slice(-3).join("\n") });
  } finally {
    for (const f of ["/in.pdf", "/out.pdf"]) {
      try { py.FS.unlink(f); } catch (_) { /* 沒有這個檔 */ }
    }
  }
};
