#!/usr/bin/env python3
"""Provision Nginx Proxy Manager for the ONYX platform (docs/design/11 §3).

Integrated into setup.sh. Idempotent end to end:

  1. log in to the NPM API (POST /api/tokens);
  2. ensure a Let's Encrypt WILDCARD certificate for *.DOMAIN + DOMAIN,
     issued via DNS-01 with the rfc2136 provider (RFC 2136 dynamic update,
     TSIG key) — the same pattern as the other innotelinc platform projects;
  3. ensure the `onyx-api-basic-auth` Access List protects the `api` and
     `backup` hosts, and merge the API CORS preflight rules into the `api` host;
  4. ensure an NPM proxy host for every entry in NPM_SUBDOMAINS — `@` is the
     apex, where the console is served — each with the wildcard cert, SSL
     forced, websockets where enabled;
  5. keep the retired `app.<domain>` console host pointing at the apex with a
     301 when nothing else claims that name;
  6. print the final URL table.

Configuration comes from the environment (see .env.example):

  NPM_BASE_URL     http://127.0.0.1:81            (NPM API; set the shared
                   edge URL for NPM_MODE=external)
  NPM_EMAIL        admin / machine account allowed to use the API
  NPM_PASSWORD     its password
  DOMAIN           onyx.innotel.us
  DNS_NAMESERVER   host[:port] of the RFC 2136 authoritative server (an IP
                   or a hostname; certbot needs the resolved IP and a
                   separate port)
  TSIG_KEY_NAME    onyx-key.
  TSIG_KEY_SECRET  base64 TSIG secret
  TSIG_KEY_ALGORITHM  hmac-sha256
  NPM_SUBDOMAINS   "@=onyx-web:80 api=onyx-api:8080 ..." (space separated;
                   `@` is the apex, where the console is served)
  NPM_API_BASIC_AUTH_USER      onyx-api (NPM login for api/backup hosts)
  NPM_API_BASIC_AUTH_PASSWORD  used only when that login must be created;
                               later runs keep the password stored in NPM

No third-party packages: stdlib urllib only. Exits non-zero on any API error.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

BASE = os.environ.get("NPM_BASE_URL", "http://127.0.0.1:81").rstrip("/")
EMAIL = os.environ.get("NPM_EMAIL", "")
PASSWORD = os.environ.get("NPM_PASSWORD", "")
DOMAIN = os.environ.get("DOMAIN", "onyx.innotel.us").strip().lstrip(".")
NAMESERVER = os.environ.get("DNS_NAMESERVER", "")
TSIG_NAME = os.environ.get("TSIG_KEY_NAME", "")
TSIG_SECRET = os.environ.get("TSIG_KEY_SECRET", "")
TSIG_ALGO = os.environ.get("TSIG_KEY_ALGORITHM", "hmac-sha256")

# Device trust (docs/design/11 §10): hosts gated by TLS client certs.
# Space-separated subdomain names (`@` is the apex); empty disables the gate.
# Only local device trust is enforced by this script's NPM host config: with
# DEVICE_TRUST=off the subdomain list is ignored so a host never gets an mTLS
# block that references a CA the NPM instance does not mount.
DEVICE_TRUST_MODE = os.environ.get("DEVICE_TRUST", "off").strip().lower()
DEVICE_TRUST_SUBDOMAINS = (
    [
        s.strip()
        for s in os.environ.get("DEVICE_TRUST_SUBDOMAINS", "admin").replace(",", " ").split()
        if s.strip()
    ]
    if DEVICE_TRUST_MODE == "local"
    else []
)
# The device CA is generated on the host by scripts/provision-device-trust.sh
# and bind-mounted into the NPM container at /etc/letsencrypt/onyx-device-ca
# (docker-compose.yml), so that path is hardcoded in the generated block.


def strip_managed_block(text: str, begin: str, end: str) -> str:
    """Remove one managed block and its trailing newline, if present."""
    if begin not in text:
        return text
    pre, rest = text.split(begin, 1)
    _, post = rest.split(end, 1)
    if post.startswith("\n"):
        post = post[1:]
    return (pre + post).lstrip("\n")


def with_device_trust(existing: str, subdomain: str) -> str:
    """Merge the mTLS directives into a proxy host's advanced config.

    Idempotent: a previously managed block is replaced in place; anything the
    operator added is preserved. When subdomain is not gated, a stale managed
    block is stripped so re-runs converge in both directions.
    """
    begin, end = "# managed by npm-proxy-hosts.py (device trust", "# end device trust"
    text = strip_managed_block(existing or "", begin, end)
    if subdomain not in DEVICE_TRUST_SUBDOMAINS:
        return text
    block = (
        f"{begin}, docs/design/11 §10)\n"
        "ssl_client_certificate /etc/letsencrypt/onyx-device-ca/ca.crt;\n"
        "ssl_verify_client on;\n"
        "ssl_verify_depth 2;\n"
        f"{end}\n"
    )
    return (block + text).strip() + "\n" if text.strip() else block


# API login (docs/design/11 §3.1). NPM checks HTTP Basic Auth before proxying
# api.<domain> and backup.<domain>. The console asks for the same login and
# onyx-backup-run reads it from /etc/onyx/onyx-api-auth.conf.
API_ACCESS_LIST_NAME = "onyx-api-basic-auth"
API_AUTH_SUBDOMAINS = ("api", "backup")
API_CORS_SUBDOMAIN = "api"
API_BASIC_AUTH_USER = os.environ.get("NPM_API_BASIC_AUTH_USER", "onyx-api").strip() or "onyx-api"
API_BASIC_AUTH_PASSWORD = os.environ.get("NPM_API_BASIC_AUTH_PASSWORD", "")

CORS_BEGIN = "# managed by npm-proxy-hosts.py (api CORS preflight"
CORS_END = "# end api CORS preflight"
# This block first went onto the live API host by hand; strip the unmanaged
# copy on the first re-run so the managed replacement does not duplicate it.
LEGACY_API_CORS_RE = re.compile(
    r"# ONYX console CORS preflight:[^\r\n]*\r?\n"
    r"(?:#[^\r\n]*\r?\n)*"
    r"add_header Access-Control-Allow-Origin [^\r\n]*\r?\n"
    r"(?:add_header [^\r\n]*\r?\n)*"
    r"if \(\$request_method = OPTIONS\) \{\r?\n\s*return 204;\r?\n\}\r?\n?"
)


def with_api_cors_preflight(existing: str, enabled: bool) -> str:
    """Merge the API CORS preflight directives into a host's advanced config.

    Idempotent: replaces the managed block, migrates the hand-written block it
    supersedes, and preserves operator directives and other managed blocks.
    Non-API hosts lose a stale managed block. Browsers omit the Basic Auth
    header on OPTIONS, so preflight must answer before the Access List check;
    proxied responses keep the API's own Access-Control-* headers.
    """
    text = existing or ""
    had_block = CORS_BEGIN in text
    if had_block:
        text = strip_managed_block(text, CORS_BEGIN, CORS_END)
    stripped = LEGACY_API_CORS_RE.sub("", text)
    if stripped != text:
        text = stripped
        had_block = True
    if not enabled:
        if not had_block:
            return text
        text = text.strip()
        return f"{text}\n" if text else ""
    text = text.strip()
    block = (
        f"{CORS_BEGIN}, docs/design/11 §3.1)\n"
        "# ONYX console CORS preflight: browsers do not send the Basic Auth header on\n"
        "# OPTIONS, so answer preflight before the Access List login check. Real\n"
        "# requests still require the onyx-api login; proxied responses keep the API's\n"
        "# own Access-Control-Allow-Origin and CORS headers.\n"
        f'add_header Access-Control-Allow-Origin "https://{DOMAIN}" always;\n'
        'add_header Access-Control-Allow-Credentials "true" always;\n'
        'add_header Access-Control-Allow-Headers "Accept, Content-Type, Authorization, X-Onyx-Request-ID" always;\n'
        'add_header Access-Control-Allow-Methods "GET, POST, PUT, PATCH, DELETE, OPTIONS" always;\n'
        "if ($request_method = OPTIONS) {\n"
        "    return 204;\n"
        "}\n"
        f"{CORS_END}\n"
    )
    return (block + text + "\n") if text else block


def ensure_api_access_list(token: str) -> int:
    """Ensure the onyx-api Basic Auth Access List and return its id.

    NPM masks stored passwords, so an existing user is updated with an empty
    password (NPM keeps the stored one). NPM_API_BASIC_AUTH_PASSWORD is needed
    only when the list or its user must be created. The password is never
    printed.
    """
    lists = api("GET", "/api/nginx/access-lists", token)
    if not isinstance(lists, list):
        die("GET /api/nginx/access-lists returned an unexpected shape")
    existing = next((row for row in lists if row.get("name") == API_ACCESS_LIST_NAME), None)
    items: list = []
    if existing:
        detail = api("GET", f"/api/nginx/access-lists/{int(existing['id'])}?expand=items,clients", token)
        if isinstance(detail, dict) and isinstance(detail.get("items"), list):
            items = detail["items"]
    has_user = any(
        isinstance(item, dict) and item.get("username") == API_BASIC_AUTH_USER for item in items
    )
    if has_user:
        password = ""  # NPM keeps the stored password for an empty password
        password_note = "kept"
    else:
        password = API_BASIC_AUTH_PASSWORD
        if not password:
            die(
                f"Access List {API_ACCESS_LIST_NAME} needs the {API_BASIC_AUTH_USER} login; "
                "set NPM_API_BASIC_AUTH_PASSWORD in .env before the first run"
            )
        password_note = "set"

    desired = {
        "name": API_ACCESS_LIST_NAME,
        "satisfy_any": False,
        "pass_auth": False,
        "items": [{"username": API_BASIC_AUTH_USER, "password": password}],
        "clients": [],
    }
    if existing:
        list_id = int(existing["id"])
        api("PUT", f"/api/nginx/access-lists/{list_id}", token, desired)
        print(
            f"  access list: updated {API_ACCESS_LIST_NAME} "
            f"(id={list_id}, user={API_BASIC_AUTH_USER}, password {password_note})"
        )
        return list_id

    created = api("POST", "/api/nginx/access-lists", token, desired)
    list_id = created.get("id")
    if not list_id:
        die("access list create returned no id")
    print(f"  access list: created {API_ACCESS_LIST_NAME} (id={list_id}, user={API_BASIC_AUTH_USER})")
    return int(list_id)


# WebDAV ingress (docs/design/05 §5). onyx-davd serves /webdav/<share>, but it
# authenticates nobody itself: it requires the identity header its gateway
# asserts and refuses a request that has none. So the gateway has to assert it,
# and the username comes from the Authentik forward-auth header — which is what
# makes the WebDAV connection string the Shares page copies out a URL that works
# instead of one that answers 401.
WEBDAV_SUBDOMAIN = os.environ.get("WEBDAV_SUBDOMAIN", "@").strip() or "@"
WEBDAV_TARGET = os.environ.get("WEBDAV_TARGET", "onyx-davd:8081").strip()
WEBDAV_IDENTITY_HEADER = "X-Onyx-User"
WEBDAV_IDENTITY_SOURCE = "$http_x_authentik_username"


def webdav_location() -> dict:
    """The /webdav location added to the WebDAV subdomain's proxy host."""
    host, _, port = WEBDAV_TARGET.partition(":")
    return {
        "path": "/webdav",
        "forward_scheme": "http",
        "forward_host": host,
        "forward_port": int(port or 8081),
        # The path is preserved: davd routes on /webdav/<share>, so a rewrite
        # would send every request to a share named nothing.
        "forward_path": "/webdav",
        "advanced_config": (
            "# managed by npm-proxy-hosts.py (webdav identity, docs/design/05 §5)\n"
            f"proxy_set_header {WEBDAV_IDENTITY_HEADER} {WEBDAV_IDENTITY_SOURCE};\n"
        ),
    }


def hostname_for(sub: str) -> str:
    """The hostname a NPM_SUBDOMAINS entry names. `@` (or nothing) is the apex."""
    sub = sub.strip()
    return DOMAIN if sub in ("", "@") else f"{sub}.{DOMAIN}"


def die(msg: str) -> None:
    print(f"[npm-proxy-hosts] error: {msg}", file=sys.stderr)
    sys.exit(1)


def api(method: str, path: str, token: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=30) as resp:
            raw = resp.read()
            if not raw:
                return {}
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        die(f"{method} {path} -> HTTP {e.code}: {detail}")
    except Exception as e:  # noqa: BLE001 - surface any transport failure
        die(f"{method} {path} -> {e}")


def login() -> str:
    if not EMAIL or not PASSWORD:
        die("NPM_EMAIL / NPM_PASSWORD are required (set them in .env)")
    body = api("POST", "/api/tokens", "", {"identity": EMAIL, "secret": PASSWORD})
    token = body.get("token")
    if not token:
        die("login failed: no token returned (wrong NPM credentials?)")
    return token


def certificate_has_wildcard(cert: dict) -> bool:
    """Does this NPM certificate actually cover *.DOMAIN in its SAN?

    NPM stores the uploaded certificate's domain_names from what was entered
    in the UI, so a shared edge certificate can be named
    `cerulean-<domain>-wildcard` and carry the wildcard SAN in its PEM while
    NPM lists only the apex in domain_names. Check the certificate bytes too,
    so a re-run reuses that certificate instead of trying to issue another one.
    """
    meta = cert.get("meta")
    if not isinstance(meta, dict):
        return False
    pem = meta.get("certificate")
    if not isinstance(pem, str):
        return False
    match = re.search(
        r"-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----", pem, re.S
    )
    if not match:
        return False
    try:
        der = base64.b64decode(re.sub(r"\s+", "", match.group(1)), validate=True)
    except Exception:  # noqa: BLE001 - malformed PEM is not a reusable cert
        return False
    # The SAN dNSName is stored as ASCII inside the DER certificate.
    return f"*.{DOMAIN}".encode() in der


def certificate_expiry(cert: dict) -> datetime | None:
    """Parse NPM's expires_on timestamp as an aware UTC datetime."""
    raw = cert.get("expires_on")
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        expiry = datetime.fromisoformat(value)
    except ValueError:
        return None
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    return expiry.astimezone(timezone.utc)


def rfc2136_target(value: str) -> tuple[str, str]:
    """Split DNS_NAMESERVER into the IP and port certbot's rfc2136 plugin needs."""
    raw = value.strip()
    if not raw:
        die("DNS_NAMESERVER is required for RFC 2136 DNS-01 (for example 192.0.2.10:53)")
    host = raw
    port = "53"
    if raw.startswith("["):
        end = raw.find("]")
        if end < 0:
            die(f"DNS_NAMESERVER {value!r} has an unmatched '['")
        host = raw[1:end]
        rest = raw[end + 1 :]
        if rest:
            if not rest.startswith(":"):
                die(f"DNS_NAMESERVER {value!r} is not a valid host[:port]")
            port = rest[1:]
    elif raw.count(":") == 1:
        host, port = raw.rsplit(":", 1)
    if not host or not port.isdigit() or not 1 <= int(port) <= 65535:
        die(f"DNS_NAMESERVER {value!r} is not a valid host[:port] (RFC 2136 target)")
    try:
        ip = str(ipaddress.ip_address(host))
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, int(port), type=socket.SOCK_STREAM)
        except OSError as e:
            die(f"DNS_NAMESERVER host {host!r} could not be resolved: {e}")
        addresses = [info[4][0] for info in infos if info and info[4]]
        if not addresses:
            die(f"DNS_NAMESERVER host {host!r} did not resolve to an address")
        ipv4 = [address for address in addresses if ":" not in address]
        ip = ipv4[0] if ipv4 else addresses[0]
    return ip, port


def ensure_wildcard_cert(token: str) -> int:
    wildcard = f"*.{DOMAIN}"
    certs = api("GET", "/api/nginx/certificates", token)
    if not isinstance(certs, list):
        die("GET /api/nginx/certificates returned an unexpected shape")
    now = datetime.now(timezone.utc)
    rejected: list[str] = []
    for c in certs:
        names = c.get("domain_names") or []
        if not (wildcard in names or certificate_has_wildcard(c)):
            continue
        expiry = certificate_expiry(c)
        if expiry is None:
            rejected.append(f"id={c.get('id')} has no readable expires_on")
            continue
        if expiry <= now:
            rejected.append(f"id={c.get('id')} expired on {expiry.date().isoformat()}")
            continue
        print(
            f"  certificate: reuse existing id={c.get('id')} for {wildcard} "
            f"(expires {expiry.date().isoformat()})"
        )
        return int(c["id"])
    if rejected:
        die(
            f"refusing to reuse the wildcard certificate for {wildcard}: "
            + "; ".join(rejected)
            + " — renew the certificate before running setup.sh"
        )

    if not NAMESERVER or not TSIG_NAME or not TSIG_SECRET:
        die(
            "wildcard certificate requested but DNS_NAMESERVER / TSIG_KEY_NAME / "
            "TSIG_KEY_SECRET are not set (RFC 2136 DNS-01 challenge)"
        )

    ns_host, ns_port = rfc2136_target(NAMESERVER)
    creds = "\n".join(
        [
            "# ONYX wildcard cert — RFC 2136 (TSIG) DNS challenge",
            f"dns_rfc2136_server = {ns_host}",
            f"dns_rfc2136_port = {ns_port}",
            f"dns_rfc2136_name = {TSIG_NAME}",
            f"dns_rfc2136_secret = {TSIG_SECRET}",
            f"dns_rfc2136_algorithm = {TSIG_ALGO}",
        ]
    )
    payload = {
        "provider": "letsencrypt",
        "domain_names": [wildcard, DOMAIN],
        "meta": {
            "letsencrypt_agree": True,
            "dns_challenge": True,
            "dns_provider": "rfc2136",
            "dns_provider_credentials": creds,
            "propagation_seconds": 30,
        },
    }
    cert = api("POST", "/api/nginx/certificates", token, payload)
    cid = cert.get("id")
    if not cid:
        die("certificate request accepted but no id returned")
    print(f"  certificate: requested id={cid} for {wildcard} (issuance runs in background)")
    return int(cid)


DEFAULT_SUBDOMAINS = {
    "@": "onyx-web:80",
    "api": "onyx-api:8080",
    "auth": "authentic-server:9000",
    "storage": "onyx-objectstore:9000",
    "backup": "onyx-backupd:8084",
    "admin": "onyx-api:8080",
}


def configured_subdomains() -> dict[str, str]:
    subdomains: dict[str, str] = {}
    for pair in os.environ.get("NPM_SUBDOMAINS", "").split():
        if "=" not in pair:
            continue
        sub, target = pair.split("=", 1)
        subdomains[sub.strip()] = target.strip()
    if not subdomains:
        print("  subdomains: NPM_SUBDOMAINS unset, using platform defaults")
        return dict(DEFAULT_SUBDOMAINS)
    return subdomains


def ensure_proxy_hosts(
    token: str,
    cert_id: int,
    access_list_id: int,
    subdomains: dict[str, str] | None = None,
) -> list[dict]:
    if subdomains is None:
        subdomains = configured_subdomains()

    hosts = api("GET", "/api/nginx/proxy-hosts", token)
    if not isinstance(hosts, list):
        die("GET /api/nginx/proxy-hosts returned an unexpected shape")
    by_domain: dict[str, dict] = {}
    for h in hosts:
        for name in h.get("domain_names") or []:
            by_domain[name] = h

    results = []
    for sub, target in sorted(subdomains.items()):
        fqdn = hostname_for(sub)
        host, _, port = target.partition(":")
        existing = by_domain.get(fqdn)
        gated = "mTLS" if sub in DEVICE_TRUST_SUBDOMAINS else "open"
        if sub in API_AUTH_SUBDOMAINS:
            gated += ", API login"
        existing_advanced = existing.get("advanced_config") if existing else ""
        advanced = with_device_trust(existing_advanced, sub)
        advanced = with_api_cors_preflight(advanced, sub == API_CORS_SUBDOMAIN)
        # Keep an existing host's WebSocket choice; new hosts get the defaults.
        ws_default = sub in ("@", "app", "api", "admin")
        allow_ws = (
            bool(existing["allow_websocket_upgrade"])
            if existing and isinstance(existing.get("allow_websocket_upgrade"), bool)
            else ws_default
        )
        desired = {
            "domain_names": [fqdn],
            "forward_scheme": "http",
            "forward_host": host,
            "forward_port": int(port or 80),
            "certificate_id": cert_id,
            "ssl_forced": True,
            "block_exploits": True,
            "caching_enabled": False,
            "allow_websocket_upgrade": allow_ws,
            "access_list_id": str(access_list_id) if sub in API_AUTH_SUBDOMAINS else "0",
            "advanced_config": advanced,
            # The WebDAV surface lives under /webdav on one subdomain (default
            # the console host, so the URL the Shares page advertises resolves).
            "locations": [webdav_location()] if sub == WEBDAV_SUBDOMAIN else [],
            "hsts_enabled": False,
            "hsts_subdomains": False,
            "http2_support": True,
            "meta": {"letsencrypt_agree": True, "dns_challenge": True},
        }
        if existing:
            api("PUT", f"/api/nginx/proxy-hosts/{existing['id']}", token, desired)
            print(f"  proxy host: updated {fqdn} -> {host}:{port} (id={existing['id']}, {gated})")
            results.append({"fqdn": fqdn, "target": f"{host}:{port}", "action": "updated", "gate": gated})
        else:
            created = api("POST", "/api/nginx/proxy-hosts", token, desired)
            print(f"  proxy host: created {fqdn} -> {host}:{port} (id={created.get('id')}, {gated})")
            results.append({"fqdn": fqdn, "target": f"{host}:{port}", "action": "created", "gate": gated})
    return results


# The console used to live at app.<domain>. Moving it to the apex would break
# every bookmark and every URL already handed out, so the old name is kept as a
# permanent 301 instead of being deleted. NPM refuses a redirect on a name that
# a proxy host still uses, so an operator who has re-pointed `app` at something
# else keeps their host and is told about it.
RETIRED_CONSOLE = "app"


def console_redirect_payload(cert_id: int) -> dict:
    return {
        "domain_names": [hostname_for(RETIRED_CONSOLE)],
        "forward_scheme": "https",
        "forward_domain_name": DOMAIN,
        "forward_http_code": 301,
        "preserve_path": True,
        "certificate_id": cert_id,
        "ssl_forced": True,
        "http2_support": True,
        "block_exploits": True,
        # NPM's schema requires the column even when the redirect needs no
        # advanced directives; omitting it is a 500 from the insert.
        "advanced_config": "",
        # The host only redirects; it never asks for a certificate of its own.
        "meta": {"letsencrypt_agree": False, "dns_challenge": False},
    }


def ensure_console_redirect(token: str, cert_id: int) -> str:
    fqdn = hostname_for(RETIRED_CONSOLE)
    proxies = api("GET", "/api/nginx/proxy-hosts", token)
    if isinstance(proxies, list) and any(fqdn in (h.get("domain_names") or []) for h in proxies):
        print(f"  redirect: {fqdn} is still a proxy host, left alone")
        return "left alone"

    payload = console_redirect_payload(cert_id)
    redirects = api("GET", "/api/nginx/redirection-hosts", token)
    if isinstance(redirects, list):
        for r in redirects:
            if fqdn in (r.get("domain_names") or []):
                api("PUT", f"/api/nginx/redirection-hosts/{r['id']}", token, payload)
                print(f"  redirect: {fqdn} -> https://{DOMAIN} (301, updated)")
                return "updated"
    api("POST", "/api/nginx/redirection-hosts", token, payload)
    print(f"  redirect: {fqdn} -> https://{DOMAIN} (301, created)")
    return "created"


def main() -> None:
    print(f"[npm-proxy-hosts] provisioning NPM at {BASE} for *.{DOMAIN}")
    token = login()
    cert_id = ensure_wildcard_cert(token)
    subdomains = configured_subdomains()
    login_hosts = [s for s in API_AUTH_SUBDOMAINS if s in subdomains]
    access_list_id = ensure_api_access_list(token) if login_hosts else 0
    results = ensure_proxy_hosts(token, cert_id, access_list_id, subdomains)
    redirect = ensure_console_redirect(token, cert_id)

    print("\nONYX platform endpoints (provisioned):")
    width = max(len(r["fqdn"]) for r in results)
    for r in results:
        print(f"  https://{r['fqdn']:<{width}}  ->  {r['target']}  ({r['action']}, {r['gate']})")
    print(
        "\nWebDAV: https://{fqdn}/webdav/<share> -> {target} (identity header "
        "{header}, from Authentik forward-auth)".format(
            fqdn=hostname_for(WEBDAV_SUBDOMAIN), target=WEBDAV_TARGET, header=WEBDAV_IDENTITY_HEADER
        )
    )
    print(f"Old console host: https://{hostname_for(RETIRED_CONSOLE)} -> https://{DOMAIN} ({redirect})")
    if login_hosts:
        print(
            "API login: Access List {name} guards {hosts}".format(
                name=API_ACCESS_LIST_NAME,
                hosts=", ".join(f"https://{hostname_for(s)}" for s in login_hosts),
            )
        )
    if API_CORS_SUBDOMAIN in subdomains:
        print(f"API CORS preflight: https://{hostname_for(API_CORS_SUBDOMAIN)} allows https://{DOMAIN}")
    if DEVICE_TRUST_SUBDOMAINS:
        print(
            "\nDevice trust: {subs} require a client certificate from the ONYX device CA.\n"
            "Issue device certs with: scripts/provision-device-trust.sh issue <name>".format(
                subs=", ".join(f"https://{hostname_for(s)}" for s in DEVICE_TRUST_SUBDOMAINS)
            )
        )


if __name__ == "__main__":
    main()
