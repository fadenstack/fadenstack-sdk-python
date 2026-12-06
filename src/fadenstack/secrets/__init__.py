"""Encryption at rest for what the SDK keeps on a device: DPAPI on Windows, the OS key store (Keychain, Secret Service) on macOS
and Linux, owner-only files otherwise. TypeScript: `@fadenstack/agents` `secretProtection.ts`. .NET: `Fadenstack.Secrets` and
`Fadenstack.Auth.SecretProtection`.

This part imports nothing of the rest of the SDK.
"""

from fadenstack.secrets.fadenstack_secrets import use_os_key_store
from fadenstack.secrets.log import SECRETS_LOG_CATEGORY, SecretsLogEvent, SecretsLogger
from fadenstack.secrets.secret_protection import (
    DpapiSecretProtector,
    OwnerOnlyFileProtector,
    SecretProtectionError,
    SecretProtector,
    default_protector,
    owner_only,
    read_kept,
    read_shared,
    use_protector,
    write_owner_only,
)

__all__ = [
    "SECRETS_LOG_CATEGORY",
    "DpapiSecretProtector",
    "OwnerOnlyFileProtector",
    "SecretProtectionError",
    "SecretProtector",
    "SecretsLogEvent",
    "SecretsLogger",
    "default_protector",
    "owner_only",
    "read_kept",
    "read_shared",
    "use_os_key_store",
    "use_protector",
    "write_owner_only",
]
