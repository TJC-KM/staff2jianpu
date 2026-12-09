// 改譜頁（edit.html）「做新的譜」的背景工作：在瀏覽器裡跑 Python（Pyodide），
// 用跟維護的電腦同一份 transpose2jianpu.py 移調、把排好的譜（SVG）轉成 PDF（舊的移調譜再寫簡譜）。
// 排版（Verovio）在 edit.html 裡做，這裡只做 Python 的部分。全部在瀏覽器裡，不經過維護的電腦。

// 跟 worker.js 用同一版 Pyodide（0.29 系列內建 PyMuPDF）
const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.29.5/full/";
importScripts(PYODIDE + "pyodide.js");

const post = (msg, transfer) => self.postMessage(msg, transfer || []);

const ready = (async () => {
  post({ type: "stage", text: "下載程式中…（第一次要等一下，約 25 MB）" });
  const py = await loadPyodide({ indexURL: PYODIDE });
  post({ type: "stage", text: "下載做譜的元件中…" });
  await py.loadPackage(["numpy", "pymupdf"]);
  for (const name of ["staff2jianpu.py", "transpose2jianpu.py"]) {
    const code = await (await fetch(name, { cache: "no-cache" })).text();
    py.FS.writeFile("/home/pyodide/" + name, code);
  }
  py.runPython("import sys; sys.path.insert(0, '/home/pyodide'); import transpose2jianpu");
  return py;
})();

// 升降記號對照圖：要放時才下載
let chartPng = null;
async function loadChart() {
  if (!chartPng) {
    chartPng = fetch("solfege-chart.png")
      .then((res) => (res.ok ? res.arrayBuffer() : null))
      .catch(() => null);
  }
  const buf = await chartPng;
  if (!buf) chartPng = null;
  return buf;
}

// options：排版設定（兩次載入各一份），跟維護的電腦一樣
function options(py) {
  return JSON.parse(py.runPython(`
import json, transpose2jianpu as T
json.dumps({"first": T.first_options(), "render": T.render_options()})
`));
}

// prepare：原調譜（改好的）→ 要排版的譜（移調、清乾淨）
function prepare(py, xmls, semis) {
  py.globals.set("js_xmls", JSON.stringify(xmls));
  py.globals.set("js_semis", Number(semis));
  return JSON.parse(py.runPython(`
import json, transpose2jianpu as T
json.dumps([T.score_for_render(x, js_semis) for x in json.loads(js_xmls)])
`));
}

// build：排好的每頁 SVG → PDF（jianpu 是 true 才寫簡譜）
async function build(py, msg) {
  let chartPath = "";
  if (msg.chart) {
    const buf = await loadChart();
    if (buf) {
      py.FS.writeFile("/chart.png", new Uint8Array(buf));
      chartPath = "/chart.png";
    }
  }
  py.globals.set("js_pieces", JSON.stringify(msg.pieces));
  py.globals.set("js_title", String(msg.title));
  py.globals.set("js_semis", Number(msg.semis));
  py.globals.set("opt_size", Number(msg.size) || 8);
  py.globals.set("opt_blank", !!msg.blank);
  py.globals.set("opt_chart", chartPath);
  py.globals.set("opt_letters", !!msg.letters);
  py.globals.set("opt_color", !!msg.color);
  py.globals.set("opt_jianpu", msg.jianpu !== false);
  py.globals.set("js_log", (text) => post({ type: "log", text }));
  const summary = JSON.parse(py.runPython(`
import json, transpose2jianpu as T
pieces = [(p["xml"], p["svgs"]) for p in json.loads(js_pieces)]
title = f"{js_title}（{T.SEMI_NAME[js_semis]}）" if js_semis in T.SEMI_NAME else js_title
data, summary = T.build_pdf(pieces, title, size=opt_size, letters=opt_letters, colored=opt_color,
                            blank_key_change=opt_blank, chart=opt_chart or None, log=js_log, jianpu=opt_jianpu)
if data:
    open("/out.pdf", "wb").write(data)
json.dumps(summary, ensure_ascii=False)
`));
  if (!summary.pages) return { summary };
  const out = py.FS.readFile("/out.pdf");
  return { summary, bytes: out.buffer };
}

self.onmessage = async (e) => {
  const msg = e.data;
  let py;
  try {
    py = await ready;
  } catch (err) {
    post({ type: "error", id: msg.id, text: "程式載入失敗：" + err });
    return;
  }
  try {
    if (msg.cmd === "options") {
      post({ type: "done", id: msg.id, result: options(py) });
    } else if (msg.cmd === "prepare") {
      post({ type: "done", id: msg.id, result: prepare(py, msg.xmls, msg.semis) });
    } else if (msg.cmd === "build") {
      const r = await build(py, msg);
      post({ type: "done", id: msg.id, result: r }, r.bytes ? [r.bytes] : []);
    }
  } catch (err) {
    post({ type: "error", id: msg.id, text: String(err).split("\n").slice(-3).join("\n") });
  } finally {
    for (const f of ["/out.pdf", "/chart.png"]) {
      try { py.FS.unlink(f); } catch (_) { /* 沒有這個檔 */ }
    }
  }
};
