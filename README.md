<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/banner-dark.png">
    <img alt="Fadenstack SDK for Python: governed AI agents inside your own software" src="docs/images/readme/banner-light.png" width="100%">
  </picture>
</p>

# Fadenstack SDK for Python

This is the Python SDK for [Fadenstack](https://fadenstack.com), on PyPI as `fadenstack-sdk`: `pip install fadenstack-sdk`
(or `uv add fadenstack-sdk`).

It follows the feature set and the names of the
[Fadenstack TypeScript SDK](https://github.com/fadenstack/fadenstack-sdk-typescript), and, where a desktop differs
from a browser, the behaviour of the [Fadenstack .NET SDK](https://github.com/fadenstack/fadenstack-sdk-dotnet).

## What is in it

- `fadenstack.client`: the connection to a Fadenstack server, sign-in by password or pairing, and the connection to your own
  model endpoint.
- `fadenstack.agents`: the governed agent runtime: sessions, host tools, tool modes, approvals, the record of tool calls,
  your data on the device and Stop everything.
- `fadenstack.secrets`: protected storage of keys and sign-ins on the device.
- `fadenstack.skills`, `fadenstack.mcp` (local servers and programs), `fadenstack.provenance` (content marking).
- `fadenstack.maf`: the bridge to the Microsoft Agent Framework.
- `fadenstack.testing`: a fake server and a fake endpoint for tests.

[docs/index.md](docs/index.md) is where the documentation starts, and [samples/README.md](samples/README.md) has the samples. Add
the extras you need when you install, for example `pip install "fadenstack-sdk[mcp]"`. The samples, and work on the SDK
itself, need a checkout of this repository (see below).

## Contributing

How the code is ported, named and tested is in [PORTING.md](PORTING.md). Read it, and then
[CONTRIBUTING.md](CONTRIBUTING.md), before you open a pull request.

To work on the code you need [uv](https://docs.astral.sh/uv/) and Python 3.11 or later:

```bash
uv sync --all-extras
uv run pytest
uv run ruff check src tests
uv run pyright
```

## More

- [Changelog](CHANGELOG.md)
- [Security policy](SECURITY.md)
- [Trademarks](TRADEMARKS.md)
- [Third-party notices](THIRD-PARTY-NOTICES)
- Licensed under the [Apache License 2.0](LICENSE)
