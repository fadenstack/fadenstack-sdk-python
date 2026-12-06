"""A person's own AI endpoint (standalone mode): its address, its errors, and where a host points.
TypeScript: `@fadenstack/client` `endpoints/`.
"""

from fadenstack.client.endpoints.endpoint_errors import (
    EndpointContextLengthError,
    EndpointKeyRejectedError,
    EndpointModelNotFoundError,
    EndpointNotCompatibleError,
    EndpointOriginRefusedError,
    EndpointPlainHttpRefusedError,
    EndpointUnreachableError,
    PlainHttpRefusal,
    ServerCertificateError,
)
from fadenstack.client.endpoints.endpoint_text import (
    clean_endpoint_text,
    safe_endpoint_code,
)
from fadenstack.client.endpoints.endpoint_url import (
    endpoint_base,
    endpoint_chat_completions,
    endpoint_models,
    endpoint_origin,
    endpoint_root,
    endpoint_route,
)
from fadenstack.client.endpoints.host_scope import (
    AddressScope,
    host_scope,
)

__all__ = [
    "AddressScope",
    "EndpointContextLengthError",
    "EndpointKeyRejectedError",
    "EndpointModelNotFoundError",
    "EndpointNotCompatibleError",
    "EndpointOriginRefusedError",
    "EndpointPlainHttpRefusedError",
    "EndpointUnreachableError",
    "PlainHttpRefusal",
    "ServerCertificateError",
    "clean_endpoint_text",
    "endpoint_base",
    "endpoint_chat_completions",
    "endpoint_models",
    "endpoint_origin",
    "endpoint_root",
    "endpoint_route",
    "host_scope",
    "safe_endpoint_code",
]
