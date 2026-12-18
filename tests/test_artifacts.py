import io
import json
from concurrent.futures import ThreadPoolExecutor
from zipfile import ZipFile

import pytest
from botocore.exceptions import ClientError

from python_artifacts.fetch import fetch
from python_artifacts.publish import publish


class Store(dict):
    def put_object(self, Bucket, Key, Body, IfNoneMatch=None, IfMatch=None):
        if IfMatch:
            assert IfMatch == str(hash(self[Key]))
            self[Key] = Body
            return
        assert IfNoneMatch == "*"
        if self.setdefault(Key, Body) is not Body:
            raise ClientError(
                {"ResponseMetadata": {"HTTPStatusCode": 412}}, "PutObject"
            )

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self[Key]), "ETag": str(hash(self[Key]))}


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


def test_latest_and_replay(dist):
    from python_artifacts.latest import promote, verified_latest

    store = Store()
    key = upload(store, dist)["manifest"]
    manifest = json.loads(store[key])
    latest = "python/example/latest.json"
    promote(store, "bucket", latest, manifest)
    assert verified_latest(store, "bucket", "python", "example") == (
        ("example", "1.0"),
        manifest["artifacts"][0]["sha256"],
    )
    assert promote(store, "bucket", latest, manifest) == manifest
    with pytest.raises(ValueError, match="Conflicting"):
        promote(store, "bucket", latest, dict(manifest, commit="a" * 40))
    store[latest] = json.dumps(dict(manifest, commit="a" * 40)).encode()
    with pytest.raises(ValueError, match="Source commit"):
        verified_latest(store, "bucket", "python", "example")


def test_out_of_order_publications(dist):
    from python_artifacts.latest import promote

    store = Store()
    first = json.loads(store[upload(store, dist)["manifest"]])

    def version(n):
        wheel = dict(first["artifacts"][0], filename=f"example-{n}.0-py3-none-any.whl")
        return dict(first, version=f"{n}.0", artifacts=[wheel])

    promote(store, "bucket", "latest", first)
    promote(store, "bucket", "latest", version(3))
    assert promote(store, "bucket", "latest", version(2)) == version(3)
    assert json.loads(store["latest"]) == version(3)


def test_two_consumers_of_main_race(tmp_path, monkeypatch):
    from python_artifacts.latest import git, reconcile

    monkeypatch.chdir(tmp_path)
    git("init", "--bare", "--initial-branch=main", "remote")
    git("clone", "remote", "one")
    monkeypatch.chdir("one")
    from pathlib import Path

    lock = Path("lock")
    metadata = Path("setup.cfg")
    lock.write_text("example==1.0 --hash=sha256:" + "a" * 64 + "\n")
    metadata.write_text("    example==1.0\n")
    git("add", ".")
    git(
        "-c",
        "user.name=test",
        "-c",
        "user.email=t@example.org",
        "commit",
        "-m",
        "initial",
    )
    git("push", "origin", "main")
    git("clone", "../remote", "../two")

    def race():
        if not Path("../two/web").exists():
            Path("../two/web").write_text("another release")
            git("-C", "../two", "add", "web")
            git(
                "-C",
                "../two",
                "-c",
                "user.name=test",
                "-c",
                "user.email=t@example.org",
                "commit",
                "-m",
                "web",
            )
            git("-C", "../two", "push")
        return ("example", "1.0.post10"), "b" * 64

    assert reconcile(lock, metadata, race)
    assert Path("web").read_text() == "another release"
    assert not reconcile(lock, metadata, race)
    assert not reconcile(lock, metadata, lambda: (("example", "1.0.post9"), "c" * 64))
    assert metadata.read_text().strip() == "example==1.0.post10"
    assert lock.read_text().strip() == "example==1.0.post10 --hash=sha256:" + "b" * 64
    with pytest.raises(ValueError, match="Digest"):
        reconcile(lock, metadata, lambda: (("example", "1.0.post10"), "c" * 64))
