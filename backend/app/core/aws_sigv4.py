"""Shared AWS Signature Version 4 request signer using standard-library HMAC/SHA-256."""

import hashlib
import hmac
from collections.abc import Mapping, Sequence
from datetime import datetime
from urllib.parse import quote


def _aws_hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _canonical_uri(path: str) -> str:
    cleaned = path if path.startswith("/") else f"/{path}"
    return quote(cleaned, safe="/-_.~")


def canonicalize_query_params(
    query_params: Mapping[str, str] | Sequence[tuple[str, str]] | None,
) -> str:
    """Return RFC 3986 percent-encoded sorted query string required by AWS SigV4."""
    if not query_params:
        return ""
    items = list(query_params.items()) if isinstance(query_params, Mapping) else list(query_params)
    encoded_pairs = sorted(
        (quote(str(k), safe="-_.~"), quote(str(v), safe="-_.~")) for k, v in items
    )
    return "&".join(f"{k}={v}" for k, v in encoded_pairs)


def sign_aws_v4(
    *,
    method: str,
    host: str,
    path: str,
    body: bytes,
    region: str,
    service: str,
    access_key_id: str,
    secret_access_key: str,
    now: datetime,
    query_params: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
    extra_headers: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Compute AWS SigV4 Authorization and required X-Amz-* headers for an HTTP request."""
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body).hexdigest()

    headers_to_sign: dict[str, str] = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    passthrough_headers: dict[str, str] = {}
    if extra_headers:
        for raw_key, raw_val in extra_headers.items():
            lower_key = raw_key.strip().lower()
            clean_val = " ".join(str(raw_val).strip().split())
            if not lower_key or lower_key == "authorization":
                continue
            headers_to_sign[lower_key] = clean_val
            passthrough_headers[raw_key.strip()] = clean_val

    sorted_header_names = sorted(headers_to_sign.keys())
    canonical_headers = "".join(f"{name}:{headers_to_sign[name]}\n" for name in sorted_header_names)
    signed_headers = ";".join(sorted_header_names)
    canonical_query = canonicalize_query_params(query_params)
    canonical_request = "\n".join(
        [
            method.upper(),
            _canonical_uri(path),
            canonical_query,
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )

    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    k_date = _aws_hmac(f"AWS4{secret_access_key}".encode(), date_stamp)
    k_region = _aws_hmac(k_date, region)
    k_service = _aws_hmac(k_region, service)
    k_signing = _aws_hmac(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    authorization = (
        f"AWS4-HMAC-SHA256 Credential={access_key_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )

    result: dict[str, str] = {
        **passthrough_headers,
        "Host": host,
        "X-Amz-Date": amz_date,
        "X-Amz-Content-Sha256": payload_hash,
        "Authorization": authorization,
    }
    return result
