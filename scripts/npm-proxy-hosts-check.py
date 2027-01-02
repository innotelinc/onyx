#!/usr/bin/env python3
"""Focused checks for scripts/npm-proxy-hosts.py (no network).

Covers the API Basic Auth Access List lifecycle and the managed API CORS
preflight block, including the first re-run against the hand-written block on
the live API host. Run: python3 scripts/npm-proxy-hosts-check.py
"""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import pathlib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

SCRIPT = pathlib.Path(__file__).with_name("npm-proxy-hosts.py")
SPEC = importlib.util.spec_from_file_location("npm_proxy_hosts", SCRIPT)
assert SPEC and SPEC.loader
npm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(npm)

SUBDOMAINS = "@=onyx-web:80 api=onyx-api:8080 backup=onyx-backupd:8084 storage=onyx-objectstore:9000"

# The block that was applied by hand to api.onyx.innotel.us before the script
# managed it. The first re-run must replace it, not duplicate it.
LEGACY_API_CORS = """# ONYX console CORS preflight: browsers do not send the Basic Auth header on
# OPTIONS, so answer preflight before the Access List login check. Real
# requests still require the onyx-api login; proxied responses keep the API's
# own Access-Control-Allow-Origin and CORS headers.
add_header Access-Control-Allow-Origin "https://onyx.innotel.us" always;
add_header Access-Control-Allow-Credentials "true" always;
add_header Access-Control-Allow-Headers "Accept, Content-Type, Authorization, X-Onyx-Request-ID" always;
add_header Access-Control-Allow-Methods "GET, POST, PUT, PATCH, DELETE, OPTIONS" always;
if ($request_method = OPTIONS) {
    return 204;
}
"""


class FakeNpm:
    """Minimal in-memory NPM API with masked Access List passwords."""

    def __init__(self, hosts=None, lists=None):
        self.hosts = [dict(host) for host in (hosts or [])]
        self.lists = [dict(row) for row in (lists or [])]
        self.calls = []
        self.next_id = 100

    @staticmethod
    def _access_detail(row):
        return {
            "id": row["id"],
            "name": row["name"],
            "satisfy_any": row.get("satisfy_any", False),
            "pass_auth": row.get("pass_auth", False),
            "clients": [dict(client) for client in row.get("clients", [])],
            "items": [
                {"username": item["username"], "password": "", "hint": "********"}
                for item in row.get("items", [])
            ],
        }

    def __call__(self, method, path, token, body=None):
        payload = json.loads(json.dumps(body)) if body is not None else None
        self.calls.append((method, path, payload))
        route, _, _query = path.partition("?")

        if route == "/api/nginx/access-lists" and method == "GET":
            return [self._access_detail(row) for row in self.lists]
        if route == "/api/nginx/access-lists" and method == "POST":
            list_id = self.next_id
            self.next_id += 1
            row = {
                "id": list_id,
                "name": payload["name"],
                "satisfy_any": payload.get("satisfy_any", False),
                "pass_auth": payload.get("pass_auth", False),
                "items": [dict(item) for item in payload.get("items", [])],
                "clients": [dict(client) for client in payload.get("clients", [])],
            }
            self.lists.append(row)
            return self._access_detail(row)
        if route.startswith("/api/nginx/access-lists/"):
            list_id = int(route.rsplit("/", 1)[1])
            row = next((r for r in self.lists if r["id"] == list_id), None)
            if row is None:
                raise AssertionError(f"unknown access list {list_id}")
            if method == "GET":
                return self._access_detail(row)
            if method == "PUT":
                row["name"] = payload["name"]
                row["satisfy_any"] = payload.get("satisfy_any", False)
                row["pass_auth"] = payload.get("pass_auth", False)
                old_items = {item["username"]: item for item in row.get("items", [])}
                new_items = []
                for item in payload.get("items", []):
                    if item.get("password"):
                        new_items.append(dict(item))
                    elif item["username"] in old_items:
                        # NPM keeps the stored password when the sent one is empty.
                        new_items.append(dict(old_items[item["username"]]))
                row["items"] = new_items
                row["clients"] = [dict(client) for client in payload.get("clients", [])]
                return self._access_detail(row)

        if route == "/api/nginx/proxy-hosts" and method == "GET":
            return [dict(host) for host in self.hosts]
        if route == "/api/nginx/proxy-hosts" and method == "POST":
            host_id = self.next_id
            self.next_id += 1
            row = {"id": host_id, **payload}
            self.hosts.append(row)
            return dict(row)
        if route.startswith("/api/nginx/proxy-hosts/"):
            host_id = int(route.rsplit("/", 1)[1])
            row = next((h for h in self.hosts if h["id"] == host_id), None)
            if row is None:
                raise AssertionError(f"unknown proxy host {host_id}")
            if method == "PUT":
                row.update(payload)
                return dict(row)

        raise AssertionError(f"unexpected NPM call: {method} {path}")


def run_capture(func, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            result = func(*args)
        except SystemExit as exc:
            return exc.code, out.getvalue(), err.getvalue(), None
    return 0, out.getvalue(), err.getvalue(), result


class NpmProxyHostsCheck(unittest.TestCase):
    GLOBALS = (
        "DOMAIN",
        "DEVICE_TRUST_SUBDOMAINS",
        "API_ACCESS_LIST_NAME",
        "API_AUTH_SUBDOMAINS",
        "API_CORS_SUBDOMAIN",
        "API_BASIC_AUTH_USER",
        "API_BASIC_AUTH_PASSWORD",
        "WEBDAV_SUBDOMAIN",
        "WEBDAV_TARGET",
        "api",
    )

    def setUp(self):
        self.saved = {name: getattr(npm, name) for name in self.GLOBALS}
        self.saved_subdomains = os.environ.get("NPM_SUBDOMAINS")
        os.environ["NPM_SUBDOMAINS"] = SUBDOMAINS
        npm.DOMAIN = "onyx.innotel.us"
        npm.DEVICE_TRUST_SUBDOMAINS = []
        npm.API_ACCESS_LIST_NAME = "onyx-api-basic-auth"
        npm.API_AUTH_SUBDOMAINS = ("api", "backup")
        npm.API_CORS_SUBDOMAIN = "api"
        npm.API_BASIC_AUTH_USER = "onyx-api"
        npm.API_BASIC_AUTH_PASSWORD = ""
        npm.WEBDAV_SUBDOMAIN = "@"
        npm.WEBDAV_TARGET = "onyx-davd:8081"

    def tearDown(self):
        for name, value in self.saved.items():
            setattr(npm, name, value)
        if self.saved_subdomains is None:
            os.environ.pop("NPM_SUBDOMAINS", None)
        else:
            os.environ["NPM_SUBDOMAINS"] = self.saved_subdomains

    def test_access_list_created_then_password_kept_on_rerun(self):
        fake = FakeNpm()
        npm.api = fake
        fake_pw = "fake-unit-test-pw"
        npm.API_BASIC_AUTH_PASSWORD = fake_pw

        code, out, err, list_id = run_capture(npm.ensure_api_access_list, "tok")
        self.assertEqual(code, 0, err)
        self.assertEqual(list_id, 100)
        posts = [call for call in fake.calls if call[0] == "POST"]
        self.assertEqual(len(posts), 1)
        self.assertEqual(
            posts[0][2],
            {
                "name": "onyx-api-basic-auth",
                "satisfy_any": False,
                "pass_auth": False,
                "items": [{"username": "onyx-api", "password": fake_pw}],
                "clients": [],
            },
        )
        self.assertEqual(fake.lists[0]["items"][0]["password"], fake_pw)
        self.assertNotIn(fake_pw, out + err)

        npm.API_BASIC_AUTH_PASSWORD = ""
        fake.calls.clear()
        code, out, err, list_id = run_capture(npm.ensure_api_access_list, "tok")
        self.assertEqual(code, 0, err)
        self.assertEqual(list_id, 100)
        puts = [call for call in fake.calls if call[0] == "PUT"]
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0][2]["items"], [{"username": "onyx-api", "password": ""}])
        self.assertEqual(len(fake.lists), 1)
        self.assertEqual(fake.lists[0]["items"][0]["password"], fake_pw)
        self.assertNotIn(fake_pw, out + err)
        self.assertIn("password kept", out)

    def test_existing_password_is_not_replaced_when_env_is_set(self):
        fake_pw = "fake-existing-pw"
        new_pw = "fake-new-pw"
        fake = FakeNpm(
            lists=[
                {
                    "id": 4,
                    "name": "onyx-api-basic-auth",
                    "satisfy_any": False,
                    "pass_auth": False,
                    "items": [{"username": "onyx-api", "password": fake_pw}],
                    "clients": [],
                }
            ]
        )
        npm.api = fake
        npm.API_BASIC_AUTH_PASSWORD = new_pw

        code, out, err, list_id = run_capture(npm.ensure_api_access_list, "tok")
        self.assertEqual(code, 0, err)
        self.assertEqual(list_id, 4)
        puts = [call for call in fake.calls if call[0] == "PUT"]
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0][2]["items"], [{"username": "onyx-api", "password": ""}])
        self.assertEqual(fake.lists[0]["items"][0]["password"], fake_pw)
        self.assertNotIn(fake_pw, out + err)
        self.assertNotIn(new_pw, out + err)

    def test_missing_password_fails_before_writing(self):
        fake = FakeNpm(
            lists=[{"id": 4, "name": "onyx-api-basic-auth", "items": []}]
        )
        npm.api = fake
        npm.API_BASIC_AUTH_PASSWORD = ""

        code, out, err, _ = run_capture(npm.ensure_api_access_list, "tok")
        self.assertEqual(code, 1)
        self.assertIn("NPM_API_BASIC_AUTH_PASSWORD", err)
        self.assertFalse(any(call[0] in ("POST", "PUT") for call in fake.calls))

    def test_existing_list_without_user_adds_it_with_new_password(self):
        fake_pw = "fake-added-pw"
        fake = FakeNpm(
            lists=[
                {
                    "id": 4,
                    "name": "onyx-api-basic-auth",
                    "items": [{"username": "other", "password": "fake-other-pw"}],
                    "clients": [{"directive": "allow", "address": "127.0.0.1"}],
                }
            ]
        )
        npm.api = fake
        npm.API_BASIC_AUTH_PASSWORD = fake_pw

        code, out, err, list_id = run_capture(npm.ensure_api_access_list, "tok")
        self.assertEqual(code, 0, err)
        self.assertEqual(list_id, 4)
        self.assertEqual(
            fake.lists[0]["items"], [{"username": "onyx-api", "password": fake_pw}]
        )
        self.assertEqual(fake.lists[0]["clients"], [])
        self.assertNotIn(fake_pw, out + err)

    def test_cors_block_migrates_legacy_and_is_idempotent(self):
        existing = LEGACY_API_CORS + "\n# operator: keep\nproxy_buffer_size 32k;\n"
        once = npm.with_api_cors_preflight(existing, True)
        twice = npm.with_api_cors_preflight(once, True)
        self.assertEqual(once, twice)
        self.assertEqual(once.count(npm.CORS_BEGIN), 1)
        self.assertEqual(once.count(npm.CORS_END), 1)
        self.assertEqual(once.count("if ($request_method = OPTIONS)"), 1)
        self.assertEqual(once.count("add_header Access-Control-Allow-Origin"), 1)
        self.assertIn(
            'add_header Access-Control-Allow-Origin "https://onyx.innotel.us" always;',
            once,
        )
        self.assertIn("Authorization", once)
        self.assertIn("# operator: keep", once)
        self.assertIn("proxy_buffer_size 32k;", once)

    def test_cors_and_device_trust_blocks_coexist(self):
        npm.DEVICE_TRUST_SUBDOMAINS = ["api"]
        existing = "# operator\nproxy_buffer_size 64k;\n" + LEGACY_API_CORS
        merged = npm.with_api_cors_preflight(
            npm.with_device_trust(existing, "api"), True
        )
        again = npm.with_api_cors_preflight(
            npm.with_device_trust(merged, "api"), True
        )
        self.assertEqual(merged, again)
        self.assertEqual(
            merged.count("# managed by npm-proxy-hosts.py (device trust"), 1
        )
        self.assertEqual(merged.count(npm.CORS_BEGIN), 1)
        self.assertEqual(merged.count("ssl_verify_client on;"), 1)
        self.assertEqual(merged.count("if ($request_method = OPTIONS)"), 1)
        self.assertIn("# operator", merged)
        self.assertIn("proxy_buffer_size 64k;", merged)

    def test_cors_block_is_stripped_from_non_api_hosts(self):
        existing = npm.with_api_cors_preflight(
            LEGACY_API_CORS + "# operator\nproxy_buffer_size 32k;\n", True
        )
        stripped = npm.with_api_cors_preflight(existing, False)
        self.assertEqual(stripped, "# operator\nproxy_buffer_size 32k;\n")
        legacy_only = npm.with_api_cors_preflight(
            LEGACY_API_CORS + "# operator\nproxy_buffer_size 32k;\n", False
        )
        self.assertEqual(legacy_only, "# operator\nproxy_buffer_size 32k;\n")

    def test_proxy_hosts_wire_access_list_and_cors_on_rerun(self):
        fake = FakeNpm(
            hosts=[
                {
                    "id": 1,
                    "domain_names": ["onyx.innotel.us"],
                    "advanced_config": "# operator apex\nproxy_buffer_size 32k;\n",
                    "access_list_id": "0",
                },
                {
                    "id": 2,
                    "domain_names": ["api.onyx.innotel.us"],
                    "advanced_config": LEGACY_API_CORS
                    + "# operator api\nproxy_buffer_size 32k;\n",
                    "access_list_id": "0",
                },
                {
                    "id": 3,
                    "domain_names": ["backup.onyx.innotel.us"],
                    "advanced_config": "# operator backup\nproxy_buffer_size 32k;\n",
                    "access_list_id": "0",
                },
                {
                    "id": 4,
                    "domain_names": ["storage.onyx.innotel.us"],
                    "advanced_config": "# operator storage\nproxy_buffer_size 32k;\n",
                    "access_list_id": "0",
                },
            ]
        )
        npm.api = fake

        code, out, err, results = run_capture(npm.ensure_proxy_hosts, "tok", 7, 4)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(results), 4)
        fake.calls.clear()
        by_id = {host["id"]: host for host in fake.hosts}

        self.assertEqual(by_id[1]["access_list_id"], "0")
        self.assertEqual(by_id[1]["advanced_config"], "# operator apex\nproxy_buffer_size 32k;\n")
        self.assertEqual(by_id[2]["access_list_id"], "4")
        self.assertEqual(by_id[3]["access_list_id"], "4")
        self.assertEqual(by_id[4]["access_list_id"], "0")
        self.assertEqual(by_id[3]["advanced_config"], "# operator backup\nproxy_buffer_size 32k;\n")
        self.assertEqual(by_id[4]["advanced_config"], "# operator storage\nproxy_buffer_size 32k;\n")

        api_config = by_id[2]["advanced_config"]
        self.assertEqual(api_config.count(npm.CORS_BEGIN), 1)
        self.assertEqual(api_config.count("if ($request_method = OPTIONS)"), 1)
        self.assertEqual(api_config.count("add_header Access-Control-Allow-Origin"), 1)
        self.assertIn('"https://onyx.innotel.us" always;', api_config)
        self.assertIn("# operator api", api_config)
        self.assertIn("proxy_buffer_size 32k;", api_config)

        # Re-run with the managed block already in place: no duplicate blocks.
        code, out, err, _ = run_capture(npm.ensure_proxy_hosts, "tok", 7, 4)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(fake.hosts), 4)
        by_id = {host["id"]: host for host in fake.hosts}
        self.assertEqual(by_id[2]["advanced_config"], api_config)
        self.assertEqual(by_id[3]["access_list_id"], "4")
        self.assertEqual(by_id[3]["advanced_config"], "# operator backup\nproxy_buffer_size 32k;\n")
        self.assertEqual(by_id[2]["advanced_config"].count(npm.CORS_BEGIN), 1)
        puts = [call for call in fake.calls if call[0] == "PUT"]
        posts = [call for call in fake.calls if call[0] == "POST"]
        self.assertEqual(len(puts), 4)
        self.assertEqual(posts, [])

    def test_wildcard_cert_reuse_checks_san_when_domain_names_has_only_apex(self):
        pem = (
            "-----BEGIN CERTIFICATE-----\n"
            + base64.b64encode(b"fake-cert-*.onyx.innotel.us-san").decode()
            + "\n-----END CERTIFICATE-----\n"
        )
        cert = {
            "id": 35,
            "domain_names": ["onyx.innotel.us"],
            "meta": {"certificate": pem},
            "expires_on": "2099-01-01T00:00:00.000Z",
        }

        def fake_api(method, path, token, body=None):
            if method == "GET" and path == "/api/nginx/certificates":
                return [cert]
            raise AssertionError(f"unexpected NPM call: {method} {path}")

        with mock.patch.object(npm, "api", fake_api):
            code, out, err, cert_id = run_capture(npm.ensure_wildcard_cert, "tok")
        self.assertEqual(code, 0, err)
        self.assertEqual(cert_id, 35)
        self.assertIn("reuse existing id=35", out)
        self.assertIn("expires 2099-01-01", out)

    def test_expired_wildcard_cert_is_not_reused(self):
        pem = (
            "-----BEGIN CERTIFICATE-----\n"
            + base64.b64encode(b"fake-cert-*.onyx.innotel.us-san").decode()
            + "\n-----END CERTIFICATE-----\n"
        )
        cert = {
            "id": 35,
            "domain_names": ["onyx.innotel.us"],
            "meta": {"certificate": pem},
            "expires_on": "2020-01-01T00:00:00.000Z",
        }

        def fake_api(method, path, token, body=None):
            if method == "GET" and path == "/api/nginx/certificates":
                return [cert]
            raise AssertionError(f"unexpected NPM call: {method} {path}")

        with mock.patch.object(npm, "api", fake_api):
            code, out, err, cert_id = run_capture(npm.ensure_wildcard_cert, "tok")
        self.assertEqual(code, 1)
        self.assertIsNone(cert_id)
        self.assertIn("refusing to reuse the wildcard certificate", err)
        self.assertIn("expired on 2020-01-01", err)
        self.assertNotIn("reuse existing", out)

    def test_rfc2136_target_splits_port_and_resolves_hostname(self):
        self.assertEqual(npm.rfc2136_target("192.168.1.74:5353"), ("192.168.1.74", "5353"))
        self.assertEqual(npm.rfc2136_target("192.168.1.74"), ("192.168.1.74", "53"))
        infos = [
            (npm.socket.AF_INET6, npm.socket.SOCK_STREAM, 6, "", ("2001:db8::7", 53, 0, 0)),
            (npm.socket.AF_INET, npm.socket.SOCK_STREAM, 6, "", ("192.0.2.44", 53)),
        ]
        with mock.patch.object(npm.socket, "getaddrinfo", return_value=infos):
            self.assertEqual(npm.rfc2136_target("ns.example.test:53"), ("192.0.2.44", "53"))

    def test_wildcard_cert_request_writes_ip_and_port_credentials(self):
        captured = {}

        def fake_api(method, path, token, body=None):
            if method == "GET" and path == "/api/nginx/certificates":
                return []
            if method == "POST" and path == "/api/nginx/certificates":
                captured.update(body or {})
                return {"id": 77}
            raise AssertionError(f"unexpected NPM call: {method} {path}")

        infos = [(npm.socket.AF_INET, npm.socket.SOCK_STREAM, 6, "", ("192.0.2.44", 5353))]
        with mock.patch.object(npm, "NAMESERVER", "ns.example.test:5353"), mock.patch.object(
            npm, "TSIG_NAME", "onyx-key."
        ), mock.patch.object(npm, "TSIG_SECRET", "dGVzdC1zZWNyZXQ="), mock.patch.object(
            npm, "TSIG_ALGO", "hmac-sha256"
        ), mock.patch.object(npm.socket, "getaddrinfo", return_value=infos), mock.patch.object(
            npm, "api", fake_api
        ):
            code, out, err, cert_id = run_capture(npm.ensure_wildcard_cert, "tok")
        self.assertEqual(code, 0, err)
        self.assertEqual(cert_id, 77)
        self.assertEqual(captured["domain_names"], ["*.onyx.innotel.us", "onyx.innotel.us"])
        meta = captured["meta"]
        self.assertTrue(meta["dns_challenge"])
        self.assertEqual(meta["dns_provider"], "rfc2136")
        creds = meta["dns_provider_credentials"]
        self.assertIn("dns_rfc2136_server = 192.0.2.44\n", creds)
        self.assertIn("dns_rfc2136_port = 5353\n", creds)
        self.assertIn("dns_rfc2136_name = onyx-key.\n", creds)
        self.assertIn("dns_rfc2136_secret = dGVzdC1zZWNyZXQ=\n", creds)
        self.assertIn("dns_rfc2136_algorithm = hmac-sha256", creds)

    def test_main_skips_access_list_when_api_hosts_are_not_configured(self):
        os.environ["NPM_SUBDOMAINS"] = "@=onyx-web:80 storage=onyx-objectstore:9000"
        results = [
            {"fqdn": "onyx.innotel.us", "target": "onyx-web:80", "action": "updated", "gate": "open"}
        ]
        with mock.patch.object(npm, "login", return_value="tok"), mock.patch.object(
            npm, "ensure_wildcard_cert", return_value=7
        ), mock.patch.object(npm, "ensure_api_access_list") as ensure_list, mock.patch.object(
            npm, "ensure_proxy_hosts", return_value=results
        ) as ensure_hosts, mock.patch.object(
            npm, "ensure_console_redirect", return_value="created"
        ):
            code, out, err, _ = run_capture(npm.main)
        self.assertEqual(code, 0, err)
        ensure_list.assert_not_called()
        self.assertEqual(
            ensure_hosts.call_args.args,
            ("tok", 7, 0, {"@": "onyx-web:80", "storage": "onyx-objectstore:9000"}),
        )
        self.assertNotIn("API login:", out)
        self.assertNotIn("API CORS preflight:", out)

    def test_main_wires_access_list_and_cors_when_api_hosts_are_configured(self):
        results = [
            {"fqdn": "api.onyx.innotel.us", "target": "onyx-api:8080", "action": "updated", "gate": "open, API login"}
        ]
        with mock.patch.object(npm, "login", return_value="tok"), mock.patch.object(
            npm, "ensure_wildcard_cert", return_value=7
        ), mock.patch.object(
            npm, "ensure_api_access_list", return_value=4
        ) as ensure_list, mock.patch.object(
            npm, "ensure_proxy_hosts", return_value=results
        ) as ensure_hosts, mock.patch.object(
            npm, "ensure_console_redirect", return_value="created"
        ):
            code, out, err, _ = run_capture(npm.main)
        self.assertEqual(code, 0, err)
        ensure_list.assert_called_once_with("tok")
        self.assertEqual(ensure_hosts.call_args.args[2], 4)
        self.assertIn("API login: Access List onyx-api-basic-auth guards https://api.onyx.innotel.us, https://backup.onyx.innotel.us", out)
        self.assertIn("API CORS preflight: https://api.onyx.innotel.us allows https://onyx.innotel.us", out)

    def test_operator_advanced_config_is_untouched_on_non_api_hosts(self):
        operator_config = "# operator\nproxy_buffer_size 32k;"  # no trailing newline
        self.assertEqual(
            npm.with_api_cors_preflight(operator_config, False), operator_config
        )

    def test_new_proxy_hosts_receive_access_list_and_cors(self):
        npm.DEVICE_TRUST_SUBDOMAINS = ["admin"]
        fake = FakeNpm()
        npm.api = fake

        code, out, err, _ = run_capture(npm.ensure_proxy_hosts, "tok", 9, 12)
        self.assertEqual(code, 0, err)
        created = {host["domain_names"][0]: host for host in fake.hosts}
        self.assertEqual(len(created), 4)
        self.assertEqual(created["onyx.innotel.us"]["access_list_id"], "0")
        self.assertEqual(created["api.onyx.innotel.us"]["access_list_id"], "12")
        self.assertEqual(created["backup.onyx.innotel.us"]["access_list_id"], "12")
        self.assertEqual(created["storage.onyx.innotel.us"]["access_list_id"], "0")
        self.assertEqual(created["api.onyx.innotel.us"]["advanced_config"].count(npm.CORS_BEGIN), 1)
        self.assertEqual(created["backup.onyx.innotel.us"]["advanced_config"], "")
        self.assertEqual(created["onyx.innotel.us"]["advanced_config"], "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
