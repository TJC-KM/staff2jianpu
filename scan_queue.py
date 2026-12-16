"""掃描的譜排隊處理（給維護的電腦用）。

網頁「掃描的譜」把 PDF 送到收件服務（gas-scan/）排隊，這支程式定時去領：
跑 Audiveris 認譜、用 scan2jianpu.py 標簡譜，標好的譜傳回收件服務（存到「02.詩譜/加工回覆區」，
要 LINE 回覆的由收件服務排進小幫手），要 Email 回覆的由這台電腦用 Gmail 寄出。
網頁的「移調」模式也排在同一個隊伍：Audiveris 和 homr 一起認（omr_merge.py），
移調、重新排版（transpose2jianpu.py，只移調、不寫簡譜），連辨識好的原調譜一起傳回去（改錯音頁用）。

  python scan_queue.py run              處理排隊中的譜（工作排程器定時跑這個）
  python scan_queue.py check            檢查設定和連線，不處理譜
  python scan_queue.py setup-service    設定收件服務網址、產生鑰匙（第一次、換電腦、重新部署時）
  python scan_queue.py setup-mail       設定寄信的 Gmail 帳號和應用程式密碼（--from-json 從別的程式的設定檔匯入）

網址、鑰匙、Gmail 應用程式密碼存在 Windows 認證管理員（keyring），不寫進任何檔案。
紀錄檔：%LOCALAPPDATA%\\Staff2Jianpu\\scan_queue.log
"""
import argparse
import base64
import getpass
import json
import logging
import logging.handlers
import os
import re
import secrets
import smtplib
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr

import keyring

from scan2jianpu import annotate_scan, find_audiveris, fitz, run_audiveris, user_notes

KEYRING = "staff2jianpu-scan"  # Windows 認證管理員裡的名稱
HOME = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "Staff2Jianpu")
SITE = "https://jianpu.liming-tjc.org/"
MAX_TRIES = 2  # 同一份領了這麼多次都沒做完（處理到一半電腦當掉、關機），就當失敗
MAX_ATTACH = 18 * 1024 * 1024  # Gmail 附件上限 25 MB，編碼後會大三分之一；超過只給連結
NOTICE = "這是電腦辨識掃描譜標的，可能有錯，請對照五線譜確認；橘色圈、橘色框起來的地方最沒把握。"
NOTICE_CLEAN = "這是電腦辨識掃描譜標的，可能有錯，請對照五線譜確認。"
NO_CHART = "第一頁左上角沒有空位，這次沒有加上升降記號對照圖。"
CHART = os.path.join(os.path.dirname(os.path.abspath(__file__)), "solfege-chart.png")
FOOTER = f"——\n這封信是「五線譜加簡譜」自動寄出的：{SITE}"
# 移調模式：升為正、降為負，各 1～6 個半音（跟 transpose2jianpu.py、收件服務一樣）
SEMI_NAME = {n: f"{'升' if n > 0 else '降'} {abs(n)} 個半音" for n in range(-6, 7) if n}
NOTICE_TRANSPOSE = "這是電腦辨識原譜後自動移調的譜，可能有少數錯音，請對照原譜確認。"

log = logging.getLogger("scan_queue")


class ServiceError(Exception):
    pass


def setup_logging():
    if log.handlers:
        return
    os.makedirs(HOME, exist_ok=True)
    log.setLevel(logging.INFO)
    file = logging.handlers.RotatingFileHandler(os.path.join(HOME, "scan_queue.log"), maxBytes=1_000_000,
                                                backupCount=3, encoding="utf-8")
    file.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(file)
    if sys.stderr:  # 工作排程器用 pythonw 跑，沒有主控台
        screen = logging.StreamHandler()
        screen.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(screen)


def post(url, body, timeout=300):
    """送 JSON 給收件服務，回傳它的回覆；失敗丟 ServiceError"""
    data = json.dumps(body).encode("utf-8")
    # text/plain：Apps Script 只收簡單的請求；轉址到 googleusercontent 時 urllib 會自動改用 GET 去拿回覆
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "text/plain;charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            text = res.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as e:
        raise ServiceError(f"連不到收件服務：{e}") from e
    try:
        reply = json.loads(text)
    except ValueError:
        raise ServiceError("收件服務回的不是預期的格式（部署後還沒授權？網址貼錯？）：" + text[:200]) from None
    if not reply.get("ok"):
        raise ServiceError(reply.get("error") or "收件服務沒說原因")
    return reply


def call(action, timeout=300, **fields):
    url = keyring.get_password(KEYRING, "url")
    key = keyring.get_password(KEYRING, "key")
    if not url or not key:
        raise ServiceError("還沒設定收件服務：先跑 python scan_queue.py setup-service")
    fields["action"] = action
    fields["key"] = key
    return post(url, fields, timeout)


def send_mail(to, subject, body, attach=None, attach_name=None):
    user = keyring.get_password(KEYRING, "smtp_user")
    password = keyring.get_password(KEYRING, "smtp_pass")
    if not user or not password:
        raise RuntimeError("還沒設定寄信帳號：先跑 python scan_queue.py setup-mail")
    msg = EmailMessage()
    msg["From"] = formataddr(("五線譜加簡譜", user))
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    if attach:
        msg.add_attachment(attach, maintype="application", subtype="pdf", filename=attach_name)
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=60) as smtp:
        smtp.starttls()
        gmail_login(smtp, user, password)
        smtp.send_message(msg)


def gmail_login(smtp, user, password):
    """登入 Gmail。帳號或應用程式密碼不對時，Gmail 回 535 就切斷連線，smtplib 接著換另一種方式登入才發現斷了，
    丟出來的是「Connection unexpectedly closed」，看起來像連不到 Gmail：改成登入失敗"""
    try:
        smtp.login(user, password)
    except smtplib.SMTPServerDisconnected:
        raise smtplib.SMTPAuthenticationError(535, "登入時 Gmail 切斷連線，多半是帳號或應用程式密碼不對")


def single_instance():
    """上一次還沒跑完（譜很多、Audiveris 很慢）就不要再開一個；回傳 None 表示已經有一個在跑"""
    path = os.path.join(HOME, "scan_queue.lock")
    f = open(path, "a+b")
    try:
        import msvcrt
    except ImportError:
        return f
    try:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        f.close()
        return None
    return f


def result_base(name):
    return re.sub(r"\.pdf$", "", name, flags=re.I)


def try_mail(job, subject, body, attach=None, attach_name=None):
    """寄一封 Email，回傳要記在派工記錄「Email 回覆」的文字（寄出時間或失敗原因）"""
    try:
        send_mail(job["email"], subject, body, attach, attach_name)
        text = "已寄出 " + time.strftime("%m/%d %H:%M")
        log.info(f"#{job['no']} Email {text}（{subject}）")
    except Exception as e:
        text = f"寄信失敗：{e}"
        log.error(f"#{job['no']} {text}")
    return text


def record_mail(job, texts):
    """把寄信結果記到派工記錄；兩封都在同一分鐘寄出就寫一次加「（2 封）」"""
    if len(texts) > 1 and len(set(texts)) == 1:
        text = texts[0] + f"（{len(texts)} 封）"
    else:
        text = "；".join(texts)
    try:
        call("mailed", no=job["no"], text=text)
    except ServiceError as e:
        log.error(f"#{job['no']} 回報寄信結果失敗：{e}")


def attach_or_link(pdf, url):
    """夠小就附在信裡，太大只給連結；回傳 (附件, 信裡說明檔案在哪的那句話)"""
    if len(pdf) <= MAX_ATTACH:
        if url:
            return pdf, f"譜附在這封信裡（也可以從這裡下載：{url} ）。"
        return pdf, "譜附在這封信裡。"
    return None, f"檔案太大沒辦法附在信裡，請從這裡下載：\n{url}"


def give_up(job, reason):
    log.warning(f"#{job['no']} 沒辦法標：{reason}")
    try:
        call("fail", no=job["no"], reason=reason)
    except ServiceError as e:
        log.error(f"#{job['no']} 回報失敗也失敗了：{e}（之後會再領到這份）")
        return
    if job["email"]:
        what = "移調" if job.get("transpose") in SEMI_NAME else "標簡譜"
        body = (f"平安！\n\n很抱歉，您在「五線譜加簡譜」網頁傳的〈{job['name']}〉沒辦法自動{what}：{reason}。\n"
                f"原檔已經留給維護的同工看看。\n\n{FOOTER}\n")
        record_mail(job, [try_mail(job, f"五線譜加簡譜：〈{job['name']}〉沒辦法{what}", body)])


def handle(job, exe):
    no = job["no"]
    log.info(f"#{no}〈{job['name']}〉開始處理（第 {job['tries']} 次）")
    if job["tries"] > MAX_TRIES:
        give_up(job, "處理了好幾次都沒有完成")
        return
    if job.get("transpose") in SEMI_NAME:
        handle_transpose(job, exe)
        return
    lines = []

    def note(text):
        lines.append(text)
        log.info(f"#{no} {text}")

    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "score.pdf")
        out = os.path.join(tmp, "out.pdf")
        clean_out = os.path.join(tmp, "clean.pdf")
        flat = os.path.join(tmp, "flat.pdf")
        with open(src, "wb") as f:
            f.write(base64.b64decode(job["data"]))
        try:
            with fitz.open(src) as doc:
                pages = doc.page_count
            omr = run_audiveris(exe, src, note, timeout=120 + 60 * pages, flat_pdf=flat)
            if omr is None:
                give_up(job, "電腦認不出這份譜（可能不是五線譜，或掃描得太模糊、太斜）")
                return
            chart = CHART if job.get("chart") else None
            if os.path.exists(flat):  # 照片歪的頁拉平過，標在拉平的譜上
                src = flat
            r = annotate_scan(src, out, omr, size=job["size"], blank_key_change=job["blank"], log=note,
                              pdf_clean=clean_out, chart=chart,
                              letters=job.get("letters", False), colored=job.get("color", False))
        except subprocess.TimeoutExpired:
            give_up(job, "電腦辨識太久，沒有完成")
            return
        except Exception:
            log.exception(f"#{no} 處理時出錯")
            give_up(job, "處理時發生錯誤")
            return
        if not r["numbers"]:
            give_up(job, "沒有讀到人聲的音符")
            return
        with open(out, "rb") as f:
            pdf = f.read()
        with open(clean_out, "rb") as f:
            clean = f.read()

    notes = user_notes(lines)
    summary = (f"{r['numbers']} 個數字，人聲譜表 {r['vocal']} 條；沒把握 {r['low']}、和弦少音 {r['chord']}、"
               f"分不出聲部 {r['voice']}、空小節 {r['empty']}")
    if r["chart"] is False:
        summary += "；第一頁左上角沒有空位放對照圖"
    if notes:
        summary += "\n" + "\n".join(notes)
    marks = r["low"] + r["chord"] + r["voice"] + r["empty"]
    try:
        reply = call("done", timeout=600, no=no, data=base64.b64encode(pdf).decode("ascii"),
                     clean=base64.b64encode(clean).decode("ascii"), marks=marks, chart=r["chart"], summary=summary)
    except ServiceError as e:
        log.error(f"#{no} 傳回標好的譜失敗：{e}（之後會再領到這份重做）")
        return
    log.info(f"#{no} 完成：{r['numbers']} 個數字")
    if not job["email"]:
        return

    base = result_base(job["name"])
    texts = []
    attach, where = attach_or_link(pdf, reply["url"])
    if marks:
        what = "這封是有橘色記號的一份：橘色圈、橘色框起來的地方電腦最沒把握，請對照五線譜確認。"
    else:
        what = "這封是核對用的一份。這次電腦沒有特別沒把握的地方，所以沒有橘色記號。"
    body = (f"平安！\n\n您在「五線譜加簡譜」網頁傳的〈{job['name']}〉已經標好簡譜了，分兩封信寄給您。\n\n"
            f"{what}{where}\n\n共標了 {r['numbers']} 個數字。\n")
    if r["chart"] is False:
        body += f"\n{NO_CHART}\n"
    if notes:
        body += "\n要請您核對、或自己手寫的地方：\n" + "\n".join("・" + t for t in notes) + "\n"
    body += f"\n{NOTICE}\n\n{FOOTER}\n"
    texts.append(try_mail(job, f"五線譜加簡譜：〈{job['name']}〉標好了（1/2 橘框標記）", body,
                          attach, base + "-簡譜-橘框標記.pdf"))

    attach, where = attach_or_link(clean, reply.get("cleanUrl", ""))
    body = f"平安！\n\n這封是〈{job['name']}〉沒有橘色記號的一份，方便印出來，自己手寫補上、改正。{where}\n\n"
    if marks:
        body += "要核對的地方寫在另一封信裡（有橘色記號的那份）。\n\n"
    body += f"{NOTICE_CLEAN}\n\n{FOOTER}\n"
    texts.append(try_mail(job, f"五線譜加簡譜：〈{job['name']}〉標好了（2/2 列印用）", body,
                          attach, base + "-簡譜-列印用.pdf"))
    record_mail(job, texts)


def skipped_note(skipped):
    """一頁一頁認時跳過的頁 → 印在譜上、寫在信裡的一句話；沒有跳過的頁回傳 None"""
    if not skipped:
        return None
    return "原稿第 " + "、".join(str(n) for n in skipped) + " 頁電腦認不出樂譜，沒有換調"


def handle_transpose(job, exe):
    """網頁的「移調」模式：兩個辨識程式合用 → 移調 → 重新排版（不寫簡譜）；原調譜一起傳回去給改錯音頁用"""
    from omr_merge import find_homr, recognize
    from transpose2jianpu import make
    no = job["no"]
    semis = job["transpose"]

    def note(text):
        log.info(f"#{no} {text}")

    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "score.pdf")
        with open(src, "wb") as f:
            f.write(base64.b64decode(job["data"]))
        try:
            with fitz.open(src) as doc:
                pages = doc.page_count
            skipped = []
            xmls = recognize(src, exe, find_homr(), log=note, timeout=120 + 150 * pages, skipped=skipped)
            if not xmls:
                give_up(job, "電腦認不出這份譜（可能不是五線譜，或掃描得太模糊、太斜）")
                return
            warn = skipped_note(skipped)
            pdf, r = make(xmls, semis, result_base(job["name"]), jianpu=False, log=note, warn=warn)
        except subprocess.TimeoutExpired:
            give_up(job, "電腦辨識太久，沒有完成")
            return
        except Exception:
            log.exception(f"#{no} 處理時出錯")
            give_up(job, "處理時發生錯誤")
            return
    if pdf is None:
        give_up(job, "換調之後排不出譜")
        return

    summary = f"{SEMI_NAME[semis]}；{r['pages']} 頁"
    if warn:
        summary += f"；{warn}"
    try:
        reply = call("done", timeout=600, no=no, data=base64.b64encode(pdf).decode("ascii"), xmls=xmls,
                     numbers=0, summary=summary)
    except ServiceError as e:
        log.error(f"#{no} 傳回換好調的譜失敗：{e}（之後會再領到這份重做）")
        return
    log.info(f"#{no} 完成：{SEMI_NAME[semis]}、{r['pages']} 頁")
    if not job["email"]:
        return

    attach, where = attach_or_link(pdf, reply["url"])
    body = f"平安！\n\n您在「五線譜加簡譜」網頁傳的〈{job['name']}〉已經換好調了（{SEMI_NAME[semis]}）。{where}\n"
    if warn:
        body += f"\n{warn}。\n"
    if reply.get("editUrl"):
        body += f"\n有錯音的話，可以點這裡自己改，改好就能直接下載新的譜：\n{reply['editUrl']}\n"
    body += f"\n{NOTICE_TRANSPOSE}\n\n{FOOTER}\n"
    name = result_base(job["name"]) + "-" + SEMI_NAME[semis].replace(" ", "") + ".pdf"
    record_mail(job, [try_mail(job, f"五線譜加簡譜：〈{job['name']}〉換好調了（{SEMI_NAME[semis]}）", body, attach, name)])


def cmd_run(args):
    setup_logging()
    lock = single_instance()
    if lock is None:
        log.info("上一次還在跑，這次跳過")
        return 0
    exe = find_audiveris(args.audiveris)
    if not exe:
        log.error("找不到 Audiveris，這次不領工作（安裝，或設環境變數 AUDIVERIS）")
        return 1
    count = 0
    for _ in range(args.max):
        try:
            job = call("next").get("job")
        except ServiceError as e:
            log.error(f"領工作失敗：{e}")
            return 1
        if not job:
            break
        handle(job, exe)
        count += 1
    if count:
        log.info(f"這次處理了 {count} 份")
    else:
        log.info("沒有排隊中的譜")
    return 0


def drive_id(text):
    """貼網址或 ID 都可以"""
    if not text:
        return None
    m = re.search(r"/(?:d|folders)/([\w-]+)", text)
    if m:
        return m.group(1)
    return text.strip()


def cmd_setup_service(args):
    url = (args.url or input("收件服務網址（https://script.google.com/macros/s/…/exec）：")).strip()
    if not re.match(r"^https://script\.google\.com/macros/s/[\w-]+/exec$", url):
        print("網址格式不對：要是部署後拿到的「網頁應用程式」網址，結尾是 /exec")
        return 1
    old = keyring.get_password(KEYRING, "key")
    fresh = secrets.token_urlsafe(32)
    body = {"action": "setup", "key": old or fresh}
    if old and args.new_key:
        body["newKey"] = fresh
    for name, value in (("JOB_SHEET_ID", args.job_sheet), ("PARENT_FOLDER_ID", args.folder),
                        ("LINE_SHEET_ID", args.line_sheet)):
        if value:
            body[name] = drive_id(value)
    try:
        r = post(url, body)
    except ServiceError as e:
        print(f"設定失敗：{e}")
        if "鑰匙不對" in str(e):
            print("收件服務已經有別的鑰匙：到 Apps Script 編輯器「專案設定 → 指令碼屬性」刪掉 KEY，再跑一次")
        return 1
    keyring.set_password(KEYRING, "url", url)
    keyring.set_password(KEYRING, "key", body.get("newKey") or body["key"])
    print(f"設定好了：派工記錄 {r['jobs']} 筆，回覆的檔案存在「{r['folder']}」")
    return 0


def cmd_setup_mail(args):
    if args.from_json:
        # 例如電池監控專案的 email_config.json：smtp_host、smtp_user、smtp_password
        with open(args.from_json, encoding="utf-8") as f:
            cfg = json.load(f)
        user = str(cfg.get("smtp_user") or "").strip()
        password = str(cfg.get("smtp_password") or "").replace(" ", "")
        if not user or not password:
            print("設定檔裡沒有 smtp_user 或 smtp_password")
            return 1
        if cfg.get("smtp_host", "smtp.gmail.com") != "smtp.gmail.com":
            print("只支援 Gmail（smtp.gmail.com）")
            return 1
    else:
        user = (args.user or input("寄信用的 Gmail 帳號：")).strip()
        password = getpass.getpass("這個帳號的應用程式密碼（16 個字母，打的時候不會顯示）：").replace(" ", "")
    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as smtp:
            smtp.starttls()
            gmail_login(smtp, user, password)
    except smtplib.SMTPAuthenticationError:
        print("登入失敗：帳號或應用程式密碼不對（帳號要打完整的 …@gmail.com；密碼要用應用程式密碼，不是登入 Gmail 的密碼）")
        return 1
    except OSError as e:
        print(f"連不到 Gmail：{e}")
        return 1
    keyring.set_password(KEYRING, "smtp_user", user)
    keyring.set_password(KEYRING, "smtp_pass", password)
    print("設定好了")
    if args.test:
        send_mail(user, "五線譜加簡譜：測試信", f"這是設定寄信時寄給自己的測試信。\n\n{FOOTER}\n")
        print(f"測試信已寄到 {user}")
    return 0


def cmd_check(args):
    ok = True
    exe = find_audiveris(args.audiveris)
    print("Audiveris：" + (exe or "找不到（安裝，或設環境變數 AUDIVERIS）"))
    ok = ok and bool(exe)
    try:
        r = call("check")
        print(f"收件服務：正常，派工記錄 {r['jobs']} 筆，回覆的檔案存在「{r['folder']}」")
    except ServiceError as e:
        print(f"收件服務：{e}")
        ok = False
    user = keyring.get_password(KEYRING, "smtp_user")
    if user and keyring.get_password(KEYRING, "smtp_pass"):
        print(f"寄信帳號：{user}")
    else:
        print("寄信帳號：還沒設定（python scan_queue.py setup-mail）")
        ok = False
    print(f"紀錄檔：{os.path.join(HOME, 'scan_queue.log')}")
    return 0 if ok else 1


def main():
    for stream in (sys.stdout, sys.stderr):
        if stream:
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description="掃描的譜排隊處理（給維護的電腦用）")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("run", help="處理排隊中的譜")
    p.add_argument("--max", type=int, default=10, help="一次最多處理幾份，預設 10")
    p.add_argument("--audiveris", help="Audiveris.exe 的路徑")
    p = sub.add_parser("check", help="檢查設定和連線")
    p.add_argument("--audiveris", help="Audiveris.exe 的路徑")
    p = sub.add_parser("setup-service", help="設定收件服務網址、產生鑰匙")
    p.add_argument("--url", help="收件服務的網頁應用程式網址（…/exec）")
    p.add_argument("--job-sheet", help="派工記錄試算表的網址或 ID（第一次設定、要換時才給）")
    p.add_argument("--folder", help="「02.詩譜」資料夾的網址或 ID")
    p.add_argument("--line-sheet", help="LINE 小幫手試算表的網址或 ID")
    p.add_argument("--new-key", action="store_true", help="換一把新鑰匙")
    p = sub.add_parser("setup-mail", help="設定寄信的 Gmail 帳號和應用程式密碼")
    p.add_argument("--user", help="Gmail 帳號")
    p.add_argument("--from-json", help="從別的程式的寄信設定檔匯入帳號和應用程式密碼（smtp_user、smtp_password）")
    p.add_argument("--test", action="store_true", help="設定好寄一封測試信給自己")
    args = ap.parse_args()
    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd == "check":
        return cmd_check(args)
    if args.cmd == "setup-service":
        return cmd_setup_service(args)
    if args.cmd == "setup-mail":
        return cmd_setup_mail(args)
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
