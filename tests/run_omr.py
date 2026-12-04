"""成績單（tests/accuracy.py）要用的 Audiveris 辨識檔：把測試譜都跑過 Audiveris 存起來，已經有的跳過。
- 掃描的譜、讀不到音符的電子檔：原稿直接給 Audiveris，辨識檔存到 _test/辨識檔/
- 標得出來的電子檔：先轉成 300 dpi 灰階圖片（假掃描）存到 _test/假掃描/，辨識檔也存在那裡

用法：python tests/run_omr.py [--audiveris Audiveris.exe 的路徑] [第幾組 共幾組]
  第幾組 共幾組：分給幾個程式同時跑，例如開兩個視窗各跑 0 2、1 2（每個約用 1 GB 記憶體）
  Audiveris 找法跟 scan2jianpu.py 一樣：--audiveris → 環境變數 AUDIVERIS → 預設安裝位置
很慢（每頁約 20 秒）。Audiveris 換版本時，把 _test/辨識檔/、_test/假掃描/ 裡的 .omr 刪掉重跑。
"""
import json
import os
import sys
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import scan2jianpu  # noqa: E402
import staff2jianpu  # noqa: E402

fitz = staff2jianpu.fitz
T = os.path.join(ROOT, "_test")


def fake_scan(src, dst, dpi=300):
    """電子檔每一頁轉成灰階圖片，存成一樣大小的 PDF（像掃描的譜）"""
    doc = fitz.open(src)
    out = fitz.open()
    for page in doc:
        pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
        p = out.new_page(width=page.rect.width, height=page.rect.height)
        p.insert_image(p.rect, pixmap=pix)
    out.save(dst, deflate=True)
    doc.close()
    out.close()


def jobs():
    """要跑的 [(種類, 原稿, 給 Audiveris 的 PDF, 辨識檔)]，大的先跑；回傳時一起給每份的頁數"""
    expected = json.load(open(os.path.join(ROOT, "tests", "expected.json"), encoding="utf-8"))
    todo = []
    for name in sorted(os.listdir(os.path.join(T, "原稿"))):
        base = os.path.splitext(name)[0]
        src = os.path.join(T, "原稿", name)
        kind = expected.get(name, {}).get("結果")
        if kind == "標得出來":
            fake = os.path.join(T, "假掃描", name)
            todo.append(("假掃描", src, fake, os.path.join(T, "假掃描", base + "-辨識.omr")))
        else:
            todo.append(("原稿", src, src, os.path.join(T, "辨識檔", base + "-辨識.omr")))
    pages = {}
    for job in todo:
        doc = fitz.open(job[1])
        pages[job[1]] = len(doc)
        doc.close()
    order = {"原稿": 0, "假掃描": 1}
    todo.sort(key=lambda j: (order[j[0]], -pages[j[1]]))
    return todo, pages


def main():
    args = sys.argv[1:]
    given = None
    if "--audiveris" in args:
        i = args.index("--audiveris")
        given = args[i + 1]
        del args[i:i + 2]
    me, total = 0, 1
    if len(args) >= 2:
        me, total = int(args[0]), int(args[1])
    exe = scan2jianpu.find_audiveris(given)
    if not exe:
        sys.exit("找不到 Audiveris：用 --audiveris 或環境變數 AUDIVERIS 指定 Audiveris.exe 的位置")
    os.makedirs(os.path.join(T, "辨識檔"), exist_ok=True)
    os.makedirs(os.path.join(T, "假掃描"), exist_ok=True)
    todo, pages = jobs()
    for i, (kind, src, pdf, omr) in enumerate(todo):
        if i % total != me or os.path.exists(omr):
            continue
        name = os.path.basename(src)
        if kind == "假掃描" and not os.path.exists(pdf):
            fake_scan(src, pdf)
        t = time.time()
        data = scan2jianpu.run_audiveris(exe, pdf, lambda *a: None, timeout=3600)
        sec = time.time() - t
        if data is None:
            print(f"失敗 {kind} {name}（{pages[src]} 頁，{sec:.0f} 秒）", flush=True)
            continue
        with open(omr, "wb") as f:
            f.write(data)
        print(f"完成 {kind} {name}（{pages[src]} 頁，{sec:.0f} 秒）", flush=True)
    print(f"第 {me} 組全部跑完", flush=True)


if __name__ == "__main__":
    main()
