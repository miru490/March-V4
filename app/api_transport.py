"""HTTPS transport shared by the single-shot worker and the model-list probe."""
import hashlib
import http.client
import json
import ssl
from urllib.parse import urlsplit

import api_settings

_PATHS = {"GPT": "/responses", "DS": "/chat/completions"}


def route_id(snapshot, provider):
    """Bind a local reservation to a route, without writing the endpoint or key to the ledger."""
    item = snapshot[provider]
    data = [provider, item["base"], item["model"], snapshot["revision"]]
    return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()


def endpoint(provider, base, *, models=False):
    """Treat the supplied base as a prefix, never resolve server-provided URLs."""
    if provider not in _PATHS:
        raise ValueError("未知的服务类型")
    prefix = urlsplit(api_settings.normalize_base(base))
    path = prefix.path.rstrip("/") + ("/models" if models else _PATHS[provider])
    return prefix.hostname, prefix.port or 443, path


def connect(host, port, timeout):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_default_certs()
    if (context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname
            or context.keylog_filename is not None):
        raise PermissionError()
    client = http.client.HTTPSConnection(host, port, context=context, timeout=timeout)
    client.auto_open = 0
    try:
        client.connect()
        if not client.sock.getpeercert() or client.sock.server_hostname != host:
            raise PermissionError()
        return client
    except BaseException:
        client.close()
        raise
