"""A person's own AI endpoint (standalone mode): its address, its errors, where a host points, its chat client, and the check
that tries it. TypeScript: `@fadenstack/client` `endpoints/`.
"""

from fadenstack.client.endpoints.direct_chat_client import DirectChatClient
from fadenstack.client.endpoints.endpoint import (
    EndpointDialect,
    EndpointPreset,
    EndpointServer,
    KeyHeader,
    MaxTokensField,
    ModelEndpoint,
    ThinkingSwitch,
    WatermarkSwitchOff,
    endpoint_server_by_host,
)
from fadenstack.client.endpoints.endpoint_check import (
    EndpointCheck,
    EndpointCheckOptions,
    EndpointPlace,
    EndpointProblem,
    EndpointReport,
    EndpointReportData,
)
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
from fadenstack.client.endpoints.endpoint_transport import (
    ENDPOINT_MAX_BODY_CHARS,
    EndpointRequest,
    EndpointTransport,
    ParsedEndpointError,
    check_plain_http,
    parse_endpoint_error,
    to_endpoint_error,
)
from fadenstack.client.endpoints.endpoint_url import (
    endpoint_base,
    endpoint_chat_completions,
    endpoint_models,
    endpoint_origin,
    endpoint_root,
    endpoint_route,
)
from fadenstack.client.endpoints.endpoint_wire import (
    ENDPOINT_PASS_THROUGH,
    endpoint_request,
    is_deterministic,
    is_unread,
    parse_watermark_header,
)
from fadenstack.client.endpoints.host_scope import (
    AddressResolver,
    AddressScope,
    host_scope,
    resolve_host,
)
from fadenstack.client.endpoints.text_watermarks import (
    EndpointWatermarkStatus,
    TextWatermark,
    TextWatermarks,
)

__all__ = [
    "ENDPOINT_MAX_BODY_CHARS",
    "ENDPOINT_PASS_THROUGH",
    "AddressResolver",
    "AddressScope",
    "DirectChatClient",
    "EndpointCheck",
    "EndpointCheckOptions",
    "EndpointContextLengthError",
    "EndpointDialect",
    "EndpointKeyRejectedError",
    "EndpointModelNotFoundError",
    "EndpointNotCompatibleError",
    "EndpointOriginRefusedError",
    "EndpointPlace",
    "EndpointPlainHttpRefusedError",
    "EndpointPreset",
    "EndpointProblem",
    "EndpointReport",
    "EndpointReportData",
    "EndpointRequest",
    "EndpointServer",
    "EndpointTransport",
    "EndpointUnreachableError",
    "EndpointWatermarkStatus",
    "KeyHeader",
    "MaxTokensField",
    "ModelEndpoint",
    "ParsedEndpointError",
    "PlainHttpRefusal",
    "ServerCertificateError",
    "TextWatermark",
    "TextWatermarks",
    "ThinkingSwitch",
    "WatermarkSwitchOff",
    "check_plain_http",
    "clean_endpoint_text",
    "endpoint_base",
    "endpoint_chat_completions",
    "endpoint_models",
    "endpoint_origin",
    "endpoint_request",
    "endpoint_root",
    "endpoint_route",
    "endpoint_server_by_host",
    "host_scope",
    "is_deterministic",
    "is_unread",
    "parse_endpoint_error",
    "parse_watermark_header",
    "resolve_host",
    "safe_endpoint_code",
    "to_endpoint_error",
]
