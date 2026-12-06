"""The one call a host makes to encrypt the SDK's data on this device. .NET: `Fadenstack.Secrets/FadenstackSecrets.cs`."""

from __future__ import annotations

import os

from fadenstack.secrets import os_key_store
from fadenstack.secrets.log import SecretsLogger
from fadenstack.secrets.secret_protection import use_protector

__all__ = ["use_os_key_store"]


def use_os_key_store(logger: SecretsLogger | None = None, *, data_root: str | os.PathLike[str]) -> bool:
    """Makes the OS key store the default protector (`use_protector`). Call it once at start-up, before any store, token store
    or agent is created. Returns whether data is now encrypted at rest; False (headless Linux without a Secret Service) leaves
    the owner-only files, and the agent then keeps transcripts in memory only. `data_root` is
    `fadenstack.client.storage.data_root()`; see `os_key_store.try_create`. .NET: `FadenstackSecrets.UseOsKeyStore`."""
    encrypts, protector = os_key_store.try_create(logger, data_root=data_root)
    if encrypts:
        use_protector(protector)
    return encrypts
