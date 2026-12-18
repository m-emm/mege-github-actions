import json
import logging

from botocore.exceptions import ClientError

from python_artifacts.latest import promote
from python_artifacts.manifest import (
    artifact_kind,
    check_wheel,
    describe,
    release,
    validate,
)


def create(s3, bucket, key, data):
    logging.getLogger(__name__).info("Publishing %s", key)
    try:
        s3.put_object(Bucket=bucket, Key=key, Body=data, IfNoneMatch="*")
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
            raise
    if s3.get_object(Bucket=bucket, Key=key)["Body"].read() != data:
        raise ValueError(f"Conflicting bytes at {key}. Use a new version.")


def publish(s3, bucket, prefix, directory, commit, package, version, advance=False):
    expected = release(package, version)
    base = f"{prefix}/{package}/{version}"
    files = {}
    for path in sorted(directory.iterdir()):
        if path.is_symlink() or not path.is_file():
            raise ValueError("Only distribution files allowed")
        data = path.read_bytes()
        if artifact_kind(path.name, expected) == "wheel":
            check_wheel(data, expected)
        files[path.name] = data
    manifest = {
        "schema_version": 1,
        "package": package,
        "version": version,
        "commit": commit,
        "artifacts": [describe(name, data) for name, data in files.items()],
    }
    wheel = validate(manifest, expected)
    for name, data in files.items():
        create(s3, bucket, f"{base}/{name}", data)
    key = f"{base}/manifest.json"
    create(s3, bucket, key, json.dumps(manifest, sort_keys=True, indent=2).encode())
    if advance:
        promote(s3, bucket, f"{prefix}/{package}/latest.json", manifest)
    return {
        "sha256": wheel["sha256"],
        "package": package,
        "version": version,
        "manifest": key,
        "requirement": f"{package}=={version} --hash=sha256:{wheel['sha256']}",
    }
