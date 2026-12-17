import io
import json
from concurrent.futures import ThreadPoolExecutor
from zipfile import ZipFile

import pytest
from botocore.exceptions import ClientError

from python_artifacts.fetch import fetch
from python_artifacts.publish import publish


class Store(dict):
    def put_object(self, Bucket, Key, Body, IfNoneMatch):
        assert IfNoneMatch == "*"
        if self.setdefault(Key, Body) is not Body:
            raise ClientError(
                {"ResponseMetadata": {"HTTPStatusCode": 412}}, "PutObject"
            )

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self[Key])}


@pytest.fixture
def dist(tmp_path):
    directory = tmp_path / "dist"
    directory.mkdir()
    with ZipFile(directory / "example-1.0-py3-none-any.whl", "w") as z:
        z.writestr("example-1.0.dist-info/METADATA", "Name: example\nVersion: 1.0\n")
        z.writestr(
            "example-1.0.dist-info/WHEEL", "Tag: py3-none-any\nRoot-Is-Purelib: true\n"
        )
    return directory


def upload(s3, dist):
    return publish(s3, "bucket", "python", dist, "1" * 40, "example", "1.0")


def test_concurrent_retry_and_receipt(tmp_path, dist):
    store = Store()
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: upload(store, dist), range(2))
    assert first == second
    assert list(store)[-1] == first["manifest"]
    lock = tmp_path / "lock"
    lock.write_text(first["requirement"])
    fetch(store, "bucket", "python", lock, tmp_path / "out")
    assert (
        json.loads((tmp_path / "out/receipt.json").read_text())[0]["commit"] == "1" * 40
    )
    with pytest.raises(FileExistsError):
        fetch(store, "bucket", "python", lock, tmp_path / "out")


def test_conflict(dist):
    store = Store()
    upload(store, dist)
    with ZipFile(next(dist.iterdir()), "a") as z:
        z.writestr("extra", "data")
    with pytest.raises(ValueError, match="Conflicting"):
        upload(store, dist)


@pytest.mark.parametrize(
    "fault", ["missing", "path", "bytes", "hash", "version", "second"]
)
def test_no_partial_destination(tmp_path, dist, fault):
    store = Store()
    result = upload(store, dist)
    key = result["manifest"]
    manifest = json.loads(store[key])
    lock = tmp_path / "lock"
    line = result["requirement"]
    if fault == "missing":
        del store[key]
    elif fault == "path":
        manifest["artifacts"][0]["filename"] = "../example-1.0-py3-none-any.whl"
        store[key] = json.dumps(manifest).encode()
    elif fault == "bytes":
        store[next(iter(store))] = b"corrupt"
    elif fault == "hash":
        line = line[:-64] + "0" * 64
    elif fault == "version":
        manifest["version"] = "2"
        store[key] = json.dumps(manifest).encode()
    else:
        line += "\n" + line.replace("example", "other")
    lock.write_text(line)
    with pytest.raises(RuntimeError):
        fetch(store, "bucket", "python", lock, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    if fault == "missing":
        upload(store, dist)
        fetch(store, "bucket", "python", lock, tmp_path / "out")


def test_metadata_checked_before_upload(dist):
    next(dist.iterdir()).rename(dist / "other-1.0-py3-none-any.whl")
    with pytest.raises(ValueError, match="metadata"):
        publish(Store(), "bucket", "python", dist, "1" * 40, "other", "1.0")


def test_reject_two_wheels(dist):
    (dist / "example-1.0-1-py3-none-any.whl").write_bytes(
        next(dist.iterdir()).read_bytes()
    )
    with pytest.raises(ValueError, match="Duplicate"):
        upload(Store(), dist)
