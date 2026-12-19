"""Run PaddleOCR for one document in an isolated process."""

import json
import os
import sys
from pathlib import Path


def main(pdf_path: str, output_path: str, options: str) -> None:
    Path(os.environ["PADDLE_PDX_CACHE_HOME"]).mkdir(parents=True, exist_ok=True)

    from paddleocr import PaddleOCR

    ocr = PaddleOCR(**json.loads(options))
    lines = []
    for page in ocr.predict_iter(pdf_path):
        lines.extend(page["rec_texts"])
    Path(output_path).write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
