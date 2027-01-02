#!/usr/bin/env python3
"""Renew the shared Onyx wildcard certificate and upload it to NPM certificate 35.

Uses lego with the RFC 2136 (dnsupdate) DNS-01 provider against the Technitium
DNS server, scoped to the onyx-acme.innotel.us TSIG key and TXT records under
*.onyx.innotel.us. After lego runs, uploads the renewed certificate to
certificate 35 on the shared NPM edge using the dedicated
onyx-edge-cert@innotel.us service account and reloads nginx when the
certificate on disk changed. Pass --force-renew to force a new certificate.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

CONF_DIR = Path("/opt/onyx-edge-cert")
TSIG_ENV = CONF_DIR / "tsig.env"
NPM_ENV = CONF_DIR / "npm.env"
LEGO = "/usr/local/bin/lego"
LEGO_PATH = CONF_DIR / "lego"
DOMAIN = "onyx.innotel.us"
EMAIL = "admin@innotel.us"
ACME_SERVER = "https://acme-v02.api.letsencrypt.org/directory"
NPM_BASE = "http://127.0.0.1:81"
CERT_ID = 35
NPM_CERT_FILE = Path(f"/srv/npm-edge/data/custom_ssl/npm-{CERT_ID}/fullchain.pem")


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        key, value = s.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key.strip()] = value
    return values


def redact(text: str, secret_values: list[str]) -> str:
    for value in secret_values:
        if value:
            text = text.replace(value, "<redacted>")
    return text


def run(cmd: list[str], *, env: dict[str, str] | None = None, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, env=env, input=input_text, text=True, capture_output=True)


def cert_fingerprint_from_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    result = run(["openssl", "x509", "-in", str(path), "-noout", "-fingerprint", "-sha256"])
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def multipart_upload(url: str, token: str, cert_text: str, key_text: str) -> tuple[int, str]:
    boundary = "----onyxedge" + secrets.token_hex(16)
    parts: list[bytes] = []
    for field, filename, content in (
        ("certificate", "fullchain.pem", cert_text),
        ("certificate_key", "privkey.pem", key_text),
    ):
        parts.append(
            (
                f'--{boundary}\r\n'
                f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
                "Content-Type: application/x-pem-file\r\n\r\n"
            ).encode()
            + content.encode()
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Authorization", "Bearer " + token)
    request.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, response.read().decode(errors="replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(errors="replace")


def npm_api(method: str, path: str, token: str | None = None, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(NPM_BASE + path, data=data, method=method)
    if token:
        request.add_header("Authorization", "Bearer " + token)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
        return json.loads(raw) if raw else {}


def main() -> int:
    args = sys.argv[1:]
    unknown = [arg for arg in args if arg != "--force-renew"]
    if unknown:
        print(f"unknown argument(s): {' '.join(unknown)}", file=sys.stderr)
        return 2
    force_renew = "--force-renew" in args

    tsig = read_env(TSIG_ENV)
    needed = ("DNS_NAMESERVER", "TSIG_KEY_NAME", "TSIG_KEY_SECRET")
    missing = [key for key in needed if not tsig.get(key)]
    if missing:
        print(f"missing keys in {TSIG_ENV}: {', '.join(missing)}", file=sys.stderr)
        return 1
    secret_values = [tsig["TSIG_KEY_SECRET"]]

    LEGO_PATH.mkdir(parents=True, exist_ok=True)
    os.chmod(LEGO_PATH, 0o700)

    env = os.environ.copy()
    env.update(
        {
            "DNSUPDATE_NAMESERVER": tsig["DNS_NAMESERVER"],
            "DNSUPDATE_TSIG_KEY": tsig["TSIG_KEY_NAME"],
            "DNSUPDATE_TSIG_SECRET": tsig["TSIG_KEY_SECRET"],
            "DNSUPDATE_TSIG_ALGORITHM": tsig.get("TSIG_KEY_ALGORITHM", "hmac-sha256"),
            "DNSUPDATE_ZONES": DOMAIN,
            "DNSUPDATE_PROPAGATION_TIMEOUT": "120",
            "DNSUPDATE_SEQUENCE_INTERVAL": "5",
            "DNSUPDATE_TTL": "60",
        }
    )
    lego_cmd = [
        LEGO,
        "run",
        "--accept-tos",
        "--email",
        EMAIL,
        "--server",
        ACME_SERVER,
        "--dns",
        "dnsupdate",
        "--path",
        str(LEGO_PATH),
        "--renew-days",
        "30",
        "--domains",
        f"*.{DOMAIN}",
        "--domains",
        DOMAIN,
    ]
    if force_renew:
        lego_cmd.append("--renew-force")
    lego_result = run(lego_cmd, env=env)
    lego_output = redact((lego_result.stdout + lego_result.stderr).strip(), secret_values)
    for line in lego_output.splitlines():
        print("lego: " + line)
    if lego_result.returncode != 0:
        print(f"lego failed with exit code {lego_result.returncode}", file=sys.stderr)
        return lego_result.returncode or 1

    cert_path = LEGO_PATH / "certificates" / f"_.{DOMAIN}.crt"
    key_path = LEGO_PATH / "certificates" / f"_.{DOMAIN}.key"
    if not cert_path.is_file() or not key_path.is_file():
        print(f"lego completed but certificate files are missing under {LEGO_PATH / 'certificates'}", file=sys.stderr)
        return 1
    cert_text = cert_path.read_text()
    key_text = key_path.read_text()

    san = run(["openssl", "x509", "-in", str(cert_path), "-noout", "-ext", "subjectAltName"])
    if san.returncode != 0:
        print("could not read renewed certificate SAN", file=sys.stderr)
        return 1
    for name in (f"*.{DOMAIN}", DOMAIN):
        if f"DNS:{name}" not in san.stdout:
            print(f"renewed certificate does not cover {name}", file=sys.stderr)
            return 1
    fresh = run(["openssl", "x509", "-in", str(cert_path), "-noout", "-checkend", "2592000"])
    if fresh.returncode != 0:
        print("renewed certificate is not valid for at least 30 days", file=sys.stderr)
        return 1
    local_fp = cert_fingerprint_from_file(cert_path)
    if not local_fp:
        print("could not fingerprint renewed certificate", file=sys.stderr)
        return 1

    current_fp = cert_fingerprint_from_file(NPM_CERT_FILE)
    if current_fp == local_fp:
        print(f"certificate {CERT_ID} already current ({local_fp[:24]}...); no upload needed")
        return 0

    npm = read_env(NPM_ENV)
    if not npm.get("NPM_EMAIL") or not npm.get("NPM_PASSWORD"):
        print(f"NPM_EMAIL / NPM_PASSWORD missing in {NPM_ENV}", file=sys.stderr)
        return 1
    secret_values.append(npm["NPM_PASSWORD"])
    try:
        token_body = npm_api("POST", "/api/tokens", body={"identity": npm["NPM_EMAIL"], "secret": npm["NPM_PASSWORD"]})
        token = token_body.get("token")
        if not token:
            print("NPM login returned no token", file=sys.stderr)
            return 1
        status, upload_body = multipart_upload(
            f"{NPM_BASE}/api/nginx/certificates/{CERT_ID}/upload", token, cert_text, key_text
        )
        if status not in (200, 201):
            print(redact(f"NPM certificate upload failed HTTP {status}: {upload_body[:300]}", secret_values), file=sys.stderr)
            return 1
        after_fp = cert_fingerprint_from_file(NPM_CERT_FILE)
        if after_fp != local_fp:
            print("NPM upload succeeded but cert 35 file fingerprint did not change to the renewed leaf", file=sys.stderr)
            return 1
        cert = npm_api("GET", f"/api/nginx/certificates/{CERT_ID}", token=token)
        print(
            f"uploaded certificate {CERT_ID}: expires_on={cert.get('expires_on')} "
            f"domain_names={cert.get('domain_names')} provider={cert.get('provider')}"
        )
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        print("NPM upload error: " + redact(str(error), secret_values), file=sys.stderr)
        return 1

    test = run(["docker", "exec", "npm-edge", "nginx", "-t"])
    if test.returncode != 0:
        print("nginx configuration test failed: " + redact((test.stdout + test.stderr)[:500], secret_values), file=sys.stderr)
        return 1
    reload_result = run(["docker", "exec", "npm-edge", "nginx", "-s", "reload"])
    if reload_result.returncode != 0:
        print("nginx reload failed: " + redact((reload_result.stdout + reload_result.stderr)[:500], secret_values), file=sys.stderr)
        return 1
    print(f"certificate {CERT_ID} renewed and nginx reloaded")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
