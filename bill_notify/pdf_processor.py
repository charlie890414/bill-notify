"""PDF Processor - Extract text from PDFs using PaddleOCR"""

import contextlib
import io
import logging
import os
import tempfile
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
        self.ocr_kwargs = {}
        if text_detection_model_name is not None:
            self.ocr_kwargs["text_detection_model_name"] = text_detection_model_name
        if text_recognition_model_name is not None:
            self.ocr_kwargs["text_recognition_model_name"] = text_recognition_model_name
        if cpu_threads is not None:
            self.ocr_kwargs["cpu_threads"] = cpu_threads
        if not self.ocr_kwargs:
            self.ocr_kwargs["lang"] = lang
        self._ocr = None  # Lazy initialization

    @property
    def ocr(self):
        """Lazy-load PaddleOCR on first use"""
        if self._ocr is None:
            self.ocr_cache_dir.mkdir(parents=True, exist_ok=True)
            os.environ["PADDLE_PDX_CACHE_HOME"] = str(self.ocr_cache_dir.resolve())
            os.environ.setdefault("PADDLE_PDX_MODEL_SOURCE", "bos")
            os.environ.setdefault("DISABLE_MODEL_SOURCE_CHECK", "True")

            logger.info(f"Using OCR model cache: {self.ocr_cache_dir}")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
                io.StringIO()
            ):
                from paddleocr import PaddleOCR

                self._ocr = PaddleOCR(**self.ocr_kwargs)
        return self._ocr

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

        # Try to decrypt with password (retry loop for interactive providers)
        while True:
            password = self.password_provider.get_password(sender_email)

            if not password:
                raise PDFProcessingError(
                    f"PDF is encrypted and no password found for {sender_email}",
                    original_error=None,
                )

            logger.info(f"Attempting decryption with password for {sender_email}")
            result = reader.decrypt(password)

            if result:
                logger.info("PDF decrypted successfully")
                if hasattr(self.password_provider, "save_password"):
                    self.password_provider.save_password(sender_email, password)
                return self._write_decrypted_pdf(reader)

            # Decryption failed - clear cached password so provider can prompt again
            logger.warning("Decryption failed, will prompt for correct password")

            # Try to clear and retry if the provider supports it
            if hasattr(self.password_provider, 'clear_password'):
                self.password_provider.clear_password(sender_email)
            else:
                raise PDFProcessingError(
                    f"PDF decryption failed with provided password for {sender_email}",
                    original_error=None,
                )

    def _write_decrypted_pdf(self, reader: PdfReader) -> bytes:
        """Write decrypted PDF to bytes"""
        writer = PdfWriter(clone_from=reader)

        output = BytesIO()
        writer.write(output)
        return output.getvalue()

    def _extract_text(self, pdf_bytes: bytes) -> str:
        """Extract text from PDF using PaddleOCR"""
        try:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                tmp.write(pdf_bytes)
                tmp.flush()
                tmp_path = tmp.name

            try:
                result = self.ocr.predict(tmp_path)
                all_text = []
                for page in result:
                    all_text.extend(page["rec_texts"])
                return "\n".join(all_text)
            finally:
                Path(tmp_path).unlink(missing_ok=True)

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
