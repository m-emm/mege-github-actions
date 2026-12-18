import argparse
import logging
import os
import re
from pathlib import Path

import boto3

from python_artifacts.fetch import fetch
from python_artifacts.publish import publish


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("botocore").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(required=True)
    for operation in (fetch, publish):
        command = commands.add_parser(operation.__name__)
        command.set_defaults(operation=operation)
        for name in ("bucket", "prefix"):
            command.add_argument("--" + name, required=True)
        if operation is fetch:
            command.add_argument("--requirements", type=Path, required=True)
            command.add_argument("--destination", type=Path, required=True)
        else:
            command.add_argument("--advance", action="store_true")
            command.add_argument("--directory", type=Path, required=True)
            for name in ("commit", "package", "version"):
                command.add_argument("--" + name, required=True)
    args = vars(parser.parse_args())
    operation = args.pop("operation")
    if not re.fullmatch(r"[\w-]+(/[\w-]+)*", args["prefix"]):
        parser.error("Invalid prefix")
    try:
        result = operation(boto3.client("s3"), **args)
    except Exception as exc:  # noqa: BLE001 - command boundary
        parser.exit(1, f"{operation.__name__}: {exc}\n")
    for name, value in result.items():
        if "\n" in value or "\r" in value:
            parser.error("Multiline output")
        print(f"{name}={value}")
        if "GITHUB_OUTPUT" in os.environ:
            with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
                print(f"{name}={value}", file=stream)
