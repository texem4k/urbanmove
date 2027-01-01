"""Tests del S3Store con cliente falso. Se saltan si el adaptador AWS no está en el repo."""
import gzip
import io

import pytest
from botocore.exceptions import ClientError

pytest.importorskip("urbanmove_shared.adapters.aws.s3_store")
from urbanmove_shared.adapters import factory  # noqa: E402
from urbanmove_shared.adapters.aws.s3_store import S3Store, _S3RangeReader  # noqa: E402
from urbanmove_shared.adapters.formats import iter_batches  # noqa: E402
from urbanmove_shared.config import ConfigError, Settings  # noqa: E402
from urbanmove_shared.ports import ObjectStore, StreamingObjectStore  # noqa: E402


class FakeS3:
    """Cliente S3 mínimo en memoria."""
    def __init__(self): self.objs = {}

    def put_object(self, Bucket, Key, Body, IfNoneMatch=None, **extra):
        if IfNoneMatch == "*" and Key in self.objs:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.objs[Key] = bytes(Body)

    def head_object(self, Bucket, Key): return {"ContentLength": len(self.objs[Key])}

    def get_object(self, Bucket, Key, Range=None):
        data = self.objs[Key]
        if Range:
            a, b = Range.removeprefix("bytes=").split("-")
            if int(b) < int(a):
                raise ValueError("rango inválido")
            data = data[int(a):int(b) + 1]
        return {"Body": io.BytesIO(data)}

    def get_paginator(self, name):
        outer = self

        class P:
            def paginate(self, Bucket, Prefix):
                ks = sorted(k for k in outer.objs if k.startswith(Prefix))
                yield {"Contents": [{"Key": k} for k in ks[:1]]}  # dos páginas
                yield {"Contents": [{"Key": k} for k in ks[1:]]}
        return P()


@pytest.fixture
def s3():
    return S3Store(FakeS3(), "b")


def test_cumple_los_puertos(s3):
    assert isinstance(s3, ObjectStore)
    assert isinstance(s3, StreamingObjectStore)


def test_put_get_list_paginado(s3):
    s3.put("a/1", b"x"); s3.put("a/2", b"y"); s3.put("b/3", b"z")
    assert s3.get("a/1") == b"x"
    assert s3.list("a/") == ["a/1", "a/2"]


def test_put_no_sobrescribe(s3):
    s3.put("k", b"1")
    with pytest.raises(FileExistsError):
        s3.put("k", b"2")
    assert s3.get("k") == b"1"


def test_range_reader_buffered_y_seek(s3):
    s3.put("f", b"0123456789")
    with s3.open_seekable("f") as f:
        assert f.seekable() and f.readable()
        f.seek(-3, io.SEEK_END)
        assert f.read() == b"789"
        f.seek(2)
        assert f.tell() == 2 and f.read(3) == b"234"


def test_readinto_buffer_vacio(s3):
    s3.put("f", b"abc")
    assert _S3RangeReader(s3._s3, "b", "f").readinto(bytearray(0)) == 0


def test_formatos_sobre_s3(s3):
    s3.put("t.csv", 'id,nota\n1,"ab"\n'.encode())
    s3.put("t.jsonl.gz", gzip.compress(b'{"n": 1}\n{"n": 2}\n'))
    assert [r for b in iter_batches(s3, "t.csv") for r in b] == [{"id": "1", "nota": "ab"}]
    assert [len(b) for b in iter_batches(s3, "t.jsonl.gz", batch_size=1)] == [1, 1]


@pytest.mark.parametrize("key", ["trusted/x", "curated/x"])
def test_overwrite_rehace_lo_derivado(s3, key):
    s3.put(key, b"1")
    s3.put(key, b"2", overwrite=True)
    assert s3.get(key) == b"2"
    with pytest.raises(FileExistsError):  # sin pedirlo, sigue protegido
        s3.put(key, b"3")


def test_raw_solo_admite_anadir(s3):
    s3.put("raw/x", b"1", overwrite=True)  # clave nueva: se añade
    with pytest.raises(FileExistsError):
        s3.put("raw/x", b"2", overwrite=True)
    assert s3.get("raw/x") == b"1"


def test_factory_construye_el_store_de_aws(monkeypatch):
    cliente = FakeS3()
    monkeypatch.setattr(factory, "_boto_client", lambda settings, servicio: cliente)
    store = factory.build_object_store(Settings.from_env({"BACKEND": "aws", "DATA_BUCKET": "b"}))
    assert isinstance(store, S3Store)
    store.put("trusted/x", b"1")
    assert cliente.objs == {"trusted/x": b"1"}


def test_factory_exige_bucket_en_aws():
    with pytest.raises(ConfigError, match="DATA_BUCKET"):
        factory.build_object_store(Settings.from_env({"BACKEND": "aws"}))
