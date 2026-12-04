"""Tests del ObjectStore en memoria y de `iter_batches` contra él. No usan AWS ni boto3."""
import gzip
import io

import pytest

from urbanmove_shared.adapters.formats import iter_batches
from urbanmove_shared.adapters.memory.s3_store import InMemoryObjectStore
from urbanmove_shared.ports import ObjectStore, StreamingObjectStore


def test_cumple_los_puertos(store):
    assert isinstance(store, ObjectStore)
    assert isinstance(store, StreamingObjectStore)


def test_put_get_list(store):
    store.put("a/1", b"x"); store.put("a/2", b"y"); store.put("b/3", b"z")
    assert store.get("a/1") == b"x"
    assert store.list("a/") == ["a/1", "a/2"]
    assert store.list() == ["a/1", "a/2", "b/3"]


def test_get_inexistente(store):
    with pytest.raises(KeyError):
        store.get("nada")


def test_no_sobrescribe_por_defecto(store):
    store.put("k", b"1")
    with pytest.raises(FileExistsError):
        store.put("k", b"2")
    assert store.get("k") == b"1"


def test_overwrite_explicito():
    s = InMemoryObjectStore(overwrite=True)
    s.put("k", b"1"); s.put("k", b"2")
    assert s.get("k") == b"2"


def test_no_hay_delete(store):
    assert not hasattr(store, "delete")


def test_streams_seekables(store):
    store.put("f", b"0123456789")
    with store.open_seekable("f") as f:
        f.seek(-3, io.SEEK_END)
        assert f.read() == b"789"
        f.seek(2)
        assert f.tell() == 2 and f.read(3) == b"234"
    assert store.open_stream("f").read(4) == b"0123"


def test_csv_con_separador_unicode_en_campo(store):
    store.put("t.csv", 'id,nota\n1,"ab"\n2,c\n'.encode())
    rows = [r for b in iter_batches(store, "t.csv") for r in b]
    assert rows == [{"id": "1", "nota": "ab"}, {"id": "2", "nota": "c"}]


def test_jsonl_gz_por_lotes(store):
    raw = "\n".join('{"n": %d}' % i for i in range(5)).encode()
    store.put("t.jsonl.gz", gzip.compress(raw))
    lotes = list(iter_batches(store, "t.jsonl.gz", batch_size=2))
    assert [len(b) for b in lotes] == [2, 2, 1]


def test_formato_no_soportado(store):
    with pytest.raises(ValueError):
        list(iter_batches(store, "x.txt"))


def test_parquet_roundtrip(store):
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq
    buf = io.BytesIO()
    pq.write_table(pa.table({"a": list(range(10))}), buf)
    store.put("t.parquet", buf.getvalue())
    filas = [r for b in iter_batches(store, "t.parquet", batch_size=4) for r in b]
    assert [r["a"] for r in filas] == list(range(10))
