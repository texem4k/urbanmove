"""
Simula S3 en memoria para testear sin AWS. Cumple `ObjectStore` y `StreamingObjectStore`.
"""
from __future__ import annotations

import io
from typing import BinaryIO

from urbanmove_shared.ports import RAW_PREFIX

_BUFFER = 64 * 1024  # pequeño a propósito: en tests se ven varias lecturas por rangos


class _InMemoryRangeReader(io.RawIOBase):
    """Fichero con seek sobre bytes en memoria; réplica de `_S3RangeReader` sin red.

    Solo entrega bytes: no sabe nada de Parquet. `reads` guarda cada rango leído
    (inicio, fin exclusivo) para que los tests comprueben qué partes se han pedido.
    """

    def __init__(self, data: bytes) -> None:
        super().__init__()
        self._data = data  # snapshot: un `put` posterior no altera una lectura en curso
        self._size = len(data)
        self._pos = 0
        self.reads: list[tuple[int, int]] = []

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence not in (io.SEEK_SET, io.SEEK_CUR, io.SEEK_END):
            raise ValueError(f"whence inválido: {whence}")
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._pos, io.SEEK_END: self._size}[whence]
        self._pos = max(0, min(base + offset, self._size))
        return self._pos

    def tell(self) -> int:
        return self._pos

    def readinto(self, buf) -> int:
        if len(buf) == 0 or self._pos >= self._size:
            return 0
        end = min(self._pos + len(buf), self._size)
        chunk = self._data[self._pos:end]
        buf[:len(chunk)] = chunk
        self.reads.append((self._pos, end))
        self._pos = end
        return len(chunk)


class InMemoryObjectStore:

    def __init__(self, overwrite: bool = False) -> None:
        self._d: dict[str, bytes] = {}  # Replica S3, {key: contenido}
        self._overwrite = overwrite

    def put(self, key: str, content: bytes, content_type: str | None = None,
            *, overwrite: bool = False) -> None:
        replaceable = (overwrite or self._overwrite) and not key.startswith(RAW_PREFIX)
        if key in self._d and not replaceable:
            raise FileExistsError(key)
        self._d[key] = bytes(content)

    def get(self, key: str) -> bytes:
        return self._d[key]  # KeyError si no existe

    def list(self, prefix: str = "") -> list[str]:
        return sorted(k for k in self._d if k.startswith(prefix))

    def open_stream(self, key: str) -> BinaryIO:
        return io.BytesIO(self._d[key])

    def open_seekable(self, key: str) -> BinaryIO:
        return io.BufferedReader(_InMemoryRangeReader(self._d[key]), buffer_size=_BUFFER)
