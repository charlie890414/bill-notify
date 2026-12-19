"""Test PDF decryption - Verify decryption works correctly"""

import os
import sys
import tempfile
import types
from pathlib import Path

try:
    from pypdf import PdfWriter, PdfReader
    from reportlab.pdfgen import canvas
    import io
except ImportError:
    print("pypdf not installed. Install with: uv add pypdf")
    sys.exit(1)

from bill_notify.pdf_processor import PDFProcessor
from bill_notify.password_providers import YamlPasswordProvider, NoOpPasswordProvider
from bill_notify.exceptions import PDFProcessingError


def test_ocr_sets_cache_environment_before_import(tmp_path, monkeypatch):
    """PaddleOCR should use the configured persistent cache directory."""
    captured = {}

    class FakePaddleOCR:
        def __init__(self, **kwargs):
            captured["kwargs"] = kwargs
            captured["cache_home"] = os.environ.get("PADDLE_PDX_CACHE_HOME")
            captured["model_source"] = os.environ.get("PADDLE_PDX_MODEL_SOURCE")
            captured["disable_model_source_check"] = os.environ.get(
                "DISABLE_MODEL_SOURCE_CHECK"
            )

    fake_module = types.SimpleNamespace(PaddleOCR=FakePaddleOCR)
    monkeypatch.setitem(sys.modules, "paddleocr", fake_module)
    monkeypatch.delenv("PADDLE_PDX_CACHE_HOME", raising=False)
    monkeypatch.delenv("PADDLE_PDX_MODEL_SOURCE", raising=False)
    monkeypatch.delenv("DISABLE_MODEL_SOURCE_CHECK", raising=False)

    processor = PDFProcessor(
        password_provider=NoOpPasswordProvider(),
        ocr_cache_dir=tmp_path / "paddlex-cache",
        text_detection_model_name="custom-det",
        text_recognition_model_name="custom-rec",
        cpu_threads=2,
    )

    assert processor.ocr is not None
    assert captured["kwargs"] == {
        "text_detection_model_name": "custom-det",
        "text_recognition_model_name": "custom-rec",
        "cpu_threads": 2,
    }
    assert captured["cache_home"] == str((tmp_path / "paddlex-cache").resolve())
    assert captured["model_source"] == "bos"
    assert captured["disable_model_source_check"] == "True"


def test_ocr_uses_original_default_arguments(tmp_path, monkeypatch):
    """PaddleOCR should use the original lang-only default unless overridden."""
    captured = {}

    class FakePaddleOCR:
        def __init__(self, **kwargs):
            captured["kwargs"] = kwargs

    fake_module = types.SimpleNamespace(PaddleOCR=FakePaddleOCR)
    monkeypatch.setitem(sys.modules, "paddleocr", fake_module)

    processor = PDFProcessor(
        password_provider=NoOpPasswordProvider(),
        ocr_cache_dir=tmp_path / "paddlex-cache",
    )

    assert processor.ocr is not None
    assert captured["kwargs"] == {"lang": "chinese_cht"}


def create_encrypted_pdf(password: str = "test123") -> Path:
    """Create a simple encrypted PDF for testing"""
    packet = io.BytesIO()
    can = canvas.Canvas(packet)
    can.drawString(100, 700, "Hello World")
    can.save()

    packet.seek(0)

    text_pdf = PdfReader(packet)

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    writer.encrypt(password)

    temp_dir = Path(tempfile.gettempdir())
    pdf_path = temp_dir / "test_encrypted.pdf"
    with open(pdf_path, "wb") as f:
        writer.write(f)

    return pdf_path


def test_pdf_decryption():
    """Test that PDF decryption works correctly"""
    print("Creating encrypted test PDF...")
    pdf_path = create_encrypted_pdf("test123")

    # Use YamlPasswordProvider with the password
    password_provider = YamlPasswordProvider({"*": "test123"})
    processor = PDFProcessor(password_provider=password_provider)

    print("Processing PDF with decryption...")
    try:
        result = processor.process_pdf(pdf_path, sender_email="test@example.com")
        # Result should be a string (even if empty due to OCR limitations on simple PDFs)
        assert isinstance(result, str), "Processing did not return text"
        print("✓ PDF processed successfully (decryption worked)")
    except Exception as e:
        print(f"✗ Test failed with error: {e}")
        import traceback
        traceback.print_exc()
        raise
    finally:
        if pdf_path.exists():
            pdf_path.unlink()


def test_pdf_without_password():
    """Test processing unencrypted PDF without password mapping"""
    print("\nTesting unencrypted PDF...")

    # Create unencrypted PDF
    packet = io.BytesIO()
    can = canvas.Canvas(packet)
    can.drawString(100, 700, "Hello World")
    can.save()
    packet.seek(0)

    text_pdf = PdfReader(packet)
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    writer.add_page(text_pdf.pages[0])

    temp_dir = Path(tempfile.gettempdir())
    pdf_path = temp_dir / "test_unencrypted.pdf"
    with open(pdf_path, "wb") as f:
        writer.write(f)

    processor = PDFProcessor(password_provider=NoOpPasswordProvider())

    try:
        result = processor.process_pdf(pdf_path)
        assert result and isinstance(result, str), "Failed to process unencrypted PDF"
        print("✓ Unencrypted PDF processed successfully")
    except Exception as e:
        print(f"✗ Error: {e}")
        raise
    finally:
        if pdf_path.exists():
            pdf_path.unlink()


def test_wrong_password():
    """Test PDF with wrong password raises PDFProcessingError"""
    print("\nTesting wrong password raises exception...")
    pdf_path = create_encrypted_pdf("correct_password")

    # Configure with wrong password
    password_provider = YamlPasswordProvider({"*": "wrong_password"})
    processor = PDFProcessor(password_provider=password_provider)

    try:
        result = processor.process_pdf(pdf_path, sender_email="test@example.com")
        print(f"✗ Expected PDFProcessingError but got result: {result}")
        raise AssertionError("Should have raised PDFProcessingError")
    except PDFProcessingError as e:
        print(f"✓ Correctly raised PDFProcessingError: {e}")
    finally:
        if pdf_path.exists():
            pdf_path.unlink()


def test_no_password_provider():
    """Test that encrypted PDF without password raises error"""
    print("\nTesting encrypted PDF without password...")
    pdf_path = create_encrypted_pdf("test123")

    processor = PDFProcessor(password_provider=NoOpPasswordProvider())

    try:
        result = processor.process_pdf(pdf_path, sender_email="test@example.com")
        print(f"✗ Expected PDFProcessingError but got result: {result}")
        raise AssertionError("Should have raised PDFProcessingError")
    except PDFProcessingError as e:
        print(f"✓ Correctly raised PDFProcessingError: {e}")
    finally:
        if pdf_path.exists():
            pdf_path.unlink()


def test_successful_decryption_saves_verified_password():
    """Test that passwords are only saved after successful decryption."""
    pdf_path = create_encrypted_pdf("test123")

    class RecordingPasswordProvider:
        def __init__(self):
            self.saved = []

        def get_password(self, sender_email: str) -> str | None:
            return "test123"

        def clear_password(self, sender_email: str) -> None:
            pass

        def save_password(self, sender_email: str, password: str) -> None:
            self.saved.append((sender_email, password))

    password_provider = RecordingPasswordProvider()
    processor = PDFProcessor(password_provider=password_provider)

    try:
        processor._decrypt_if_needed(pdf_path.read_bytes(), "test@example.com")

        assert password_provider.saved == [("test@example.com", "test123")]
    finally:
        if pdf_path.exists():
            pdf_path.unlink()


def test_failed_decryption_does_not_save_password():
    """Test that wrong passwords are not saved."""
    pdf_path = create_encrypted_pdf("correct_password")

    class RecordingPasswordProvider:
        def __init__(self):
            self.saved = []
            self.calls = 0

        def get_password(self, sender_email: str) -> str | None:
            self.calls += 1
            if self.calls == 1:
                return "wrong_password"
            return None

        def clear_password(self, sender_email: str) -> None:
            pass

        def save_password(self, sender_email: str, password: str) -> None:
            self.saved.append((sender_email, password))

    password_provider = RecordingPasswordProvider()
    processor = PDFProcessor(password_provider=password_provider)

    try:
        try:
            processor._decrypt_if_needed(pdf_path.read_bytes(), "test@example.com")
        except PDFProcessingError:
            pass

        assert password_provider.saved == []
    finally:
        if pdf_path.exists():
            pdf_path.unlink()


def test_atomic_download_decryption(tmp_path, monkeypatch):
    import pytest

    downloads = tmp_path / "downloads"
    downloads.mkdir()
    path = downloads / "bill.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=200)
    writer.encrypt("test123")
    writer.write(str(path))
    encrypted = path.read_bytes()
    processor = PDFProcessor(YamlPasswordProvider({"*": "test123"}), download_dir=downloads)
    monkeypatch.setattr(processor, "_extract_text", lambda data: "ok")

    def fail_sync(fd):
        raise OSError("sync failed")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail_sync)
        with pytest.raises(PDFProcessingError, match="sync failed"):
            processor.process_pdf(path, "test@example.com")
    assert path.read_bytes() == encrypted
    assert list(downloads.iterdir()) == [path]

    def interrupt_sync(fd):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", interrupt_sync)
        with pytest.raises(KeyboardInterrupt):
            processor.process_pdf(path, "test@example.com")
    assert path.read_bytes() == encrypted
    assert list(downloads.iterdir()) == [path]

    def fail_replace(src, dst):
        assert Path(src).parent == downloads
        assert Path(dst) == path
        assert not PdfReader(src).is_encrypted
        assert Path(dst).read_bytes() == encrypted
        raise OSError("replace failed")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_replace)
        with pytest.raises(PDFProcessingError, match="replace failed"):
            processor.process_pdf(path, "test@example.com")
    assert path.read_bytes() == encrypted
    assert list(downloads.iterdir()) == [path]

    def fail_ocr(data):
        assert path.read_bytes() == data
        raise PDFProcessingError("OCR failed")

    with monkeypatch.context() as patch:
        patch.setattr(processor, "_extract_text", fail_ocr)
        with pytest.raises(PDFProcessingError, match="OCR failed"):
            processor.process_pdf(path, "test@example.com")
    reader = PdfReader(path)
    assert not reader.is_encrypted
    assert len(reader.pages) == 1
    inode = path.stat().st_ino
    assert processor.process_pdf(path, "test@example.com") == "ok"
    assert path.stat().st_ino == inode

    outside = tmp_path / "other.pdf"
    outside.write_bytes(encrypted)
    processor.process_pdf(outside, "test@example.com")
    assert outside.read_bytes() == encrypted


if __name__ == "__main__":
    print("=" * 60)
    print("PDF Decryption Tests")
    print("=" * 60)
    print()

    try:
        test_pdf_decryption()
        test_pdf_without_password()
        test_wrong_password()
        test_no_password_provider()

        print("\n" + "=" * 60)
        print("All tests passed! ✓")
        sys.exit(0)
    except Exception:
        print("\n" + "=" * 60)
        print("Some tests failed ✗")
        sys.exit(1)


def test_ocr_collects_text_from_iterator_and_removes_temporary_pdf():
    class FakeOCR:
        def predict_iter(self, path):
            self.path = Path(path)
            assert self.path.read_bytes() == b"pdf bytes"
            yield {"rec_texts": ["First page"]}
            yield {"rec_texts": ["Second page"]}

    processor = PDFProcessor(password_provider=NoOpPasswordProvider())
    ocr = FakeOCR()
    processor._ocr = ocr

    assert processor._extract_text(b"pdf bytes") == "First page\nSecond page"
    assert not ocr.path.exists()


def test_known_pdf_password_candidates_are_tried_in_order():
    import pytest

    path = create_encrypted_pdf("second")
    provider = YamlPasswordProvider({"sender@example.com": ["first", "second"]})
    processor = PDFProcessor(password_provider=provider)
    try:
        decrypted = processor._decrypt_if_needed(path.read_bytes(), "sender@example.com")
        assert not PdfReader(io.BytesIO(decrypted)).is_encrypted
        assert list(provider.iter_passwords("sender@example.com")) == ["first", "second"]
        with pytest.raises(PDFProcessingError, match="decryption failed"):
            PDFProcessor(
                password_provider=YamlPasswordProvider({"*": ["wrong", "also wrong"]})
            )._decrypt_if_needed(path.read_bytes(), "sender@example.com")
    finally:
        path.unlink()
