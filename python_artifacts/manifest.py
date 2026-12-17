import hashlib
import io
import re
from email.parser import BytesParser
from zipfile import ZipFile

from packaging.utils import (
    canonicalize_name,
    parse_sdist_filename,
    parse_wheel_filename,
)
from packaging.version import Version


def release(name, version):
    if (
        canonicalize_name(name, validate=True) != name
        or str(Version(version)) != version
    ):
        raise ValueError("Expected a normalized package and canonical version")
    return name, version


def artifact_kind(filename, expected):
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+!-]*", filename):
        raise ValueError("Unsafe artifact name")
    if filename.endswith("-py3-none-any.whl"):
        name, version, *_ = parse_wheel_filename(filename)
        kind = "wheel"
    elif filename.endswith(".tar.gz"):
        name, version = parse_sdist_filename(filename)
        kind = "source"
    else:
        raise ValueError("Expected a py3-none-any wheel or source tar.gz")
    if (name, str(version)) != expected:
        raise ValueError("Filename does not match requested release")
    return kind


def check_wheel(data, expected):
    with ZipFile(io.BytesIO(data)) as archive:
        [path] = [
            p
            for p in archive.namelist()
            if re.fullmatch(r"[^/]+\.dist-info/METADATA", p)
        ]
        metadata = BytesParser().parsebytes(archive.read(path))
        [name] = metadata.get_all("Name", [])
        [version] = metadata.get_all("Version", [])
        if (canonicalize_name(name, validate=True), str(Version(version))) != expected:
            raise ValueError("Wheel metadata mismatch")
        info = BytesParser().parsebytes(
            archive.read(path.removesuffix("METADATA") + "WHEEL")
        )
        if info.get_all("Tag") != ["py3-none-any"] or info["Root-Is-Purelib"] != "true":
            raise ValueError("Unsupported wheel metadata")


def describe(filename, data):
    return {
        "filename": filename,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def validate(manifest, expected):
    if (
        type(manifest["schema_version"]) is not int
        or manifest["schema_version"] != 1
        or (manifest["package"], manifest["version"]) != expected
    ):
        raise ValueError("Unexpected manifest schema or release")
    if not re.fullmatch("[0-9a-f]{40}", manifest["commit"]):
        raise ValueError("Expected a full source commit")
    artifacts = {}
    for entry in manifest["artifacts"]:
        kind = artifact_kind(entry["filename"], expected)
        if (
            kind in artifacts
            or type(entry["size"]) is not int
            or entry["size"] <= 0
            or not re.fullmatch("[0-9a-f]{64}", entry["sha256"])
        ):
            raise ValueError("Duplicate or malformed artifact")
        artifacts[kind] = entry
    if "wheel" not in artifacts:
        raise ValueError("No wheel")
    return artifacts["wheel"]
