import json
import logging
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from python_artifacts.manifest import check_wheel, describe, release, validate


def pins(requirements):
    seen = set()
    for line in requirements.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        match = re.fullmatch(r"(\S+)==(\S+) --hash=sha256:([0-9a-f]{64})", line)
        if not match or match[1] in seen:
            raise ValueError("Expected one exact SHA256 pin per package")
        seen.add(match[1])
        yield release(match[1], match[2]), match[3]
    if not seen:
        raise ValueError("Empty lock")


def download(s3, bucket, base, expected, digest, folder):
    logging.getLogger(__name__).info("Reading manifest %s", base)
    manifest = json.loads(
        s3.get_object(Bucket=bucket, Key=f"{base}/manifest.json")["Body"].read()
    )
    wheel = validate(manifest, expected)
    if wheel["sha256"] != digest:
        raise ValueError("Manifest disagrees with consumer hash")
    filename = wheel["filename"]
    key = f"{base}/{filename}"
    logging.getLogger(__name__).info("Verifying %s", key)
    data = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    if describe(filename, data) != wheel:
        raise ValueError("Size or SHA256 mismatch")
    check_wheel(data, expected)
    (folder / filename).write_bytes(data)
    return dict(key=key, commit=manifest["commit"], **wheel)


def fetch(s3, bucket, prefix, requirements, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    receipt = []
    with TemporaryDirectory(dir=destination.parent) as temp:
        for expected, digest in pins(requirements):
            base = f"{prefix}/{'/'.join(expected)}"
            try:
                receipt.append(download(s3, bucket, base, expected, digest, Path(temp)))
            except Exception as exc:
                raise RuntimeError(f"Fetching {base}: {exc}") from exc
        (Path(temp) / "receipt.json").write_text(json.dumps(receipt, indent=2))
        Path(temp).rename(destination)
    return {"directory": str(destination), "receipt": str(destination / "receipt.json")}
