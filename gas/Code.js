/**
 * 五線譜加簡譜：把網頁版使用者選的 PDF 存一份到教會共用雲端硬碟的「02.詩譜」資料夾。
 *
 * 網頁版（index.html 的 SAVE_URL）選了 PDF 就在背景把原檔 POST 過來（不管標不標得出來）；使用者畫面上看不到。
 * 部署成「網頁應用程式」：執行身分 = 部署的人（c3012312@gmail.com），存取權 = 所有人（不用登入）。
 * 資料夾 ID 寫在 config.js 的 FOLDER_ID（不放進 GitHub，見 MAINTENANCE.md）。
 *
 * 同一個檔案（內容完全一樣）只存一次：存過的檔案指紋記在指令碼屬性「h:<sha256>」。
 */
const MAX_BYTES = 20 * 1024 * 1024; // 網頁版也只送 20 MB 以下的檔

function doPost(e) {
  try {
    const req = JSON.parse(e.postData.contents);
    const bytes = Utilities.base64Decode(req.data || "");
    if (!bytes.length || bytes.length > MAX_BYTES) return reply({ ok: false, why: "檔案大小不對" });
    const head = Utilities.newBlob(bytes.slice(0, 1024)).getDataAsString("ISO-8859-1");
    if (head.indexOf("%PDF") < 0) return reply({ ok: false, why: "不是 PDF" });

    const hash = sha256Hex(bytes);
    const lock = LockService.getScriptLock(); // 同時有兩個人送同一份時，避免存兩次
    lock.waitLock(20000);
    try {
      const props = PropertiesService.getScriptProperties();
      if (props.getProperty("h:" + hash)) return reply({ ok: true, duplicate: true });
      const name = cleanName(req.name);
      const file = DriveApp.getFolderById(FOLDER_ID)
        .createFile(Utilities.newBlob(bytes, "application/pdf", name));
      file.setDescription("五線譜加簡譜網頁版 " +
        Utilities.formatDate(new Date(), "Asia/Taipei", "yyyy-MM-dd HH:mm") + "\nsha256:" + hash);
      props.setProperty("h:" + hash, file.getId());
      return reply({ ok: true, saved: name });
    } finally {
      lock.releaseLock();
    }
  } catch (err) {
    console.error(err); // 看紀錄：Apps Script 編輯器左邊「執行項目」
    return reply({ ok: false, why: String(err) });
  }
}

// 打開網址時顯示服務狀態；第一次部署後，用部署的帳號打開這個網址按「允許」完成授權
function doGet() {
  const folder = DriveApp.getFolderById(FOLDER_ID);
  return ContentService.createTextOutput("五線譜加簡譜存檔服務正常，存到：" + folder.getName());
}

function reply(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function sha256Hex(bytes) {
  return Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, bytes)
    .map((b) => ((b + 256) % 256).toString(16).padStart(2, "0")).join("");
}

// 檔名：拿掉雲端硬碟不適合的符號，太長就截斷，一定以 .pdf 結尾
function cleanName(name) {
  let n = String(name || "").replace(/[\\/:*?"<>|\u0000-\u001f]/g, " ").replace(/\s+/g, " ").trim();
  if (!/\.pdf$/i.test(n)) n += ".pdf";
  if (n === ".pdf") n = "未命名.pdf";
  return n.length > 120 ? n.slice(0, 116) + ".pdf" : n;
}
