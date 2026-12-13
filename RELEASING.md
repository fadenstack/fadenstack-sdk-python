# Releasing

The workflow `.github/workflows/release.yml` does what is described here.

A tag publishes a release. The workflow checks that the tag names the package's version (`src/fadenstack/_version.py`), runs
the lint, the format check, the type check and the tests, and builds the wheel and the source distribution once with uv
(`uv build`). It then makes a GitHub release for the tag with those two files, and core's shared release workflow adds an SBOM
for each file (CycloneDX), the OSV scan with OpenVEX and CSAF, the OpenSSF Scorecard, keyless cosign signatures
and GitHub's attestations to it. Only then does it publish the same two files to PyPI with Trusted Publishing, which also
uploads their PEP 740 attestations: no PyPI token is stored anywhere. A high-severity finding without a statement in the
repository's OpenVEX file (`.vex/openvex.json`) stops the release before anything is published. The SBOMs do not list
the packages this one depends on, so the scan does not cover them. `uv audit` checks them in
`uv.lock` before the build, and any known flaw there stops the release. The publish job uses the GitHub
environment `pypi`, so it waits for the maintainers' explicit go.

Started by hand (**Run workflow**), the workflow is a dry run: the checks, the build, and the supply chain's SBOM, scan and
Scorecard, shown in the run's summary. Nothing is signed, uploaded or published, and the GitHub release and PyPI jobs do not
run, not even when it is started on a tag.

1. Set the version in `src/fadenstack/_version.py` (a release has no `.dev` part: `0.4.0`, or `0.4.0rc1` for a pre-release),
   then update the lock file:

    ```bash
    uv lock
    ```

2. Commit, then tag and push. The tag is `v` and the version, exactly:

    ```bash
    git tag vX.Y.Z
    git push origin main vX.Y.Z
    ```

3. Watch the **Release** workflow, and give the go for the `pypi` environment when it asks. A version with a suffix
   (`X.Y.ZrcN`, tag `vX.Y.ZrcN`) is a pre-release on PyPI, so `pip install` and `uv add` keep getting the latest release.

A version can never be published twice on PyPI, not even after it is removed. Rehearse with an rc version. If the workflow
stops half-way, run it again: it builds again (hatchling's files do not change with the time of the build), replaces the
GitHub release's files with this run's, and skips the files that are on PyPI already.

## Checking a release's files

Core's shared workflow signs and attests, so name its repository as the signer:

```bash
gh release download vX.Y.Z -R fadenstack/fadenstack-sdk-python -p "fadenstack_sdk-X.Y.Z-py3-none-any.whl"
gh attestation verify fadenstack_sdk-X.Y.Z-py3-none-any.whl --repo fadenstack/fadenstack-sdk-python --signer-repo fadenstack/fadenstack
```

PyPI serves the same bytes (the SHA-256 it lists for each file is the file's digest) and shows the PEP 740 attestation of each
file the workflow published. Each file's SBOM (`.cdx.json`), its OpenVEX document and the cosign bundles (`.sigstore.json`) are
next to it on the release.

## Before the first release (once)

PyPI can trust a workflow before the project exists, so the first version needs no manual upload: you register a pending
publisher. These steps are for the maintainers.

1. Your PyPI account has two-factor authentication and may create the `fadenstack-sdk` project.
2. Make the repository public. The supply chain signs keyless, which writes the repository's address to a public log, and its
   shared workflow refuses keyless signing in a private repository; GitHub's attestations also need a public one, and so do
   an environment's required reviewers, unless the organization is on GitHub Enterprise. Do it before the first tag, not
   after.
3. In this repository's **Settings**, **Environments**, create `pypi`, allow only tags `v*` to deploy to it, and add the
   maintainers as required reviewers: that is the explicit go for each publish. Leave **Prevent self-review** off when the
   person who pushes the tag is the one who gives the go.
4. On pypi.org, under **Your account**, **Publishing**, add a pending publisher for `fadenstack-sdk` with this repository
   (`fadenstack/fadenstack-sdk-python`), the workflow `release.yml` and the environment `pypi`. A pending publisher does not
   reserve the name, so publish the first version soon after. After the first release the project takes the same setting
   under **Manage**, **Publishing**.
5. Build and test from a clean checkout of the commit you mean to tag:

    ```bash
    uv sync --all-extras --locked
    uv run ruff check src tests tools samples
    uv run ruff format --check src tests tools samples
    uv run pyright
    uv run pytest
    uv build
    ```

6. Check the text of the release: `CHANGELOG.md` has a section for the version, and `README.md`, `SECURITY.md`,
   `docs/index.md` and `docs/parity.md` name it.
