# Fadenstack SDK for Python

**In development: not released.** This is the Python SDK for [Fadenstack](https://fadenstack.com). No version has been
published on PyPI, so there is nothing to install yet, and anything in this repository may be incomplete or change at
any time.

It follows the feature set and the names of the
[Fadenstack TypeScript SDK](https://github.com/fadenstack/fadenstack-sdk-typescript), and, where a desktop differs
from a browser, the behaviour of the [Fadenstack .NET SDK](https://github.com/fadenstack/fadenstack-sdk-dotnet).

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
