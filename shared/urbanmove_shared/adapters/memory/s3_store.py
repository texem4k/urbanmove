"""
Fichero que tiene una clase para simular S3 en local, para testear antes de pasar
a un conector de AWS.
"""
from __future__ import annotations

import io
from typing import BinaryIO


class InMemoryObjectStore:

    def __init__(self, overwrite: bool = False) -> None:
        self._d: dict[str, bytes] = {} #Replica S3, {key: contenido}
        self._overwrite = overwrite

    def put(self, key: str, content: bytes, content_type: str | None = None) -> None:
        if key in self._d and not self._overwrite:
            raise FileExistsError(key)
        self._d[key] = bytes(content)

    def get(self, key: str) -> bytes:
        return self._d[key]  # KeyError si no existe

    def list(self, prefix: str = "") -> list[str]:
        return sorted(k for k in self._d if k.startswith(prefix))

    def open_stream(self, key: str) -> BinaryIO:
        return io.BytesIO(self._d[key])

    open_seekable = open_stream
