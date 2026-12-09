"""homr 一頁一頁認（omr_merge.homr_mxl() 叫的；要用 .venv-homr 的 Python，homr 跟主程式的套件分開裝）。
  .venv-homr/Scripts/python -X utf8 homr_pages.py <PDF> <存檔資料夾>
結果：<存檔資料夾>/page<第幾頁>.musicxml（認不出來的頁沒有檔）"""
import os
import shutil
import sys

from homr.main import ProcessingConfig, process_image
from homr.music_xml_generator import XmlGeneratorArguments
from homr.pdf_utils import render_pdf_to_image


def main():
    pdf, out = sys.argv[1], sys.argv[2]
    config = ProcessingConfig(False, False, False, False, -1, False, False, False, False)
    args = XmlGeneratorArguments()
    for i, image in enumerate(render_pdf_to_image(pdf)):
        try:
            xml = process_image(image, config, args)
        except Exception as e:  # noqa: BLE001  一頁認不出來（例如沒有五線譜的頁）就跳過
            print(f"第 {i + 1} 頁認不出來：{e}", flush=True)
            continue
        shutil.copy(xml, os.path.join(out, f"page{i + 1}.musicxml"))
        print(f"第 {i + 1} 頁好了", flush=True)


if __name__ == "__main__":
    main()
