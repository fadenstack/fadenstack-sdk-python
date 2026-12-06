"""What a release publishes. TypeScript: `test/release.test.ts`.

Not applicable: the cases `ships LICENSE and NOTICE in %s as the repository has them` (TypeScript ships several packages; this
repository is one).
"""

from importlib.metadata import version

from fadenstack.client.manifest import SDK_VERSION


def test_reports_the_packages_version_as_sdk_version() -> None:
    assert version("fadenstack-sdk") == SDK_VERSION
