import asyncio
import json
import socket
import tempfile
import threading
from datetime import datetime, timedelta, timezone
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import main
from proxy_pool import ProxyPoolStore, normalize_email_alias_key, normalize_proxy_url, open_proxied_socket, to_httpx_proxy_url


class ProxyPoolStorageTest(unittest.TestCase):
    def test_normalize_proxy_url_and_alias_key(self):
        self.assertEqual(
            "socks5h://user:pass@example.com:1080",
            normalize_proxy_url("  SOCKS5H://user:pass@EXAMPLE.COM:1080/  "),
        )
        self.assertEqual(
            "user@outlook.com",
            normalize_email_alias_key("User+newsletter@Outlook.com"),
        )
        self.assertEqual(
            "user@outlook.com",
            normalize_email_alias_key("u.ser@outlook.com"),
        )
        self.assertEqual(
            "socks5://user:pass@example.com:1080",
            to_httpx_proxy_url("socks5h://user:pass@example.com:1080"),
        )

    def test_proxy_store_persists_probe_and_resets_failure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = ProxyPoolStore(Path(temp_dir) / "proxies.json")
            entry, created = store.upsert("socks5h://127.0.0.1:1080", "primary", "US")
            self.assertTrue(created)
            self.assertEqual("primary", entry["label"])
            self.assertEqual("US", entry["country_override"])
            failed = store.record_failure(entry["url"], "timeout")
            self.assertEqual(1, failed["failure_count"])
            store.record_probe(entry["id"], "8.8.8.8", "美国", "US", 88, "")
            reloaded = ProxyPoolStore(Path(temp_dir) / "proxies.json").get(entry["id"])
            self.assertEqual("8.8.8.8", reloaded["exit_ip"])
            self.assertEqual("美国", reloaded["country"])
            self.assertEqual(88, reloaded["latency_ms"])
            self.assertEqual(0, reloaded["failure_count"])
            store.record_probe(entry["id"], "", "", "", 0, "probe timeout")
            failed_probe = store.get(entry["id"])
            self.assertEqual("8.8.8.8", failed_probe["exit_ip"])
            self.assertFalse(failed_probe["probe_success"])
            store.record_probe(entry["id"], "9.9.9.9", "美国", "US", 90, "")
            changed_probe = store.get(entry["id"])
            self.assertEqual("8.8.8.8", changed_probe["previous_exit_ip"])


class ProxyProbePersistenceTest(unittest.TestCase):
    def test_probe_keeps_label_and_country_override(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_store = main.proxy_pool_store
            main.proxy_pool_store = ProxyPoolStore(Path(temp_dir) / "proxies.json")
            try:
                main.proxy_pool_store.upsert("socks5h://127.0.0.1:1080", "主代理", "US")
                probe_result = {
                    "url": "socks5h://127.0.0.1:1080",
                    "exit_ip": "8.8.8.8",
                    "country": "美国",
                    "country_code": "US",
                    "latency_ms": 42,
                    "error": "",
                }
                with patch.object(main, "probe_proxy_url", new=AsyncMock(return_value=probe_result)):
                    asyncio.run(main.probe_and_store_proxy("socks5h://127.0.0.1:1080"))
                entry = main.proxy_pool_store.get_by_url("socks5h://127.0.0.1:1080")
                self.assertEqual("主代理", entry["label"])
                self.assertEqual("US", entry["country_override"])
                self.assertEqual("8.8.8.8", entry["exit_ip"])
            finally:
                main.proxy_pool_store = original_store


class AccountProxyAllocationTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_store = main.proxy_pool_store
        self.original_fallback = main.get_proxy_fallback_settings
        main.proxy_binding_reservations.clear()
        main.proxy_pool_store = ProxyPoolStore(Path(self.temp_dir.name) / "proxies.json")
        main.get_proxy_fallback_settings = lambda settings=None: {"enabled": True, "threshold": 3}
        self.proxy_a = self.add_proxy("socks5h://127.0.0.1:1001", "1.1.1.1", "US", 100)
        self.proxy_b = self.add_proxy("socks5h://127.0.0.1:1002", "2.2.2.2", "US", 20)
        self.proxy_c = self.add_proxy("socks5h://127.0.0.1:1003", "3.3.3.3", "US", 30)

    def tearDown(self):
        main.proxy_pool_store = self.original_store
        main.get_proxy_fallback_settings = self.original_fallback
        main.proxy_binding_reservations.clear()
        self.temp_dir.cleanup()

    def add_proxy(self, url, exit_ip, country_code, latency_ms):
        entry, _created = main.proxy_pool_store.upsert(url)
        main.proxy_pool_store.record_probe(entry["id"], exit_ip, "美国", country_code, latency_ms, "")
        return entry

    def test_alias_group_reuses_proxy_and_other_group_gets_unique_ip(self):
        accounts = {
            "owner@outlook.com": {
                "refresh_token": "r",
                "client_id": "c",
                "proxy_url": self.proxy_a["url"],
                "proxy_group_key": "owner@outlook.com",
            },
            "other@outlook.com": {
                "refresh_token": "r",
                "client_id": "c",
                "proxy_url": self.proxy_b["url"],
                "proxy_group_key": "other@outlook.com",
            },
        }
        self.assertEqual(
            self.proxy_a["url"],
            main.find_same_group_proxy("owner+tag@outlook.com", accounts),
        )
        selected = main.select_available_proxy("third@outlook.com", accounts)
        self.assertEqual(self.proxy_c["url"], selected["url"])
        self.assertEqual("3.3.3.3", selected["exit_ip"])

    def test_proxy_reservation_blocks_concurrent_registration(self):
        token = main.reserve_proxy_binding("first@outlook.com", self.proxy_a["url"])
        try:
            with self.assertRaises(main.HTTPException) as context:
                main.reserve_proxy_binding("second@outlook.com", self.proxy_a["url"])
            self.assertEqual(409, context.exception.status_code)
            selected = main.select_available_proxy("second@outlook.com", {})
            self.assertNotEqual(self.proxy_a["url"], selected["url"])
        finally:
            main.release_proxy_binding("first@outlook.com", token)
        second_token = main.reserve_proxy_binding("second@outlook.com", self.proxy_a["url"])
        main.release_proxy_binding("second@outlook.com", second_token)

    def test_manual_proxy_rejects_same_exit_for_different_group(self):
        accounts = {
            "other@outlook.com": {
                "refresh_token": "r",
                "client_id": "c",
                "proxy_url": self.proxy_a["url"],
                "proxy_group_key": "other@outlook.com",
            },
        }
        with self.assertRaises(main.HTTPException) as context:
            main.ensure_proxy_binding_is_unique("new@outlook.com", self.proxy_a["url"], accounts)
        self.assertEqual(409, context.exception.status_code)

    def test_missing_existing_accounts_get_unique_proxies_and_alias_groups_share(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_accounts_file = main.ACCOUNTS_FILE
            main.ACCOUNTS_FILE = Path(temp_dir) / "accounts.json"
            try:
                main.ACCOUNTS_FILE.write_text(json.dumps({
                    "owner+one@outlook.com": {"refresh_token": "r", "client_id": "c"},
                    "owner+two@outlook.com": {"refresh_token": "r", "client_id": "c"},
                    "other@outlook.com": {"refresh_token": "r", "client_id": "c"},
                }), encoding="utf-8")
                result = main.assign_missing_account_proxies()
                self.assertEqual(3, result["assigned_count"])
                stored = main.load_accounts_data()
                self.assertEqual(
                    stored["owner+one@outlook.com"]["proxy_url"],
                    stored["owner+two@outlook.com"]["proxy_url"],
                )
                self.assertNotEqual(
                    stored["owner+one@outlook.com"]["proxy_url"],
                    stored["other@outlook.com"]["proxy_url"],
                )
            finally:
                main.ACCOUNTS_FILE = original_accounts_file

    def test_proxy_is_mandatory_for_account_requests(self):
        credentials = main.AccountCredentials(
            email="user@outlook.com",
            refresh_token="refresh",
            client_id="client",
        )
        with self.assertRaises(main.HTTPException) as context:
            main.require_account_proxy(credentials)
        self.assertEqual(400, context.exception.status_code)


class ImapRuntimeIsolationTest(unittest.TestCase):
    def test_different_mailboxes_never_share_imap_connection_objects(self):
        pool = main.IMAPConnectionPool(max_connections=2)
        proxy_url = "socks5h://127.0.0.1:1080"

        def create_connection(email, access_token, selected_proxy):
            return SimpleNamespace(
                account_proxy_url=selected_proxy,
                noop=lambda: None,
                mailbox=email,
            )

        with patch.object(pool, "_create_connection", side_effect=create_connection):
            first = pool.get_connection("first@outlook.com", "token-a", proxy_url)
            second = pool.get_connection("second@outlook.com", "token-b", proxy_url)
        self.assertIsNot(first, second)
        self.assertEqual("first@outlook.com", first.mailbox)
        self.assertEqual("second@outlook.com", second.mailbox)
        self.assertIn(("first@outlook.com", proxy_url), pool.connections)
        self.assertIn(("second@outlook.com", proxy_url), pool.connections)


class ProxyTunnelTest(unittest.TestCase):
    def _serve_once(self, handler):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]

        def run():
            connection, _address = server.accept()
            try:
                handler(connection)
            finally:
                connection.close()
                server.close()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return port, thread

    def test_http_connect_tunnel_is_established(self):
        def handler(connection):
            request = b""
            while b"\r\n\r\n" not in request:
                request += connection.recv(4096)
            self.assertIn(b"CONNECT target.example:443", request)
            connection.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            payload = connection.recv(4)
            connection.sendall(payload)

        port, thread = self._serve_once(handler)
        tunnel = open_proxied_socket(f"http://127.0.0.1:{port}", "target.example", 443, 2)
        try:
            tunnel.sendall(b"ping")
            self.assertEqual(b"ping", tunnel.recv(4))
        finally:
            tunnel.close()
        thread.join(timeout=2)

    def test_socks5h_tunnel_uses_remote_dns(self):
        def handler(connection):
            self.assertEqual(b"\x05\x01\x00", connection.recv(3))
            connection.sendall(b"\x05\x00")
            request = connection.recv(512)
            self.assertEqual(5, request[0])
            self.assertEqual(1, request[1])
            self.assertEqual(3, request[3])
            address_length = request[4]
            host = request[5:5 + address_length].decode("ascii")
            port = int.from_bytes(request[5 + address_length:7 + address_length], "big")
            self.assertEqual("target.example", host)
            self.assertEqual(443, port)
            connection.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            payload = connection.recv(4)
            connection.sendall(payload)

        port, thread = self._serve_once(handler)
        tunnel = open_proxied_socket(f"socks5h://127.0.0.1:{port}", "target.example", 443, 2)
        try:
            tunnel.sendall(b"pong")
            self.assertEqual(b"pong", tunnel.recv(4))
        finally:
            tunnel.close()
        thread.join(timeout=2)


class ProxyFallbackTest(unittest.TestCase):
    def test_failure_threshold_falls_back_to_same_country_unique_proxy(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_store = main.proxy_pool_store
            original_accounts_file = main.ACCOUNTS_FILE
            original_fallback = main.get_proxy_fallback_settings
            main.proxy_pool_store = ProxyPoolStore(Path(temp_dir) / "proxies.json")
            main.ACCOUNTS_FILE = Path(temp_dir) / "accounts.json"
            main.get_proxy_fallback_settings = lambda settings=None: {"enabled": True, "threshold": 3}
            try:
                entries = []
                for index, exit_ip in enumerate(("1.1.1.1", "2.2.2.2", "3.3.3.3"), start=1):
                    entry, _created = main.proxy_pool_store.upsert(f"socks5h://127.0.0.1:10{index:02d}")
                    main.proxy_pool_store.record_probe(entry["id"], exit_ip, "美国", "US", index * 10, "")
                    entries.append(entry)
                main.ACCOUNTS_FILE.write_text(json.dumps({
                    "owner@outlook.com": {
                        "refresh_token": "r",
                        "client_id": "c",
                        "proxy_url": entries[0]["url"],
                        "proxy_group_key": "owner@outlook.com",
                    },
                    "owner+tag@outlook.com": {
                        "refresh_token": "r",
                        "client_id": "c",
                        "proxy_url": entries[0]["url"],
                        "proxy_group_key": "owner@outlook.com",
                    },
                    "other@outlook.com": {
                        "refresh_token": "r",
                        "client_id": "c",
                        "proxy_url": entries[1]["url"],
                        "proxy_group_key": "other@outlook.com",
                    },
                }), encoding="utf-8")

                self.assertEqual("", main.handle_account_proxy_failure_sync("owner@outlook.com", entries[0]["url"], "timeout"))
                self.assertEqual("", main.handle_account_proxy_failure_sync("owner@outlook.com", entries[0]["url"], "timeout"))
                fallback = main.handle_account_proxy_failure_sync("owner@outlook.com", entries[0]["url"], "timeout")
                self.assertEqual(entries[2]["url"], fallback)
                stored_accounts = main.load_accounts_data()
                self.assertEqual(entries[2]["url"], stored_accounts["owner@outlook.com"]["proxy_url"])
                self.assertEqual(entries[2]["url"], stored_accounts["owner+tag@outlook.com"]["proxy_url"])
            finally:
                main.proxy_pool_store = original_store
                main.ACCOUNTS_FILE = original_accounts_file
                main.get_proxy_fallback_settings = original_fallback


class FrontendProxySubmissionTest(unittest.TestCase):
    def test_add_account_function_reads_proxy_input(self):
        html = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(encoding="utf-8")
        add_account_start = html.index("async function addAccount()")
        add_account_end = html.index("async function batchAddAccounts()", add_account_start)
        add_account_source = html[add_account_start:add_account_end]
        self.assertIn("const proxyUrl = document.getElementById('accountProxyUrl').value.trim();", add_account_source)
        self.assertIn("proxy_url: proxyUrl || null", add_account_source)


class TokenMetadataPersistenceTest(unittest.TestCase):
    def test_new_token_metadata_is_saved_and_stale_save_cannot_overwrite_it(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_accounts_file = main.ACCOUNTS_FILE
            main.ACCOUNTS_FILE = Path(temp_dir) / "accounts.json"
            try:
                main.ACCOUNTS_FILE.write_text(json.dumps({
                    "token@outlook.com": {
                        "refresh_token": "old",
                        "client_id": "client",
                        "proxy_url": "socks5h://127.0.0.1:1080",
                    }
                }), encoding="utf-8")
                fresh_credentials = main.AccountCredentials(
                    email="token@outlook.com",
                    refresh_token="old",
                    client_id="client",
                    proxy_url="socks5h://127.0.0.1:1080",
                )
                main.persist_account_token_metadata(
                    fresh_credentials,
                    {"refresh_token": "rotated", "expires_in": 3600},
                    "socks5h://127.0.0.1:1080",
                )
                stored = main.load_accounts_data()["token@outlook.com"]
                self.assertEqual("rotated", stored["refresh_token"])
                self.assertEqual(3600, stored["access_token_ttl_seconds"])

                stale_credentials = main.AccountCredentials(
                    email="token@outlook.com",
                    refresh_token="stale",
                    client_id="client",
                    proxy_url="socks5h://127.0.0.1:1080",
                    token_refreshed_at="2000-01-01T00:00:00+00:00",
                )
                asyncio.run(main.save_account_credentials("token@outlook.com", stale_credentials))
                stored = main.load_accounts_data()["token@outlook.com"]
                self.assertEqual("rotated", stored["refresh_token"])
            finally:
                main.ACCOUNTS_FILE = original_accounts_file

    def test_first_account_save_keeps_token_metadata(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_accounts_file = main.ACCOUNTS_FILE
            main.ACCOUNTS_FILE = Path(temp_dir) / "accounts.json"
            try:
                credentials = main.AccountCredentials(
                    email="new@outlook.com",
                    refresh_token="rotated-new",
                    client_id="client",
                    proxy_url="socks5h://127.0.0.1:1080",
                    token_refreshed_at="2026-12-14T03:00:00+00:00",
                    access_token_expires_at="2026-12-14T04:00:00+00:00",
                    access_token_ttl_seconds=3600,
                )
                asyncio.run(main.save_account_credentials("new@outlook.com", credentials))
                stored = main.load_accounts_data()["new@outlook.com"]
                self.assertEqual("rotated-new", stored["refresh_token"])
                self.assertEqual("2026-12-14T03:00:00+00:00", stored["token_refreshed_at"])
                self.assertEqual(3600, stored["access_token_ttl_seconds"])
            finally:
                main.ACCOUNTS_FILE = original_accounts_file


class AccountRuntimeProxyTest(unittest.TestCase):
    def test_token_success_does_not_reset_persistent_imap_failures(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_store = main.proxy_pool_store
            original_accounts_file = main.ACCOUNTS_FILE
            main.proxy_pool_store = ProxyPoolStore(Path(temp_dir) / "proxies.json")
            main.ACCOUNTS_FILE = Path(temp_dir) / "accounts.json"
            try:
                entry, _created = main.proxy_pool_store.upsert("socks5h://127.0.0.1:1080")
                main.proxy_pool_store.record_probe(entry["id"], "1.1.1.1", "美国", "US", 20, "")
                main.proxy_pool_store.record_failure(entry["url"], "imap timeout")
                main.proxy_pool_store.record_failure(entry["url"], "imap timeout")
                credentials = main.AccountCredentials(
                    email="runtime@outlook.com",
                    refresh_token="refresh",
                    client_id="client",
                    proxy_url=entry["url"],
                )
                token_result = ("token", {"expires_in": 3600}, "https://example.com/token")
                with patch.object(main, "request_access_token_with_proxy", new=AsyncMock(return_value=token_result)):
                    asyncio.run(main.get_access_token(credentials))
                stored_entry = main.proxy_pool_store.get(entry["id"])
                self.assertEqual(2, stored_entry["failure_count"])
            finally:
                main.proxy_pool_store = original_store
                main.ACCOUNTS_FILE = original_accounts_file

    def test_imap_fallback_updates_credentials_with_effective_proxy(self):
        credentials = main.AccountCredentials(
            email="imap@outlook.com",
            refresh_token="refresh",
            client_id="client",
            proxy_url="socks5h://127.0.0.1:1000",
        )
        fake_connection = SimpleNamespace(
            account_proxy_url="socks5h://127.0.0.1:1001",
            noop=lambda: None,
        )
        with patch.object(main, "get_access_token", new=AsyncMock(return_value="token")), patch.object(
            main.imap_pool,
            "get_connection",
            return_value=fake_connection,
        ), patch.object(main.imap_pool, "return_connection", return_value=None):
            asyncio.run(main.evaluate_account_health(credentials))
        self.assertEqual("socks5h://127.0.0.1:1001", credentials.proxy_url)


class KeepaliveScheduleTest(unittest.TestCase):
    def test_same_settings_keep_existing_due_time(self):
        original_state = dict(main.keepalive_state)
        try:
            main.keepalive_state.clear()
            main.keepalive_state.update({
                "running": False,
                "last_run_at": None,
                "next_run_at": None,
                "checked": 0,
                "failed": 0,
                "last_error": "",
            })
            now = datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc)
            settings = {"enabled": True, "interval_hours": 4}
            first_due = main.ensure_keepalive_schedule(settings, now)
            second_due = main.ensure_keepalive_schedule(settings, now + timedelta(minutes=20))
            self.assertEqual(first_due, second_due)
            changed_due = main.ensure_keepalive_schedule(
                {"enabled": True, "interval_hours": 2},
                now + timedelta(minutes=20),
            )
            self.assertNotEqual(first_due, changed_due)
        finally:
            main.keepalive_state.clear()
            main.keepalive_state.update(original_state)


class SiteNetworkSettingsTest(unittest.TestCase):
    def test_proxy_fallback_and_keepalive_settings_persist(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_settings_file = main.SITE_SETTINGS_FILE
            main.SITE_SETTINGS_FILE = Path(temp_dir) / "site_settings.json"
            try:
                defaults = main.get_default_site_settings()
                main.save_site_settings({
                    **defaults,
                    "proxy_fallback_enabled": False,
                    "proxy_fallback_threshold": 7,
                    "keepalive_enabled": False,
                    "keepalive_interval_hours": 6,
                })
                stored = main.load_site_settings()
                self.assertFalse(stored["proxy_fallback_enabled"])
                self.assertEqual(7, stored["proxy_fallback_threshold"])
                self.assertFalse(stored["keepalive_enabled"])
                self.assertEqual(6, stored["keepalive_interval_hours"])
            finally:
                main.SITE_SETTINGS_FILE = original_settings_file


class ProxyExitConflictTest(unittest.TestCase):
    def test_changed_exit_ip_moves_conflicting_group_to_unique_proxy(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_store = main.proxy_pool_store
            original_accounts_file = main.ACCOUNTS_FILE
            original_fallback = main.get_proxy_fallback_settings
            main.proxy_pool_store = ProxyPoolStore(Path(temp_dir) / "proxies.json")
            main.ACCOUNTS_FILE = Path(temp_dir) / "accounts.json"
            main.get_proxy_fallback_settings = lambda settings=None: {"enabled": True, "threshold": 3}
            try:
                first, _ = main.proxy_pool_store.upsert("socks5h://127.0.0.1:4001")
                main.proxy_pool_store.record_probe(first["id"], "1.1.1.1", "美国", "US", 10, "")
                second, _ = main.proxy_pool_store.upsert("socks5h://127.0.0.1:4002")
                main.proxy_pool_store.record_probe(second["id"], "2.2.2.2", "美国", "US", 20, "")
                third, _ = main.proxy_pool_store.upsert("socks5h://127.0.0.1:4003")
                main.proxy_pool_store.record_probe(third["id"], "3.3.3.3", "美国", "US", 30, "")
                main.ACCOUNTS_FILE.write_text(json.dumps({
                    "first@outlook.com": {
                        "refresh_token": "r",
                        "client_id": "c",
                        "proxy_url": first["url"],
                        "proxy_group_key": "first@outlook.com",
                    },
                    "second@outlook.com": {
                        "refresh_token": "r",
                        "client_id": "c",
                        "proxy_url": second["url"],
                        "proxy_group_key": "second@outlook.com",
                    },
                }), encoding="utf-8")
                main.proxy_pool_store.record_probe(first["id"], "2.2.2.2", "美国", "US", 11, "")
                changed_entry = main.proxy_pool_store.get(first["id"])
                reassigned = main.resolve_proxy_exit_ip_conflicts(first["url"], changed_entry)
                self.assertEqual(1, len(reassigned))
                stored = main.load_accounts_data()
                self.assertEqual(third["url"], stored["first@outlook.com"]["proxy_url"])
                self.assertEqual(second["url"], stored["second@outlook.com"]["proxy_url"])
            finally:
                main.proxy_pool_store = original_store
                main.ACCOUNTS_FILE = original_accounts_file
                main.get_proxy_fallback_settings = original_fallback


class ProxyAccountTransactionTest(unittest.TestCase):
    def test_fallback_and_token_update_do_not_overwrite_each_other(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_store = main.proxy_pool_store
            original_accounts_file = main.ACCOUNTS_FILE
            original_fallback = main.get_proxy_fallback_settings
            original_select = main.select_available_proxy
            main.proxy_pool_store = ProxyPoolStore(Path(temp_dir) / "proxies.json")
            main.ACCOUNTS_FILE = Path(temp_dir) / "accounts.json"
            main.get_proxy_fallback_settings = lambda settings=None: {"enabled": True, "threshold": 1}
            entered_select = threading.Event()
            release_select = threading.Event()
            try:
                first, _ = main.proxy_pool_store.upsert("socks5h://127.0.0.1:3001")
                main.proxy_pool_store.record_probe(first["id"], "1.1.1.1", "美国", "US", 10, "")
                second, _ = main.proxy_pool_store.upsert("socks5h://127.0.0.1:3002")
                main.proxy_pool_store.record_probe(second["id"], "2.2.2.2", "美国", "US", 20, "")
                main.ACCOUNTS_FILE.write_text(json.dumps({
                    "race@outlook.com": {
                        "refresh_token": "old",
                        "client_id": "client",
                        "proxy_url": first["url"],
                        "proxy_group_key": "race@outlook.com",
                    }
                }), encoding="utf-8")

                def delayed_select(*args, **kwargs):
                    entered_select.set()
                    release_select.wait(timeout=2)
                    return original_select(*args, **kwargs)

                main.select_available_proxy = delayed_select
                fallback_result = {}
                fallback_thread = threading.Thread(
                    target=lambda: fallback_result.setdefault(
                        "proxy",
                        main.handle_account_proxy_failure_sync("race@outlook.com", first["url"], "timeout"),
                    )
                )
                fallback_thread.start()
                self.assertTrue(entered_select.wait(timeout=2))

                credentials = main.AccountCredentials(
                    email="race@outlook.com",
                    refresh_token="old",
                    client_id="client",
                    proxy_url=first["url"],
                )
                persist_thread = threading.Thread(
                    target=lambda: main.persist_account_token_metadata(
                        credentials,
                        {"refresh_token": "rotated", "expires_in": 3600},
                        first["url"],
                    )
                )
                persist_thread.start()
                release_select.set()
                fallback_thread.join(timeout=3)
                persist_thread.join(timeout=3)
                self.assertFalse(fallback_thread.is_alive())
                self.assertFalse(persist_thread.is_alive())
                self.assertEqual(second["url"], fallback_result["proxy"])
                stored = main.load_accounts_data()["race@outlook.com"]
                self.assertEqual(second["url"], stored["proxy_url"])
                self.assertEqual("rotated", stored["refresh_token"])
            finally:
                main.proxy_pool_store = original_store
                main.ACCOUNTS_FILE = original_accounts_file
                main.get_proxy_fallback_settings = original_fallback
                main.select_available_proxy = original_select


class ProxyCountryFallbackTest(unittest.TestCase):
    def test_unknown_country_does_not_fallback_cross_region(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_store = main.proxy_pool_store
            original_accounts_file = main.ACCOUNTS_FILE
            original_fallback = main.get_proxy_fallback_settings
            main.proxy_pool_store = ProxyPoolStore(Path(temp_dir) / "proxies.json")
            main.ACCOUNTS_FILE = Path(temp_dir) / "accounts.json"
            main.get_proxy_fallback_settings = lambda settings=None: {"enabled": True, "threshold": 1}
            try:
                first, _ = main.proxy_pool_store.upsert("socks5h://127.0.0.1:2001")
                main.proxy_pool_store.record_probe(first["id"], "1.1.1.1", "", "", 10, "")
                second, _ = main.proxy_pool_store.upsert("socks5h://127.0.0.1:2002")
                main.proxy_pool_store.record_probe(second["id"], "2.2.2.2", "德国", "DE", 20, "")
                main.ACCOUNTS_FILE.write_text(json.dumps({
                    "owner@outlook.com": {
                        "refresh_token": "r",
                        "client_id": "c",
                        "proxy_url": first["url"],
                        "proxy_group_key": "owner@outlook.com",
                    }
                }), encoding="utf-8")
                fallback = main.handle_account_proxy_failure_sync("owner@outlook.com", first["url"], "timeout")
                self.assertEqual("", fallback)
                self.assertEqual(first["url"], main.load_accounts_data()["owner@outlook.com"]["proxy_url"])
            finally:
                main.proxy_pool_store = original_store
                main.ACCOUNTS_FILE = original_accounts_file
                main.get_proxy_fallback_settings = original_fallback


class AccountProxyPersistenceTest(unittest.TestCase):
    def test_save_account_credentials_persists_proxy(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_accounts_file = main.ACCOUNTS_FILE
            main.ACCOUNTS_FILE = Path(temp_dir) / "accounts.json"
            try:
                credentials = main.AccountCredentials(
                    email="persist@outlook.com",
                    refresh_token="refresh",
                    client_id="client",
                    proxy_url="socks5h://127.0.0.1:1080",
                    proxy_group_key="persist@outlook.com",
                )
                asyncio.run(main.save_account_credentials(str(credentials.email), credentials))
                stored = main.load_accounts_data()["persist@outlook.com"]
                self.assertEqual("socks5h://127.0.0.1:1080", stored["proxy_url"])
                self.assertEqual("persist@outlook.com", stored["proxy_group_key"])
            finally:
                main.ACCOUNTS_FILE = original_accounts_file


if __name__ == "__main__":
    unittest.main()
