"""掃描的譜排隊處理的測試：假的收件服務（gas_mock.js 跑真的 gas-scan/Code.js）＋ scan_queue.py。
鑰匙（keyring）、寄信（smtplib）、Audiveris 都攔掉，不會連到 Google、不會寄信；Audiveris 改讀 _test/辨識檔/ 裡現成的 .omr。
移調模式的辨識（Audiveris＋homr）也攔掉，改讀 _test/移調試驗/校對/ 裡現成的原調 MusicXML（要裝 verovio）。
要有 node。用法：python tests/scan_queue_test.py（約 1 分鐘）"""
import base64
import email
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
scratch = tempfile.mkdtemp(prefix="scan_queue_test_")
sys.path.insert(0, repo)
os.environ["LOCALAPPDATA"] = os.path.join(scratch, "appdata")  # 紀錄檔寫到暫存資料夾

import fitz  # noqa: E402
import keyring  # noqa: E402
import smtplib  # noqa: E402

with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    PORT = _s.getsockname()[1]
URL = f"http://127.0.0.1:{PORT}/"
store = {}
keyring.get_password = lambda svc, name: store.get(name)
keyring.set_password = lambda svc, name, value: store.__setitem__(name, value)
sent = []


class FakeSMTP:
    def __init__(self, host, port, timeout=None):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self):
        pass

    def login(self, user, pw):
        assert user == "sender@example.com" and pw == "apppass", "登入資料不對"

    def send_message(self, msg):
        sent.append(msg)


smtplib.SMTP = FakeSMTP

import scan_queue  # noqa: E402

scan_queue.find_audiveris = lambda given: "Audiveris.exe"

dump_dir = os.path.join(scratch, "mockdump")
os.makedirs(dump_dir, exist_ok=True)
mock = subprocess.Popen(["node", os.path.join(repo, "tests", "gas_mock.js"), os.path.join(repo, "gas-scan", "Code.js"), str(PORT), dump_dir])
time.sleep(1.5)
fails = []


def check(cond, what):
    print(("  OK  " if cond else "  XX  ") + what)
    if not cond:
        fails.append(what)


def post(body):
    try:
        return scan_queue.post(URL, body)
    except scan_queue.ServiceError as e:
        return {"ok": False, "error": str(e)}


def submit(path, **kw):
    with open(path, "rb") as f:
        data = base64.b64encode(f.read()).decode()
    body = dict(action="submit", name=os.path.basename(path), data=data, size=8, blank=True)
    body.update(kw)
    return post(body)


chart_pix = fitz.Pixmap(os.path.join(repo, "solfege-chart.png"))


def chart_rects(msg):
    """信的附件第一頁上，升降記號對照圖的位置（沒有就是空的）和頁面大小"""
    pdf = fitz.open(stream=next(msg.iter_attachments()).get_content(), filetype="pdf")
    pg = pdf[0]
    rects = [r for img in pg.get_images() if (img[2], img[3]) == (chart_pix.width, chart_pix.height)
             for r in pg.get_image_rects(img[0])]
    return rects, pg.rect


def mark_style(msg):
    """信的附件上標的字（Helvetica）：有哪些字、哪些顏色（0x1F4F9E = 預設的藍色）"""
    pdf = fitz.open(stream=next(msg.iter_attachments()).get_content(), filetype="pdf")
    chars, colors = set(), set()
    for pg in pdf:
        for b in pg.get_text("rawdict")["blocks"]:
            for line in b.get("lines", []):
                for sp in line["spans"]:
                    if "Helvetica" in sp["font"]:
                        for c in sp["chars"]:
                            if c["c"].strip():
                                chars.add(c["c"])
                                colors.add(sp["color"])
    return chars, colors


def get(**params):
    with urllib.request.urlopen(URL + "?" + urllib.parse.urlencode(params)) as res:
        return json.loads(res.read().decode("utf-8"))


def state():
    urllib.request.urlopen(URL + "dump").read()
    with open(os.path.join(dump_dir, "state.json"), encoding="utf-8") as f:
        return json.load(f)


try:
    T = os.path.join(repo, "_test", "原稿")
    OMR = os.path.join(repo, "_test", "辨識檔")
    good = os.path.join(T, "傳救恩到遙遠之地.pdf")
    good2 = os.path.join(T, "攜手同行.pdf")
    vector = os.path.join(T, "測試-感謝譜.pdf")
    print("設定")
    r = post({"action": "next", "key": "x" * 40})
    check(not r["ok"] and "鑰匙" in r["error"], "沒設定鑰匙時不能領工作：" + r["error"])
    key = "k" * 43
    r = post({"action": "setup", "key": key, "JOB_SHEET_ID": "job1", "PARENT_FOLDER_ID": "fold1", "LINE_SHEET_ID": "line1"})
    check(r["ok"] and r["folder"] == "加工回覆區", f"第一次設定收下鑰匙、建好加工回覆區：{r}")
    r = post({"action": "setup", "key": "y" * 43})
    check(not r["ok"], "已經有鑰匙，別的鑰匙不能再設定")
    store.update(url=URL, key=key, smtp_user="sender@example.com", smtp_pass="apppass")

    print("網頁送件")
    r = submit(good, email="A@Example.com ", lineName="王 小明", chart=True)
    check(r["ok"] and r["ways"] == ["Email", "LINE"] and r["ahead"] == 0, f"Email＋LINE：{r}")
    r = submit(good, lineName="李大同")
    check(not r["ok"] and "不只一位" in r["error"], f"同名兩位、沒填 Email 不收：{r}")
    r = submit(good2, lineName="陳不在", email="b@example.com", size=9, blank=False, letters=True, color=True)
    check(r["ok"] and r["ways"] == ["Email"] and "找不到" in r["note"] and r["ahead"] == 1, f"名字找不到但有 Email：{r}")
    r = submit(good, lineName="-")
    check(not r["ok"] and "找不到" in r["error"], f"名字是 - 不收：{r}")
    r = submit(os.path.join(repo, "og.png"), email="c@example.com")
    check(not r["ok"] and "PDF" in r["error"], f"不是 PDF 不收：{r}")
    r = submit(good)
    check(not r["ok"] and "Email" in r["error"], f"兩個都沒填不收：{r}")
    r = submit(good, email="bad@mail")
    check(not r["ok"] and "格式" in r["error"], f"Email 格式不對不收：{r}")
    r = submit(vector, lineName="mary chen")
    check(r["ok"] and r["ways"] == ["LINE"], f"英文名不分大小寫：{r}")
    r = submit(good, email="=cmd@x.com")
    check(r["ok"], "開頭是 = 的 Email 照收（存成文字）")
    for i in range(2):
        submit(vector, email="a@example.com")
    r = submit(vector, email="a@example.com")
    check(not r["ok"] and "一天最多" in r["error"], f"同一人一天第 4 份不收：{r}")
    s = state()
    head = s["job"][0]
    rows = [dict(zip(head, row)) for row in s["job"][1:]]
    check(len(rows) == 6, f"派工記錄 6 筆（實際 {len(rows)}）")
    check(rows[0]["Email"] == "a@example.com" and rows[0]["LINE 姓名"] == "王小明" and rows[0]["LINE 編號"] == "Uaaa", "第 1 筆欄位")
    check(rows[0]["設定"] == "數字 8 點、轉調前後留白、附對照圖", "第 1 筆設定有附對照圖")
    check(rows[1]["設定"] == "數字 9 點、轉調前後照標、寫英文字、彩色" and rows[1]["LINE 編號"] == "",
          "第 2 筆設定（英文字、彩色）、沒有 LINE 編號")
    check(all(r["狀態"] == "待處理" for r in rows), "都是待處理")
    check(s["tz"]["JOB"] == "Asia/Taipei", "派工記錄的時區改成台北")
    t = head.index("收件時間") + 1
    check(all(s["formats"].get(f"{r},{t}") == "yyyy/MM/dd HH:mm" for r in range(2, 8)), "收件時間顯示到分鐘")

    print("電腦處理（Audiveris 用 _test/辨識檔/ 裡現成的 .omr）")
    omrs = {os.path.getsize(good): os.path.join(OMR, "傳救恩到遙遠之地-辨識.omr"),
            os.path.getsize(good2): os.path.join(OMR, "攜手同行-辨識.omr")}

    def fake_audiveris(exe, src, log, timeout=None, flat_pdf=None):
        assert timeout and timeout > 120
        p = omrs.get(os.path.getsize(src))
        if not p:
            return None
        with open(p, "rb") as f:
            return f.read()

    scan_queue.run_audiveris = fake_audiveris

    class A:
        max = 10
        audiveris = None

    rc = scan_queue.cmd_run(A())
    check(rc == 0, "run 結束碼 0")
    s = state()
    rows = [dict(zip(head, row)) for row in s["job"][1:]]
    for r in rows:
        print(f"    #{r['編號']} {r['原檔名']} {r['狀態']} 次數={r['處理次數']} Email回覆={r['Email 回覆']!r} LINE回覆={r['LINE 回覆']!r}")
        print("       摘要：" + str(r["結果摘要"]).replace("\n", " | ")[:200])
    check([r["狀態"] for r in rows] == ["完成", "完成", "失敗", "完成", "失敗", "失敗"], "狀態：完成、完成、失敗、完成、失敗、失敗")
    check(rows[0]["LINE 回覆"].startswith("已排入小幫手") and rows[0]["LINE 回覆"].endswith("（2 則）")
          and rows[0]["Email 回覆"].startswith("已寄出") and rows[0]["Email 回覆"].endswith("（2 封）"), "第 1 筆 LINE 2 則、Email 2 封")
    check(rows[1]["LINE 回覆"] == "" and rows[1]["Email 回覆"].endswith("（2 封）"), "第 2 筆只寄 Email（2 封）")
    check(all(r["列印用的譜"] for r in rows if r["狀態"] == "完成"), "完成的都有列印用的譜")
    check(rows[2]["LINE 回覆"].startswith("已排入") and rows[2]["Email 回覆"] == "", "第 3 筆（失敗）只發 LINE")
    sched = s["schedule"][1:]
    check(len(sched) == 3 and all(x[1] in ("Uaaa", "Ueee") and x[2] == "text" and x[6] == "pending" and len(x) == 8 for x in sched), "小幫手排程 3 列，格式對")
    check("第 1 份有橘色記號" in sched[0][3] and "第 2 份沒有橘色記號" in sched[1][3] and "沒辦法自動標簡譜" in sched[2][3],
          "LINE：完成的分兩則（橘框標記、列印用），失敗的一則")
    for x in sched:
        print("    LINE → " + x[1] + "：" + x[3].replace("\n", " | "))
    for suffix in ("-簡譜-橘框標記.pdf", "-簡譜-列印用.pdf"):
        outs = [f for f in s["files"].values() if f["name"].endswith(suffix)]
        check(len(outs) == 3 and all(f["sharing"] == "ANYONE_WITH_LINK/VIEW" and f["folder"] == "加工回覆區" for f in outs),
              f"{suffix} 3 份存在加工回覆區、開了連結")
    check(len(sent) == 8, f"寄了 8 封信：完成 3 份各 2 封、失敗 2 封（實際 {len(sent)}）")
    for m in sent:
        atts = [p.get_filename() for p in m.iter_attachments()]
        print(f"    信 → {m['To']}：{m['Subject']}  附件={atts}")
    m = sent[0]
    body = m.get_body(("plain",)).get_content()
    print("    ---- 第 1 封內文 ----\n" + "\n".join("    " + t for t in body.splitlines()))
    check([p.get_filename() for p in m.iter_attachments()] == ["傳救恩到遙遠之地-簡譜-橘框標記.pdf"], "第 1 封附件檔名")
    check([p.get_filename() for p in sent[1].iter_attachments()] == ["傳救恩到遙遠之地-簡譜-列印用.pdf"], "第 2 封附件檔名")
    print("    ---- 第 2 封內文 ----\n" + "\n".join("    " + t for t in sent[1].get_body(("plain",)).get_content().splitlines()))
    orange = []
    for msg in sent[:2]:
        pdf = fitz.open(stream=next(msg.iter_attachments()).get_content(), filetype="pdf")
        orange.append(sum(1 for pg in pdf for d in pg.get_drawings() if d.get("color") and
                          all(abs(a - b) < .01 for a, b in zip(d["color"], (1.0, 0.5, 0.0)))))
    check(orange[0] > 0 and orange[1] == 0, f"橘框標記那份有橘色記號、列印用那份沒有：{orange}")
    check(len(chart_rects(sent[0])[0]) == 1 and len(chart_rects(sent[1])[0]) == 1, "有勾對照圖：兩份第一頁都有對照圖")
    check(len(chart_rects(sent[4])[0]) == 0, "沒勾對照圖：沒有對照圖")
    digits, letters = set("1234567"), set("drmfslt")
    chars, colors = mark_style(sent[0])
    check(chars & digits and not chars & letters and colors == {0x1F4F9E}, f"預設：藍色數字（字={sorted(chars)} 顏色={colors}）")
    chars, colors = mark_style(sent[2])
    check(chars & letters and not chars & digits and colors and 0 not in colors,
          f"選英文字、彩色：彩色英文字（字={sorted(chars)} 顏色={colors}）")
    raw = sent[0].as_bytes()
    check(email.message_from_bytes(raw)["From"] is not None, "寄件人有寫")
    with open(os.path.join(dump_dir, "mail1.eml"), "wb") as f:
        f.write(raw)

    print("同一份重複回報完成，不會多存一份")
    r = post({"action": "done", "key": key, "no": 1, "data": "JVBERg==", "summary": "x"})
    check(r["ok"] and r.get("again") and r.get("cleanUrl"), f"第二次 done 回原本的兩個連結：{r}")

    print("電腦都有把握（沒有橘色記號）的譜")
    calm = os.path.join(T, "一生約定.pdf")
    omrs[os.path.getsize(calm)] = os.path.join(OMR, "一生約定-辨識.omr")
    sent.clear()
    submit(calm, lineName="王小明", email="e@example.com", chart=True)
    scan_queue.cmd_run(A())
    s = state()
    last_line = s["schedule"][-2][3]
    first_mail = sent[0].get_body(("plain",)).get_content()
    second_mail = sent[1].get_body(("plain",)).get_content()
    check("第 1 份是核對用的" in last_line and "沒有特別沒把握" in first_mail and "另一封信" not in second_mail,
          "沒有橘色記號時，LINE 和信都說這次沒有橘色記號")
    rects, page = chart_rects(sent[1])
    check(len(rects) == 1 and rects[0].width / page.width > 0.18, f"大張的掃描頁，對照圖跟著放大：寬 {rects[0].width:.0f}／頁寬 {page.width:.0f}")

    print("第一頁左上角沒有空位放對照圖")
    full = os.path.join(T, "THE LORD BLESS YOU AND KEEP YOU.pdf")
    omrs[os.path.getsize(full)] = os.path.join(OMR, "THE LORD BLESS YOU AND KEEP YOU-辨識.omr")
    sent.clear()
    r = submit(full, lineName="王小明", email="f@example.com", chart=True)
    check(r["ok"], f"送件：{r}")
    scan_queue.cmd_run(A())
    s = state()
    last = dict(zip(head, s["job"][-1]))
    first_line = s["schedule"][-2][3]
    first_mail = sent[0].get_body(("plain",)).get_content()
    check(last["狀態"] == "完成" and "沒有空位" in last["結果摘要"], f"派工記錄寫沒有空位：{last['結果摘要'][:80]}")
    check("沒有加上升降記號對照圖" in first_line and "沒有加上升降記號對照圖" in first_mail, "LINE 第 1 則和第 1 封信都說沒有加上對照圖")
    check(len(chart_rects(sent[0])[0]) == 0, "沒有硬放對照圖")

    print("移調模式（只移調，不寫簡譜）")
    import omr_merge
    original = os.path.join(repo, "_test", "移調試驗", "校對", "輕聲盼望-原調.musicxml")
    with open(original, encoding="utf-8") as f:
        original_xml = f.read()
    seen = []

    def fake_recognize(pdf, exe, homr_python=None, log=print, timeout=None, skipped=None):
        assert timeout and timeout > 120
        seen.append(os.path.getsize(pdf))
        if os.path.getsize(pdf) == os.path.getsize(vector):
            return []
        skipped += [3, 5]  # 一頁一頁認時有兩頁認不出來
        return [original_xml]

    omr_merge.recognize = fake_recognize
    sent.clear()
    r = submit(good, lineName="mary chen", email="t@example.com", transpose=3, color=True)
    check(r["ok"] and r["ways"] == ["Email", "LINE"], f"送件（升 3 個半音）：{r}")
    r = submit(vector, email="u@example.com", transpose=-2)
    check(r["ok"], f"送件（降 2 個半音，認不出來的譜）：{r}")
    r = submit(calm, email="v@example.com", transpose=7)
    check(r["ok"], f"送件（超過 6 個半音，當成一般掃描）：{r}")
    s = state()
    rows = [dict(zip(head, row)) for row in s["job"][1:]]
    check(rows[-3]["設定"] == "移調：升 3 個半音" and rows[-2]["設定"] == "移調：降 2 個半音"
          and rows[-1]["設定"] == "數字 8 點、轉調前後留白", f"設定欄記下移調：{[x['設定'] for x in rows[-3:]]}")
    scan_queue.cmd_run(A())
    check(len(seen) == 2, f"只有移調的兩份走兩個程式合用的辨識（實際 {len(seen)} 份）")
    s = state()
    rows = [dict(zip(head, row)) for row in s["job"][1:]]
    t, bad, plain = rows[-3], rows[-2], rows[-1]
    print(f"    #{t['編號']} {t['狀態']} 摘要：{t['結果摘要']}")
    edit_key = str(t["改譜鑰匙"])
    skip = "原稿第 3、5 頁電腦認不出樂譜，沒有換調"
    check(t["狀態"] == "完成" and t["結果摘要"] == f"升 3 個半音；7 頁；{skip}",
          "移調的譜完成，摘要寫升 3 個半音、頁數（沒有數字個數）、哪幾頁認不出來")
    check(len(edit_key) == 64 and all(c in "0123456789abcdef" for c in edit_key) and t["原調譜"], "有原調譜和 64 碼的改譜鑰匙")
    check(t["列印用的譜"] == "", "移調的譜只有一份（沒有列印用的另一份）")
    outs = [f for f in s["files"].values() if f["name"] == "傳救恩到遙遠之地-升3個半音.pdf"]
    check(len(outs) == 1 and outs[0]["sharing"] == "ANYONE_WITH_LINK/VIEW", "換好調的譜存好、開了連結")
    raw = [f for f in s["files"].values() if f["name"].endswith("-原調譜.json")]
    check(len(raw) == 1 and not raw[0].get("sharing"), "原調譜存好、沒有開連結")
    line = s["schedule"][-1][3]
    print("    LINE → " + line.replace("\n", " | "))
    check("換好調了（升 3 個半音）" in line and "edit.html#" + edit_key in line and "可能有少數錯音" in line
          and "簡譜" not in line.replace("五線譜加簡譜", ""), "LINE 有換好調的譜和改譜連結，沒提簡譜")
    check(bad["狀態"] == "失敗" and "沒辦法自動移調：" in sent[1].get_body(("plain",)).get_content(),
          f"認不出來的譜：失敗、寄信說沒辦法移調（{bad['狀態']}）")
    check(plain["狀態"] == "完成" and plain["列印用的譜"] and not plain["改譜鑰匙"], "不認得的移調當一般掃描處理")
    m = sent[0]
    body = m.get_body(("plain",)).get_content()
    print("    ---- 移調的信 ----\n" + "\n".join("    " + x for x in body.splitlines()))
    check([p.get_filename() for p in m.iter_attachments()] == ["傳救恩到遙遠之地-升3個半音.pdf"], "信的附件檔名")
    first_page = fitz.open(stream=next(m.iter_attachments()).get_content(), filetype="pdf")[0].get_text().replace("\n", "")
    check(skip + "。" in body and skip in first_page, "認不出來的頁：信裡和譜的第一頁都有寫")
    check("換好調了（升 3 個半音）" in m["Subject"] and "edit.html#" + edit_key in body
          and "簡譜" not in body.replace("五線譜加簡譜", ""), "信的主旨、改譜連結，沒提簡譜")
    chars, colors = mark_style(m)
    check(not chars, f"送件帶了彩色也不寫簡譜：譜上沒有簡譜數字（{sorted(chars)}）")

    print("設定欄的移調（新舊寫法）")
    js = ("const vm = require('vm'); const c = {}; vm.createContext(c);"
          "vm.runInContext(require('fs').readFileSync(process.argv[1], 'utf8'), c);"
          "console.log(JSON.stringify(process.argv.slice(2).map((t) => vm.runInContext('parseSetting(' + JSON.stringify(t) + ')', c))));")
    texts = ["移調：降半音", "移調：降全音", "先降半音、數字 8 點、轉調前後留白", "移調：升 6 個半音", "移調：降 4 個半音",
             "數字 8 點、轉調前後留白、附對照圖"]
    out = subprocess.run(["node", "-e", js, os.path.join(repo, "gas-scan", "Code.js")] + texts,
                         capture_output=True, text=True, encoding="utf-8").stdout
    got = [(x["semis"], x["jianpu"]) for x in json.loads(out)]
    check(got == [(-1, False), (-2, False), (-1, True), (6, False), (-4, False), (0, True)],
          f"舊的「降半音」「降全音」、新的「升 6 個半音」都讀得對：{got}")

    print("改譜頁拿原調譜")
    r = get(score=edit_key)
    check(r["ok"] and r["xmls"] == [original_xml] and r["semis"] == 3 and r["title"] == "傳救恩到遙遠之地"
          and r["jianpu"] is False, f"鑰匙對：拿到原調譜和設定（{ {k: v for k, v in r.items() if k != 'xmls'} }）")
    r = get(score="0" * 64)
    check(not r["ok"] and "找不到" in r["error"], f"鑰匙不對：找不到（{r}）")
    r = get(score="abc")
    check(not r["ok"] and "網址不完整" in r["error"], f"鑰匙格式不對（{r}）")
    r = get()
    check(r["ok"] and "service" in r and "xmls" not in r, "沒帶鑰匙：只回服務名稱")
    r = post({"action": "done", "key": key, "no": t["編號"], "data": "JVBERg==", "summary": "x"})
    check(r["ok"] and r.get("again") and r.get("editUrl", "").endswith(edit_key), f"重複回報完成，回原本的改譜連結：{r}")

    print("卡在處理中")
    submit(good, email="d@example.com")
    r = post({"action": "next", "key": key})
    no = r["job"]["no"]
    check(r["job"]["tries"] == 1, "第一次領")
    r = post({"action": "next", "key": key})
    check(r["job"] is None, "處理中的不會馬上再給")
    urllib.request.urlopen(URL + "age").read()
    r = post({"action": "next", "key": key})
    check(r["job"] and r["job"]["no"] == no and r["job"]["tries"] == 2, "超過 3 小時再給一次（第 2 次）")
    urllib.request.urlopen(URL + "age").read()
    sent.clear()
    scan_queue.cmd_run(A())
    s = state()
    rows = [dict(zip(head, row)) for row in s["job"][1:]]
    last = rows[-1]
    check(last["狀態"] == "失敗" and "好幾次" in last["結果摘要"] and len(sent) == 1, f"第 3 次就放棄、寄失敗通知：{last['狀態']} {last['結果摘要']}")
    print("    失敗信：" + sent[0].get_body(("plain",)).get_content().replace("\n", " | "))
finally:
    mock.terminate()
    time.sleep(0.5)
    shutil.rmtree(scratch, ignore_errors=True)  # 裡面有標好的測試譜（有著作權）

print()
print("全部通過" if not fails else f"有 {len(fails)} 項沒過：{fails}")
sys.exit(1 if fails else 0)
