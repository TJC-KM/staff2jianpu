/**
 * 五線譜加簡譜：掃描的譜收件服務（Apps Script 網頁應用程式，跟 gas/ 的存檔服務是兩個專案）
 *
 * 網頁（index.html 寫簡譜模式的「掃描的譜」、移調模式）把 PDF 送進來排隊，記在派工記錄試算表；
 * 維護的電腦（scan_queue.py）定時帶鑰匙來領工作，標好簡譜（移調模式是移好調）再傳回來。
 * 移調的譜另外存一份辨識好的原調譜（不公開），改譜頁（edit.html#鑰匙）用 doGet 帶鑰匙來拿。
 * 標好的譜（橘框標記、列印用兩份）存到「02.詩譜/加工回覆區」；要用 LINE 回覆的，寫到小幫手的發送排程（Schedule），由小幫手發出。
 *
 * 試算表、資料夾 ID 和鑰匙放在指令碼屬性，不寫在程式裡（這個 repo 是公開的）：
 *   KEY               電腦領工作用的鑰匙（scan_queue.py setup-service 產生，第一次設定時寫進來）
 *   JOB_SHEET_ID      派工記錄試算表（用第一個分頁，標題列沒有會自己補）
 *   PARENT_FOLDER_ID  「02.詩譜」資料夾（底下的「加工回覆區」沒有會自己建）
 *   LINE_SHEET_ID     LINE 小幫手的試算表（讀 Users 分頁找人、寫 Schedule 分頁發訊息）
 */

const HEADERS = ['編號', '收件時間', '原檔名', '原檔', '回覆方式', 'Email', 'LINE 姓名', 'LINE 編號', '設定',
  '狀態', '開始處理', '處理次數', '處理完成時間', '標好的譜', '列印用的譜', '結果摘要', 'Email 回覆', 'LINE 回覆', '備註', '原調譜', '改譜鑰匙'];
const OUT_FOLDER = '加工回覆區';
const USERS_TAB = 'Users';
const SCHEDULE_TAB = 'Schedule';
const MAX_BYTES = 20 * 1024 * 1024;
const PER_PERSON_PER_DAY = 3;
const TOTAL_PER_DAY = 20;
const STUCK_HOURS = 3; // 「處理中」超過這麼久沒回報（電腦當掉、關機），下次重新給
const TZ = 'Asia/Taipei';
const TIME_FORMAT = 'yyyy/MM/dd HH:mm';
const TIME_COLUMNS = ['收件時間', '開始處理', '處理完成時間'];
const NOTICE = '這是電腦辨識掃描譜標的，可能有錯，請對照五線譜確認；橘色圈、橘色框起來的地方最沒把握。';
const NOTICE_CLEAN = '這是電腦辨識掃描譜標的，可能有錯，請對照五線譜確認。';
const NO_CHART = '第一頁左上角沒有空位，這次沒有加上升降記號對照圖。';
const NOTICE_TRANSPOSE = '這是電腦辨識原譜後自動移調的譜，可能有少數錯音，請對照原譜確認。';
const MAX_SEMIS = 6; // 移調模式：升、降各 1～6 個半音
const EDIT_PAGE = 'https://jianpu.liming-tjc.org/edit.html';

function doGet(e) {
  const key = e && e.parameter ? e.parameter.score : '';
  if (!key) return reply({ ok: true, service: '五線譜加簡譜：掃描的譜收件服務' });
  try {
    return reply(score(String(key)));
  } catch (err) {
    console.error(err);
    return reply({ ok: false, error: '譜打不開，請稍後再試一次。' });
  }
}

/**
 * 改譜頁帶鑰匙來拿辨識好的原調譜（鑰匙對得上派工記錄的「改譜鑰匙」才給）
 */
function score(key) {
  if (!/^[0-9a-f]{64}$/.test(key)) return { ok: false, error: '網址不完整，請從 LINE 或 Email 裡的連結重新打開。' };
  const sheet = jobSheet();
  const col = columns(sheet);
  const data = sheet.getDataRange().getValues();
  for (let i = 1; i < data.length; i++) {
    const r = data[i];
    if (String(r[col['改譜鑰匙'] - 1]).trim() !== key) continue;
    const text = DriveApp.getFileById(fileId(r[col['原調譜'] - 1])).getBlob().getDataAsString('UTF-8');
    const setting = parseSetting(r[col['設定'] - 1]);
    return {
      ok: true,
      title: String(r[col['原檔名'] - 1]).replace(/\.pdf$/i, ''),
      semis: setting.semis,
      jianpu: setting.jianpu,
      size: setting.size,
      blank: setting.blank,
      chart: setting.chart,
      letters: setting.letters,
      color: setting.color,
      xmls: JSON.parse(text).xmls,
    };
  }
  return { ok: false, error: '找不到這份譜，可能已經刪掉了。請洽負責的同工。' };
}

function doPost(e) {
  let body;
  try {
    body = JSON.parse(e.postData.contents);
  } catch (err) {
    return reply({ ok: false, error: '傳來的資料格式不對' });
  }
  try {
    if (body.action === 'submit') return reply(submit(body));
    if (body.action === 'setup') return reply(setup(body));
    checkKey(body.key);
    if (body.action === 'check') return reply(check());
    if (body.action === 'next') return reply(nextJob());
    if (body.action === 'done') return reply(jobDone(body));
    if (body.action === 'fail') return reply(jobFailed(body));
    if (body.action === 'mailed') return reply(jobMailed(body));
    return reply({ ok: false, error: '不認得的動作：' + body.action });
  } catch (err) {
    if (err.refused) return reply({ ok: false, refused: true, error: err.message });
    console.error(err);
    return reply({ ok: false, error: String(err.message || err) });
  }
}

/**
 * 網頁送來一份掃描的譜：檢查、存原檔、記一列「待處理」
 */
function submit(body) {
  const name = String(body.name || '').replace(/[\\/:*?"<>|\r\n\t]/g, ' ').trim().slice(0, 120);
  if (!/\.pdf$/i.test(name)) refuse('請選 PDF 檔（檔名結尾是 .pdf）。');
  const email = String(body.email || '').trim().toLowerCase();
  const lineName = String(body.lineName || '').replace(/\s+/g, '');
  if (!email && !lineName) refuse('請填名字（含姓氏）或 Email，標好才能傳給您。');
  if (email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) refuse('Email 格式不對，請再檢查一次。');
  if (!body.data) refuse('沒有收到檔案，請再選一次。');
  const bytes = Utilities.base64Decode(String(body.data));
  if (bytes.length > MAX_BYTES) refuse('檔案太大（超過 20 MB），沒辦法收。');
  if (!isPdf(bytes)) refuse('這個檔案不是 PDF。');
  let size = 8;
  if ([7, 8, 9].indexOf(Number(body.size)) >= 0) size = Number(body.size);
  const blank = body.blank !== false;
  const chart = body.chart === true;
  const letters = body.letters === true; // 寫英文字 d r m（預設寫數字）
  const color = body.color === true; // 每一部不同顏色（預設都用藍色）
  let semis = 0; // 移調模式：升為正、降為負，-6～6（只移調，不寫簡譜）
  const t = Number(body.transpose);
  if (Number.isInteger(t) && t !== 0 && Math.abs(t) <= MAX_SEMIS) semis = t;

  let lineId = '';
  let note = '';
  if (lineName) {
    const ids = findLineIds(lineName);
    if (ids.length === 1) {
      lineId = ids[0];
    } else {
      let why = 'LINE 小幫手的名單裡找不到「' + lineName + '」';
      let fix = '請確認名字（含姓氏）沒有打錯。還沒加 LINE 小幫手的話，請先加好友、傳一個貼圖給它，等名單更新後再送；或改用 Email 收。';
      let later = '下次要用 LINE 收，請先加 LINE 小幫手好友、傳一個貼圖給它。';
      if (ids.length > 1) {
        why = 'LINE 小幫手的名單裡有不只一位「' + lineName + '」';
        fix = '請改用 Email 收。';
        later = '';
      }
      if (!email) refuse(why + '。\n' + fix);
      note = why + '，這次只寄 Email。' + later;
    }
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const sheet = jobSheet();
    const col = columns(sheet);
    const rows = sheet.getDataRange().getValues().slice(1);
    const today = Utilities.formatDate(new Date(), TZ, 'yyyy-MM-dd');
    let lastNo = 0;
    let ahead = 0;
    let todayAll = 0;
    let todayMine = 0;
    rows.forEach(function (r) {
      lastNo = Math.max(lastNo, Number(r[col['編號'] - 1]) || 0);
      const status = r[col['狀態'] - 1];
      if (status === '待處理' || status === '處理中') ahead++;
      const time = r[col['收件時間'] - 1];
      if (!(time instanceof Date) || Utilities.formatDate(time, TZ, 'yyyy-MM-dd') !== today) return;
      todayAll++;
      const sameEmail = email && String(r[col['Email'] - 1]).trim().toLowerCase() === email;
      const sameName = lineName && String(r[col['LINE 姓名'] - 1]).trim() === lineName;
      if (sameEmail || sameName) todayMine++;
    });
    if (todayAll >= TOTAL_PER_DAY) refuse('今天收的譜已經滿了，請明天再傳。');
    if (todayMine >= PER_PERSON_PER_DAY) refuse('同一個人一天最多傳 ' + PER_PERSON_PER_DAY + ' 份，請明天再傳。');

    const file = outFolder().createFile(Utilities.newBlob(bytes, 'application/pdf', name));
    const ways = [];
    if (email) ways.push('Email');
    if (lineId) ways.push('LINE');
    const no = lastNo + 1;
    appendRecord(sheet, col, {
      '編號': no,
      '收件時間': new Date(),
      '原檔名': safe(name),
      '原檔': file.getUrl(),
      '回覆方式': ways.join('、'),
      'Email': safe(email),
      'LINE 姓名': safe(lineName),
      'LINE 編號': lineId,
      '設定': settingText(size, blank, chart, letters, color, semis),
      '狀態': '待處理',
      '備註': note,
    });
    return { ok: true, no: no, ahead: ahead, ways: ways, note: note };
  } finally {
    lock.releaseLock();
  }
}

/**
 * 電腦來領工作：給最早一份「待處理」（或卡在「處理中」太久的），連原檔一起給
 */
function nextJob() {
  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const sheet = jobSheet();
    const col = columns(sheet);
    const data = sheet.getDataRange().getValues();
    const now = new Date();
    for (let i = 1; i < data.length; i++) {
      const r = data[i];
      const status = r[col['狀態'] - 1];
      const started = r[col['開始處理'] - 1];
      let stuck = false;
      if (status === '處理中') {
        stuck = !(started instanceof Date) || now - started > STUCK_HOURS * 3600 * 1000;
      }
      if (status !== '待處理' && !stuck) continue;

      let bytes;
      try {
        bytes = DriveApp.getFileById(fileId(r[col['原檔'] - 1])).getBlob().getBytes();
      } catch (err) {
        setCells(sheet, i + 1, col, { '狀態': '失敗', '處理完成時間': now, '結果摘要': '原檔打不開：' + err.message });
        continue;
      }
      const tries = (Number(r[col['處理次數'] - 1]) || 0) + 1;
      setCells(sheet, i + 1, col, { '狀態': '處理中', '開始處理': now, '處理次數': tries });
      const setting = parseSetting(r[col['設定'] - 1]);
      return {
        ok: true,
        job: {
          no: Number(r[col['編號'] - 1]),
          name: String(r[col['原檔名'] - 1]),
          data: Utilities.base64Encode(bytes),
          size: setting.size,
          blank: setting.blank,
          chart: setting.chart,
          letters: setting.letters,
          color: setting.color,
          transpose: setting.semis,
          email: String(r[col['Email'] - 1]).trim(),
          line: String(r[col['LINE 編號'] - 1]).trim() !== '',
          tries: tries,
        },
      };
    }
    return { ok: true, job: null };
  } finally {
    lock.releaseLock();
  }
}

/**
 * 電腦傳回標好的譜：存檔、開連結、記錄；要 LINE 回覆的排進小幫手
 */
function jobDone(body) {
  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const sheet = jobSheet();
    const col = columns(sheet);
    const found = findRow(sheet, col, body.no);
    const r = found.values;
    const oldUrl = String(r[col['標好的譜'] - 1]).trim();
    if (r[col['狀態'] - 1] === '完成' && oldUrl) {
      return { ok: true, url: oldUrl, cleanUrl: String(r[col['列印用的譜'] - 1]).trim(),
        editUrl: editUrl(String(r[col['改譜鑰匙'] - 1]).trim()), again: true };
    }

    const title = String(r[col['原檔名'] - 1]);
    const base = title.replace(/\.pdf$/i, '');
    const semis = parseSetting(r[col['設定'] - 1]).semis;
    if (semis) return transposeDone(sheet, col, found, body, title, base, semis);
    const url = saveResult(body.data, base + '-簡譜-橘框標記.pdf');
    let cleanUrl = '';
    if (body.clean) cleanUrl = saveResult(body.clean, base + '-簡譜-列印用.pdf');
    const values = {
      '狀態': '完成',
      '處理完成時間': new Date(),
      '標好的譜': url,
      '列印用的譜': cleanUrl,
      '結果摘要': String(body.summary || '').slice(0, 3000),
    };
    const lineId = String(r[col['LINE 編號'] - 1]).trim();
    if (lineId) {
      values['LINE 回覆'] = queueDoneLines(lineId, title, url, cleanUrl, Number(body.marks), body.chart === false);
    }
    setCells(sheet, found.row, col, values);
    return { ok: true, url: url, cleanUrl: cleanUrl };
  } finally {
    lock.releaseLock();
  }
}

/**
 * 移調的譜傳回來：存換好調的譜，另存原調譜（不公開）、產生改譜鑰匙；要 LINE 回覆的排進小幫手
 */
function transposeDone(sheet, col, found, body, title, base, semis) {
  const r = found.values;
  const url = saveResult(body.data, base + '-' + semiName(semis).replace(/ /g, '') + '.pdf');
  const values = {
    '狀態': '完成',
    '處理完成時間': new Date(),
    '標好的譜': url,
    '結果摘要': String(body.summary || '').slice(0, 3000),
  };
  let key = '';
  if (Array.isArray(body.xmls) && body.xmls.length) {
    const file = outFolder().createFile(
      Utilities.newBlob(JSON.stringify({ xmls: body.xmls }), 'application/json', base + '-原調譜.json'));
    key = (Utilities.getUuid() + Utilities.getUuid()).replace(/-/g, '').toLowerCase();
    values['原調譜'] = file.getUrl();
    values['改譜鑰匙'] = key;
  }
  const lineId = String(r[col['LINE 編號'] - 1]).trim();
  if (lineId) {
    let text = '平安！您在「五線譜加簡譜」傳的〈' + title + '〉已經換好調了（' + semiName(semis) + '）';
    text += '，請點連結下載：\n' + url;
    if (key) text += '\n\n有錯音的話，可以點這裡自己改，改好就能直接下載新的譜：\n' + editUrl(key);
    values['LINE 回覆'] = queueLine(lineId, text + '\n\n' + NOTICE_TRANSPOSE);
  }
  setCells(sheet, found.row, col, values);
  return { ok: true, url: url, editUrl: editUrl(key) };
}

function editUrl(key) {
  return key ? EDIT_PAGE + '#' + key : '';
}

/**
 * 電腦處理失敗：記錄原因；要 LINE 回覆的通知一聲
 */
function jobFailed(body) {
  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const sheet = jobSheet();
    const col = columns(sheet);
    const found = findRow(sheet, col, body.no);
    const r = found.values;
    const reason = String(body.reason || '沒有說明原因');
    const values = { '狀態': '失敗', '處理完成時間': new Date(), '結果摘要': reason.slice(0, 3000) };
    const lineId = String(r[col['LINE 編號'] - 1]).trim();
    const sent = String(r[col['LINE 回覆'] - 1]).trim();
    if (lineId && !sent) {
      const what = parseSetting(r[col['設定'] - 1]).semis ? '移調' : '標簡譜';
      const text = '平安！很抱歉，您在「五線譜加簡譜」傳的〈' + r[col['原檔名'] - 1] + '〉沒辦法自動' + what + '：' +
        reason + '。\n原檔已經留給維護的同工看看。';
      values['LINE 回覆'] = queueLine(lineId, text);
    }
    setCells(sheet, found.row, col, values);
    return { ok: true };
  } finally {
    lock.releaseLock();
  }
}

/**
 * 電腦寄完 Email（或寄失敗）回報結果
 */
function jobMailed(body) {
  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const sheet = jobSheet();
    const col = columns(sheet);
    const found = findRow(sheet, col, body.no);
    setCells(sheet, found.row, col, { 'Email 回覆': String(body.text || '').slice(0, 500) });
    return { ok: true };
  } finally {
    lock.releaseLock();
  }
}

/**
 * 第一次設定（指令碼屬性還沒有 KEY）時直接收下鑰匙；之後要帶原本的鑰匙才能改
 */
function setup(body) {
  const props = PropertiesService.getScriptProperties();
  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const current = props.getProperty('KEY');
    const values = {};
    if (current) {
      checkKey(body.key);
    } else {
      if (String(body.key || '').length < 32) throw new Error('鑰匙太短');
      values.KEY = String(body.key);
    }
    if (body.newKey) {
      if (String(body.newKey).length < 32) throw new Error('新鑰匙太短');
      values.KEY = String(body.newKey);
    }
    ['JOB_SHEET_ID', 'PARENT_FOLDER_ID', 'LINE_SHEET_ID'].forEach(function (name) {
      if (body[name]) values[name] = String(body[name]).trim();
    });
    props.setProperties(values);
  } finally {
    lock.releaseLock();
  }
  return check();
}

/**
 * 檢查設定的試算表、資料夾都打得開（「加工回覆區」沒有會在這時建好）
 */
function check() {
  const sheet = jobSheet();
  const col = columns(sheet);
  if (sheet.getMaxRows() > 1) {
    TIME_COLUMNS.forEach(function (name) {
      sheet.getRange(2, col[name], sheet.getMaxRows() - 1, 1).setNumberFormat(TIME_FORMAT);
    });
  }
  const folder = outFolder();
  const book = lineBook();
  if (!book.getSheetByName(USERS_TAB)) throw new Error('小幫手試算表裡找不到 ' + USERS_TAB + ' 分頁');
  if (!book.getSheetByName(SCHEDULE_TAB)) throw new Error('小幫手試算表裡找不到 ' + SCHEDULE_TAB + ' 分頁');
  return { ok: true, jobs: Math.max(sheet.getLastRow() - 1, 0), folder: folder.getName() };
}

/**
 * 標好的譜存到「加工回覆區」、開知道連結的人可檢視，回傳連結
 */
function saveResult(data, name) {
  const file = outFolder().createFile(
    Utilities.newBlob(Utilities.base64Decode(String(data)), 'application/pdf', name));
  try {
    file.setSharing(DriveApp.Access.ANYONE_WITH_LINK, DriveApp.Permission.VIEW);
  } catch (err) {
    console.warn('開連結失敗（資料夾本來就是知道連結的人可檢視的話不影響）：' + err.message);
  }
  return file.getUrl();
}

/**
 * 標好的通知：有列印用的一份就分兩則（橘框標記、列印用），回傳要記在「LINE 回覆」的文字
 */
function queueDoneLines(lineId, title, url, cleanUrl, marks, noChart) {
  const hello = '平安！您在「五線譜加簡譜」傳的〈' + title + '〉已經標好簡譜了';
  if (!cleanUrl) return queueLine(lineId, hello + '，請點連結下載：\n' + url + '\n\n' + NOTICE);

  let first = hello + '，分兩則傳給您。\n\n第 1 份有橘色記號：橘色圈、橘色框起來的地方電腦最沒把握，請對照五線譜確認：\n' + url;
  if (marks === 0) {
    first = hello + '，分兩則傳給您。\n\n第 1 份是核對用的，這次電腦沒有特別沒把握的地方，所以沒有橘色記號：\n' + url;
  }
  if (noChart) first += '\n\n' + NO_CHART;
  const second = '〈' + title + '〉第 2 份沒有橘色記號，方便印出來，自己手寫補上、改正：\n' + cleanUrl + '\n\n' + NOTICE_CLEAN;
  const a = queueLine(lineId, first);
  const b = queueLine(lineId, second);
  if (a === b) return a + '（2 則）';
  return a + '；' + b;
}

/**
 * 在小幫手的發送排程加一列文字訊息（人名欄留空，小幫手每 30 分鐘發一次 pending 的列）
 */
function queueLine(userId, text) {
  try {
    const sheet = lineBook().getSheetByName(SCHEDULE_TAB);
    const now = new Date();
    sheet.appendRow([now, userId, 'text', text, '', '', 'pending', now]);
    return '已排入小幫手 ' + Utilities.formatDate(now, TZ, 'MM/dd HH:mm');
  } catch (err) {
    console.error(err);
    return '排入小幫手失敗：' + err.message;
  }
}

/**
 * 小幫手 Users 分頁 B 欄（名稱）跟填的名字完全相同的 userId（不分大小寫、不管空白）
 */
function findLineIds(name) {
  const wanted = name.toLowerCase();
  if (wanted.length < 2 || /^[-—–_.]*$/.test(wanted)) return [];
  const sheet = lineBook().getSheetByName(USERS_TAB);
  const last = sheet.getLastRow();
  if (last < 2) return [];
  const rows = sheet.getRange(2, 1, last - 1, 2).getValues();
  const ids = [];
  rows.forEach(function (r) {
    const id = String(r[0]).trim();
    const who = String(r[1]).replace(/\s+/g, '').toLowerCase();
    if (id && who === wanted && ids.indexOf(id) < 0) ids.push(id);
  });
  return ids;
}

// 試算表的時區跟程式不同的話，寫進去的時間會差好幾個小時（新建的試算表常是美國時區）
function jobSheet() {
  const book = SpreadsheetApp.openById(prop('JOB_SHEET_ID'));
  if (book.getSpreadsheetTimeZone() !== TZ) book.setSpreadsheetTimeZone(TZ);
  return book.getSheets()[0];
}

function lineBook() {
  return SpreadsheetApp.openById(prop('LINE_SHEET_ID'));
}

function outFolder() {
  const parent = DriveApp.getFolderById(prop('PARENT_FOLDER_ID'));
  const found = parent.getFoldersByName(OUT_FOLDER);
  if (found.hasNext()) return found.next();
  return parent.createFolder(OUT_FOLDER);
}

/**
 * 標題名稱 → 第幾欄；缺的標題補在最後面（試算表欄位可以自己調順序）
 */
function columns(sheet) {
  let head = [];
  if (sheet.getLastColumn() > 0) {
    head = sheet.getRange(1, 1, 1, sheet.getLastColumn()).getValues()[0].map(function (v) {
      return String(v).trim();
    });
  }
  const missing = HEADERS.filter(function (h) { return head.indexOf(h) < 0; });
  if (missing.length) {
    sheet.getRange(1, head.length + 1, 1, missing.length).setValues([missing]).setFontWeight('bold');
    sheet.setFrozenRows(1);
    head = head.concat(missing);
  }
  const col = {};
  head.forEach(function (h, i) {
    if (h) col[h] = i + 1;
  });
  return col;
}

function appendRecord(sheet, col, values) {
  const row = [];
  for (let i = 0; i < sheet.getLastColumn(); i++) row.push('');
  Object.keys(values).forEach(function (name) {
    row[col[name] - 1] = values[name];
  });
  sheet.appendRow(row);
  formatTimes(sheet, sheet.getLastRow(), col, values);
}

function setCells(sheet, row, col, values) {
  Object.keys(values).forEach(function (name) {
    sheet.getRange(row, col[name]).setValue(values[name]);
  });
  formatTimes(sheet, row, col, values);
}

// 時間欄顯示到分鐘（不設的話有的格子只顯示日期）
function formatTimes(sheet, row, col, values) {
  Object.keys(values).forEach(function (name) {
    if (values[name] instanceof Date) sheet.getRange(row, col[name]).setNumberFormat(TIME_FORMAT);
  });
}

function findRow(sheet, col, no) {
  const data = sheet.getDataRange().getValues();
  for (let i = 1; i < data.length; i++) {
    if (Number(data[i][col['編號'] - 1]) === Number(no)) return { row: i + 1, values: data[i] };
  }
  throw new Error('找不到編號 ' + no);
}

/**
 * 移調的名稱：降 2 個半音、升 1 個半音
 */
function semiName(semis) {
  return (semis > 0 ? '升 ' : '降 ') + Math.abs(semis) + ' 個半音';
}

function settingText(size, blank, chart, letters, color, semis) {
  if (semis) return '移調：' + semiName(semis);
  let text = '數字 ' + size + ' 點、' + (blank ? '轉調前後留白' : '轉調前後照標');
  if (chart) text += '、附對照圖';
  if (letters) text += '、寫英文字';
  if (color) text += '、彩色';
  return text;
}

function parseSetting(text) {
  const s = String(text);
  const m = s.match(/數字 (\d+) 點/);
  let size = 8;
  if (m) size = Number(m[1]);
  let semis = 0;
  const n = s.match(/([升降]) (\d+) 個半音/);
  if (n) semis = (n[1] === '升' ? 1 : -1) * Number(n[2]);
  else if (s.indexOf('降全音') >= 0) semis = -2; // 2026-12-09 以前送的寫「降半音」「降全音」
  else if (s.indexOf('降半音') >= 0) semis = -1;
  return {
    size: size, blank: s.indexOf('照標') < 0, chart: s.indexOf('附對照圖') >= 0,
    letters: s.indexOf('英文字') >= 0, color: s.indexOf('彩色') >= 0, semis: semis,
    // 移調模式不寫簡譜；改成兩種模式之前送的移調譜（設定寫「先降半音、數字 8 點…」）有寫
    jianpu: !semis || m !== null,
  };
}

function fileId(url) {
  const m = String(url).match(/\/d\/([\w-]+)/);
  if (!m) throw new Error('原檔連結格式不對');
  return m[1];
}

function isPdf(bytes) {
  const head = [0x25, 0x50, 0x44, 0x46]; // %PDF
  const limit = Math.min(bytes.length - 4, 1024);
  for (let i = 0; i <= limit; i++) {
    if (bytes[i] === head[0] && bytes[i + 1] === head[1] && bytes[i + 2] === head[2] && bytes[i + 3] === head[3]) {
      return true;
    }
  }
  return false;
}

// 使用者填的字開頭是 = + - @ 的話，試算表會當成公式
function safe(text) {
  if (/^[=+\-@]/.test(text)) return "'" + text;
  return text;
}

function prop(name) {
  const value = PropertiesService.getScriptProperties().getProperty(name);
  if (!value) throw new Error('指令碼屬性還沒設定 ' + name);
  return value;
}

function checkKey(key) {
  const real = PropertiesService.getScriptProperties().getProperty('KEY');
  if (!real || String(key || '') !== real) throw new Error('鑰匙不對');
}

function refuse(message) {
  const err = new Error(message);
  err.refused = true;
  throw err;
}

function reply(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

/**
 * 部署後在編輯器執行一次這個函式、按「允許」授權，網頁才收得到（不會改任何資料）
 */
function authorize() {
  DriveApp.getRootFolder();
  console.log('授權完成');
}
