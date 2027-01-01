"""Implementación de los puertos de objetos (ports.py) sobre S3.

- `S3Store`: put/get/list del puerto `ObjectStore`, más lectura en streaming.
- `_S3RangeReader`: fichero con seek para Parquet; el contenido de metadatos está al
  final, así que solo se descargan los rangos necesarios (columnas/filas concretas).

El cliente boto3 se inyecta ya construido: este módulo nunca ve credenciales.
"""
from __future__ import annotations

import io
from typing import BinaryIO

from botocore.exceptions import ClientError

from urbanmove_shared.ports import RAW_PREFIX

_PARQUET_BUFFER = 8 * 1024 * 1024


class _S3RangeReader(io.RawIOBase):
    """Fichero de S3 con seek: cada readinto() es un GetObject con Range."""

    def __init__(self, client, bucket: str, key: str) -> None:
        super().__init__()
        self._s3, self._bucket, self._key = client, bucket, key
        self._size = client.head_object(Bucket=bucket, Key=key)["ContentLength"]
        self._pos = 0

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

    def readinto(self, buf) -> int:
        if len(buf) == 0 or self._pos >= self._size:
            return 0
        end = min(self._pos + len(buf), self._size) - 1
        body = self._s3.get_object(Bucket=self._bucket, Key=self._key,
                                   Range=f"bytes={self._pos}-{end}")["Body"]
        try:
            data = body.read()
        finally:
            body.close()
        buf[:len(data)] = data
        self._pos += len(data)
        return len(data)


class S3Store:
    """Cumple `ObjectStore` y `StreamingObjectStore`."""

    def __init__(self, client, bucket: str) -> None:
        self._s3, self._bucket = client, bucket

    def put(self, key: str, content: bytes, content_type: str | None = None,
            *, overwrite: bool = False) -> None:
        extra = {"ContentType": content_type} if content_type else {}
        if not overwrite or key.startswith(RAW_PREFIX):
            # S3 rechaza (412) la escritura si la clave ya existe, igual que el store en memoria.
            extra["IfNoneMatch"] = "*"
        try:
            self._s3.put_object(Bucket=self._bucket, Key=key, Body=content, **extra)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "PreconditionFailed":
                raise FileExistsError(key) from None
            raise

    def get(self, key: str) -> bytes:
        body = self._s3.get_object(Bucket=self._bucket, Key=key)["Body"]
        try:
            return body.read()
        finally:
            body.close()

    def list(self, prefix: str = "") -> list[str]:
        keys: list[str] = []
        for page in self._s3.get_paginator("list_objects_v2").paginate(
                Bucket=self._bucket, Prefix=prefix):
            keys.extend(obj["Key"] for obj in page.get("Contents", []))
        return keys

    def open_stream(self, key: str) -> BinaryIO:
        """StreamingBody: se lee por trozos con .read(n). Hay que cerrarlo."""
        return self._s3.get_object(Bucket=self._bucket, Key=key)["Body"]

    def open_seekable(self, key: str) -> BinaryIO:
        # El buffer evita una petición por cada read() pequeño
        return io.BufferedReader(_S3RangeReader(self._s3, self._bucket, key), buffer_size=_PARQUET_BUFFER)
