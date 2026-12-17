# 五線譜加簡譜（Staff2Jianpu）：給 AI 的規矩

人要看的說明在 README.md（使用）、MAINTENANCE.md（維護、改程式），這裡只放 AI 做事的規矩；教會共通規則寫過的不重抄。

## 改完程式一定要跑測試

- 改了 `staff2jianpu.py`，或換了 PyMuPDF 版本，commit 之前一定跑 `.venv/Scripts/python -X utf8 tests/regress.py`，全部「相同」才能 commit
- 有「不同」：
  - 不是這次要改的譜也變了（尤其數字變少、完成訊息變了），就是改壞了，先修程式
  - 是這次刻意改的：看圖核對新結果是對的，跟使用者說哪幾份變了、為什麼，再跑 `--update`，`tests/expected.json` 跟程式放同一個 commit
- 回報給使用者時寫出測試結果（幾份相同、幾份不同），不要只說「測過了」
- 重大改版（Audiveris 換版本；改到判斷人聲、調號、音高、連結線、分聲部；換 PyMuPDF）還要跑成績單 `tests/accuracy.py`（MAINTENANCE.md「重大改版：成績單」），回報標對率、要手寫、每 100 個數字錯幾個，跟成績紀錄的上一次比。測試個案（`tests/cases.json`）由負責人跟 AI 說要換哪些，AI 來改
- 改到 `worker.js`、`index.html` 還要在本機測網頁版（MAINTENANCE.md「改程式之後怎麼確認」），測試時攔掉存檔服務（`script.google.com`），不要把測試譜存進教會雲端
- 改了 `gas-scan/Code.js` 或 `scan_queue.py`，commit 之前跑 `.venv/Scripts/python -X utf8 tests/scan_queue_test.py`，全部 OK 才能 commit
- 改了 `transpose2jianpu.py` 的換調（`region_interval`、`plain_spelling`、`transpose_xml`），commit 之前跑 `.venv/Scripts/python -X utf8 tests/transpose_test.py`，全部 OK 才能 commit
- 不要拿正式的掃描收件服務測試（測試譜會存進教會雲端、還會發 LINE、寄信）；要測正式的先問負責人，用負責人自己的名字和信箱

## 改判斷邏輯

- 原本讀得出來的譜要走原本的路：新的判斷只當退路（舊方法讀不出來時才用），或只補舊方法漏掉的。負責人的原話：「實在擔心增加判斷邏輯導致錯誤率提升」
- 新功能（例如讀掃描的譜）另外做一個按鈕，不要塞進原本的「選擇 PDF 檔」。負責人的原話：「新功能可以新增按鈕，不用做在同一個按鈕，避免影響到原有功能。功能測試完成後再討論合併按鈕。」
- 測試譜有著作權，不進 git（`_test/` 已排除）；`tests/expected.json` 只放數字個數、訊息和指紋
