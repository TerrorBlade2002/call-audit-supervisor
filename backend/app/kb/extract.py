"""Content hashing for knowledge-base documents.

Documents are attached to the AI as the original files, so nothing is extracted from them any
more; the hash identifies a document's content (a replaced file gets a new hash, which is what
makes the attacher upload it afresh).
"""

from __future__ import annotations

import hashlib


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()
