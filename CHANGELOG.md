# Changelog

All notable changes to the Fadenstack Python SDK (the `fadenstack-sdk` package). The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the package follows [Semantic Versioning](https://semver.org/):
before 1.0, a minor version may break the API, and this file says where it does.

## [Unreleased]

The package is in development and has not been released. What it holds today:

- `fadenstack.client`: the connection to a Fadenstack server (`FadenstackClient`), sign-in with a password or by pairing,
  agent tokens and their stores, the chat client, the connection to your own model endpoint (`ModelEndpoint`, `EndpointCheck`),
  errors, governance notices and logging.
- `fadenstack.agents`: the governed agent runtime. The builder, sessions and the turn loop, host tools, tool modes and
  approvals, grants, the record of tool calls, local sessions, your data on the device (export and removal), Stop everything,
  and standalone mode on your own endpoint.
- `fadenstack.secrets` and the storage paths (`fadenstack.client.storage.paths`): protected storage of keys and sign-ins on the
  device, and the person's own folders for data, settings and logs.
- `fadenstack.skills`: Agent Skills on the device, the person's own and bundled ones.
- `fadenstack.mcp`: local MCP servers as tools, over HTTP and as programs the SDK starts, with the person's list, their policy
  and the checks on a program that changed.
- `fadenstack.provenance`: content marking, with the device's own signing in standalone mode.
- `fadenstack.maf`: the bridge to the Microsoft Agent Framework (`as_maf_agent`; needs the `maf` extra).
- `fadenstack.testing`: a fake Fadenstack server and a fake model endpoint, for tests.
- `samples/`: a console agent, a script on your own model, and a live check with the fake it runs against.
