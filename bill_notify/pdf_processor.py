"""PDF Processor - Extract text from PDFs using PaddleOCR"""

import json
import logging
import os
import subprocess
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from io import BytesIO
from pathlib import Path
from pypdf import PdfReader, PdfWriter
from bill_notify.interfaces import PasswordProvider
from bill_notify.exceptions import PDFProcessingError


logger = logging.getLogger(__name__)


class PDFProcessor:
    """PDF Processor with PaddleOCR text extraction"""

    def __init__(
        self,
        password_provider: PasswordProvider,
        ocr_cache_dir: Path | str | None = None,
        lang: str = "chinese_cht",
        text_detection_model_name: str | None = None,
        text_recognition_model_name: str | None = None,
        cpu_threads: int | None = None,
        download_dir: Path | str = "downloads",
    ):
        self.password_provider = password_provider
        self.download_dir = Path(download_dir).resolve()
        self.ocr_cache_dir = Path(ocr_cache_dir or "./.cache/paddlex").expanduser()
        self.ocr_kwargs = {
            "use_doc_orientation_classify": False,
            "use_doc_unwarping": False,
            "use_textline_orientation": False,
        }
        if text_detection_model_name is not None:
            self.ocr_kwargs["text_detection_model_name"] = text_detection_model_name
        if text_recognition_model_name is not None:
            self.ocr_kwargs["text_recognition_model_name"] = text_recognition_model_name
        if cpu_threads is not None:
            self.ocr_kwargs["cpu_threads"] = cpu_threads
        if text_detection_model_name is None and text_recognition_model_name is None:
            self.ocr_kwargs["lang"] = lang
        self._ocr_stack = None
        self._ocr_worker = None

    @contextmanager
    def ocr_session(self):
        """Reuse the worker across documents and close it at the end of the batch."""
        if self._ocr_stack is not None:
            yield
            return

        with ExitStack() as stack:
            self._ocr_stack = stack
            try:
                yield
            finally:
                self._ocr_stack = None
                self._ocr_worker = None

    def _start_ocr_worker(self):
        env = os.environ.copy()
        env["PADDLE_PDX_CACHE_HOME"] = str(self.ocr_cache_dir.resolve())
        env.setdefault("PADDLE_PDX_MODEL_SOURCE", "bos")
        env.setdefault("DISABLE_MODEL_SOURCE_CHECK", "True")
        worker = subprocess.Popen(
            [sys.executable, "-m", "bill_notify.ocr_worker", json.dumps(self.ocr_kwargs)],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        return worker

    @staticmethod
    def _close_ocr_worker(worker):
        try:
            worker.stdin.close()
            worker.wait(timeout=5)
        except (subprocess.TimeoutExpired, BrokenPipeError):
            worker.kill()
            worker.wait()
        finally:
            worker.stdout.close()

    def process_pdf(self, pdf_path: Path, sender_email: str = "") -> str:
        """
        Process PDF file and extract text using PaddleOCR.
        Args:
            pdf_path: PDF file path
            sender_email: Sender email for password lookup
        Returns:
            Extracted text from PDF
        Raises:
            PDFProcessingError: If PDF processing or OCR fails
        """
        if not pdf_path.exists():
            raise FileNotFoundError(f"PDF file does not exist: {pdf_path}")

        # Read PDF bytes
        try:
            pdf_bytes = pdf_path.read_bytes()
        except Exception as e:
            raise PDFProcessingError(
                f"Failed to read PDF file: {e}", original_error=e
            ) from e

        # Decrypt if needed
        processed_bytes = self._decrypt_if_needed(pdf_bytes, sender_email)

        if processed_bytes != pdf_bytes and pdf_path.parent.resolve() == self.download_dir:
            self._replace_download(pdf_path, processed_bytes)

        # Extract text with OCR
        return self._extract_text(processed_bytes)

    @staticmethod
    def _replace_download(pdf_path: Path, data: bytes) -> None:
        """Publish the decrypted file only after the entire write succeeds."""
        try:
            with tempfile.NamedTemporaryFile(
                dir=pdf_path.parent, delete_on_close=False
            ) as tmp:
                tmp.write(data)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, pdf_path)
        except OSError as exc:
            raise PDFProcessingError(
                f"Failed to replace downloaded PDF: {exc}", original_error=exc
            ) from exc

    def _decrypt_if_needed(
        self, pdf_bytes: bytes, sender_email: str
    ) -> bytes:
        """Decrypt PDF if it's encrypted. Retries on failure if interactive provider available."""
        try:
            reader = PdfReader(BytesIO(pdf_bytes))
        except Exception as e:
            raise PDFProcessingError(
                f"Failed to read PDF: {e}", original_error=e
            ) from e

        # If not encrypted, return as-is
        if not reader.is_encrypted:
            logger.debug("PDF is not encrypted")
            return pdf_bytes

        candidates = getattr(self.password_provider, "iter_passwords", None)
        attempted = False
        passwords = (
            candidates(sender_email) if candidates else self._legacy_passwords(sender_email)
        )
        for password in passwords:
            attempted = True
            if reader.decrypt(password):
                decrypted = self._write_decrypted_pdf(reader)
                if hasattr(self.password_provider, "save_password"):
                    self.password_provider.save_password(sender_email, password)
                logger.info("PDF decrypted successfully")
                return decrypted

        message = (
            "PDF decryption failed with provided passwords"
            if attempted else "PDF is encrypted and no password found"
        )
        raise PDFProcessingError(f"{message} for {sender_email}", original_error=None)

    def _legacy_passwords(self, sender_email: str):
        while password := self.password_provider.get_password(sender_email):
            yield password
            if not hasattr(self.password_provider, "clear_password"):
                return
            self.password_provider.clear_password(sender_email)

    def _write_decrypted_pdf(self, reader: PdfReader) -> bytes:
        """Write decrypted PDF to bytes"""
        writer = PdfWriter(clone_from=reader)

        output = BytesIO()
        writer.write(output)
        return output.getvalue()

    def _extract_text(self, pdf_bytes: bytes) -> str:
        """Extract text from PDF using PaddleOCR"""
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "document.pdf"
                path.write_bytes(pdf_bytes)
                output = path.with_suffix(".txt")
                with self.ocr_session():
                    if self._ocr_worker is None or self._ocr_worker.poll() is not None:
                        self._ocr_worker = self._start_ocr_worker()
                        self._ocr_stack.callback(self._close_ocr_worker, self._ocr_worker)
                    worker = self._ocr_worker
                    worker.stdin.write(json.dumps([str(path), str(output)]) + "\n")
                    worker.stdin.flush()
                    reply = worker.stdout.readline()
                    if not reply:
                        raise RuntimeError("OCR worker exited without returning a result")
                    if error := json.loads(reply):
                        raise RuntimeError(error)
                return output.read_text(encoding="utf-8")

        except Exception as e:
            raise PDFProcessingError(
                f"OCR text extraction failed: {e}", original_error=e
            ) from e

    def process_pdf_bytes(
        self, pdf_bytes: bytes, sender_email: str = ""
    ) -> str:
        """
        Process PDF bytes directly (for testing).
        Returns extracted text.
        """
        processed_bytes = self._decrypt_if_needed(pdf_bytes, sender_email)
        return self._extract_text(processed_bytes)
