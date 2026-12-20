"""代理池与账号代理隧道的基础能力。

该模块只负责代理条目的持久化、探测结果、别名分组和底层连接建立，不依赖 FastAPI。
账号与代理的绑定仍由主应用统一编排，便于把唯一性检查放在同一条业务链路中。
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import socket
import ssl
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit


SUPPORTED_PROXY_SCHEMES = {"http", "https", "socks5", "socks5h"}
DEFAULT_PROXY_FALLBACK_THRESHOLD = 3
MAX_PROXY_FALLBACK_THRESHOLD = 20
PROXY_POOL_LOCK = threading.RLock()


class ProxyValidationError(ValueError):
    """代理地址格式不合法。"""


@dataclass(frozen=True)
class ProxyEndpoint:
    scheme: str
    host: str
    port: int
    username: str = ""
    password: str = ""


def utc_now_iso() -> str:
    """返回统一格式的 UTC 时间字符串。"""
    return datetime.now(timezone.utc).isoformat()


def normalize_proxy_url(value: Any) -> str:
    """校验并归一化代理地址，保证等价写法只在池中出现一次。"""
    raw_value = str(value or "").strip()
    if not raw_value:
        raise ProxyValidationError("代理地址不能为空")

    parsed = urlsplit(raw_value)
    scheme = parsed.scheme.lower()
    if scheme not in SUPPORTED_PROXY_SCHEMES:
        raise ProxyValidationError("代理协议仅支持 http、https、socks5、socks5h")
    try:
        host = str(parsed.hostname or "").strip().lower()
        port = int(parsed.port or 0)
    except ValueError as exc:
        raise ProxyValidationError("代理端口格式不正确") from exc

    if not host or port < 1 or port > 65535:
        raise ProxyValidationError("代理地址必须包含有效主机和 1-65535 端口")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ProxyValidationError("代理地址不能包含路径、查询参数或片段")

    userinfo = ""
    if "@" in parsed.netloc:
        userinfo = parsed.netloc.rsplit("@", 1)[0] + "@"
    host_part = f"[{host}]" if ":" in host else host
    return f"{scheme}://{userinfo}{host_part}:{port}"


def to_httpx_proxy_url(value: Any) -> str:
    """把 socks5h 转为 httpx 0.25 可接受的 socks5 写法。

    httpx 0.25 的 SOCKS5 实现会把目标域名原样交给代理，等价于 socks5h 的远程解析语义。
    """
    normalized = normalize_proxy_url(value)
    if normalized.startswith("socks5h://"):
        return "socks5://" + normalized[len("socks5h://"):]
    return normalized


def parse_proxy_endpoint(value: Any) -> ProxyEndpoint:
    """把归一化代理地址拆成连接所需字段。"""
    normalized = normalize_proxy_url(value)
    parsed = urlsplit(normalized)
    return ProxyEndpoint(
        scheme=parsed.scheme.lower(),
        host=str(parsed.hostname or ""),
        port=int(parsed.port or 0),
        username=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
    )


def build_proxy_id(value: Any) -> str:
    """代理 URL 的稳定 ID，供前端避免把带斜杠 URL 放进路由路径。"""
    normalized = normalize_proxy_url(value)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def normalize_email_alias_key(email: Any) -> str:
    """把 Outlook 点号与加号别名归到同一邮箱绑定组。"""
    normalized = str(email or "").strip().lower()
    if "@" not in normalized:
        return normalized
    local_part, domain = normalized.rsplit("@", 1)
    local_part = local_part.split("+", 1)[0].replace(".", "")
    return f"{local_part}@{domain}"


def _read_payload(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"proxies": []}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"proxies": []}
    proxies = payload.get("proxies") if isinstance(payload, dict) else []
    return {"proxies": proxies if isinstance(proxies, list) else []}


def _atomic_write_payload(path: Path, payload: dict[str, Any]) -> None:
    """先写临时文件再原子替换，避免进程中断留下半个 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as temporary_file:
            json.dump(payload, temporary_file, indent=2, ensure_ascii=False)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def build_empty_proxy_entry(url: str, label: str = "", country_override: str = "") -> dict[str, Any]:
    """创建新代理条目的默认结构。"""
    normalized = normalize_proxy_url(url)
    now = utc_now_iso()
    return {
        "id": build_proxy_id(normalized),
        "url": normalized,
        "label": str(label or "").strip()[:120],
        "country_override": str(country_override or "").strip().upper()[:8],
        "enabled": True,
        "exit_ip": "",
        "previous_exit_ip": "",
        "country": "",
        "country_code": "",
        "latency_ms": 0,
        "last_checked_at": None,
        "last_success_at": None,
        "probe_success": False,
        "last_probe_exit_ip": "",
        "last_probe_country": "",
        "last_probe_country_code": "",
        "last_error": "",
        "failure_count": 0,
        "last_failure_at": None,
        "created_at": now,
        "updated_at": now,
    }


def normalize_proxy_entry(raw_entry: Any) -> dict[str, Any] | None:
    """兼容旧文件或被手工编辑的字段，非法条目直接跳过。"""
    if not isinstance(raw_entry, dict):
        return None
    try:
        normalized_url = normalize_proxy_url(raw_entry.get("url"))
    except ProxyValidationError:
        return None

    entry = build_empty_proxy_entry(
        normalized_url,
        str(raw_entry.get("label") or ""),
        str(raw_entry.get("country_override") or ""),
    )
    for field in (
        "exit_ip",
        "previous_exit_ip",
        "country",
        "country_code",
        "last_probe_exit_ip",
        "last_probe_country",
        "last_probe_country_code",
        "last_error",
    ):
        entry[field] = str(raw_entry.get(field) or "").strip()
    entry["last_probe_country_code"] = entry["last_probe_country_code"].upper()
    entry["probe_success"] = bool(raw_entry.get("probe_success", False))
    for field in ("last_checked_at", "last_success_at", "last_failure_at", "created_at", "updated_at"):
        value = str(raw_entry.get(field) or "").strip()
        entry[field] = value or entry.get(field)
    entry["enabled"] = bool(raw_entry.get("enabled", True))
    try:
        entry["latency_ms"] = max(0, int(raw_entry.get("latency_ms") or 0))
    except (TypeError, ValueError):
        entry["latency_ms"] = 0
    try:
        entry["failure_count"] = max(0, int(raw_entry.get("failure_count") or 0))
    except (TypeError, ValueError):
        entry["failure_count"] = 0
    entry["country_code"] = entry["country_code"].upper()
    entry["country_override"] = entry["country_override"].upper()
    return entry


class ProxyPoolStore:
    """线程安全、每次操作即时落盘的代理池。"""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _load_unlocked(self) -> dict[str, Any]:
        payload = _read_payload(self.path)
        entries: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for raw_entry in payload.get("proxies", []):
            entry = normalize_proxy_entry(raw_entry)
            if not entry or entry["id"] in seen_ids:
                continue
            seen_ids.add(entry["id"])
            entries.append(entry)
        return {"proxies": entries}

    def _save_unlocked(self, payload: dict[str, Any]) -> None:
        _atomic_write_payload(self.path, payload)

    def list(self) -> list[dict[str, Any]]:
        with PROXY_POOL_LOCK:
            return [dict(entry) for entry in self._load_unlocked().get("proxies", [])]

    def get(self, proxy_id: str) -> dict[str, Any] | None:
        with PROXY_POOL_LOCK:
            for entry in self._load_unlocked().get("proxies", []):
                if entry.get("id") == proxy_id:
                    return dict(entry)
        return None

    def get_by_url(self, url: str) -> dict[str, Any] | None:
        normalized = normalize_proxy_url(url)
        proxy_id = build_proxy_id(normalized)
        return self.get(proxy_id)

    def upsert(self, url: str, label: str = "", country_override: str = "") -> tuple[dict[str, Any], bool]:
        """新增或更新配置字段，返回条目和是否为新条目。"""
        normalized = normalize_proxy_url(url)
        new_entry = build_empty_proxy_entry(normalized, label, country_override)
        with PROXY_POOL_LOCK:
            payload = self._load_unlocked()
            entries = payload["proxies"]
            for index, entry in enumerate(entries):
                if entry.get("id") != new_entry["id"]:
                    continue
                entry["label"] = new_entry["label"]
                entry["country_override"] = new_entry["country_override"]
                entry["updated_at"] = utc_now_iso()
                entries[index] = entry
                self._save_unlocked(payload)
                return dict(entry), False
            entries.append(new_entry)
            self._save_unlocked(payload)
            return dict(new_entry), True

    def update(self, proxy_id: str, url: str, label: str, country_override: str, enabled: bool) -> dict[str, Any]:
        normalized = normalize_proxy_url(url)
        target_id = build_proxy_id(normalized)
        with PROXY_POOL_LOCK:
            payload = self._load_unlocked()
            entries = payload["proxies"]
            current = next((entry for entry in entries if entry.get("id") == proxy_id), None)
            if current is None:
                raise KeyError("代理不存在")
            if target_id != proxy_id and any(entry.get("id") == target_id for entry in entries):
                raise ValueError("目标代理地址已存在")

            if target_id == proxy_id:
                current["url"] = normalized
                current["label"] = str(label or "").strip()[:120]
                current["country_override"] = str(country_override or "").strip().upper()[:8]
                current["enabled"] = bool(enabled)
                current["updated_at"] = utc_now_iso()
            else:
                replacement = build_empty_proxy_entry(normalized, label, country_override)
                replacement["enabled"] = bool(enabled)
                replacement["created_at"] = current.get("created_at") or replacement["created_at"]
                entries[entries.index(current)] = replacement
                current = replacement
            self._save_unlocked(payload)
            return dict(current)

    def remove(self, proxy_id: str) -> bool:
        with PROXY_POOL_LOCK:
            payload = self._load_unlocked()
            entries = payload["proxies"]
            remaining = [entry for entry in entries if entry.get("id") != proxy_id]
            if len(remaining) == len(entries):
                return False
            payload["proxies"] = remaining
            self._save_unlocked(payload)
            return True

    def record_probe(
        self,
        proxy_id: str,
        exit_ip: str,
        country: str,
        country_code: str,
        latency_ms: int,
        error: str,
    ) -> dict[str, Any] | None:
        with PROXY_POOL_LOCK:
            payload = self._load_unlocked()
            for entry in payload["proxies"]:
                if entry.get("id") != proxy_id:
                    continue
                now = utc_now_iso()
                normalized_ip = str(exit_ip or "").strip()
                normalized_country = str(country or "").strip()
                normalized_country_code = str(country_code or "").strip().upper()
                entry["latency_ms"] = max(0, int(latency_ms or 0))
                entry["last_checked_at"] = now
                entry["last_probe_exit_ip"] = normalized_ip
                entry["last_probe_country"] = normalized_country
                entry["last_probe_country_code"] = normalized_country_code
                entry["last_error"] = str(error or "").strip()[:500]
                entry["updated_at"] = now
                if normalized_ip and not error:
                    previous_ip = str(entry.get("exit_ip") or "").strip()
                    if previous_ip and previous_ip != normalized_ip:
                        entry["previous_exit_ip"] = previous_ip
                    elif previous_ip == normalized_ip:
                        entry["previous_exit_ip"] = ""
                    entry["exit_ip"] = normalized_ip
                    entry["country"] = normalized_country
                    entry["country_code"] = normalized_country_code
                    entry["last_success_at"] = now
                    entry["probe_success"] = True
                    entry["failure_count"] = 0
                    entry["last_failure_at"] = None
                else:
                    # 探测失败时保留最后一次成功出口，避免唯一性检查误判为空闲。
                    entry["probe_success"] = False
                    entry["failure_count"] = max(0, int(entry.get("failure_count") or 0)) + 1
                    entry["last_failure_at"] = now
                self._save_unlocked(payload)
                return dict(entry)
        return None

    def record_failure(self, url: str, error: str = "") -> dict[str, Any] | None:
        normalized = normalize_proxy_url(url)
        proxy_id = build_proxy_id(normalized)
        with PROXY_POOL_LOCK:
            payload = self._load_unlocked()
            for entry in payload["proxies"]:
                if entry.get("id") != proxy_id:
                    continue
                now = utc_now_iso()
                entry["failure_count"] = max(0, int(entry.get("failure_count") or 0)) + 1
                entry["last_failure_at"] = now
                entry["last_error"] = str(error or "").strip()[:500]
                entry["updated_at"] = now
                self._save_unlocked(payload)
                return dict(entry)
        return None

    def record_success(self, url: str) -> dict[str, Any] | None:
        normalized = normalize_proxy_url(url)
        proxy_id = build_proxy_id(normalized)
        with PROXY_POOL_LOCK:
            payload = self._load_unlocked()
            for entry in payload["proxies"]:
                if entry.get("id") != proxy_id:
                    continue
                if int(entry.get("failure_count") or 0) == 0 and not entry.get("last_error"):
                    return dict(entry)
                entry["failure_count"] = 0
                entry["last_error"] = ""
                entry["updated_at"] = utc_now_iso()
                self._save_unlocked(payload)
                return dict(entry)
        return None


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise OSError("代理连接提前关闭")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _read_http_headers(sock: socket.socket, limit: int = 65536) -> bytes:
    buffer = bytearray()
    while b"\r\n\r\n" not in buffer:
        chunk = sock.recv(4096)
        if not chunk:
            raise OSError("HTTP 代理在 CONNECT 阶段关闭连接")
        buffer.extend(chunk)
        if len(buffer) > limit:
            raise OSError("HTTP 代理响应头过大")
    return bytes(buffer)


def _open_http_tunnel(endpoint: ProxyEndpoint, target_host: str, target_port: int, timeout: float) -> socket.socket:
    sock = socket.create_connection((endpoint.host, endpoint.port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        if endpoint.scheme == "https":
            context = ssl.create_default_context()
            sock = context.wrap_socket(sock, server_hostname=endpoint.host)

        target = f"[{target_host}]" if ":" in target_host else target_host
        headers = [
            f"CONNECT {target}:{target_port} HTTP/1.1",
            f"Host: {target}:{target_port}",
            "Proxy-Connection: Keep-Alive",
        ]
        if endpoint.username or endpoint.password:
            credentials = base64.b64encode(
                f"{endpoint.username}:{endpoint.password}".encode("utf-8")
            ).decode("ascii")
            headers.append(f"Proxy-Authorization: Basic {credentials}")
        sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
        response = _read_http_headers(sock)
        first_line = response.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
        match = re.match(r"HTTP/\d(?:\.\d)?\s+(\d{3})", first_line)
        if not match or int(match.group(1)) != 200:
            raise OSError(f"HTTP 代理 CONNECT 失败：{first_line or '无响应状态'}")
        return sock
    except Exception:
        sock.close()
        raise


def _encode_socks_target(endpoint: ProxyEndpoint, target_host: str, target_port: int) -> tuple[int, bytes]:
    """按 socks5 本地解析、socks5h 远程解析生成目标地址。"""
    if endpoint.scheme == "socks5h":
        encoded_host = target_host.encode("idna")
        if len(encoded_host) > 255:
            raise OSError("目标域名过长")
        return 3, bytes([len(encoded_host)]) + encoded_host + target_port.to_bytes(2, "big")

    try:
        target_ip = ipaddress.ip_address(target_host)
    except ValueError:
        resolved = socket.getaddrinfo(target_host, target_port, type=socket.SOCK_STREAM)
        if not resolved:
            raise OSError(f"无法解析目标主机：{target_host}")
        target_ip = ipaddress.ip_address(resolved[0][4][0])

    if target_ip.version == 4:
        return 1, target_ip.packed + target_port.to_bytes(2, "big")
    return 4, target_ip.packed + target_port.to_bytes(2, "big")


def _open_socks_tunnel(endpoint: ProxyEndpoint, target_host: str, target_port: int, timeout: float) -> socket.socket:
    sock = socket.create_connection((endpoint.host, endpoint.port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        methods = b"\x00\x02" if endpoint.username or endpoint.password else b"\x00"
        sock.sendall(b"\x05" + bytes([len(methods)]) + methods)
        version, method = _recv_exact(sock, 2)
        if version != 5:
            raise OSError("SOCKS 代理版本不匹配")
        if method == 2:
            username = endpoint.username.encode("utf-8")
            password = endpoint.password.encode("utf-8")
            if len(username) > 255 or len(password) > 255:
                raise OSError("SOCKS5 用户名或密码过长")
            sock.sendall(b"\x01" + bytes([len(username)]) + username + bytes([len(password)]) + password)
            auth_version, auth_status = _recv_exact(sock, 2)
            if auth_version != 1 or auth_status != 0:
                raise OSError("SOCKS5 认证失败")
        elif method != 0:
            raise OSError("SOCKS5 代理不接受当前认证方式")

        address_type, encoded_target = _encode_socks_target(endpoint, target_host, target_port)
        sock.sendall(b"\x05\x01\x00" + bytes([address_type]) + encoded_target)
        version, reply, _reserved, address_type = _recv_exact(sock, 4)
        if version != 5 or reply != 0:
            reply_messages = {
                1: "通用失败",
                2: "规则拒绝",
                3: "网络不可达",
                4: "主机不可达",
                5: "连接被拒绝",
                6: "TTL 过期",
                7: "命令不支持",
                8: "地址类型不支持",
            }
            raise OSError(f"SOCKS5 连接失败：{reply_messages.get(reply, f'错误码 {reply}')}")

        if address_type == 1:
            _recv_exact(sock, 4 + 2)
        elif address_type == 4:
            _recv_exact(sock, 16 + 2)
        elif address_type == 3:
            address_length = _recv_exact(sock, 1)[0]
            _recv_exact(sock, address_length + 2)
        else:
            raise OSError("SOCKS5 代理返回未知地址类型")
        return sock
    except Exception:
        sock.close()
        raise


def open_proxied_socket(proxy_url: str, target_host: str, target_port: int, timeout: float) -> socket.socket:
    """建立到目标的普通 TCP socket，调用方负责按目标协议封装 TLS。"""
    endpoint = parse_proxy_endpoint(proxy_url)
    if endpoint.scheme in {"http", "https"}:
        return _open_http_tunnel(endpoint, target_host, target_port, timeout)
    return _open_socks_tunnel(endpoint, target_host, target_port, timeout)
