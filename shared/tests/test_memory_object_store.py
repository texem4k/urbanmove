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


def test_open_seekable_lee_por_rangos(store):
    store.put("f", b"0123456789")
    with store.open_seekable("f") as f:
        f.seek(-3, io.SEEK_END)
        assert f.read() == b"789"
    with pytest.raises(KeyError):
        store.open_seekable("nada")


def test_seekable_es_snapshot():
    s = InMemoryObjectStore(overwrite=True)
    s.put("k", b"abcdef")
    f = s.open_seekable("k")
    s.put("k", b"XXXXXX")
    assert f.read() == b"abcdef"


def test_parquet_solo_lee_los_rangos_necesarios():
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq
    from urbanmove_shared.adapters.memory.s3_store import _InMemoryRangeReader
    buf = io.BytesIO()
    pq.write_table(pa.table({"a": list(range(200_000)), "b": [float(i) for i in range(200_000)]}),
                   buf, row_group_size=20_000)
    data = buf.getvalue()
    reader = _InMemoryRangeReader(data)
    cols = pq.ParquetFile(io.BufferedReader(reader, buffer_size=4096)).read_row_group(0, columns=["a"])
    assert cols.num_rows == 20_000
    leidos = sum(fin - ini for ini, fin in reader.reads)
    assert leidos < len(data) // 2  # no se descargó el fichero entero


@pytest.mark.parametrize("key", ["trusted/x", "curated/x"])
def test_overwrite_rehace_lo_derivado(store, key):
    store.put(key, b"1")
    store.put(key, b"2", overwrite=True)
    assert store.get(key) == b"2"
    with pytest.raises(FileExistsError):  # sin pedirlo, sigue protegido
        store.put(key, b"3")


def test_raw_solo_admite_anadir(store):
    store.put("raw/x", b"1", overwrite=True)  # clave nueva: se añade
    with pytest.raises(FileExistsError):
        store.put("raw/x", b"2", overwrite=True)
    assert store.get("raw/x") == b"1"


def test_raw_protegido_aunque_el_store_permita_overwrite():
    s = InMemoryObjectStore(overwrite=True)
    s.put("raw/x", b"1")
    with pytest.raises(FileExistsError):
        s.put("raw/x", b"2")
    assert s.get("raw/x") == b"1"
