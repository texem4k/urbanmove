"""Lectura por lotes de ficheros del datalake según su extensión.

Así no se carga el fichero entero en memoria al leer un objeto grande de S3.
"""
from __future__ import annotations

import csv
import gzip
import io
import json
from typing import Any, Iterator

from urbanmove_shared.ports import StreamingObjectStore

Batch = list[dict[str, Any]]


def iter_batches(store: StreamingObjectStore, key: str, batch_size: int = 5_000) -> Iterator[Batch]:
    """Lee `key` por lotes según su extensión, sin cargarlo entero en memoria."""
    name = key.lower()
    if name.endswith(".parquet"):
        yield from _parquet(store, key, batch_size)
        return

    inner = name[:-3] if name.endswith(".gz") else name
    if not inner.endswith((".csv", ".jsonl", ".ndjson")):
        raise ValueError("Formato no soportado para lectura por partes")

    stream = store.open_stream(key)
    try:
        if name.endswith(".gz"):
            stream = gzip.GzipFile(fileobj=stream)
        # newline="" imprescindible para csv; TextIOWrapper solo parte líneas en \n, \r, \r\n
        with io.TextIOWrapper(stream, encoding="utf-8", newline="") as text:
            if inner.endswith(".csv"):
                rows = csv.DictReader(text)
            else:
                rows = (json.loads(line) for line in text if line.strip())
            yield from _chunked(rows, batch_size)
    finally:
        stream.close()


def _parquet(store: StreamingObjectStore, key: str, batch_size: int) -> Iterator[Batch]:
    try:
        import pyarrow.parquet as pq
    except ImportError as e:
        raise ImportError("Leer Parquet requiere: pip install 'urbanmove-shared[parquet]'") from e
    with store.open_seekable(key) as f:
        for rb in pq.ParquetFile(f).iter_batches(batch_size=batch_size):
            yield rb.to_pylist()


def _chunked(rows, size: int) -> Iterator[Batch]:
    batch: Batch = []
    for row in rows:
        batch.append(row)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch
