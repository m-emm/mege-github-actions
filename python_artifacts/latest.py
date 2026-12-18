"""Advance a package's latest manifest and reconcile a consumer's exact pins."""

import argparse
import json
import logging
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import boto3
from botocore.exceptions import ClientError
from packaging.version import Version

from python_artifacts.fetch import download, pins
from python_artifacts.manifest import release, validate


def promote(s3, bucket, key, manifest):
    """Compare and swap so even a delayed publisher cannot roll back latest."""
    data = json.dumps(manifest, sort_keys=True).encode()
    condition = {"IfNoneMatch": "*"}
    for _ in range(8):
        try:
            s3.put_object(Bucket=bucket, Key=key, Body=data, **condition)
            return manifest
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] not in (409, 412):
                raise
        result = s3.get_object(Bucket=bucket, Key=key)
        current = json.loads(result["Body"].read())
        validate(current, release(manifest["package"], current["version"]))
        if Version(current["version"]) >= Version(manifest["version"]):
            if (
                Version(current["version"]) == Version(manifest["version"])
                and current != manifest
            ):
                raise ValueError("Conflicting release at the same version")
            return current
        condition = {"IfMatch": result["ETag"]}
    raise RuntimeError("Concurrent updates to latest manifest")


def verified_latest(s3, bucket, prefix, package):
    base = f"{prefix}/{package}"
    latest = json.loads(
        s3.get_object(Bucket=bucket, Key=f"{base}/latest.json")["Body"].read()
    )
    expected = release(package, latest["version"])
    wheel = validate(latest, expected)
    with TemporaryDirectory() as tmp:
        receipt = download(
            s3, bucket, f"{base}/{expected[1]}", expected, wheel["sha256"], Path(tmp)
        )
    if receipt["commit"] != latest["commit"]:
        raise ValueError("Source commit disagrees with immutable manifest")
    return expected, wheel["sha256"]


def update(lock, metadata, expected, digest):
    package, version = expected
    [((name, old), old_hash)] = [pin for pin in pins(lock) if pin[0][0] == package]
    if Version(old) >= Version(version):
        if Version(old) == Version(version) and old_hash != digest:
            raise ValueError("Digest changed for pinned version")
        return False
    previous = f"{name}=={old}"
    new = f"{name}=={version}"
    if metadata:
        content, count = re.subn(
            rf"(?m)^([ \t]*){re.escape(previous)}$",
            rf"\g<1>{new}",
            metadata.read_text(),
        )
        if count != 1:
            raise ValueError("Expected exactly one matching package metadata pin")
        metadata.write_text(content)
    lock.write_text(
        lock.read_text().replace(
            f"{previous} --hash=sha256:{old_hash}", f"{new} --hash=sha256:{digest}"
        )
    )
    return True


def git(*args):
    subprocess.run(["git", *args], check=True)


def reconcile(lock, metadata, latest):
    """Run only in a clean, disposable Actions checkout."""
    paths = [lock, metadata] if metadata else [lock]
    for _ in range(5):
        git("fetch", "origin", "refs/heads/main:refs/remotes/origin/main")
        git("checkout", "--detach", "origin/main")
        expected, digest = latest()
        logging.info("Verified %s %s (%s)", *expected, digest)
        if not update(lock, metadata, expected, digest):
            return False
        git("add", "--", *paths)
        git(
            "-c",
            "user.name=github-actions[bot]",
            "-c",
            "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit",
            "-m",
            "Update %s to %s" % expected,
        )
        try:
            git("push", "origin", "HEAD:refs/heads/main")
            return True
        except subprocess.CalledProcessError:
            logging.warning("Push failed, rechecking main and latest")
    raise RuntimeError("Could not update main after five attempts")


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser()
    for name in ("bucket", "prefix", "package"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--metadata", type=Path)
    args = parser.parse_args()
    s3 = boto3.client("s3")
    changed = reconcile(
        args.lock,
        args.metadata,
        lambda: verified_latest(s3, args.bucket, args.prefix, args.package),
    )
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print(f"changed={str(changed).lower()}", file=output)
