"""Explicit local photo text extraction and a separately confirmed Notes copy."""

from pathlib import Path
import os


def binary():
    return os.getenv("LUMEN_PHOTO_OCR_BIN", "/usr/bin/tesseract")


def ready():
    return Path(binary()).is_file()
