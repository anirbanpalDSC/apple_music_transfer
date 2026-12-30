"""
Read-only view of which files the Apple Music library lists.

A file sitting in Apple Music's media folder is not necessarily in the library:
only songs that Apple Music imported are listed, and only those can sync. The
library database is the one reliable place to tell the difference.

Apple does not document the format, so every caller must handle None, which
means "could not read it". Nothing here ever writes to the library.
"""

from __future__ import annotations

import re
import struct
import zlib
from pathlib import Path
from urllib.parse import unquote, urlparse

KEY = b"BHUILuilfghuila3"  # fixed key used by every iTunes / Apple Music library
AUDIO = {".mp3", ".m4a", ".m4b", ".m4p", ".aac", ".wav", ".aif", ".aiff", ".alac"}


def database_path(auto_add: Path) -> Path:
    """<root>/Media/Automatically Add... -> <root>/Apple Music Library.musiclibrary/Library.musicdb"""
    return auto_add.parent.parent / "Apple Music Library.musiclibrary" / "Library.musicdb"


def listed_files(auto_add: Path) -> set[Path] | None:
    """Paths of all local files the library lists, or None if it can't be read."""
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        data = database_path(auto_add).read_bytes()
        if data[:4] != b"hfma":
            return None
        header = struct.unpack_from("<I", data, 4)[0]
        encrypted = struct.unpack_from("<I", data, 84)[0]
        body = data[header:]
        size = min(encrypted, len(body))
        size -= size % 16
        dec = Cipher(algorithms.AES(KEY), modes.ECB()).decryptor()
        raw = zlib.decompressobj().decompress(dec.update(body[:size]) + body[size:])
    except Exception:
        return None

    # Each URL follows a 20-byte header: ... encoding, byte length, 8 zero bytes.
    paths = set()
    for encoding in ("utf-8", "utf-16-le"):
        for match in re.finditer(re.escape("file://".encode(encoding)), raw):
            start = match.start()
            if start < 12:
                continue
            length = struct.unpack_from("<I", raw, start - 12)[0]
            url = raw[start:start + length].decode(encoding, "ignore")
            path = Path(unquote(urlparse(url).path).lstrip("/"))
            if path.suffix.lower() in AUDIO:
                paths.add(path)
    return paths or None  # nothing found: empty library or a changed format, so don't guess


def missing_files(auto_add: Path) -> list[Path]:
    """Listed songs whose file no longer exists. These cause sync errors."""
    return sorted(p for p in listed_files(auto_add) or () if not p.exists())
