"""A deliberately narrow confidential OIDC client; no token or error logging."""

import base64
import hashlib
import hmac
import re
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

import jwt
import requests
from django.conf import settings
from django.urls import Resolver404, resolve


class AuthenticationFailed(Exception):
    """The provider or the transaction did not meet our security requirements."""


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _url(value, *, issuer=False):
    if not isinstance(value, str) or not value or value != value.strip():
        raise AuthenticationFailed
    if re.search(r"[\x00-\x20\x7f\\]", value):
        raise AuthenticationFailed
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise AuthenticationFailed from None
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.fragment or parsed.query or (port is not None and not 1 <= port <= 65535)):
        raise AuthenticationFailed
    if issuer and value.endswith("/"):
        raise AuthenticationFailed
    return parsed


def _origin(parsed):
    return parsed.scheme, parsed.hostname.lower(), parsed.port or 443


@dataclass(frozen=True)
class Config:
    issuer: str
    client_id: str
    client_secret: str
    redirect_uri: str
    success_url: str


def get_config():
    values = [getattr(settings, "CENTRAL_AUTH_" + name, None) for name in (
        "ISSUER", "CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URI", "SUCCESS_URL"
    )]
    if any(not isinstance(value, str) or not value or value.strip() != value for value in values):
        raise AuthenticationFailed
    config = Config(*values)
    if (len(config.issuer) > 500 or len(config.client_id) > 200
            or len(config.client_secret) < 32 or len(config.client_secret) > 1000
            or re.search(r"[\x00-\x1f\x7f]", config.client_id + config.client_secret)):
        raise AuthenticationFailed
    _url(config.issuer, issuer=True)
    callback = _url(config.redirect_uri)
    _url(config.success_url)
    # Never authorize an administrator-typo'd endpoint or a different URL path.
    try:
        from .views import callback as callback_view
        if resolve(callback.path).func is not callback_view:
            raise AuthenticationFailed
    except Resolver404:
        raise AuthenticationFailed from None
    # Signed-cookie sessions expose the browser secret/ticket and allow session
    # rollback. Only server-side session stores are supported.
    if settings.SESSION_ENGINE == "django.contrib.sessions.backends.signed_cookies":
        raise AuthenticationFailed
    return config


def _response_json(method, url, **kwargs):
    """No redirects, bounded download and timeouts; never include response data in errors."""
    response = None
    try:
        response = requests.request(method, url, timeout=(3.05, 8), allow_redirects=False,
                                    stream=True, **kwargs)
        if response.status_code != 200:
            raise AuthenticationFailed
        data = bytearray()
        for chunk in response.iter_content(chunk_size=8192):
            data.extend(chunk)
            if len(data) > 65536:
                raise AuthenticationFailed
        import json
        result = json.loads(data)
        if not isinstance(result, dict):
            raise AuthenticationFailed
        return result
    except (requests.RequestException, ValueError, UnicodeError, TypeError):
        raise AuthenticationFailed from None
    finally:
        if response is not None:
            response.close()


def _has(values, member):
    return isinstance(values, list) and all(isinstance(item, str) for item in values) and member in values


def discovery(config):
    metadata = _response_json("GET", config.issuer + "/.well-known/openid-configuration")
    if (metadata.get("issuer") != config.issuer
            or not _has(metadata.get("response_types_supported"), "code")
            or not _has(metadata.get("code_challenge_methods_supported"), "S256")
            or not _has(metadata.get("id_token_signing_alg_values_supported"), "RS256")
            or not _has(metadata.get("token_endpoint_auth_methods_supported"), "client_secret_post")):
        raise AuthenticationFailed
    issuer_origin = _origin(_url(config.issuer, issuer=True))
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        endpoint = metadata.get(key)
        if _origin(_url(endpoint)) != issuer_origin:
            raise AuthenticationFailed
    return metadata


def authorization_url(config, metadata, state, nonce, verifier):
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    params = {
        "response_type": "code", "client_id": config.client_id,
        "redirect_uri": config.redirect_uri, "scope": "openid", "state": state,
        "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256",
    }
    return metadata["authorization_endpoint"] + "?" + urlencode(params)


def exchange_and_validate(config, metadata, code, verifier, nonce):
    payload = _response_json("POST", metadata["token_endpoint"], data={
        "grant_type": "authorization_code", "client_id": config.client_id,
        "client_secret": config.client_secret, "code": code,
        "redirect_uri": config.redirect_uri, "code_verifier": verifier,
    }, headers={"Accept": "application/json"})
    token = payload.get("id_token")
    if not isinstance(token, str) or not token or len(token) > 16384:
        raise AuthenticationFailed
    jwks = _response_json("GET", metadata["jwks_uri"], headers={"Accept": "application/json"})
    try:
        header = jwt.get_unverified_header(token)
        if (header.get("alg") != "RS256" or not isinstance(header.get("kid"), str)
                or not header["kid"] or len(header["kid"]) > 256 or "jku" in header or "x5u" in header
                or "jwk" in header or "crit" in header):
            raise AuthenticationFailed
        keys = jwks.get("keys")
        if not isinstance(keys, list) or len(keys) > 20:
            raise AuthenticationFailed
        matching = [key for key in keys if isinstance(key, dict) and key.get("kid") == header["kid"]
                    and key.get("kty") == "RSA" and key.get("use", "sig") == "sig"
                    and key.get("alg", "RS256") == "RS256"]
        if len(matching) != 1:
            raise AuthenticationFailed
        key = jwt.PyJWK.from_dict(matching[0], algorithm="RS256").key
        if key.key_size < 2048:
            raise AuthenticationFailed
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=config.client_id,
                            issuer=config.issuer,
                            options={"require": ["iss", "sub", "aud", "exp", "iat", "nonce"]})
        subject = claims.get("sub")
        token_nonce = claims.get("nonce")
        audience = claims.get("aud")
        azp = claims.get("azp")
        if (not isinstance(subject, str) or not subject or len(subject) > 255
                or not subject.isascii() or any(ord(char) < 32 or ord(char) == 127 for char in subject)
                or not isinstance(token_nonce, str)
                or not hmac.compare_digest(token_nonce.encode("utf-8"), nonce.encode("utf-8"))
                or (isinstance(audience, list) and len(audience) > 1 and azp != config.client_id)
                or (azp is not None and azp != config.client_id)):
            raise AuthenticationFailed
        return {"iss": claims["iss"], "sub": subject}
    except (jwt.PyJWTError, ValueError, TypeError, KeyError, AttributeError):
        raise AuthenticationFailed from None
