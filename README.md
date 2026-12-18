# Python wheels on S3

Publish one tested pure Python wheel per release. Fetch exact versions without
resolving dependencies or running downloaded code. Both composite actions run
the same CLI from this checkout in a temporary virtual environment.

Use Python 3.11+ and an authenticated AWS SDK environment with a region.
Pin the actions to a full commit. The caller owns authentication, tests,
storage policy and installation. Never grant publishing credentials to PRs.

```yaml
- uses: m-emm/mege-github-actions/publish-python-package@<commit>
  id: release
  with:
    bucket: example-bucket
    prefix: python
    directory: dist
    package: example
    version: "1.0"
    commit: ${{ github.sha }}
```

The distribution directory must contain a single py3-none-any wheel and
optionally its source tarball for audit. Supply the normalized name and
canonical version. Allow GetObject and conditional PutObject on just
`python/example/*`. The tool checks each object on readback and writes
`python/example/1.0/manifest.json` last. Retry with the very same files and
source SHA. Different bytes require a new version. For a concurrent S3
conflict, retry the entire publication. Keep distributions small enough
to fit in memory.

Review and commit the emitted `requirement` line in private-requirements.txt.
List each private dependency once, including transitive dependencies.

```yaml
- uses: m-emm/mege-github-actions/fetch-python-packages@<commit>
  with:
    bucket: example-bucket
    prefix: python
    requirements: private-requirements.txt
    destination: wheels
```

Grant GetObject on approved manifests and wheels only. The destination must
be new. On success it contains verified wheels and receipt.json with source
commits, object keys, sizes and hashes. Install public dependencies separately.

```sh
python -m pip install --no-index --no-deps --require-hashes --find-links=wheels -r private-requirements.txt
python -m pip check
```

## Local use

Install this checkout with `python -m pip install .` in a dedicated environment.
The commands accept the same inputs as the actions.

```sh
mege-python-artifacts fetch --bucket example-bucket --prefix python \
  --requirements private-requirements.txt --destination wheels
mege-python-artifacts publish --bucket example-bucket --prefix python \
  --directory dist --package example --version 1.0 --commit "$(git rev-parse HEAD)"
```

Run `python -m pip install . pytest` and `python -m pytest -q` to test offline
against a synthetic store. No cloud account is needed for tests.

### Following the latest verified wheel

Set `advance: "true"` on publish to maintain a copy of the newest immutable
manifest at `<prefix>/<package>/latest.json`. Grant conditional creation on
the package prefix and conditional replacement with If-Match only on that
one key. Versions follow PEP 440 ordering. A late publisher cannot roll back
the pointer.

Run `reconcile-python-package` in a disposable main checkout with Git push
credentials and read access to both the pointer and immutable releases.
Supply `bucket`, `prefix`, `package`, `lock` and optionally `metadata`
(a setup.cfg with the same exact dependency). The action verifies the wheel
and commit, then pushes both pins together, retrying competing pushes.
It reports `changed` so the caller can dispatch its production workflow.
Always configure the source and paths in the consuming workflow. Treat a
notification only as a reason to check the pointer.
