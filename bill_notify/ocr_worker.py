"""Run PaddleOCR for a batch of documents in an isolated process."""

import json
import os
import sys
from pathlib import Path


def main(options: str) -> None:
    # Keep native Paddle logging away from the parent process's response pipe.
    with os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8") as replies:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        Path(os.environ["PADDLE_PDX_CACHE_HOME"]).mkdir(parents=True, exist_ok=True)

        from paddleocr import PaddleOCR

        ocr = PaddleOCR(**json.loads(options))
        for request in sys.stdin:
            pdf_path, output_path = json.loads(request)
            error = None
            try:
                lines = []
                for page in ocr.predict_iter(pdf_path):
                    lines.extend(page["rec_texts"])
                Path(output_path).write_text("\n".join(lines), encoding="utf-8")
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            print(json.dumps(error), file=replies, flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
