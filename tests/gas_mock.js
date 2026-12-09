// 在本機模擬 Apps Script：載入 gas-scan/Code.js，假的試算表、雲端硬碟都在記憶體裡（tests/scan_queue_test.py 用）。
// node gas_mock.js <Code.js> <port> <dumpdir>
// GET /dump 把狀態寫到 dumpdir/state.json；GET /age 把「處理中」的開始時間往前推 4 小時
const fs = require("fs");
const http = require("http");
const vm = require("vm");
const path = require("path");

const [codePath, port, dumpDir] = process.argv.slice(2);

class Range {
  constructor(sheet, r, c, nr, nc) { Object.assign(this, { sheet, r, c, nr, nc }); }
  getValues() {
    const out = [];
    for (let i = 0; i < this.nr; i++) {
      const row = [];
      for (let j = 0; j < this.nc; j++) {
        const v = (this.sheet.rows[this.r - 1 + i] || [])[this.c - 1 + j];
        row.push(v === undefined ? "" : v);
      }
      out.push(row);
    }
    return out;
  }
  getValue() { return this.getValues()[0][0]; }
  setValues(vals) {
    vals.forEach((row, i) => row.forEach((v, j) => this.sheet.put(this.r + i, this.c + j, v)));
    return this;
  }
  setValue(v) { this.sheet.put(this.r, this.c, v); return this; }
  setFontWeight() { return this; }
  setNumberFormat(f) { this.sheet.formats = this.sheet.formats || {}; this.sheet.formats[this.r + "," + this.c] = f; return this; }
  setBackground() { return this; }
}

class Sheet {
  constructor(name, rows) { this.name = name; this.rows = rows || []; }
  put(r, c, v) {
    while (this.rows.length < r) this.rows.push([]);
    const row = this.rows[r - 1];
    while (row.length < c) row.push("");
    if (typeof v === "string" && v.startsWith("'")) v = v.slice(1);
    row[c - 1] = v;
  }
  getLastRow() { return this.rows.length; }
  getMaxRows() { return Math.max(this.rows.length, 1000); }
  getLastColumn() { return this.rows.reduce((m, r) => Math.max(m, r.length), 0); }
  getRange(r, c, nr = 1, nc = 1) { return new Range(this, r, c, nr, nc); }
  getDataRange() { return new Range(this, 1, 1, this.getLastRow(), this.getLastColumn()); }
  appendRow(vals) { this.put(this.rows.length + 1, 1, ""); this.rows[this.rows.length - 1] = vals.map((v) => (typeof v === "string" && v.startsWith("'") ? v.slice(1) : v)); }
  setFrozenRows() {}
  getName() { return this.name; }
}

const books = {
  JOB: [new Sheet("工作表1")],
  LINE: [
    new Sheet("Schedule", [["發送時間", "對象", "類型", "內容/檔名", "標題(flex)", "副標｜按鈕｜網址", "狀態", "建立時間", "人名", "聖工", "工作日"]]),
    new Sheet("Users", [["userId", "名稱"], ["Uaaa", "王小明"], ["Ubbb", "李大同"], ["Uccc", "李大同"], ["Uddd", "-"], ["Ueee", "Mary Chen"]]),
  ],
};

const tz = { JOB: "America/Los_Angeles", LINE: "Asia/Taipei" }; // 新建的試算表常是美國時區
const files = {}; // id → {name, bytes, folder, sharing}
const folders = { PARENT: { name: "02.詩譜", parent: null } };
let seq = 0;

function makeFolder(id) {
  return {
    getName: () => folders[id].name,
    getFoldersByName: (name) => {
      const hits = Object.keys(folders).filter((k) => folders[k].parent === id && folders[k].name === name);
      let i = 0;
      return { hasNext: () => i < hits.length, next: () => makeFolder(hits[i++]) };
    },
    createFolder: (name) => { const k = "F" + ++seq; folders[k] = { name, parent: id }; return makeFolder(k); },
    createFile: (blob) => { const k = "D" + ++seq; files[k] = { name: blob.name, bytes: blob.bytes, folder: id }; return makeFile(k); },
  };
}
function makeFile(id) {
  return {
    getUrl: () => "https://drive.google.com/file/d/" + id + "/view?usp=drivesdk",
    setSharing: (a, p) => { files[id].sharing = a + "/" + p; },
    getBlob: () => ({
      getBytes: () => files[id].bytes,
      getDataAsString: () => (typeof files[id].bytes === "string" ? files[id].bytes : Buffer.from(files[id].bytes.map((b) => (b < 0 ? b + 256 : b))).toString("utf8")),
    }),
    getName: () => files[id].name,
  };
}

const props = { JOB_SHEET_ID: "", PARENT_FOLDER_ID: "", LINE_SHEET_ID: "" };
const pad = (n) => String(n).padStart(2, "0");
function tw(d) { return new Date(d.getTime() + 8 * 3600 * 1000); }

const ctx = {
  console,
  SpreadsheetApp: {
    openById: (id) => {
      const key = id === props.JOB_SHEET_ID ? "JOB" : id === props.LINE_SHEET_ID ? "LINE" : null;
      if (!key) throw new Error("打不開試算表 " + id);
      return {
        getSheets: () => books[key],
        getSheetByName: (n) => books[key].find((s) => s.name === n) || null,
        getSpreadsheetTimeZone: () => tz[key],
        setSpreadsheetTimeZone: (z) => { tz[key] = z; },
      };
    },
    flush: () => {},
  },
  DriveApp: {
    getFolderById: (id) => { const k = id === props.PARENT_FOLDER_ID ? "PARENT" : null; if (!k) throw new Error("打不開資料夾"); return makeFolder(k); },
    getFileById: (id) => { if (!files[id]) throw new Error("找不到檔案 " + id); return makeFile(id); },
    getRootFolder: () => ({}),
    Access: { ANYONE_WITH_LINK: "ANYONE_WITH_LINK" },
    Permission: { VIEW: "VIEW" },
  },
  LockService: { getScriptLock: () => ({ waitLock: () => {}, releaseLock: () => {} }) },
  PropertiesService: {
    getScriptProperties: () => ({
      getProperty: (k) => (props[k] === undefined || props[k] === "" ? null : props[k]),
      setProperties: (o) => Object.assign(props, o),
    }),
  },
  Utilities: {
    base64Decode: (s) => Array.from(Buffer.from(s, "base64")).map((b) => (b > 127 ? b - 256 : b)),
    base64Encode: (bytes) => Buffer.from(bytes.map((b) => (b < 0 ? b + 256 : b))).toString("base64"),
    newBlob: (bytes, mime, name) => ({ bytes, mime, name }),
    getUuid: () => require("crypto").randomUUID(),
    formatDate: (d, tz, fmt) => {
      const t = tw(d);
      return fmt.replace("yyyy", t.getUTCFullYear()).replace("MM", pad(t.getUTCMonth() + 1)).replace("dd", pad(t.getUTCDate()))
        .replace("HH", pad(t.getUTCHours())).replace("mm", pad(t.getUTCMinutes()));
    },
  },
  ContentService: {
    MimeType: { JSON: "json" },
    createTextOutput: (text) => ({ text, setMimeType() { return this; } }),
  },
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(codePath, "utf8"), ctx, { filename: "Code.js" });
// 測試用：把 Date 換成跟 vm 外面同一個，instanceof 才對得上
ctx.Date = Date;

function dump() {
  const out = {
    props: Object.assign({}, props, { KEY: props.KEY ? "(有)" : "(無)" }),
    tz,
    formats: books.JOB[0].formats || {},
    job: books.JOB[0].rows.map((r) => r.map((v) => (v instanceof Date ? "D:" + v.toISOString() : v))),
    schedule: books.LINE[0].rows.map((r) => r.map((v) => (v instanceof Date ? "D:" + v.toISOString() : v))),
    files: Object.fromEntries(Object.entries(files).map(([k, f]) => [k, { name: f.name, size: f.bytes.length, folder: folders[f.folder].name, sharing: f.sharing }])),
    folders,
  };
  fs.writeFileSync(path.join(dumpDir, "state.json"), JSON.stringify(out, null, 1));
  for (const [k, f] of Object.entries(files)) {
    if (/簡譜\.pdf$/.test(f.name)) fs.writeFileSync(path.join(dumpDir, k + "-" + f.name), Buffer.from(f.bytes.map((b) => (b < 0 ? b + 256 : b))));
  }
}

http.createServer((req, res) => {
  const cors = { "Access-Control-Allow-Origin": "*", "Content-Type": "application/json" };
  if (req.method === "GET" && req.url.startsWith("/dump")) { dump(); res.writeHead(200, cors); res.end("{}"); return; }
  if (req.method === "GET" && req.url.startsWith("/age")) {
    // 測試用：把所有「處理中」的開始時間往前推 4 小時
    const sh = books.JOB[0]; const head = sh.rows[0];
    const s = head.indexOf("狀態"), t = head.indexOf("開始處理");
    sh.rows.slice(1).forEach((r) => { if (r[s] === "處理中") r[t] = new Date(Date.now() - 4 * 3600 * 1000); });
    res.writeHead(200, cors); res.end("{}"); return;
  }
  if (req.method === "GET") {
    const parameter = Object.fromEntries(new URL(req.url, "http://127.0.0.1").searchParams);
    res.writeHead(200, cors); res.end(ctx.doGet({ parameter }).text); return;
  }
  let body = "";
  req.on("data", (c) => (body += c));
  req.on("end", () => {
    let out;
    try { out = ctx.doPost({ postData: { contents: body } }).text; } catch (e) { out = JSON.stringify({ ok: false, error: "mock: " + e.stack }); }
    res.writeHead(200, cors);
    res.end(out);
  });
}).listen(Number(port), "127.0.0.1", () => console.log("mock listening " + port));
