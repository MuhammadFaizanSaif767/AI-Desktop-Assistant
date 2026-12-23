import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class OCRStatus:
    available: bool
    package_available: bool
    executable_available: bool
    executable_path: Optional[str]
    message: str


def find_tesseract_executable() -> Optional[str]:
    configured = os.environ.get("ULTRON_TESSERACT_PATH", "").strip()
    candidates = []
    if configured:
        candidates.append(configured)
    found = shutil.which("tesseract")
    if found:
        candidates.append(found)
    program_files = os.environ.get("ProgramFiles")
    local_app_data = os.environ.get("LOCALAPPDATA")
    for base in (program_files, local_app_data):
        if base:
            candidates.append(str(Path(base) / "Tesseract-OCR" / "tesseract.exe"))
    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return str(path)
    return None


def ocr_status() -> OCRStatus:
    try:
        import pytesseract
        package_available = True
    except ImportError:
        pytesseract = None
        package_available = False
    executable = find_tesseract_executable()
    windows_ocr_available = False
    try:
        from winrt.windows.media.ocr import OcrEngine
        windows_ocr_available = OcrEngine.try_create_from_user_profile_languages() is not None
    except Exception:
        windows_ocr_available = False

    available = (package_available and executable is not None) or windows_ocr_available
    if available:
        if windows_ocr_available:
            message = "Local OCR available through Windows built-in OCR."
        else:
            message = f"Local OCR available: {executable}"
    elif not package_available:
        message = (
            "OCR is unavailable: install the Python package with "
            "py -3.12 -m pip install pytesseract."
        )
    else:
        message = (
            "OCR is unavailable: install Tesseract OCR and set "
            "ULTRON_TESSERACT_PATH to tesseract.exe."
        )
    return OCRStatus(available, package_available, executable is not None, executable, message)


def extract_text_windows(image) -> tuple:
    try:
        from io import BytesIO
        from winrt.windows.graphics.imaging import BitmapDecoder
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import InMemoryRandomAccessStream, DataWriter

        buffer = BytesIO()
        image.save(buffer, format="PNG")
        stream = InMemoryRandomAccessStream()
        writer = DataWriter(stream)
        writer.write_bytes(buffer.getvalue())
        writer.store_async().get()
        writer.detach_stream()
        stream.seek(0)

        decoder = BitmapDecoder.create_async(stream).get()
        software_bitmap = decoder.get_software_bitmap_async().get()
        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            return False, "Windows OCR is unavailable: no recognizer language is installed."
        result = engine.recognize_async(software_bitmap).get()
        text = "\n".join(str(line.text).strip() for line in result.lines if str(line.text).strip())
    except Exception as error:
        return False, f"Windows OCR failed: {error}"
    if not text:
        return True, "OCR completed, but no text was detected."
    return True, "OCR text:\n" + text[:5000]


def extract_text(image) -> tuple:
    status = ocr_status()
    if not status.available:
        return False, status.message
    try:
        if status.executable_available and status.package_available:
            import pytesseract
            pytesseract.pytesseract.tesseract_cmd = status.executable_path
            text = pytesseract.image_to_string(image).strip()
        else:
            return extract_text_windows(image)
    except Exception as error:
        return False, f"OCR failed: {error}"
    if not text:
        return True, "OCR completed, but no text was detected."
    return True, "OCR text:\n" + text[:5000]

