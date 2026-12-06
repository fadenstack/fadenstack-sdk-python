# Releasing

**This is the plan. The release workflow does not exist yet, and the SDK has not been released.** Until the
workflow is in `.github/workflows/release.yml`, nothing below happens and nothing is published.

A tag will publish a release. The workflow will check that the tag names the package's version, run the type check,
the lint and the tests, and build the wheel and the source distribution once with uv (`uv build`). It will then make a
GitHub release for the tag with those files, and core's shared release workflow will add an SBOM (CycloneDX, BSI
TR-03183-2), the OSV scan with OpenVEX and CSAF, the OpenSSF Scorecard, keyless cosign signatures and GitHub's
attestations to it. Only then will it publish the same files to PyPI with Trusted Publishing, which also uploads their
PEP 740 attestations: no PyPI token is stored anywhere. A high-severity finding without a statement in the
repository's OpenVEX file will stop the release before anything is published. Each publish waits for the maintainers'
explicit go.

Started by hand (**Run workflow**), the workflow will be a dry run: the build and the supply chain's SBOM, scan and
Scorecard, shown in the run's summary; nothing is signed, uploaded or published.

1. Set the version in `src/fadenstack/_version.py`, then update the lock file:

    ```bash
    uv lock
    ```

2. Commit, then tag and push:

    ```bash
    git tag vX.Y.Z
    git push origin main vX.Y.Z
    ```

3. Watch the **Release** workflow. A version with a suffix (`X.Y.ZrcN`, tag `vX.Y.ZrcN`) is a pre-release on PyPI,
   so `pip install` and `uv add` keep getting the latest release.

A version can never be published twice on PyPI, not even after it is removed. Rehearse with an rc version. If the
workflow stops half-way, run it again: it skips the files that are on PyPI already.

## Checking a release's files

Core's shared workflow signs and attests, so name its repository as the signer:

```bash
gh release download vX.Y.Z -R fadenstack/fadenstack-sdk-python -p "fadenstack_sdk-X.Y.Z-py3-none-any.whl"
gh attestation verify fadenstack_sdk-X.Y.Z-py3-none-any.whl --repo fadenstack/fadenstack-sdk-python --signer-repo fadenstack/fadenstack
```

PyPI serves the same bytes (the SHA-256 it lists for each file is the file's digest) and shows the PEP 740
attestation of each file the workflow published. Each file's SBOM (`.cdx.json`), its OpenVEX document and the cosign
bundles (`.sigstore.json`) are next to it on the release.

## Before the first release (once)

PyPI can trust a workflow before the project exists, so the first version needs no manual upload: you register a
pending publisher. These steps are for the maintainers and wait for the workflow to exist.

1. Your PyPI account has two-factor authentication and may create the `fadenstack-sdk` project.
2. Build and test from a clean checkout of the tag:

    ```bash
    uv sync --all-extras --locked
    uv run ruff check src tests
    uv run pyright
    uv run pytest
    uv build
    ```

3. On pypi.org, under **Your account**, **Publishing**, add a pending publisher for `fadenstack-sdk` with this
   repository (`fadenstack/fadenstack-sdk-python`), the workflow `release.yml` and the environment `pypi`. The project
   then takes the same setting under **Manage**, **Publishing**.
4. In this repository's **Settings**, **Environments**, create `pypi`, allow only tags `v*` to deploy to it, and add
   the maintainers as required reviewers: that is the explicit go for each publish.
