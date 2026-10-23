"""The closed Photos input registry shared by catalog, upload and import."""
from pathlib import PurePath

FORMATS = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".bmp": "image/bmp", ".tif": "image/tiff", ".tiff": "image/tiff",
    ".webp": "image/webp", ".heic": "image/heic", ".heif": "image/heif",
    ".avif": "image/avif", ".jxl": "image/jxl",
    ".dng": "image/x-adobe-dng", ".cr2": "image/x-canon-cr2", ".cr3": "image/x-canon-cr3",
    ".nef": "image/x-nikon-nef", ".arw": "image/x-sony-arw", ".raf": "image/x-fuji-raf",
    ".orf": "image/x-olympus-orf", ".rw2": "image/x-panasonic-rw2",
    ".mp4": "video/mp4", ".mov": "video/quicktime", ".m4v": "video/mp4",
    ".webm": "video/webm", ".avi": "video/x-msvideo", ".mkv": "video/x-matroska",
}
RAW_MIMES = frozenset(value for extension, value in FORMATS.items()
                      if extension in (".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2"))
ALIASES = {"image/x-ms-bmp": "image/bmp", "image/x-tiff": "image/tiff",
           "image/dng": "image/x-adobe-dng", "image/x-dng": "image/x-adobe-dng",
           "image/x-fujifilm-raf": "image/x-fuji-raf", "video/x-m4v": "video/mp4"}
MIMES = frozenset(FORMATS.values()) | ALIASES.keys()
SQL_MIMES = ",".join("'" + mime + "'" for mime in sorted(MIMES))
PREVIEW_FORMATS = frozenset(("jpeg", "png", "gif", "bmp", "tiff", "webp", "heif", "avif", "jxl", "raw", "video"))


def normalize_mime(name, declared):
    expected = FORMATS.get(PurePath(name or "").suffix.lower())
    actual = ALIASES.get(declared, declared)
    if expected and actual in (None, "", "application/octet-stream", expected):
        return expected
    if expected in ("image/heic", "image/heif") and actual in ("image/heic", "image/heif"):
        return expected
    return None


def matches_header(mime, header):
    mime = ALIASES.get(mime, mime)
    if mime == "image/jpeg":
        return header.startswith(b"\xff\xd8\xff")
    if mime == "image/png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/gif":
        return header.startswith((b"GIF87a", b"GIF89a"))
    if mime == "image/bmp":
        return header.startswith(b"BM")
    if mime == "image/webp":
        return header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    if mime == "image/jxl":
        return header.startswith((b"\xff\x0a", b"\x00\x00\x00\x0cJXL \r\n\x87\n"))
    if mime in RAW_MIMES or mime == "image/tiff":
        return header.startswith((b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+", b"IIRO", b"MMOR", b"IIU\x00", b"FUJIFILMCCD-RAW")) or (mime == "image/x-canon-cr3" and header[4:8] == b"ftyp")
    if mime in ("video/webm", "video/x-matroska"):
        return header.startswith(b"\x1aE\xdf\xa3")
    if mime == "video/x-msvideo":
        return header[:4] == b"RIFF" and header[8:12] == b"AVI "
    return mime in MIMES and header[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free")
