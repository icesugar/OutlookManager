"""
Microsoft-Email-Manager 邮件管理系统 - 主应用模块

基于FastAPI和IMAP协议的高性能邮件管理系统
支持多账户管理、邮件查看、搜索过滤等功能

Author: Microsoft-Email-Manager Team
Version: 1.0.0
"""

import asyncio
import email
import fcntl
import html as html_lib
import hashlib
import hmac
import imaplib
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import sqlite3
import ssl
import tempfile
import threading
import time
from contextlib import asynccontextmanager, closing, contextmanager
from datetime import datetime, timedelta, timezone
from itertools import groupby
from pathlib import Path
from contextvars import ContextVar
from queue import Empty, Queue
from typing import Any, AsyncGenerator, List, Optional
from urllib.parse import quote, urlparse

import httpx
from email.header import decode_header
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, EmailStr, Field

from proxy_pool import (
    DEFAULT_PROXY_FALLBACK_THRESHOLD,
    MAX_PROXY_FALLBACK_THRESHOLD,
    ProxyPoolStore,
    ProxyValidationError,
    normalize_email_alias_key,
    normalize_proxy_url,
    open_proxied_socket,
    to_httpx_proxy_url,
)



# ============================================================================
# 配置常量
# ============================================================================

# 文件路径配置
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
ACCOUNTS_FILE = Path(os.getenv("ACCOUNTS_FILE", str(DATA_DIR / "accounts.json")))
AUTH_FILE = Path(os.getenv("AUTH_FILE", str(DATA_DIR / "auth.json")))
SESSIONS_FILE = Path(os.getenv("SESSIONS_FILE", str(DATA_DIR / "sessions.json")))
API_KEYS_FILE = Path(os.getenv("API_KEYS_FILE", str(DATA_DIR / "api_keys.json")))
PUBLIC_SHARES_FILE = Path(os.getenv("PUBLIC_SHARES_FILE", str(DATA_DIR / "public_shares.json")))
OPEN_ACCESS_SESSIONS_FILE = Path(os.getenv("OPEN_ACCESS_SESSIONS_FILE", str(DATA_DIR / "open_access_sessions.json")))
ADMIN_LOGIN_ATTEMPTS_FILE = Path(os.getenv("ADMIN_LOGIN_ATTEMPTS_FILE", str(DATA_DIR / "admin_login_attempts.json")))
ACCOUNT_HEALTH_FILE = Path(os.getenv("ACCOUNT_HEALTH_FILE", str(DATA_DIR / "account_health.json")))
ACCOUNT_CLASSIFICATIONS_FILE = Path(os.getenv("ACCOUNT_CLASSIFICATIONS_FILE", str(DATA_DIR / "account_classifications.json")))
EMAIL_TAGS_FILE = Path(os.getenv("EMAIL_TAGS_FILE", str(DATA_DIR / "email_tags.json")))
SITE_SETTINGS_FILE = Path(os.getenv("SITE_SETTINGS_FILE", str(DATA_DIR / "site_settings.json")))
PROXY_POOL_FILE = Path(os.getenv("PROXY_POOL_FILE", str(DATA_DIR / "proxies.json")))
ALL_EMAIL_SQLITE_FILE = Path(os.getenv("ALL_EMAIL_SQLITE_FILE", str(DATA_DIR / "all_emails.sqlite3")))
STATIC_DIR = BASE_DIR / "static"
HTML_NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}
ICON_CACHE_DIR = DATA_DIR / "icon_cache"
ICON_ASSET_DIR = STATIC_DIR / "assets" / "icons"
SESSION_COOKIE = "outlookmanager_session"
SESSION_TTL_HOURS = max(1, int(os.getenv("SESSION_TTL_HOURS", "24")))
API_KEY_PREFIX = "om_"
API_KEY_USAGE_LOG_LIMIT = 500
OPEN_ACCESS_SESSION_TTL_HOURS = max(1, int(os.getenv("OPEN_ACCESS_SESSION_TTL_HOURS", "12")))
OPEN_ACCESS_FAILURE_LIMIT = max(1, int(os.getenv("OPEN_ACCESS_FAILURE_LIMIT", "5")))
OPEN_ACCESS_FAILURE_WINDOW_MINUTES = max(1, int(os.getenv("OPEN_ACCESS_FAILURE_WINDOW_MINUTES", "15")))
OPEN_ACCESS_LOCKOUT_MINUTES = max(1, int(os.getenv("OPEN_ACCESS_LOCKOUT_MINUTES", "15")))
ADMIN_LOGIN_FAILURE_LIMIT = max(1, int(os.getenv("ADMIN_LOGIN_FAILURE_LIMIT", "5")))
ADMIN_LOGIN_FAILURE_WINDOW_MINUTES = max(1, int(os.getenv("ADMIN_LOGIN_FAILURE_WINDOW_MINUTES", "15")))
ADMIN_LOGIN_LOCKOUT_MINUTES = max(1, int(os.getenv("ADMIN_LOGIN_LOCKOUT_MINUTES", "15")))
TRUST_PROXY_HEADERS = str(os.getenv("TRUST_PROXY_HEADERS", "")).strip().lower() in {"1", "true", "yes", "on"}
TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
DEFAULT_ADMIN_LOGIN_PATH = "/admin"
DEFAULT_HOME_TITLE = "Microsoft-Email-Manager"
DEFAULT_HOME_INTRO = "批量管理 微软邮箱账户\n邮件与 API 自动化中枢"

# OAuth2配置
TOKEN_URL = "https://login.microsoftonline.com/consumers/oauth2/v2.0/token"
IMAP_OAUTH_SCOPE = "https://outlook.office.com/IMAP.AccessAsUser.All offline_access"
GRAPH_OAUTH_SCOPE = "https://graph.microsoft.com/Mail.Read offline_access"
GRAPH_API_BASE_URL = "https://graph.microsoft.com/v1.0"
COMMON_TOKEN_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
DEFAULT_ACCOUNT_AUTH_METHOD = "imap"
SUPPORTED_ACCOUNT_AUTH_METHODS = {"imap", "graph", "oauth2"}

# IMAP服务器配置
IMAP_SERVER = "outlook.live.com"
IMAP_PORT = 993

# 连接池配置
MAX_CONNECTIONS = 5
CONNECTION_TIMEOUT = 30
SOCKET_TIMEOUT = 15

# 缓存配置
CACHE_EXPIRE_TIME = 60  # 缓存过期时间（秒）
ALL_EMAIL_CACHE_TTL = max(30, int(os.getenv("ALL_EMAIL_CACHE_TTL", "300")))
ALL_EMAIL_FIRST_LOAD_WAIT_SECONDS = max(0.05, float(os.getenv("ALL_EMAIL_FIRST_LOAD_WAIT_SECONDS", "0.15")))
ALL_EMAIL_FORCE_REFRESH_WAIT_SECONDS = max(0.05, float(os.getenv("ALL_EMAIL_FORCE_REFRESH_WAIT_SECONDS", "0.08")))
ALL_EMAIL_ACCOUNT_CONCURRENCY = max(1, int(os.getenv("ALL_EMAIL_ACCOUNT_CONCURRENCY", "10")))
ALL_EMAIL_ACCOUNT_TIMEOUT_SECONDS = max(5.0, float(os.getenv("ALL_EMAIL_ACCOUNT_TIMEOUT_SECONDS", "25")))
ALL_EMAIL_SQLITE_REFRESH_LIMIT = max(1, int(os.getenv("ALL_EMAIL_SQLITE_REFRESH_LIMIT", "5")))
ALL_EMAIL_SQLITE_ACCOUNT_TIMEOUT_SECONDS = max(5.0, float(os.getenv("ALL_EMAIL_SQLITE_ACCOUNT_TIMEOUT_SECONDS", "60")))
ALL_EMAIL_SQLITE_AUTO_SYNC_DEFAULT_ENABLED = True
ALL_EMAIL_SQLITE_AUTO_SYNC_DEFAULT_INTERVAL_MINUTES = 30
ALL_EMAIL_SQLITE_RETENTION_DEFAULT_DAYS = 30
KEEPALIVE_DEFAULT_ENABLED = True
KEEPALIVE_DEFAULT_INTERVAL_HOURS = 4
PROXY_PROBE_TIMEOUT_SECONDS = 15.0
PROXY_FAILURE_HTTP_STATUSES = {407, 502, 503, 504}
CLASSIFICATION_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
EMAIL_ADDRESS_PATTERN = re.compile(r"[A-Z0-9._%+\-']+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.IGNORECASE)
BUILTIN_CLASSIFICATION_REMARK = "此分类此标签为适配MREGISTER开源项目"
SUPPORTED_SETUP_MODES = {"mregister", "normal", "commercial"}
BUILTIN_ACCOUNT_CLASSIFICATIONS: dict[str, dict[str, dict[str, Any]]] = {
    "categories": {
        "mregister": {
            "name_zh": "MREGISTER",
            "name_en": "mregister",
            "remark": BUILTIN_CLASSIFICATION_REMARK,
        }
    },
    "tags": {
        "chatgpt_registered": {
            "name_zh": "已注册CHATGPT",
            "name_en": "chatgpt_registered",
            "remark": BUILTIN_CLASSIFICATION_REMARK,
        }
    },
}
ADMIN_LOGIN_PATH_PATTERN = re.compile(r"^/[a-zA-Z0-9/_-]{2,120}$")
HOSTNAME_PATTERN = re.compile(r"^[a-z0-9.-]+(?::\d{1,5})?$")
SAFE_BROWSER_METHODS = {"GET", "HEAD", "OPTIONS"}
LOCAL_DOMAIN_ICON_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "microsoft.svg",
        (
            "microsoft.com",
            "microsoftonline.com",
            "outlook.com",
            "live.com",
            "hotmail.com",
            "office.com",
            "office365.com",
            "msn.com",
        ),
    ),
]


def html_file_response(filename: str) -> FileResponse:
    return FileResponse(STATIC_DIR / filename, headers=HTML_NO_CACHE_HEADERS)


# 日志配置
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# 代理池统一由主进程维护；每次操作即时落盘，重启后账号绑定和探测结果都不会丢失。
proxy_pool_store = ProxyPoolStore(PROXY_POOL_FILE)
account_proxy_lock = threading.RLock()
account_registration_lock = asyncio.Lock()
proxy_binding_reservations: dict[str, dict[str, Any]] = {}
PROXY_BINDING_RESERVATION_SECONDS = 15 * 60
keepalive_wakeup_event = asyncio.Event()
keepalive_task: Optional[asyncio.Task] = None
# Graph 兼容层：保留既有函数签名，同时把账号代理上下文传递到真实请求实现。
account_request_context_var: ContextVar[Optional[Any]] = ContextVar(
    "account_request_context",
    default=None,
)


@contextmanager
def account_request_context(credentials: Any):
    """在调用链中携带账号级代理上下文。"""
    context_token = account_request_context_var.set(credentials)
    try:
        yield
    finally:
        account_request_context_var.reset(context_token)


# ============================================================================
# 数据模型 (Pydantic Models)
# ============================================================================

class AccountCredentials(BaseModel):
    """账户凭证模型"""
    email: EmailStr
    refresh_token: str
    client_id: str
    auth_method: str = Field(default=DEFAULT_ACCOUNT_AUTH_METHOD)
    category_key: Optional[str] = None
    tag_keys: List[str] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)
    proxy_url: Optional[str] = Field(default=None, max_length=512)
    proxy_group_key: Optional[str] = Field(default=None, max_length=320)
    token_refreshed_at: Optional[str] = None
    access_token_expires_at: Optional[str] = None
    access_token_ttl_seconds: Optional[int] = Field(default=None, ge=0)

    class Config:
        schema_extra = {
            "example": {
                "email": "user@outlook.com",
                "refresh_token": "0.AXoA...",
                "client_id": "your-client-id",
                "auth_method": "imap",
                "category_key": "sales",
                "tag_keys": ["registered_openai", "vip"],
                "tags": ["registered_openai", "vip"],
                "proxy_url": "socks5h://user:pass@127.0.0.1:1080"
            }
        }


class ClassificationOption(BaseModel):
    """分类或标签定义"""
    key: str
    name_zh: str
    name_en: str
    remark: Optional[str] = None
    created_at: Optional[str] = None


class ClassificationCatalogResponse(BaseModel):
    """分类与标签配置列表"""
    categories: List[ClassificationOption] = Field(default_factory=list)
    tags: List[ClassificationOption] = Field(default_factory=list)


class ClassificationCreateRequest(BaseModel):
    """创建分类或标签"""
    name_zh: str = Field(min_length=1, max_length=80)
    name_en: str = Field(min_length=1, max_length=80)
    remark: Optional[str] = Field(default=None, max_length=200)


class EmailItem(BaseModel):
    """邮件项目模型"""
    message_id: str
    folder: str
    subject: str
    from_email: str
    date: str
    is_read: bool = False
    has_attachments: bool = False
    sender_initial: str = "?"
    sender_avatar_url: Optional[str] = None
    to_email: Optional[str] = None
    tag_keys: List[str] = Field(default_factory=list)
    tag_details: List[ClassificationOption] = Field(default_factory=list)

    class Config:
        schema_extra = {
            "example": {
                "message_id": "INBOX-123",
                "folder": "INBOX",
                "subject": "Welcome to Augment Code",
                "from_email": "noreply@augmentcode.com",
                "date": "2024-01-01T12:00:00",
                "is_read": False,
                "has_attachments": False,
                "sender_initial": "A",
                "sender_avatar_url": "https://www.gravatar.com/avatar/...",
                "to_email": "example@outlook.com",
                "tag_keys": ["registered_openai"],
                "tag_details": [
                    {
                        "key": "registered_openai",
                        "name_zh": "已注册 OpenAI",
                        "name_en": "Registered OpenAI"
                    }
                ]
            }
        }


class EmailListResponse(BaseModel):
    """邮件列表响应模型"""
    email_id: str
    folder_view: str
    page: int
    page_size: int
    total_emails: int
    emails: List[EmailItem]


class AllEmailItem(EmailItem):
    """跨账户邮件列表项目"""
    account_email: str
    account_category_key: Optional[str] = None
    account_category: Optional[ClassificationOption] = None
    account_tag_keys: List[str] = Field(default_factory=list)
    account_tag_details: List[ClassificationOption] = Field(default_factory=list)


class AllEmailListResponse(BaseModel):
    """跨账户邮件列表响应模型"""
    page: int
    page_size: int
    total_emails: int
    emails: List[AllEmailItem]
    failed_accounts: List[str] = Field(default_factory=list)
    refreshing: bool = False
    cache_updated_at: Optional[str] = None
    cache_age_seconds: Optional[int] = None
    pending_accounts: int = 0


class AllEmailSqliteRefreshResponse(BaseModel):
    """全部邮件 SQLite 刷新结果"""
    total_accounts: int
    refreshed_accounts: int
    inserted_or_updated: int
    failed_accounts: List[str] = Field(default_factory=list)
    started_at: str
    completed_at: str


class AllEmailSqliteRefreshRequest(BaseModel):
    """全部邮件 SQLite 刷新参数"""
    concurrency: int = Field(default=5, ge=1, le=50)


class AllEmailSqliteRefreshStatusResponse(BaseModel):
    """全部邮件 SQLite 后台刷新状态"""
    task_id: Optional[str] = None
    running: bool = False
    total_accounts: int = 0
    checked_accounts: int = 0
    refreshed_accounts: int = 0
    inserted_or_updated: int = 0
    failed_accounts: List[str] = Field(default_factory=list)
    account_errors: dict[str, str] = Field(default_factory=dict)
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    concurrency: int = 5
    trigger: str = "manual"
    error: str = ""


class DualViewEmailResponse(BaseModel):
    """双栏视图邮件响应模型"""
    email_id: str
    inbox_emails: List[EmailItem]
    junk_emails: List[EmailItem]
    inbox_total: int
    junk_total: int


class EmailDetailsResponse(BaseModel):
    """邮件详情响应模型"""
    message_id: str
    subject: str
    from_email: str
    to_email: str
    date: str
    sender_avatar_url: Optional[str] = None
    body_plain: Optional[str] = None
    body_html: Optional[str] = None
    tag_keys: List[str] = Field(default_factory=list)
    tag_details: List[ClassificationOption] = Field(default_factory=list)


class AccountResponse(BaseModel):
    """账户操作响应模型"""
    email_id: str
    message: str


class AccountInfo(BaseModel):
    """账户信息模型"""
    email_id: str
    client_id: str
    auth_method: str = DEFAULT_ACCOUNT_AUTH_METHOD
    status: str = "active"
    category_key: Optional[str] = None
    category: Optional[ClassificationOption] = None
    tag_keys: List[str] = Field(default_factory=list)
    tag_details: List[ClassificationOption] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)
    health_score: int = 0
    health_summary: str = "未检查"
    health_checked_at: Optional[str] = None
    proxy_url: Optional[str] = None
    proxy_exit_ip: Optional[str] = None
    proxy_country: Optional[str] = None
    token_expires_at: Optional[str] = None
    token_ttl_seconds: Optional[int] = None
    token_refreshed_at: Optional[str] = None


class AccountCredentialFormatsResponse(BaseModel):
    """账户凭证复制格式"""
    email_id: str
    auth_method: str
    client_id: str
    graph_format: str
    imap_legacy_format: str


class HealthStatusCounts(BaseModel):
    """账户健康状态分组计数模型"""
    healthy: int = 0
    degraded: int = 0
    error: int = 0
    unchecked: int = 0


class AccountListResponse(BaseModel):
    """账户列表响应模型"""
    total_accounts: int
    page: int
    page_size: int
    total_pages: int
    accounts: List[AccountInfo]
    available_email_domains: List[str] = Field(default_factory=list)
    health_status_counts: HealthStatusCounts = Field(default_factory=HealthStatusCounts)


class AccountBatchDeleteRequest(BaseModel):
    """批量删除邮箱账户请求模型"""
    email_ids: List[str] = Field(default_factory=list)


class AccountBatchDeleteResponse(BaseModel):
    """批量删除邮箱账户响应模型"""
    requested: int
    deleted: List[str] = Field(default_factory=list)
    failed: dict[str, str] = Field(default_factory=dict)
    message: str


class UpdateAccountClassificationRequest(BaseModel):
    """更新账户分类和标签请求模型"""
    category_key: Optional[str] = None
    tag_keys: List[str] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)


class UpdateEmailTagsRequest(BaseModel):
    """更新邮件标签请求模型"""
    tag_keys: List[str] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)


class EmailTagUpdateResponse(BaseModel):
    """邮件标签更新响应"""
    email_id: str
    message_id: str
    message: str
    tag_keys: List[str] = Field(default_factory=list)
    tag_details: List[ClassificationOption] = Field(default_factory=list)


class ActionResponse(BaseModel):
    """通用操作响应"""
    message: str
    key: Optional[str] = None


class PasswordPayload(BaseModel):
    password: str = Field(min_length=8, max_length=256)
    turnstile_token: Optional[str] = Field(default=None, max_length=2048)


class SetupPayload(PasswordPayload):
    agreed_terms: bool = Field(default=False)
    admin_login_path: str = Field(default=DEFAULT_ADMIN_LOGIN_PATH, min_length=2, max_length=120)
    setup_mode: str = Field(default="normal", pattern="^(mregister|normal|commercial)$")


class ApiKeyCreatePayload(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    expires_mode: str = Field(default="never")
    expires_at: Optional[datetime] = None
    request_mode: str = Field(default="unlimited")
    max_requests: Optional[int] = Field(default=None, ge=1)


class PublicShareConfigPayload(BaseModel):
    enabled: bool = Field(default=False)
    expires_mode: str = Field(default="never")
    expires_at: Optional[datetime] = None
    access_password: Optional[str] = Field(default=None, max_length=256)
    clear_password: bool = Field(default=False)


class PublicShareAccessPayload(BaseModel):
    password: str = Field(min_length=1, max_length=256)
    turnstile_token: Optional[str] = Field(default=None, max_length=2048)


class SiteSettingsPayload(BaseModel):
    home_title: str = Field(default=DEFAULT_HOME_TITLE, min_length=1, max_length=80)
    home_intro: str = Field(default=DEFAULT_HOME_INTRO, min_length=1, max_length=1200)
    admin_login_path: str = Field(default=DEFAULT_ADMIN_LOGIN_PATH, min_length=2, max_length=120)
    share_domain_enabled: bool = Field(default=False)
    share_domain: Optional[str] = Field(default=None, max_length=255)
    share_domain_turnstile_enabled: bool = Field(default=False)
    share_domain_turnstile_site_key: Optional[str] = Field(default=None, max_length=512)
    share_domain_turnstile_secret_key: Optional[str] = Field(default=None, max_length=512)
    turnstile_site_key: Optional[str] = Field(default=None, max_length=512)
    turnstile_secret_key: Optional[str] = Field(default=None, max_length=512)
    turnstile_enabled_for_admin_login: bool = Field(default=False)
    turnstile_enabled_for_public_access: bool = Field(default=False)
    all_email_sqlite_auto_sync_enabled: bool = Field(default=True)
    all_email_sqlite_sync_concurrency: int = Field(default=5, ge=1, le=50)
    all_email_sqlite_auto_sync_interval_minutes: int = Field(default=30, ge=1, le=1440)
    all_email_sqlite_retention_days: int = Field(default=30, ge=1, le=3650)
    network_proxy_enabled: bool = Field(default=False)
    network_proxy_url: Optional[str] = Field(default=None, max_length=512)
    proxy_fallback_enabled: bool = Field(default=True)
    proxy_fallback_threshold: int = Field(
        default=DEFAULT_PROXY_FALLBACK_THRESHOLD,
        ge=1,
        le=MAX_PROXY_FALLBACK_THRESHOLD,
    )
    keepalive_enabled: bool = Field(default=KEEPALIVE_DEFAULT_ENABLED)
    keepalive_interval_hours: int = Field(default=KEEPALIVE_DEFAULT_INTERVAL_HOURS, ge=1, le=168)


class ProxyPoolAddRequest(BaseModel):
    """单个代理新增请求。"""
    url: str = Field(min_length=1, max_length=512)
    label: Optional[str] = Field(default=None, max_length=120)
    country_override: Optional[str] = Field(default=None, max_length=8)


class ProxyPoolBulkAddRequest(BaseModel):
    """批量代理文本，每行支持 URL 或 URL----备注----国家码。"""
    text: str = Field(min_length=1, max_length=50000)


class ProxyPoolUpdateRequest(BaseModel):
    """代理维护请求。"""
    id: str = Field(min_length=1, max_length=64)
    url: str = Field(min_length=1, max_length=512)
    label: Optional[str] = Field(default=None, max_length=120)
    country_override: Optional[str] = Field(default=None, max_length=8)
    enabled: bool = True


class ProxyPoolIdRequest(BaseModel):
    """按代理 ID 执行探测、删除或启停。"""
    id: str = Field(min_length=1, max_length=64)


class ProxyPoolToggleRequest(ProxyPoolIdRequest):
    """代理启停请求。"""
    enabled: bool = True


class ProxyFallbackSettingsPayload(BaseModel):
    """代理不可用时同国家回退设置。"""
    enabled: bool = Field(default=True)
    threshold: int = Field(default=DEFAULT_PROXY_FALLBACK_THRESHOLD, ge=1, le=MAX_PROXY_FALLBACK_THRESHOLD)


# ============================================================================
# IMAP连接池管理
# ============================================================================

class ProxiedIMAP4SSL(imaplib.IMAP4_SSL):
    """通过账号级代理建立 SSL IMAP 连接。"""

    def __init__(self, host: str, port: int, proxy_url: str, timeout: float):
        self.account_proxy_url = proxy_url
        self.proxy_timeout = timeout
        super().__init__(host, port, ssl_context=ssl.create_default_context())

    def _create_socket(self, timeout):
        # 每个邮箱连接都独立建立代理隧道，禁止把代理 socket 或 IMAP 对象跨账号复用。
        raw_socket = open_proxied_socket(
            self.account_proxy_url,
            self.host,
            self.port,
            self.proxy_timeout,
        )
        raw_socket.settimeout(self.proxy_timeout)
        return self.ssl_context.wrap_socket(raw_socket, server_hostname=self.host)


class IMAPConnectionPool:
    """按邮箱和账号代理隔离的 IMAP 连接池。"""

    def __init__(self, max_connections: int = MAX_CONNECTIONS):
        self.max_connections = max_connections
        self.connections: dict[tuple[str, str], Queue] = {}
        self.connection_count: dict[tuple[str, str], int] = {}
        self.lock = threading.RLock()
        logger.info("Initialized IMAP connection pool with max_connections=%s", max_connections)

    def _create_connection(
        self,
        email: str,
        access_token: str,
        proxy_url: str,
    ) -> imaplib.IMAP4_SSL:
        """创建连接；仅在代理隧道失败时触发同国家代理回退。"""
        if not proxy_url:
            raise RuntimeError("账户未配置代理，已阻止 IMAP 直连")

        current_proxy = proxy_url
        last_error: Exception | None = None
        for _attempt in range(2):
            try:
                imap_client = ProxiedIMAP4SSL(
                    IMAP_SERVER,
                    IMAP_PORT,
                    current_proxy,
                    CONNECTION_TIMEOUT,
                )
                imap_client.sock.settimeout(CONNECTION_TIMEOUT)
            except Exception as exc:
                last_error = exc
                fallback_proxy = handle_account_proxy_failure_sync(
                    email,
                    current_proxy,
                    str(exc),
                )
                if fallback_proxy and fallback_proxy != current_proxy:
                    current_proxy = fallback_proxy
                    continue
                raise

            try:
                auth_string = f"user={email}\x01auth=Bearer {access_token}\x01\x01".encode("utf-8")
                imap_client.authenticate("XOAUTH2", lambda _: auth_string)
                imap_client.account_proxy_url = current_proxy
                proxy_pool_store.record_success(current_proxy)
                logger.info("Successfully created proxied IMAP connection for %s", email)
                return imap_client
            except Exception:
                try:
                    imap_client.logout()
                except Exception:
                    pass
                raise

        raise last_error or RuntimeError("IMAP 代理连接失败")

    def get_connection(self, email: str, access_token: str, proxy_url: str) -> imaplib.IMAP4_SSL:
        """获取连接；同一邮箱切换代理后不会复用旧出口连接。"""
        if not proxy_url:
            raise RuntimeError("账户未配置代理，已阻止 IMAP 直连")

        initial_key = (email, proxy_url)
        with self.lock:
            self.connections.setdefault(initial_key, Queue(maxsize=self.max_connections))
            self.connection_count.setdefault(initial_key, 0)
            connection_queue = self.connections[initial_key]

            try:
                connection = connection_queue.get_nowait()
                try:
                    connection.noop()
                    logger.debug("Reused existing IMAP connection for %s", email)
                    return connection
                except Exception:
                    self.connection_count[initial_key] = max(
                        0,
                        self.connection_count.get(initial_key, 0) - 1,
                    )
            except Empty:
                pass

            if self.connection_count[initial_key] < self.max_connections:
                connection = self._create_connection(email, access_token, proxy_url)
                effective_proxy = str(getattr(connection, "account_proxy_url", proxy_url))
                effective_key = (email, effective_proxy)
                self.connections.setdefault(effective_key, Queue(maxsize=self.max_connections))
                self.connection_count[effective_key] = self.connection_count.get(effective_key, 0) + 1
                return connection

            logger.warning("Max IMAP connections reached for %s via current proxy", email)
            try:
                return connection_queue.get(timeout=30)
            except Exception as exc:
                logger.error("Timeout waiting for IMAP connection for %s: %s", email, exc)
                raise

    def return_connection(self, email: str, connection: imaplib.IMAP4_SSL, proxy_url: str | None = None) -> None:
        """把有效连接归还到对应邮箱和代理的队列。"""
        effective_proxy = str(getattr(connection, "account_proxy_url", proxy_url or ""))
        key = (email, effective_proxy)
        if key not in self.connections:
            logger.warning("Attempting to return connection for unknown proxy binding: %s", key)
            return

        try:
            connection.noop()
            self.connections[key].put_nowait(connection)
            logger.debug("Successfully returned IMAP connection for %s", email)
        except Exception as exc:
            with self.lock:
                self.connection_count[key] = max(0, self.connection_count.get(key, 0) - 1)
            logger.debug("Discarded invalid connection for %s: %s", email, exc)

    def close_all_connections(self, email: str | None = None) -> None:
        """关闭指定邮箱或全部邮箱的连接，键同时包含邮箱和代理。"""
        with self.lock:
            keys = [
                key for key in self.connections
                if email is None or key[0] == email
            ]
            total_closed = 0
            for key in keys:
                queue = self.connections.get(key)
                if queue is None:
                    continue
                while not queue.empty():
                    try:
                        connection = queue.get_nowait()
                        connection.logout()
                        total_closed += 1
                    except Exception as exc:
                        logger.debug("Error closing IMAP connection: %s", exc)
                self.connection_count[key] = 0
                self.connections.pop(key, None)
                self.connection_count.pop(key, None)
            logger.info("Closed %s IMAP connections%s", total_closed, f" for {email}" if email else "")

# ============================================================================
# 全局实例和缓存管理
# ============================================================================

# 全局连接池实例
imap_pool = IMAPConnectionPool()

# 内存缓存存储
email_cache = {}  # 邮件列表缓存
email_count_cache = {}  # 邮件总数缓存，用于检测新邮件
all_email_query_cache: dict[str, dict[str, Any]] = {}
all_email_refresh_tasks: dict[str, asyncio.Task] = {}
all_email_cache_lock = threading.RLock()
all_email_sqlite_refresh_task: Optional[asyncio.Task] = None
all_email_sqlite_auto_sync_task: Optional[asyncio.Task] = None
all_email_sqlite_refresh_status = {
    "task_id": None,
    "running": False,
    "total_accounts": 0,
    "checked_accounts": 0,
    "refreshed_accounts": 0,
    "inserted_or_updated": 0,
    "failed_accounts": [],
    "account_errors": {},
    "started_at": None,
    "completed_at": None,
    "concurrency": 5,
    "trigger": "manual",
    "error": "",
}


def get_cache_key(email: str, folder: str, page: int, page_size: int) -> str:
    """
    生成缓存键

    Args:
        email: 邮箱地址
        folder: 文件夹名称
        page: 页码
        page_size: 每页大小

    Returns:
        str: 缓存键
    """
    return f"{email}:{folder}:{page}:{page_size}"


def get_cached_emails(cache_key: str, force_refresh: bool = False):
    """
    获取缓存的邮件列表

    Args:
        cache_key: 缓存键
        force_refresh: 是否强制刷新缓存

    Returns:
        缓存的数据或None
    """
    if force_refresh:
        # 强制刷新，删除现有缓存
        if cache_key in email_cache:
            del email_cache[cache_key]
            logger.debug(f"Force refresh: removed cache for {cache_key}")
        return None

    if cache_key in email_cache:
        cached_data, timestamp = email_cache[cache_key]
        if time.time() - timestamp < CACHE_EXPIRE_TIME:
            logger.debug(f"Cache hit for {cache_key}")
            return cached_data
        else:
            # 缓存已过期，删除
            del email_cache[cache_key]
            logger.debug(f"Cache expired for {cache_key}")

    return None


def set_cached_emails(cache_key: str, data) -> None:
    """
    设置邮件列表缓存

    Args:
        cache_key: 缓存键
        data: 要缓存的数据
    """
    email_cache[cache_key] = (data, time.time())
    logger.debug(f"Cache set for {cache_key}")


def clear_email_cache(email: str = None) -> None:
    """
    清除邮件缓存

    Args:
        email: 指定邮箱地址，如果为None则清除所有缓存
    """
    if email:
        # 清除特定邮箱的缓存
        keys_to_delete = [key for key in email_cache.keys() if key.startswith(f"{email}:")]
        for key in keys_to_delete:
            del email_cache[key]
        logger.info(f"Cleared cache for {email} ({len(keys_to_delete)} entries)")
    else:
        # 清除所有缓存
        cache_count = len(email_cache)
        email_cache.clear()
        email_count_cache.clear()
        logger.info(f"Cleared all email cache ({cache_count} entries)")


def normalize_account_auth_method(auth_method: str | None) -> str:
    method = (auth_method or DEFAULT_ACCOUNT_AUTH_METHOD).strip().lower()
    return method if method in SUPPORTED_ACCOUNT_AUTH_METHODS else DEFAULT_ACCOUNT_AUTH_METHOD


# 健康状态筛选分组：与列表卡片展示的标签保持一致，把细分的原始状态合并成 4 组
ACCOUNT_HEALTH_STATUS_GROUPS: dict[str, set[str]] = {
    "healthy": {"healthy"},
    "degraded": {"imap_error", "graph_error"},
    "error": {"auth_error", "config_error", "error"},
    "unchecked": {"unchecked"},
}


def resolve_account_health_status_group(status: str | None) -> str:
    """把账户原始 status 归入展示分组；未知状态与前端一致按“未检查”处理。"""
    normalized = str(status or "").strip().lower()
    for group, raw_statuses in ACCOUNT_HEALTH_STATUS_GROUPS.items():
        if normalized in raw_statuses:
            return group
    return "unchecked"


def _dedupe_preserve_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    normalized_values: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        normalized_values.append(value)
    return normalized_values


def normalize_reference_key(value: Any) -> str:
    raw_value = str(value or "").strip()
    if not raw_value:
        return ""

    ascii_key = re.sub(r"[^a-z0-9_-]+", "_", raw_value.lower()).strip("_")
    return ascii_key or raw_value


def build_classification_key(name_en: Any) -> str:
    key = normalize_reference_key(name_en)
    if not key or not CLASSIFICATION_KEY_PATTERN.fullmatch(key):
        raise HTTPException(
            status_code=400,
            detail="English name must generate a valid API key using lowercase letters, numbers, hyphen or underscore.",
        )
    return key


def normalize_account_category_key(category_key: Any) -> Optional[str]:
    normalized = normalize_reference_key(category_key)
    return normalized or None


def normalize_account_tags(tags: Any) -> List[str]:
    if not isinstance(tags, list):
        return []
    normalized_tags = [normalize_reference_key(tag) for tag in tags]
    return _dedupe_preserve_order([tag for tag in normalized_tags if tag])


def normalize_account_tag_keys(tag_keys: Any, legacy_tags: Any = None) -> List[str]:
    primary_values = tag_keys if isinstance(tag_keys, list) and tag_keys else legacy_tags
    return normalize_account_tags(primary_values)


def normalize_classification_record(key: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": key,
        "name_zh": str(payload.get("name_zh") or "").strip(),
        "name_en": str(payload.get("name_en") or "").strip(),
        "remark": str(payload.get("remark") or "").strip(),
        "created_at": payload.get("created_at"),
    }


def normalize_setup_mode(value: Any, fallback: str | None = None) -> str | None:
    raw = str(value or "").strip().lower()
    if raw in SUPPORTED_SETUP_MODES:
        return raw
    return fallback


def get_effective_setup_mode(settings: dict[str, Any] | None = None) -> str | None:
    current_settings = settings or load_auth_settings()
    normalized_mode = normalize_setup_mode(current_settings.get("setup_mode"))
    if normalized_mode:
        return normalized_mode
    if current_settings.get("admin_password_hash") or current_settings.get("agreement_accepted"):
        return "mregister"
    return None


def get_builtin_account_classifications(setup_mode: str | None = None) -> dict[str, dict[str, dict[str, Any]]]:
    if normalize_setup_mode(setup_mode) == "mregister":
        return BUILTIN_ACCOUNT_CLASSIFICATIONS
    return {"categories": {}, "tags": {}}


def ensure_builtin_classifications(data: dict[str, Any], setup_mode: str | None = None) -> tuple[dict[str, Any], bool]:
    categories = data.get("categories")
    tags = data.get("tags")
    normalized_data = {
        "categories": categories if isinstance(categories, dict) else {},
        "tags": tags if isinstance(tags, dict) else {},
    }
    changed = not isinstance(categories, dict) or not isinstance(tags, dict)

    for collection_name, builtin_collection in get_builtin_account_classifications(setup_mode).items():
        collection = normalized_data[collection_name]
        for key, builtin_payload in builtin_collection.items():
            existing_payload = collection.get(key) if isinstance(collection.get(key), dict) else {}
            next_payload = {
                "name_zh": builtin_payload["name_zh"],
                "name_en": builtin_payload["name_en"],
                "remark": builtin_payload.get("remark"),
                "created_at": existing_payload.get("created_at"),
            }
            if normalize_classification_record(key, existing_payload) != normalize_classification_record(key, next_payload):
                collection[key] = next_payload
                changed = True

    return normalized_data, changed


def build_classification_option(key: str, payload: dict[str, Any] | None) -> ClassificationOption:
    if not payload:
        fallback_name_en = re.sub(r"[_-]+", " ", key).title() if CLASSIFICATION_KEY_PATTERN.fullmatch(key) else key
        return ClassificationOption(key=key, name_zh=key, name_en=fallback_name_en)
    normalized = normalize_classification_record(key, payload)
    return ClassificationOption(
        key=key,
        name_zh=normalized["name_zh"] or key,
        name_en=normalized["name_en"] or key,
        remark=normalized["remark"] or None,
        created_at=normalized["created_at"],
    )


def sorted_classification_options(collection: dict[str, dict[str, Any]]) -> list[ClassificationOption]:
    options = [build_classification_option(key, payload) for key, payload in collection.items()]
    return sorted(options, key=lambda item: ((item.name_zh or item.name_en or item.key).lower(), item.key))


def resolve_category_option(category_key: str | None, catalog: dict[str, Any]) -> Optional[ClassificationOption]:
    if not category_key:
        return None
    categories = catalog.get("categories", {})
    payload = categories.get(category_key)
    return build_classification_option(category_key, payload)


def resolve_tag_options(tag_keys: list[str], catalog: dict[str, Any]) -> list[ClassificationOption]:
    tags_collection = catalog.get("tags", {})
    return [build_classification_option(tag_key, tags_collection.get(tag_key)) for tag_key in tag_keys]


def validate_catalog_references(category_key: str | None, tag_keys: list[str], catalog: dict[str, Any]) -> None:
    categories = catalog.get("categories", {})
    tags = catalog.get("tags", {})

    if category_key and category_key not in categories:
        raise HTTPException(status_code=400, detail=f"Unknown category_key: {category_key}")

    invalid_tag_keys = [tag_key for tag_key in tag_keys if tag_key not in tags]
    if invalid_tag_keys:
        raise HTTPException(status_code=400, detail=f"Unknown tag_keys: {', '.join(invalid_tag_keys)}")


def build_account_credentials_from_data(email_id: str, account_data: dict[str, Any]) -> AccountCredentials:
    proxy_url = str(account_data.get("proxy_url") or "").strip()
    if proxy_url:
        try:
            proxy_url = normalize_proxy_url(proxy_url)
        except ProxyValidationError:
            proxy_url = ""
    return AccountCredentials(
        email=email_id,
        refresh_token=str(account_data["refresh_token"]),
        client_id=str(account_data["client_id"]),
        auth_method=normalize_account_auth_method(account_data.get("auth_method")),
        category_key=normalize_account_category_key(account_data.get("category_key")),
        tag_keys=normalize_account_tag_keys(account_data.get("tag_keys"), account_data.get("tags", [])),
        tags=normalize_account_tag_keys(account_data.get("tag_keys"), account_data.get("tags", [])),
        proxy_url=proxy_url or None,
        proxy_group_key=normalize_email_alias_key(account_data.get("proxy_group_key") or email_id),
        token_refreshed_at=account_data.get("token_refreshed_at"),
        access_token_expires_at=account_data.get("access_token_expires_at"),
        access_token_ttl_seconds=int(account_data.get("access_token_ttl_seconds") or 0) or None,
    )


def get_account_cache_key(credentials: AccountCredentials, folder: str, page: int, page_size: int) -> str:
    return get_cache_key(
        f"{credentials.email}:{normalize_account_auth_method(credentials.auth_method)}",
        folder,
        page,
        page_size,
    )


def get_classification_catalog_response() -> ClassificationCatalogResponse:
    catalog = load_account_classifications_data()
    return ClassificationCatalogResponse(
        categories=sorted_classification_options(catalog.get("categories", {})),
        tags=sorted_classification_options(catalog.get("tags", {})),
    )


def upsert_classification_item(collection_name: str, payload: ClassificationCreateRequest) -> ClassificationOption:
    key = build_classification_key(payload.name_en)
    data = load_account_classifications_data()
    collection = data.get(collection_name, {})
    if key in collection:
        raise HTTPException(status_code=409, detail=f"{collection_name[:-1].capitalize()} already exists: {key}")

    duplicate_name_zh = next(
        (
            existing_key
            for existing_key, item in collection.items()
            if str(item.get("name_zh") or "").strip() == payload.name_zh.strip()
        ),
        None,
    )
    if duplicate_name_zh:
        raise HTTPException(status_code=409, detail=f"Chinese name already exists: {payload.name_zh}")

    collection[key] = {
        "name_zh": payload.name_zh.strip(),
        "name_en": payload.name_en.strip(),
        "remark": str(payload.remark or "").strip(),
        "created_at": datetime.utcnow().isoformat(),
    }
    data[collection_name] = collection
    save_account_classifications_data(data)
    return build_classification_option(key, collection[key])


def remove_classification_item(collection_name: str, key: str) -> None:
    if key in BUILTIN_ACCOUNT_CLASSIFICATIONS.get(collection_name, {}):
        raise HTTPException(status_code=400, detail=f"Built-in {collection_name[:-1]} cannot be deleted: {key}")
    data = load_account_classifications_data()
    collection = data.get(collection_name, {})
    if key not in collection:
        raise HTTPException(status_code=404, detail=f"{collection_name[:-1].capitalize()} not found: {key}")
    del collection[key]
    data[collection_name] = collection
    save_account_classifications_data(data)


def get_email_tag_keys(email_id: str, message_id: str) -> list[str]:
    data = load_email_tags_data()
    email_entries = data.get("emails", {}).get(email_id, {})
    if not isinstance(email_entries, dict):
        return []
    return normalize_account_tag_keys(email_entries.get(message_id, []))


def set_email_tag_keys(email_id: str, message_id: str, tag_keys: list[str]) -> None:
    data = load_email_tags_data()
    emails = data.setdefault("emails", {})
    email_entries = emails.get(email_id)
    if not isinstance(email_entries, dict):
        email_entries = {}

    normalized_tag_keys = normalize_account_tag_keys(tag_keys)
    if normalized_tag_keys:
        email_entries[message_id] = normalized_tag_keys
        emails[email_id] = email_entries
    else:
        email_entries.pop(message_id, None)
        if email_entries:
            emails[email_id] = email_entries
        else:
            emails.pop(email_id, None)

    data["emails"] = emails
    save_email_tags_data(data)


def remove_account_category_references(category_key: str) -> None:
    with account_data_mutation():
        accounts = _read_json_file(ACCOUNTS_FILE, {})
        accounts = accounts if isinstance(accounts, dict) else {}
        if not accounts:
            return

        changed = False
        for account_data in accounts.values():
            if not isinstance(account_data, dict):
                continue
            if normalize_account_category_key(account_data.get("category_key")) == category_key:
                account_data["category_key"] = None
                changed = True

        if changed:
            _write_json_file(ACCOUNTS_FILE, accounts)
            clear_all_email_query_cache()


def remove_tag_references(tag_key: str) -> None:
    with account_data_mutation():
        accounts = _read_json_file(ACCOUNTS_FILE, {})
        accounts = accounts if isinstance(accounts, dict) else {}
        if accounts:
            accounts_changed = False
            for account_data in accounts.values():
                if not isinstance(account_data, dict):
                    continue
                normalized_tag_keys = normalize_account_tag_keys(account_data.get("tag_keys"), account_data.get("tags", []))
                updated_tag_keys = [item for item in normalized_tag_keys if item != tag_key]
                if updated_tag_keys != normalized_tag_keys:
                    account_data["tag_keys"] = updated_tag_keys
                    account_data.pop("tags", None)
                    accounts_changed = True

            if accounts_changed:
                _write_json_file(ACCOUNTS_FILE, accounts)
                clear_all_email_query_cache()

    email_tags_data = load_email_tags_data()
    emails = email_tags_data.get("emails", {})
    email_tags_changed = False

    for email_id in list(emails.keys()):
        message_map = emails.get(email_id)
        if not isinstance(message_map, dict):
            continue
        for message_id in list(message_map.keys()):
            normalized_tag_keys = normalize_account_tag_keys(message_map.get(message_id, []))
            updated_tag_keys = [item for item in normalized_tag_keys if item != tag_key]
            if updated_tag_keys != normalized_tag_keys:
                email_tags_changed = True
                if updated_tag_keys:
                    message_map[message_id] = updated_tag_keys
                else:
                    del message_map[message_id]
        if not message_map:
            del emails[email_id]

    if email_tags_changed:
        email_tags_data["emails"] = emails
        save_email_tags_data(email_tags_data)
        clear_all_email_query_cache()


def apply_email_tag_details(
    email_id: str,
    email_obj: EmailItem | EmailDetailsResponse,
    catalog: dict[str, Any] | None = None,
    email_tag_map: dict[str, Any] | None = None,
) -> EmailItem | EmailDetailsResponse:
    if isinstance(email_tag_map, dict):
        tag_keys = normalize_account_tag_keys(email_tag_map.get(email_obj.message_id, []))
    else:
        tag_keys = get_email_tag_keys(email_id, email_obj.message_id)
    catalog = catalog or load_account_classifications_data()
    email_obj.tag_keys = tag_keys
    email_obj.tag_details = resolve_tag_options(tag_keys, catalog)
    return email_obj

# ============================================================================
# 邮件处理辅助函数
# ============================================================================

def decode_header_value(header_value: str) -> str:
    """
    解码邮件头字段

    处理各种编码格式的邮件头部信息，如Subject、From等

    Args:
        header_value: 原始头部值

    Returns:
        str: 解码后的字符串
    """
    if not header_value:
        return ""

    try:
        decoded_parts = decode_header(str(header_value))
        decoded_string = ""

        for part, charset in decoded_parts:
            if isinstance(part, bytes):
                try:
                    # 使用指定编码或默认UTF-8解码
                    encoding = charset if charset else 'utf-8'
                    decoded_string += part.decode(encoding, errors='replace')
                except (LookupError, UnicodeDecodeError):
                    # 编码失败时使用UTF-8强制解码
                    decoded_string += part.decode('utf-8', errors='replace')
            else:
                decoded_string += str(part)

        return decoded_string.strip()
    except Exception as e:
        logger.warning(f"Failed to decode header value '{header_value}': {e}")
        return str(header_value) if header_value else ""


def extract_sender_email_address(from_value: str) -> str:
    """从发件人字段中提取邮箱地址"""
    _display_name, email_address = parseaddr(from_value or "")
    return (email_address or "").strip().lower()


def normalize_email_address_for_match(value: str | None) -> str:
    """标准化邮箱地址用于忽略大小写精确匹配"""
    return str(value or "").strip().lower()


def extract_recipient_email_addresses(recipient_value: str | None) -> list[str]:
    """从收件人头部文本中提取可精确匹配的邮箱地址"""
    raw_value = str(recipient_value or "").strip()
    if not raw_value:
        return []

    parsed_addresses: list[str] = []
    normalized_header = raw_value.replace(";", ",")
    for _display_name, address in getaddresses([normalized_header]):
        normalized = normalize_email_address_for_match(address)
        if "@" in normalized:
            parsed_addresses.append(normalized)

    if not parsed_addresses:
        parsed_addresses = [
            normalize_email_address_for_match(match)
            for match in EMAIL_ADDRESS_PATTERN.findall(raw_value)
        ]

    return list(dict.fromkeys(parsed_addresses))


def email_matches_recipient(
    email_obj: EmailItem | EmailDetailsResponse,
    recipient_email: str | None,
) -> bool:
    """判断邮件收件人是否与目标邮箱忽略大小写精确相等"""
    target_email = normalize_email_address_for_match(recipient_email)
    if not target_email:
        return False
    return target_email in extract_recipient_email_addresses(getattr(email_obj, "to_email", None))


def filter_email_list_response_by_recipient(
    response: EmailListResponse,
    recipient_email: str | None,
) -> EmailListResponse:
    """按目标收件人过滤邮件列表，用于排除同一账户中的别名邮件"""
    filtered_emails = [
        email_item for email_item in response.emails
        if email_matches_recipient(email_item, recipient_email)
    ]
    return EmailListResponse(
        email_id=response.email_id,
        folder_view=response.folder_view,
        page=response.page,
        page_size=response.page_size,
        total_emails=len(filtered_emails),
        emails=filtered_emails,
    )


def parse_iso_datetime_for_filter(value: str | None, end_of_day: bool = False) -> datetime | None:
    """解析筛选日期，统一转为无时区 UTC 时间。"""
    raw_value = str(value or "").strip()
    if not raw_value:
        return None

    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_value):
            suffix = "23:59:59.999999" if end_of_day else "00:00:00"
            parsed = datetime.fromisoformat(f"{raw_value}T{suffix}")
        else:
            parsed = datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid date filter: {raw_value}")

    if parsed.tzinfo:
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def parse_email_item_datetime(value: str | None) -> datetime:
    """解析邮件日期，失败时返回最小值以便排序落后。"""
    raw_value = str(value or "").strip()
    if not raw_value:
        return datetime.min

    try:
        parsed = datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(raw_value)
        except Exception:
            return datetime.min

    if parsed.tzinfo:
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def email_item_in_date_range(
    email_item: EmailItem,
    date_from: datetime | None,
    date_to: datetime | None,
) -> bool:
    email_date = parse_email_item_datetime(email_item.date)
    if date_from and email_date < date_from:
        return False
    if date_to and email_date > date_to:
        return False
    return True


def all_email_basic_search_text(
    email_item: EmailItem,
    account_email: str,
    account_category: ClassificationOption | None = None,
    account_tag_details: list[ClassificationOption] | None = None,
) -> str:
    tag_text = " ".join(
        f"{tag.key or ''} {tag.name_zh or ''} {tag.name_en or ''}"
        for tag in (email_item.tag_details or [])
    )
    account_category_text = (
        f"{account_category.key or ''} {account_category.name_zh or ''} {account_category.name_en or ''}"
        if account_category else ""
    )
    account_tag_text = " ".join(
        f"{tag.key or ''} {tag.name_zh or ''} {tag.name_en or ''}"
        for tag in (account_tag_details or [])
    )
    return " ".join([
        account_email,
        email_item.subject or "",
        email_item.from_email or "",
        email_item.to_email or "",
        email_item.folder or "",
        tag_text,
        account_category_text,
        account_tag_text,
    ]).lower()


async def all_email_matches_content(
    credentials: AccountCredentials,
    email_item: EmailItem,
    search_term: str,
) -> bool:
    try:
        detail = await get_email_details(credentials, email_item.message_id)
    except HTTPException:
        return False
    content = " ".join([
        detail.body_plain or "",
        strip_html_tags(detail.body_html or ""),
    ]).lower()
    return search_term in content


def build_all_email_item(
    account_email: str,
    email_item: EmailItem,
    account_category_key: str | None = None,
    account_category: ClassificationOption | None = None,
    account_tag_keys: list[str] | None = None,
    account_tag_details: list[ClassificationOption] | None = None,
) -> AllEmailItem:
    payload = email_item.model_dump()
    payload["account_email"] = account_email
    payload["account_category_key"] = account_category_key
    payload["account_category"] = account_category
    payload["account_tag_keys"] = account_tag_keys or []
    payload["account_tag_details"] = account_tag_details or []
    return AllEmailItem(**payload)


def datetime_to_utc_timestamp(value: datetime) -> float:
    if value == datetime.min:
        return -62135596800.0
    utc_value = value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (utc_value - epoch).total_seconds()


def email_item_datetime_to_timestamp(value: str | None) -> float:
    return datetime_to_utc_timestamp(parse_email_item_datetime(value))


def build_all_email_sqlite_search_text(account_email: str, email_item: EmailItem) -> str:
    return " ".join([
        account_email,
        email_item.subject or "",
        email_item.from_email or "",
        email_item.to_email or "",
        email_item.folder or "",
    ]).lower()


def get_all_email_sqlite_connection() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(ALL_EMAIL_SQLITE_FILE))
    connection.row_factory = sqlite3.Row
    return connection


def initialize_all_email_sqlite() -> None:
    with closing(get_all_email_sqlite_connection()) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS all_email_index (
                account_email TEXT NOT NULL,
                message_id TEXT NOT NULL,
                folder TEXT NOT NULL,
                subject TEXT NOT NULL,
                from_email TEXT NOT NULL,
                to_email TEXT,
                received_at TEXT NOT NULL,
                received_at_ts REAL NOT NULL,
                is_read INTEGER NOT NULL DEFAULT 0,
                has_attachments INTEGER NOT NULL DEFAULT 0,
                sender_initial TEXT,
                sender_avatar_url TEXT,
                search_text TEXT NOT NULL,
                synced_at TEXT NOT NULL,
                PRIMARY KEY (account_email, message_id)
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_all_email_received_at ON all_email_index(received_at_ts DESC)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_all_email_account ON all_email_index(account_email)"
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS all_email_body_cache (
                account_email TEXT NOT NULL,
                message_id TEXT NOT NULL,
                subject TEXT,
                from_email TEXT,
                to_email TEXT,
                date TEXT,
                sender_avatar_url TEXT,
                body_plain TEXT,
                body_html TEXT,
                received_at_ts REAL,
                cached_at TEXT NOT NULL,
                PRIMARY KEY (account_email, message_id)
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_all_email_body_received_at ON all_email_body_cache(received_at_ts)"
        )
        connection.commit()


def upsert_all_email_sqlite_items(account_email: str, email_items: list[EmailItem]) -> int:
    if not email_items:
        return 0

    initialize_all_email_sqlite()
    synced_at = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
    rows = [
        (
            account_email,
            email_item.message_id,
            email_item.folder,
            email_item.subject,
            email_item.from_email,
            email_item.to_email,
            email_item.date,
            email_item_datetime_to_timestamp(email_item.date),
            1 if email_item.is_read else 0,
            1 if email_item.has_attachments else 0,
            email_item.sender_initial,
            email_item.sender_avatar_url,
            build_all_email_sqlite_search_text(account_email, email_item),
            synced_at,
        )
        for email_item in email_items
    ]

    with closing(get_all_email_sqlite_connection()) as connection:
        connection.executemany(
            """
            INSERT INTO all_email_index (
                account_email, message_id, folder, subject, from_email, to_email,
                received_at, received_at_ts, is_read, has_attachments,
                sender_initial, sender_avatar_url, search_text, synced_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_email, message_id) DO UPDATE SET
                folder = excluded.folder,
                subject = excluded.subject,
                from_email = excluded.from_email,
                to_email = excluded.to_email,
                received_at = excluded.received_at,
                received_at_ts = excluded.received_at_ts,
                is_read = excluded.is_read,
                has_attachments = excluded.has_attachments,
                sender_initial = excluded.sender_initial,
                sender_avatar_url = excluded.sender_avatar_url,
                search_text = excluded.search_text,
                synced_at = excluded.synced_at
            """,
            rows,
        )
        connection.commit()
    return len(rows)


def get_all_email_sqlite_account_latest_ts(account_email: str) -> float | None:
    initialize_all_email_sqlite()
    with closing(get_all_email_sqlite_connection()) as connection:
        row = connection.execute(
            "SELECT MAX(received_at_ts) AS latest_ts FROM all_email_index WHERE account_email = ?",
            (account_email,),
        ).fetchone()
    if not row or row["latest_ts"] is None:
        return None
    return float(row["latest_ts"])


def get_all_email_sqlite_existing_ids(account_email: str, message_ids: list[str]) -> set[str]:
    if not message_ids:
        return set()
    initialize_all_email_sqlite()
    placeholders = ",".join("?" for _ in message_ids)
    with closing(get_all_email_sqlite_connection()) as connection:
        rows = connection.execute(
            f"""
            SELECT message_id
            FROM all_email_index
            WHERE account_email = ? AND message_id IN ({placeholders})
            """,
            [account_email, *message_ids],
        ).fetchall()
    return {str(row["message_id"]) for row in rows}


def update_all_email_sqlite_read_state(account_email: str, message_id: str) -> None:
    initialize_all_email_sqlite()
    with closing(get_all_email_sqlite_connection()) as connection:
        connection.execute(
            """
            UPDATE all_email_index
            SET is_read = 1
            WHERE account_email = ? AND message_id = ?
            """,
            (account_email, message_id),
        )
        connection.commit()


def delete_all_email_sqlite_account(account_email: str) -> None:
    initialize_all_email_sqlite()
    with closing(get_all_email_sqlite_connection()) as connection:
        connection.execute(
            "DELETE FROM all_email_index WHERE account_email = ?",
            (account_email,),
        )
        connection.execute(
            "DELETE FROM all_email_body_cache WHERE account_email = ?",
            (account_email,),
        )
        connection.commit()


def prune_all_email_sqlite_older_than(cutoff_ts: float) -> int:
    """裁剪 all_email_index 中早于保留窗口(received_at_ts < cutoff_ts)的旧邮件，返回删除行数。"""
    initialize_all_email_sqlite()
    with closing(get_all_email_sqlite_connection()) as connection:
        cursor = connection.execute(
            "DELETE FROM all_email_index WHERE received_at_ts < ?",
            (cutoff_ts,),
        )
        connection.execute(
            "DELETE FROM all_email_body_cache WHERE received_at_ts < ?",
            (cutoff_ts,),
        )
        connection.commit()
        return cursor.rowcount if cursor.rowcount is not None else 0


def get_all_email_body_cache(account_email: str, message_id: str):
    """读取正文缓存行；未命中返回 None。"""
    initialize_all_email_sqlite()
    with closing(get_all_email_sqlite_connection()) as connection:
        return connection.execute(
            "SELECT * FROM all_email_body_cache WHERE account_email = ? AND message_id = ?",
            (account_email, message_id),
        ).fetchone()


def upsert_all_email_body_cache(account_email: str, details: EmailDetailsResponse) -> None:
    """把首次拉取到的正文+元数据写入缓存（正文不可变，后续直接命中）。标签不缓存，查看时实时套用。"""
    initialize_all_email_sqlite()
    received_at_ts = email_item_datetime_to_timestamp(details.date)
    with closing(get_all_email_sqlite_connection()) as connection:
        connection.execute(
            """
            INSERT INTO all_email_body_cache (
                account_email, message_id, subject, from_email, to_email, date,
                sender_avatar_url, body_plain, body_html, received_at_ts, cached_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_email, message_id) DO UPDATE SET
                subject = excluded.subject,
                from_email = excluded.from_email,
                to_email = excluded.to_email,
                date = excluded.date,
                sender_avatar_url = excluded.sender_avatar_url,
                body_plain = excluded.body_plain,
                body_html = excluded.body_html,
                received_at_ts = excluded.received_at_ts,
                cached_at = excluded.cached_at
            """,
            (
                account_email,
                details.message_id,
                details.subject,
                details.from_email,
                details.to_email,
                details.date,
                details.sender_avatar_url,
                details.body_plain,
                details.body_html,
                received_at_ts,
                utc_now_iso(),
            ),
        )
        connection.commit()


def build_email_details_from_body_cache(row) -> EmailDetailsResponse:
    """用缓存行构造 EmailDetailsResponse（不含标签，标签由调用方实时套用）。"""
    return EmailDetailsResponse(
        message_id=str(row["message_id"]),
        subject=str(row["subject"] or ""),
        from_email=str(row["from_email"] or ""),
        to_email=str(row["to_email"] or ""),
        date=str(row["date"] or ""),
        sender_avatar_url=row["sender_avatar_url"],
        body_plain=row["body_plain"],
        body_html=row["body_html"],
    )


def get_all_email_sqlite_latest_synced_at() -> str | None:
    initialize_all_email_sqlite()
    with closing(get_all_email_sqlite_connection()) as connection:
        row = connection.execute("SELECT MAX(synced_at) AS synced_at FROM all_email_index").fetchone()
    if not row:
        return None
    value = str(row["synced_at"] or "").strip()
    return value or None


def build_all_email_item_from_sqlite_row(
    row: sqlite3.Row,
    accounts_data: dict[str, Any],
    catalog: dict[str, Any],
    email_tags_data: dict[str, Any],
) -> AllEmailItem:
    account_email = str(row["account_email"])
    account_data = accounts_data.get(account_email)
    account_data = account_data if isinstance(account_data, dict) else {}
    account_category_key = normalize_account_category_key(account_data.get("category_key"))
    account_tag_keys = normalize_account_tag_keys(account_data.get("tag_keys", []), account_data.get("tags", []))
    account_category = resolve_category_option(account_category_key, catalog)
    account_tag_details = resolve_tag_options(account_tag_keys, catalog)

    email_tag_map = email_tags_data.get("emails", {}).get(account_email, {})
    email_tag_map = email_tag_map if isinstance(email_tag_map, dict) else {}
    email_item = EmailItem(
        message_id=str(row["message_id"]),
        folder=str(row["folder"]),
        subject=str(row["subject"]),
        from_email=str(row["from_email"]),
        date=str(row["received_at"]),
        is_read=bool(row["is_read"]),
        has_attachments=bool(row["has_attachments"]),
        sender_initial=str(row["sender_initial"] or "?"),
        sender_avatar_url=row["sender_avatar_url"],
        to_email=row["to_email"],
    )
    email_item = apply_email_tag_details(account_email, email_item, catalog, email_tag_map)
    return build_all_email_item(
        account_email,
        email_item,
        account_category_key,
        account_category,
        account_tag_keys,
        account_tag_details,
    )


def query_all_email_sqlite_response(
    page: int,
    page_size: int,
    search: str | None = None,
    date_from_value: str | None = None,
    date_to_value: str | None = None,
    category_filter: str | None = None,
    tag_filter: str | None = None,
    read_status: str | None = None,
    filter_aliases: bool = False,
) -> AllEmailListResponse:
    accounts_data = load_accounts_data()
    # 分类/标签均为账户级数据，先把命中筛选的账户集合收窄，保证 SQL 端计数与分页准确
    category_key_filter = normalize_account_category_key(category_filter)
    tag_key_filter = normalize_reference_key(tag_filter) or None
    account_ids: list[str] = []
    for email_id, account_data in accounts_data.items():
        if not isinstance(account_data, dict):
            continue
        if category_key_filter or tag_key_filter:
            account_category = normalize_account_category_key(account_data.get("category_key"))
            account_tags = normalize_account_tag_keys(account_data.get("tag_keys", []), account_data.get("tags", []))
            if category_key_filter and account_category != category_key_filter:
                continue
            if tag_key_filter and tag_key_filter not in account_tags:
                continue
        account_ids.append(str(email_id))
    if not account_ids:
        return AllEmailListResponse(page=page, page_size=page_size, total_emails=0, emails=[])

    search_term = str(search or "").strip().lower()
    date_from = parse_iso_datetime_for_filter(date_from_value)
    date_to = parse_iso_datetime_for_filter(date_to_value, end_of_day=True)
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be later than date_to")

    initialize_all_email_sqlite()
    where_clauses = [f"account_email IN ({','.join('?' for _ in account_ids)})"]
    params: list[Any] = list(account_ids)
    if search_term:
        where_clauses.append("search_text LIKE ?")
        params.append(f"%{search_term}%")
    if date_from:
        where_clauses.append("received_at_ts >= ?")
        params.append(datetime_to_utc_timestamp(date_from))
    if date_to:
        where_clauses.append("received_at_ts <= ?")
        params.append(datetime_to_utc_timestamp(date_to))
    # 已读/未读状态筛选：is_read 是 all_email_index 的真列，可直接 WHERE 过滤
    normalized_read_status = str(read_status or "").strip().lower()
    if normalized_read_status in ("read", "1", "已读"):
        where_clauses.append("is_read = ?")
        params.append(1)
    elif normalized_read_status in ("unread", "0", "未读"):
        where_clauses.append("is_read = ?")
        params.append(0)

    where_sql = " AND ".join(where_clauses)
    offset = (page - 1) * page_size
    with closing(get_all_email_sqlite_connection()) as connection:
        if filter_aliases:
            # 别名过滤需解析原始 to_email（可能含显示名/多收件人），SQL 无法精确匹配，
            # 故取出全部候选行后在 Python 端按收件人是否匹配所属账户来过滤，再分页
            candidate_rows = connection.execute(
                f"""
                SELECT *
                FROM all_email_index
                WHERE {where_sql}
                ORDER BY received_at_ts DESC, account_email ASC, message_id ASC
                """,
                params,
            ).fetchall()
            filtered_rows = [
                row for row in candidate_rows
                if normalize_email_address_for_match(row["account_email"])
                in extract_recipient_email_addresses(row["to_email"])
            ]
            total_count = len(filtered_rows)
            rows = filtered_rows[offset:offset + page_size]
        else:
            total_row = connection.execute(
                f"SELECT COUNT(*) AS total FROM all_email_index WHERE {where_sql}",
                params,
            ).fetchone()
            total_count = int(total_row["total"] if total_row else 0)
            rows = connection.execute(
                f"""
                SELECT *
                FROM all_email_index
                WHERE {where_sql}
                ORDER BY received_at_ts DESC, account_email ASC, message_id ASC
                LIMIT ? OFFSET ?
                """,
                [*params, page_size, offset],
            ).fetchall()

    catalog = load_account_classifications_data()
    email_tags_data = load_email_tags_data()
    synced_at = get_all_email_sqlite_latest_synced_at()
    cache_age = None
    if synced_at:
        try:
            cache_age = int(max(0, (datetime.utcnow() - parse_iso_datetime_for_filter(synced_at)).total_seconds()))
        except Exception:
            cache_age = None

    return AllEmailListResponse(
        page=page,
        page_size=page_size,
        total_emails=total_count,
        emails=[
            build_all_email_item_from_sqlite_row(row, accounts_data, catalog, email_tags_data)
            for row in rows
        ],
        failed_accounts=[],
        refreshing=False,
        cache_updated_at=synced_at,
        cache_age_seconds=cache_age,
        pending_accounts=0,
    )


def build_all_email_cache_key(
    page: int,
    page_size: int,
    search: str | None,
    date_from_value: str | None,
    date_to_value: str | None,
) -> str:
    payload = {
        "page": page,
        "page_size": page_size,
        "search": str(search or "").strip().lower(),
        "date_from": str(date_from_value or "").strip(),
        "date_to": str(date_to_value or "").strip(),
    }
    raw_key = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def clear_all_email_query_cache() -> None:
    with all_email_cache_lock:
        all_email_query_cache.clear()
        for task in all_email_refresh_tasks.values():
            if not task.done():
                task.cancel()
        all_email_refresh_tasks.clear()


def get_all_email_cache_entry(cache_key: str) -> dict[str, Any] | None:
    with all_email_cache_lock:
        return all_email_query_cache.get(cache_key)


def set_all_email_cache_entry(cache_key: str, response: AllEmailListResponse) -> None:
    now = time.time()
    updated_at = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
    cached_response = response.model_copy(
        deep=True,
        update={
            "refreshing": False,
            "cache_updated_at": updated_at,
            "cache_age_seconds": 0,
            "pending_accounts": 0,
        },
    )
    with all_email_cache_lock:
        all_email_query_cache[cache_key] = {
            "response": cached_response,
            "created_at": now,
        }


def decorate_all_email_response(
    response: AllEmailListResponse,
    created_at: float | None,
    refreshing: bool,
    pending_accounts: int = 0,
) -> AllEmailListResponse:
    cache_age = int(max(0, time.time() - created_at)) if created_at else None
    return response.model_copy(
        deep=True,
        update={
            "refreshing": refreshing,
            "cache_age_seconds": cache_age,
            "pending_accounts": pending_accounts if refreshing else 0,
        },
    )


def build_empty_all_email_response(
    page: int,
    page_size: int,
    refreshing: bool,
    pending_accounts: int,
) -> AllEmailListResponse:
    return AllEmailListResponse(
        page=page,
        page_size=page_size,
        total_emails=0,
        emails=[],
        failed_accounts=[],
        refreshing=refreshing,
        pending_accounts=pending_accounts,
    )


def update_all_email_cached_read_state(account_email: str, message_id: str) -> None:
    normalized_account = str(account_email or "")
    normalized_message_id = str(message_id or "")
    if not normalized_account or not normalized_message_id:
        return

    with all_email_cache_lock:
        for entry in all_email_query_cache.values():
            response = entry.get("response")
            if not isinstance(response, AllEmailListResponse):
                continue
            changed = False
            next_emails: list[AllEmailItem] = []
            for email_item in response.emails:
                if (
                    email_item.account_email == normalized_account
                    and email_item.message_id == normalized_message_id
                    and not email_item.is_read
                ):
                    next_emails.append(email_item.model_copy(update={"is_read": True}))
                    changed = True
                else:
                    next_emails.append(email_item)
            if changed:
                entry["response"] = response.model_copy(update={"emails": next_emails})


def update_all_email_cached_tag_state(
    account_email: str,
    message_id: str,
    tag_keys: list[str],
    tag_details: list[ClassificationOption],
) -> None:
    normalized_account = str(account_email or "")
    normalized_message_id = str(message_id or "")
    normalized_tag_keys = normalize_account_tag_keys(tag_keys)
    normalized_tag_details = list(tag_details or [])
    if not normalized_account or not normalized_message_id:
        return

    with all_email_cache_lock:
        for entry in all_email_query_cache.values():
            response = entry.get("response")
            if not isinstance(response, AllEmailListResponse):
                continue
            changed = False
            next_emails: list[AllEmailItem] = []
            for email_item in response.emails:
                if (
                    email_item.account_email == normalized_account
                    and email_item.message_id == normalized_message_id
                ):
                    next_emails.append(email_item.model_copy(update={
                        "tag_keys": normalized_tag_keys,
                        "tag_details": normalized_tag_details,
                    }))
                    changed = True
                else:
                    next_emails.append(email_item)
            if changed:
                entry["response"] = response.model_copy(update={"emails": next_emails})


async def collect_account_all_emails(
    credentials: AccountCredentials,
    fetch_limit: int,
    search_term: str,
    date_from: datetime | None,
    date_to: datetime | None,
    refresh: bool,
) -> tuple[list[AllEmailItem], int]:
    response = await list_emails(credentials, "all", 1, fetch_limit, refresh)
    matched_items: list[AllEmailItem] = []
    account_email = str(credentials.email)
    catalog = load_account_classifications_data()
    account_category_key = normalize_account_category_key(credentials.category_key)
    account_tag_keys = normalize_account_tag_keys(credentials.tag_keys, credentials.tags)
    account_category = resolve_category_option(account_category_key, catalog)
    account_tag_details = resolve_tag_options(account_tag_keys, catalog)

    for email_item in response.emails:
        if not email_item_in_date_range(email_item, date_from, date_to):
            continue
        if search_term and search_term not in all_email_basic_search_text(
            email_item,
            account_email,
            account_category,
            account_tag_details,
        ):
            if not await all_email_matches_content(credentials, email_item, search_term):
                continue
        matched_items.append(build_all_email_item(
            account_email,
            email_item,
            account_category_key,
            account_category,
            account_tag_keys,
            account_tag_details,
        ))

    return matched_items, response.total_emails


async def refresh_account_emails_to_sqlite(
    credentials: AccountCredentials,
    retention_days: int | None = None,
) -> int:
    account_email = str(credentials.email)
    latest_ts = await asyncio.to_thread(get_all_email_sqlite_account_latest_ts, account_email)
    # 保留窗口：早于 now - retention_days 的邮件不入库
    cutoff_ts = None
    if retention_days is not None:
        cutoff_ts = datetime_to_utc_timestamp(datetime.utcnow() - timedelta(days=retention_days))
    response = await list_emails(
        credentials,
        "all",
        1,
        ALL_EMAIL_SQLITE_REFRESH_LIMIT,
        True,
    )
    fetched_ids = [email_item.message_id for email_item in response.emails]
    existing_ids = await asyncio.to_thread(
        get_all_email_sqlite_existing_ids,
        account_email,
        fetched_ids,
    )

    items_to_store: list[EmailItem] = []
    for email_item in response.emails:
        item_ts = email_item_datetime_to_timestamp(email_item.date)
        if latest_ts is not None and item_ts < latest_ts:
            break
        if cutoff_ts is not None and item_ts < cutoff_ts:
            continue
        if latest_ts is not None and item_ts == latest_ts and email_item.message_id in existing_ids:
            items_to_store.append(email_item)
            continue
        items_to_store.append(email_item)

    return await asyncio.to_thread(upsert_all_email_sqlite_items, account_email, items_to_store)


def normalize_all_email_sqlite_concurrency(concurrency: int | None = None) -> int:
    try:
        value = int(concurrency if concurrency is not None else 5)
    except (TypeError, ValueError):
        value = 5
    return min(max(value, 1), 50)


def utc_now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def get_all_email_sqlite_refresh_status() -> AllEmailSqliteRefreshStatusResponse:
    with all_email_cache_lock:
        status = dict(all_email_sqlite_refresh_status)
        status["failed_accounts"] = list(status.get("failed_accounts") or [])
        status["account_errors"] = dict(status.get("account_errors") or {})
    return AllEmailSqliteRefreshStatusResponse(**status)


def update_all_email_sqlite_refresh_status(**updates: Any) -> AllEmailSqliteRefreshStatusResponse:
    with all_email_cache_lock:
        all_email_sqlite_refresh_status.update(updates)
    return get_all_email_sqlite_refresh_status()


def record_all_email_sqlite_refresh_result(
    email_id: str,
    inserted_or_updated: int,
    error: str | None = None,
) -> None:
    with all_email_cache_lock:
        all_email_sqlite_refresh_status["checked_accounts"] += 1
        if error:
            failed_accounts = all_email_sqlite_refresh_status["failed_accounts"]
            if email_id not in failed_accounts:
                failed_accounts.append(email_id)
            all_email_sqlite_refresh_status["account_errors"][email_id] = error
            return
        all_email_sqlite_refresh_status["refreshed_accounts"] += 1
        all_email_sqlite_refresh_status["inserted_or_updated"] += inserted_or_updated


def reset_all_email_sqlite_refresh_status_for_tests() -> None:
    global all_email_sqlite_refresh_task
    if all_email_sqlite_refresh_task and not all_email_sqlite_refresh_task.done():
        all_email_sqlite_refresh_task.cancel()
    all_email_sqlite_refresh_task = None
    update_all_email_sqlite_refresh_status(
        task_id=None,
        running=False,
        total_accounts=0,
        checked_accounts=0,
        refreshed_accounts=0,
        inserted_or_updated=0,
        failed_accounts=[],
        account_errors={},
        started_at=None,
        completed_at=None,
        concurrency=5,
        trigger="manual",
        error="",
    )


async def run_all_email_sqlite_refresh_task(
    task_id: str,
    account_items: list[tuple[str, dict[str, Any]]],
    concurrency: int,
    retention_days: int | None = None,
) -> None:
    semaphore = asyncio.Semaphore(concurrency)

    async def refresh_one(email_id: str, account_data: dict[str, Any]) -> None:
        async with semaphore:
            try:
                credentials = build_account_credentials_from_data(email_id, account_data)
                updated = await asyncio.wait_for(
                    refresh_account_emails_to_sqlite(credentials, retention_days),
                    timeout=ALL_EMAIL_SQLITE_ACCOUNT_TIMEOUT_SECONDS,
                )
                record_all_email_sqlite_refresh_result(email_id, updated)
            except asyncio.TimeoutError:
                logger.warning("Timed out refreshing all-email SQLite index for %s", email_id)
                record_all_email_sqlite_refresh_result(email_id, 0, "刷新超时")
            except Exception as exc:
                logger.warning("Failed to refresh all-email SQLite index for %s: %s", email_id, exc)
                record_all_email_sqlite_refresh_result(email_id, 0, str(exc))

    try:
        await asyncio.gather(*(refresh_one(email_id, data) for email_id, data in account_items))
        # 按保留天数裁剪超期旧邮件，控制 all_email_index 体积
        if retention_days is not None:
            cutoff_ts = datetime_to_utc_timestamp(datetime.utcnow() - timedelta(days=retention_days))
            await asyncio.to_thread(prune_all_email_sqlite_older_than, cutoff_ts)
        clear_all_email_query_cache()
        update_all_email_sqlite_refresh_status(running=False, completed_at=utc_now_iso())
    except asyncio.CancelledError:
        update_all_email_sqlite_refresh_status(
            running=False,
            completed_at=utc_now_iso(),
            error="刷新任务已取消",
        )
        raise
    except Exception as exc:
        logger.exception("All-email SQLite refresh task failed: %s", exc)
        update_all_email_sqlite_refresh_status(
            running=False,
            completed_at=utc_now_iso(),
            error=str(exc),
        )


async def start_all_email_sqlite_refresh(
    concurrency: int | None = None,
    trigger: str = "manual",
    retention_days: int | None = None,
) -> AllEmailSqliteRefreshStatusResponse:
    global all_email_sqlite_refresh_task
    with all_email_cache_lock:
        task = all_email_sqlite_refresh_task
        if task and not task.done() and all_email_sqlite_refresh_status.get("running"):
            return get_all_email_sqlite_refresh_status()
        accounts_data = load_accounts_data()
        account_items = [
            (email_id, account_data)
            for email_id, account_data in accounts_data.items()
            if isinstance(account_data, dict)
        ]
        started_at = utc_now_iso()
        requested_concurrency = normalize_all_email_sqlite_concurrency(concurrency)
        effective_concurrency = min(requested_concurrency, max(1, len(account_items)))
        task_id = secrets.token_hex(8)

        all_email_sqlite_refresh_status.update({
            "task_id": task_id,
            "running": bool(account_items),
            "total_accounts": len(account_items),
            "checked_accounts": 0,
            "refreshed_accounts": 0,
            "inserted_or_updated": 0,
            "failed_accounts": [],
            "account_errors": {},
            "started_at": started_at,
            "completed_at": None if account_items else started_at,
            "concurrency": effective_concurrency,
            "trigger": str(trigger or "manual"),
            "error": "",
        })
        if not account_items:
            all_email_sqlite_refresh_task = None
            return get_all_email_sqlite_refresh_status()

        all_email_sqlite_refresh_task = asyncio.create_task(
            run_all_email_sqlite_refresh_task(task_id, account_items, effective_concurrency, retention_days)
    )
    return get_all_email_sqlite_refresh_status()


def get_all_email_sqlite_sync_settings(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    source = settings or load_site_settings()
    return {
        "enabled": bool(source.get("all_email_sqlite_auto_sync_enabled", True)),
        "concurrency": normalize_int_setting(source.get("all_email_sqlite_sync_concurrency"), 5, 1, 50),
        "interval_minutes": normalize_int_setting(
            source.get("all_email_sqlite_auto_sync_interval_minutes"),
            ALL_EMAIL_SQLITE_AUTO_SYNC_DEFAULT_INTERVAL_MINUTES,
            1,
            1440,
        ),
        "retention_days": normalize_int_setting(
            source.get("all_email_sqlite_retention_days"),
            ALL_EMAIL_SQLITE_RETENTION_DEFAULT_DAYS,
            1,
            3650,
        ),
    }


async def run_all_email_sqlite_auto_sync_once() -> AllEmailSqliteRefreshStatusResponse | None:
    sync_settings = get_all_email_sqlite_sync_settings()
    if not sync_settings["enabled"]:
        return None
    return await start_all_email_sqlite_refresh(
        concurrency=sync_settings["concurrency"],
        trigger="scheduled",
        retention_days=sync_settings["retention_days"],
    )


async def run_all_email_sqlite_auto_sync_scheduler() -> None:
    while True:
        sync_settings = get_all_email_sqlite_sync_settings()
        await asyncio.sleep(sync_settings["interval_minutes"] * 60)
        try:
            await run_all_email_sqlite_auto_sync_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Scheduled all-email SQLite sync failed: %s", exc)


def start_all_email_sqlite_auto_sync_scheduler() -> None:
    global all_email_sqlite_auto_sync_task
    if all_email_sqlite_auto_sync_task and not all_email_sqlite_auto_sync_task.done():
        return
    all_email_sqlite_auto_sync_task = asyncio.create_task(run_all_email_sqlite_auto_sync_scheduler())


async def stop_all_email_sqlite_auto_sync_scheduler() -> None:
    global all_email_sqlite_auto_sync_task
    task = all_email_sqlite_auto_sync_task
    if task and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    all_email_sqlite_auto_sync_task = None


async def refresh_all_account_emails_to_sqlite(concurrency: int | None = None) -> AllEmailSqliteRefreshResponse:
    accounts_data = load_accounts_data()
    account_items = [
        (email_id, account_data)
        for email_id, account_data in accounts_data.items()
        if isinstance(account_data, dict)
    ]
    started_at = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
    if not account_items:
        return AllEmailSqliteRefreshResponse(
            total_accounts=0,
            refreshed_accounts=0,
            inserted_or_updated=0,
            failed_accounts=[],
            started_at=started_at,
            completed_at=datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        )

    effective_concurrency = min(normalize_all_email_sqlite_concurrency(concurrency), len(account_items))
    semaphore = asyncio.Semaphore(effective_concurrency)

    async def refresh_one(email_id: str, account_data: dict[str, Any]) -> tuple[int, str | None]:
        async with semaphore:
            try:
                credentials = build_account_credentials_from_data(email_id, account_data)
                updated = await asyncio.wait_for(
                    refresh_account_emails_to_sqlite(credentials),
                    timeout=ALL_EMAIL_SQLITE_ACCOUNT_TIMEOUT_SECONDS,
                )
                return updated, None
            except asyncio.TimeoutError:
                logger.warning("Timed out refreshing all-email SQLite index for %s", email_id)
                return 0, email_id
            except Exception as exc:
                logger.warning("Failed to refresh all-email SQLite index for %s: %s", email_id, exc)
                return 0, email_id

    results = await asyncio.gather(
        *(refresh_one(email_id, account_data) for email_id, account_data in account_items)
    )
    failed_accounts = [failed for _updated, failed in results if failed]
    inserted_or_updated = sum(updated for updated, _failed in results)
    clear_all_email_query_cache()

    return AllEmailSqliteRefreshResponse(
        total_accounts=len(account_items),
        refreshed_accounts=len(account_items) - len(failed_accounts),
        inserted_or_updated=inserted_or_updated,
        failed_accounts=failed_accounts,
        started_at=started_at,
        completed_at=datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
    )


async def fetch_all_account_emails_response(
    page: int,
    page_size: int,
    search: str | None = None,
    date_from_value: str | None = None,
    date_to_value: str | None = None,
    refresh: bool = False,
) -> AllEmailListResponse:
    accounts_data = load_accounts_data()
    if not accounts_data:
        return AllEmailListResponse(page=page, page_size=page_size, total_emails=0, emails=[])

    search_term = str(search or "").strip().lower()
    date_from = parse_iso_datetime_for_filter(date_from_value)
    date_to = parse_iso_datetime_for_filter(date_to_value, end_of_day=True)
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be later than date_to")
    has_filters = bool(search_term or date_from or date_to)
    fetch_limit = 500 if has_filters else min(max(page * page_size, page_size), 500)
    semaphore = asyncio.Semaphore(min(ALL_EMAIL_ACCOUNT_CONCURRENCY, max(1, len(accounts_data))))

    async def collect(email_id: str, account_data: dict[str, Any]) -> tuple[list[AllEmailItem], int, str | None]:
        async with semaphore:
            try:
                credentials = build_account_credentials_from_data(email_id, account_data)
                items, total = await asyncio.wait_for(
                    collect_account_all_emails(
                        credentials,
                        fetch_limit,
                        search_term,
                        date_from,
                        date_to,
                        refresh,
                    ),
                    timeout=ALL_EMAIL_ACCOUNT_TIMEOUT_SECONDS,
                )
                return items, total, None
            except asyncio.TimeoutError:
                logger.warning("Timed out collecting all emails for %s", email_id)
                return [], 0, email_id
            except Exception as exc:
                logger.warning("Failed to collect all emails for %s: %s", email_id, exc)
                return [], 0, email_id

    tasks = [collect(email_id, data) for email_id, data in accounts_data.items() if isinstance(data, dict)]
    results = await asyncio.gather(*tasks)
    all_items = [item for items, _total, _failed in results for item in items]
    all_items.sort(key=lambda item: parse_email_item_datetime(item.date), reverse=True)

    start_index = (page - 1) * page_size
    end_index = start_index + page_size
    total_emails = len(all_items) if has_filters else sum(total for _items, total, _failed in results)
    failed_accounts = [failed for _items, _total, failed in results if failed]

    return AllEmailListResponse(
        page=page,
        page_size=page_size,
        total_emails=total_emails,
        emails=all_items[start_index:end_index],
        failed_accounts=failed_accounts,
    )


async def refresh_all_email_query_cache(
    cache_key: str,
    page: int,
    page_size: int,
    search: str | None,
    date_from_value: str | None,
    date_to_value: str | None,
    refresh: bool,
) -> None:
    try:
        response = await fetch_all_account_emails_response(
            page,
            page_size,
            search,
            date_from_value,
            date_to_value,
            refresh,
        )
        set_all_email_cache_entry(cache_key, response)
    finally:
        current_task = asyncio.current_task()
        with all_email_cache_lock:
            if all_email_refresh_tasks.get(cache_key) is current_task:
                all_email_refresh_tasks.pop(cache_key, None)


def ensure_all_email_refresh_task(
    cache_key: str,
    page: int,
    page_size: int,
    search: str | None,
    date_from_value: str | None,
    date_to_value: str | None,
    refresh: bool,
) -> asyncio.Task:
    with all_email_cache_lock:
        existing_task = all_email_refresh_tasks.get(cache_key)
        if existing_task and not existing_task.done():
            return existing_task
        task = asyncio.create_task(refresh_all_email_query_cache(
            cache_key,
            page,
            page_size,
            search,
            date_from_value,
            date_to_value,
            refresh,
        ))
        all_email_refresh_tasks[cache_key] = task
        return task


async def list_all_account_emails(
    page: int,
    page_size: int,
    search: str | None = None,
    date_from_value: str | None = None,
    date_to_value: str | None = None,
    refresh: bool = False,
    category_filter: str | None = None,
    tag_filter: str | None = None,
    read_status: str | None = None,
    filter_aliases: bool = False,
) -> AllEmailListResponse:
    _ = refresh
    return await asyncio.to_thread(
        query_all_email_sqlite_response,
        page,
        page_size,
        search,
        date_from_value,
        date_to_value,
        category_filter,
        tag_filter,
        read_status,
        filter_aliases,
    )


def build_sender_avatar_url(from_value: str, size: int = 128) -> Optional[str]:
    """构建发件人头像 URL，优先使用 Gravatar 的公开头像"""
    email_address = extract_sender_email_address(from_value)
    if not email_address:
        return None
    email_hash = hashlib.md5(email_address.encode("utf-8")).hexdigest()
    return f"https://www.gravatar.com/avatar/{email_hash}?d=404&s={size}"


def extract_email_content(email_message: email.message.EmailMessage) -> tuple[str, str]:
    """
    提取邮件的纯文本和HTML内容

    Args:
        email_message: 邮件消息对象

    Returns:
        tuple[str, str]: (纯文本内容, HTML内容)
    """
    body_plain = ""
    body_html = ""

    try:
        if email_message.is_multipart():
            # 处理多部分邮件
            for part in email_message.walk():
                content_type = part.get_content_type()
                content_disposition = str(part.get("Content-Disposition", ""))

                # 跳过附件
                if 'attachment' not in content_disposition.lower():
                    try:
                        charset = part.get_content_charset() or 'utf-8'
                        payload = part.get_payload(decode=True)

                        if payload:
                            decoded_content = payload.decode(charset, errors='replace')

                            if content_type == 'text/plain' and not body_plain:
                                body_plain = decoded_content
                            elif content_type == 'text/html' and not body_html:
                                body_html = decoded_content

                    except Exception as e:
                        logger.warning(f"Failed to decode email part ({content_type}): {e}")
        else:
            # 处理单部分邮件
            try:
                charset = email_message.get_content_charset() or 'utf-8'
                payload = email_message.get_payload(decode=True)

                if payload:
                    content = payload.decode(charset, errors='replace')
                    content_type = email_message.get_content_type()

                    if content_type == 'text/plain':
                        body_plain = content
                    elif content_type == 'text/html':
                        body_html = content
                    else:
                        # 默认当作纯文本处理
                        body_plain = content

            except Exception as e:
                logger.warning(f"Failed to decode single-part email body: {e}")

    except Exception as e:
        logger.error(f"Error extracting email content: {e}")

    return body_plain.strip(), body_html.strip()


# ============================================================================
# 账户凭证管理模块
# ============================================================================

async def get_account_credentials(email_id: str) -> AccountCredentials:
    """
    从accounts.json文件获取指定邮箱的账户凭证

    Args:
        email_id: 邮箱地址

    Returns:
        AccountCredentials: 账户凭证对象

    Raises:
        HTTPException: 账户不存在或文件读取失败
    """
    try:
        accounts = load_accounts_data()
        if not accounts:
            logger.warning(f"Accounts file {ACCOUNTS_FILE} not found")
            raise HTTPException(status_code=404, detail="No accounts configured")

        # 检查指定邮箱是否存在
        if email_id not in accounts:
            logger.warning(f"Account {email_id} not found in accounts file")
            raise HTTPException(status_code=404, detail=f"Account {email_id} not found")

        # 验证账户数据完整性
        account_data = accounts[email_id]
        required_fields = ['refresh_token', 'client_id']
        missing_fields = [field for field in required_fields if not account_data.get(field)]

        if missing_fields:
            logger.error(f"Account {email_id} missing required fields: {missing_fields}")
            raise HTTPException(status_code=500, detail="Account configuration incomplete")

        return build_account_credentials_from_data(email_id, account_data)

    except HTTPException:
        # 重新抛出HTTP异常
        raise
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON in accounts file: {e}")
        raise HTTPException(status_code=500, detail="Accounts file format error")
    except Exception as e:
        logger.error(f"Unexpected error getting account credentials for {email_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


def normalize_timestamp_sort_value(value: Any) -> datetime:
    """把可选时间字符串转为可比较的 UTC 时间；非法值视为最早。"""
    raw_value = str(value or "").strip()
    if not raw_value:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


async def save_account_credentials(email_id: str, credentials: AccountCredentials) -> None:
    """保存账户凭证，并防止较旧的 Token 结果覆盖较新的保活结果。"""
    try:
        with account_data_mutation():
            accounts = _read_json_file(ACCOUNTS_FILE, {})
            accounts = accounts if isinstance(accounts, dict) else {}
            existing = accounts.get(email_id)
            existing = existing if isinstance(existing, dict) else {}
            proxy_url = str(getattr(credentials, "proxy_url", "") or "").strip()

            existing_token_time = normalize_timestamp_sort_value(existing.get("token_refreshed_at"))
            incoming_token_time = normalize_timestamp_sort_value(getattr(credentials, "token_refreshed_at", None))
            keep_existing_token = bool(existing.get("refresh_token")) and existing_token_time > incoming_token_time
            refresh_token = existing.get("refresh_token") if keep_existing_token else credentials.refresh_token
            token_refreshed_at = existing.get("token_refreshed_at") if keep_existing_token else getattr(credentials, "token_refreshed_at", None)
            access_token_expires_at = existing.get("access_token_expires_at") if keep_existing_token else getattr(credentials, "access_token_expires_at", None)
            access_token_ttl_seconds = existing.get("access_token_ttl_seconds") if keep_existing_token else getattr(credentials, "access_token_ttl_seconds", None)

            accounts[email_id] = {
                **existing,
                'refresh_token': refresh_token,
                'client_id': credentials.client_id,
                'auth_method': normalize_account_auth_method(getattr(credentials, 'auth_method', DEFAULT_ACCOUNT_AUTH_METHOD)),
                'category_key': normalize_account_category_key(getattr(credentials, 'category_key', None)),
                'tag_keys': normalize_account_tag_keys(
                    getattr(credentials, 'tag_keys', []),
                    getattr(credentials, 'tags', []),
                ),
                'proxy_url': normalize_proxy_url(proxy_url) if proxy_url else "",
                'proxy_group_key': normalize_email_alias_key(
                    getattr(credentials, 'proxy_group_key', None) or email_id
                ),
                'token_refreshed_at': token_refreshed_at,
                'access_token_expires_at': access_token_expires_at,
                'access_token_ttl_seconds': access_token_ttl_seconds,
            }
            _write_json_file(ACCOUNTS_FILE, accounts)
        clear_all_email_query_cache()
        logger.info(f"Account credentials saved for {email_id}")
    except Exception as e:
        logger.error(f"Error saving account credentials: {e}")
        raise HTTPException(status_code=500, detail="Failed to save account")


async def get_all_accounts(
    page: int = 1, 
    page_size: int = 10, 
    email_search: Optional[str] = None,
    email_domain: Optional[str] = None,
    tag_search: Optional[str] = None,
    category_search: Optional[str] = None,
    category_key: Optional[str] = None,
    tag_key: Optional[str] = None,
    health_status: Optional[str] = None,
) -> AccountListResponse:
    """获取所有已加载的邮箱账户列表，支持分页和搜索"""
    try:
        accounts_data = load_accounts_data()
        if not accounts_data:
            return AccountListResponse(
                total_accounts=0, 
                page=page, 
                page_size=page_size, 
                total_pages=0, 
                accounts=[],
                available_email_domains=[],
            )
        health_data = load_account_health_data().get("accounts", {})
        catalog = load_account_classifications_data()
        available_email_domains: set[str] = set()
        proxy_entries_by_url = {
            str(entry.get("url") or ""): entry
            for entry in proxy_pool_store.list()
        }

        all_accounts = []
        for email_id, account_info in accounts_data.items():
            email_id_normalized = str(email_id or "").strip()
            email_domain_value = ""
            if "@" in email_id_normalized:
                email_domain_value = email_id_normalized.rsplit("@", 1)[-1].strip().lower()
            if email_domain_value:
                available_email_domains.add(email_domain_value)

            health_record = health_data.get(email_id, {})
            if not isinstance(health_record, dict):
                health_record = build_account_health_record("unchecked", 0, "未检查")

            normalized_category_key = normalize_account_category_key(account_info.get("category_key"))
            normalized_tag_keys = normalize_account_tag_keys(account_info.get("tag_keys"), account_info.get("tags", []))
            category_option = resolve_category_option(normalized_category_key, catalog)
            tag_options = resolve_tag_options(normalized_tag_keys, catalog)
            proxy_url = str(account_info.get("proxy_url") or "").strip()
            proxy_entry = proxy_entries_by_url.get(proxy_url, {})
            proxy_country, _proxy_country_code = get_effective_proxy_country(proxy_entry)

            account = AccountInfo(
                email_id=email_id,
                client_id=account_info.get('client_id', ''),
                auth_method=normalize_account_auth_method(account_info.get('auth_method')),
                status=str(health_record.get("status") or "unchecked"),
                category_key=normalized_category_key,
                category=category_option,
                tag_keys=normalized_tag_keys,
                tag_details=tag_options,
                tags=[option.name_zh or option.name_en or option.key for option in tag_options],
                health_score=max(0, min(int(health_record.get("score", 0) or 0), 100)),
                health_summary=str(health_record.get("summary") or "未检查"),
                health_checked_at=health_record.get("checked_at"),
                proxy_url=proxy_url or None,
                proxy_exit_ip=str(proxy_entry.get("exit_ip") or "").strip() or None,
                proxy_country=proxy_country or None,
                token_expires_at=account_info.get("access_token_expires_at"),
                token_ttl_seconds=int(account_info.get("access_token_ttl_seconds") or 0) or None,
                token_refreshed_at=account_info.get("token_refreshed_at"),
            )
            all_accounts.append(account)

        # 健康状态分组计数：始终基于过滤前的全量账户统计，供前端展示各状态数量
        health_status_counts_data: dict[str, int] = {group: 0 for group in ACCOUNT_HEALTH_STATUS_GROUPS}
        for account in all_accounts:
            status_group = resolve_account_health_status_group(account.status)
            health_status_counts_data[status_group] += 1

        # 应用搜索过滤
        filtered_accounts = all_accounts
        
        # 邮箱账号模糊搜索
        if email_search:
            email_search_lower = email_search.lower()
            filtered_accounts = [
                acc for acc in filtered_accounts 
                if email_search_lower in acc.email_id.lower()
            ]

        if email_domain:
            email_domain_lower = str(email_domain or "").strip().lower()
            filtered_accounts = [
                acc for acc in filtered_accounts
                if acc.email_id.lower().endswith("@" + email_domain_lower)
            ]

        if category_key:
            normalized_category_filter = normalize_account_category_key(category_key)
            filtered_accounts = [
                acc for acc in filtered_accounts
                if normalize_account_category_key(acc.category_key) == normalized_category_filter
            ]

        if category_search:
            category_search_lower = category_search.lower()
            filtered_accounts = [
                acc for acc in filtered_accounts
                if (
                    (acc.category_key and category_search_lower in acc.category_key.lower())
                    or (acc.category and category_search_lower in acc.category.name_zh.lower())
                    or (acc.category and category_search_lower in acc.category.name_en.lower())
                )
            ]

        if tag_key:
            normalized_tag_key = normalize_reference_key(tag_key)
            filtered_accounts = [
                acc for acc in filtered_accounts
                if normalized_tag_key in acc.tag_keys
            ]
        
        # 标签模糊搜索
        if tag_search:
            tag_search_lower = tag_search.lower()
            filtered_accounts = [
                acc for acc in filtered_accounts 
                if any(
                    tag_search_lower in value.lower()
                    for tag in acc.tag_details
                    for value in [tag.key, tag.name_zh, tag.name_en]
                    if value
                )
            ]

        # 健康状态筛选：按展示分组（健康/降级/异常/未检查）过滤
        health_status_filter = str(health_status or "").strip().lower()
        if health_status_filter in ACCOUNT_HEALTH_STATUS_GROUPS:
            filtered_accounts = [
                acc for acc in filtered_accounts
                if resolve_account_health_status_group(acc.status) == health_status_filter
            ]

        # 计算分页信息
        total_accounts = len(filtered_accounts)
        total_pages = (total_accounts + page_size - 1) // page_size if total_accounts > 0 else 0
        
        # 应用分页
        start_index = (page - 1) * page_size
        end_index = start_index + page_size
        paginated_accounts = filtered_accounts[start_index:end_index]

        return AccountListResponse(
            total_accounts=total_accounts,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
            accounts=paginated_accounts,
            available_email_domains=sorted(available_email_domains),
            health_status_counts=HealthStatusCounts(**health_status_counts_data),
        )

    except json.JSONDecodeError:
        logger.error("Failed to parse accounts.json")
        raise HTTPException(status_code=500, detail="Failed to read accounts file")
    except Exception as e:
        logger.error(f"Error getting accounts list: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


# ============================================================================
# OAuth2令牌管理模块
# ============================================================================

# Auth/file helpers can call each other while operating on the same on-disk state.
# Use a re-entrant lock so nested reads/writes do not deadlock the request thread.
auth_lock = threading.RLock()
account_health_check_lock = threading.RLock()
# 健康检查任务句柄，仅保留在后台内存中，用于支持取消正在运行的检查
account_health_check_task: Optional[asyncio.Task] = None
account_health_check_state: dict[str, Any] = {
    "task_id": None,
    "running": False,
    "cancelled": False,
    "total": 0,
    "checked": 0,
    "results": {},
    "started_at": None,
    "completed_at": None,
    "error": "",
}


@contextmanager
def account_data_mutation():
    """串行化账户文件的完整读改写，避免代理回退或保活覆盖并发更新。"""
    with account_proxy_lock:
        lock_path = Path(f"{ACCOUNTS_FILE}.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _read_json_file(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return json.loads(json.dumps(default))
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError:
        logger.warning(f"Invalid JSON detected in {path}, using default structure")
        return json.loads(json.dumps(default))


def _write_json_file(path: Path, payload: dict[str, Any]) -> None:
    """通过临时文件原子替换 JSON，避免并发读取看到半个文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    file_descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as temporary_file:
            json.dump(payload, temporary_file, indent=2, ensure_ascii=False)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.chmod(temporary_name, existing_mode)
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def load_auth_settings() -> dict[str, Any]:
    with auth_lock:
        return _read_json_file(
            AUTH_FILE,
            {
                "admin_password_hash": "",
                "agreement_accepted": False,
                "agreement_accepted_at": None,
                "setup_mode": None,
                "updated_at": None,
            },
        )


def save_auth_settings(settings: dict[str, Any]) -> None:
    with auth_lock:
        payload = {
            "admin_password_hash": settings.get("admin_password_hash", ""),
            "agreement_accepted": bool(settings.get("agreement_accepted", False)),
            "agreement_accepted_at": settings.get("agreement_accepted_at"),
            "setup_mode": normalize_setup_mode(settings.get("setup_mode")),
            "updated_at": datetime.utcnow().isoformat(),
        }
        _write_json_file(AUTH_FILE, payload)


def load_sessions() -> dict[str, Any]:
    with auth_lock:
        data = _read_json_file(SESSIONS_FILE, {"sessions": {}})
        sessions = data.get("sessions")
        if not isinstance(sessions, dict):
            return {"sessions": {}}
        return {"sessions": sessions}


def save_sessions(data: dict[str, Any]) -> None:
    with auth_lock:
        _write_json_file(SESSIONS_FILE, {"sessions": data.get("sessions", {})})


def load_api_keys_data() -> dict[str, Any]:
    with auth_lock:
        data = _read_json_file(API_KEYS_FILE, {"keys": {}, "usage_logs": []})
        keys = data.get("keys")
        usage_logs = data.get("usage_logs")
        return {
            "keys": keys if isinstance(keys, dict) else {},
            "usage_logs": usage_logs if isinstance(usage_logs, list) else [],
        }


def save_api_keys_data(data: dict[str, Any]) -> None:
    with auth_lock:
        _write_json_file(
            API_KEYS_FILE,
            {
                "keys": data.get("keys", {}),
                "usage_logs": data.get("usage_logs", [])[-API_KEY_USAGE_LOG_LIMIT:],
            },
        )


def load_accounts_data() -> dict[str, Any]:
    with auth_lock:
        data = _read_json_file(ACCOUNTS_FILE, {})
        return data if isinstance(data, dict) else {}


def save_accounts_data(data: dict[str, Any]) -> None:
    with auth_lock:
        _write_json_file(ACCOUNTS_FILE, data if isinstance(data, dict) else {})


def load_account_health_data() -> dict[str, Any]:
    with auth_lock:
        data = _read_json_file(ACCOUNT_HEALTH_FILE, {"accounts": {}})
        accounts = data.get("accounts")
        return {"accounts": accounts if isinstance(accounts, dict) else {}}


def save_account_health_data(data: dict[str, Any]) -> None:
    with auth_lock:
        _write_json_file(ACCOUNT_HEALTH_FILE, {"accounts": data.get("accounts", {})})


def reset_account_classifications_for_mode(setup_mode: str | None = None) -> None:
    with auth_lock:
        normalized_data, _ = ensure_builtin_classifications({"categories": {}, "tags": {}}, setup_mode)
        _write_json_file(ACCOUNT_CLASSIFICATIONS_FILE, normalized_data)


def load_account_classifications_data() -> dict[str, Any]:
    with auth_lock:
        data = _read_json_file(ACCOUNT_CLASSIFICATIONS_FILE, {"categories": {}, "tags": {}})
        normalized_data, changed = ensure_builtin_classifications(data, get_effective_setup_mode())
        if changed:
            _write_json_file(ACCOUNT_CLASSIFICATIONS_FILE, normalized_data)
        return normalized_data


def save_account_classifications_data(data: dict[str, Any]) -> None:
    with auth_lock:
        normalized_data, _ = ensure_builtin_classifications(data, get_effective_setup_mode())
        _write_json_file(
            ACCOUNT_CLASSIFICATIONS_FILE,
            normalized_data,
        )


def load_email_tags_data() -> dict[str, Any]:
    with auth_lock:
        data = _read_json_file(EMAIL_TAGS_FILE, {"emails": {}})
        emails = data.get("emails")
        return {"emails": emails if isinstance(emails, dict) else {}}


def save_email_tags_data(data: dict[str, Any]) -> None:
    with auth_lock:
        _write_json_file(EMAIL_TAGS_FILE, {"emails": data.get("emails", {})})


def load_public_shares_data() -> dict[str, Any]:
    with auth_lock:
        data = _read_json_file(PUBLIC_SHARES_FILE, {"shares": {}})
        shares = data.get("shares")
        return {"shares": shares if isinstance(shares, dict) else {}}


def save_public_shares_data(data: dict[str, Any]) -> None:
    with auth_lock:
        _write_json_file(PUBLIC_SHARES_FILE, {"shares": data.get("shares", {})})


def load_open_access_data() -> dict[str, Any]:
    with auth_lock:
        data = _read_json_file(OPEN_ACCESS_SESSIONS_FILE, {"sessions": {}, "failed_attempts": {}})
        sessions = data.get("sessions")
        failed_attempts = data.get("failed_attempts")
        return {
            "sessions": sessions if isinstance(sessions, dict) else {},
            "failed_attempts": failed_attempts if isinstance(failed_attempts, dict) else {},
        }


def save_open_access_data(data: dict[str, Any]) -> None:
    with auth_lock:
        _write_json_file(
            OPEN_ACCESS_SESSIONS_FILE,
            {
                "sessions": data.get("sessions", {}),
                "failed_attempts": data.get("failed_attempts", {}),
            },
        )


def load_admin_login_attempts_data() -> dict[str, Any]:
    with auth_lock:
        data = _read_json_file(ADMIN_LOGIN_ATTEMPTS_FILE, {"attempts": {}})
        attempts = data.get("attempts")
        return {"attempts": attempts if isinstance(attempts, dict) else {}}


def save_admin_login_attempts_data(data: dict[str, Any]) -> None:
    with auth_lock:
        _write_json_file(ADMIN_LOGIN_ATTEMPTS_FILE, {"attempts": data.get("attempts", {})})


def get_default_site_settings() -> dict[str, Any]:
    return {
        "home_title": DEFAULT_HOME_TITLE,
        "home_intro": DEFAULT_HOME_INTRO,
        "admin_login_path": DEFAULT_ADMIN_LOGIN_PATH,
        "share_domain_enabled": False,
        "share_domain": "",
        "share_domain_turnstile_enabled": False,
        "share_domain_turnstile_site_key": "",
        "share_domain_turnstile_secret_key": "",
        "turnstile_site_key": "",
        "turnstile_secret_key": "",
        "turnstile_enabled_for_admin_login": False,
        "turnstile_enabled_for_public_access": False,
        "all_email_sqlite_auto_sync_enabled": ALL_EMAIL_SQLITE_AUTO_SYNC_DEFAULT_ENABLED,
        "all_email_sqlite_sync_concurrency": 5,
        "all_email_sqlite_auto_sync_interval_minutes": ALL_EMAIL_SQLITE_AUTO_SYNC_DEFAULT_INTERVAL_MINUTES,
        "all_email_sqlite_retention_days": ALL_EMAIL_SQLITE_RETENTION_DEFAULT_DAYS,
        "network_proxy_enabled": False,
        "network_proxy_url": "",
        "proxy_fallback_enabled": True,
        "proxy_fallback_threshold": DEFAULT_PROXY_FALLBACK_THRESHOLD,
        "keepalive_enabled": KEEPALIVE_DEFAULT_ENABLED,
        "keepalive_interval_hours": KEEPALIVE_DEFAULT_INTERVAL_HOURS,
        "updated_at": None,
    }


def normalize_int_setting(value: Any, default: int, min_value: int, max_value: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return min(max(parsed, min_value), max_value)


def normalize_admin_login_path(value: str | None) -> str:
    raw_value = str(value or DEFAULT_ADMIN_LOGIN_PATH).strip()
    if "://" in raw_value:
        raise HTTPException(status_code=400, detail="管理员登录地址只支持站内路径")

    stripped = raw_value.strip("/")
    path = f"/{stripped}" if stripped else "/"
    path = re.sub(r"/{2,}", "/", path)

    if path == "/":
        raise HTTPException(status_code=400, detail="管理员登录地址不能设置为根路径 /")
    if not ADMIN_LOGIN_PATH_PATTERN.fullmatch(path):
        raise HTTPException(status_code=400, detail="管理员登录地址仅支持字母、数字、-、_ 和 /")

    reserved_prefixes = [
        "/api",
        "/open",
        "/static",
        "/docs",
        "/redoc",
        "/favicon.ico",
        "/icons",
    ]
    if any(path == prefix or path.startswith(prefix + "/") for prefix in reserved_prefixes):
        raise HTTPException(status_code=400, detail="管理员登录地址与系统保留路径冲突，请更换")

    return path


def normalize_hostname(value: str | None) -> str:
    raw_value = str(value or "").strip().lower()
    if not raw_value:
        return ""

    parsed = urlparse(raw_value if "://" in raw_value else f"https://{raw_value}")
    host = (parsed.netloc or parsed.path or "").strip().strip("/")
    if "/" in host:
        host = host.split("/", 1)[0].strip()

    if not host or not HOSTNAME_PATTERN.fullmatch(host) or ".." in host:
        raise HTTPException(status_code=400, detail="分享页面域名格式不正确")

    return host


def normalize_icon_domain(value: str | None) -> str:
    normalized = normalize_hostname(value)
    host = normalized.split(":", 1)[0].strip().lower()
    if not host:
        return ""
    if host != normalized:
        raise HTTPException(status_code=400, detail="图标域名不支持自定义端口")
    if host == "localhost" or "." not in host:
        raise HTTPException(status_code=400, detail="图标域名必须是公开域名")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    raise HTTPException(status_code=400, detail="图标域名不能直接使用 IP 地址")


def normalize_turnstile_value(value: str | None) -> str:
    return str(value or "").strip()[:512]


def build_turnstile_client_config(settings: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    source = settings or load_site_settings()
    site_key = normalize_turnstile_value(source.get("turnstile_site_key"))
    secret_key = normalize_turnstile_value(source.get("turnstile_secret_key"))
    configured = bool(site_key) and bool(secret_key)
    return {
        "enabled": configured,
        "site_key": site_key if configured else "",
        "admin_login_enabled": configured and bool(source.get("turnstile_enabled_for_admin_login", False)),
        "public_access_enabled": configured and bool(source.get("turnstile_enabled_for_public_access", False)),
    }


def build_public_turnstile_client_config(settings: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    source = settings or load_site_settings()
    share_domain_enabled = bool(source.get("share_domain_enabled")) and bool(source.get("share_domain"))
    share_site_key = normalize_turnstile_value(source.get("share_domain_turnstile_site_key"))
    share_secret_key = normalize_turnstile_value(source.get("share_domain_turnstile_secret_key"))
    share_configured = bool(share_site_key) and bool(share_secret_key)
    share_independent_enabled = share_domain_enabled and bool(source.get("share_domain_turnstile_enabled", False))
    share_independent_active = share_independent_enabled and share_configured

    if share_independent_active:
        return {
            "enabled": True,
            "site_key": share_site_key,
            "admin_login_enabled": False,
            "public_access_enabled": True,
            "mode": "share_domain_independent",
        }

    fallback = build_turnstile_client_config(source)
    return {
        **fallback,
        "mode": "shared_default",
    }


def resolve_turnstile_runtime_config(request: Request, audience: str, settings: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    source = settings or load_site_settings()
    if audience == "admin_login":
        config = build_turnstile_client_config(source)
        return {
            "enabled": bool(config.get("admin_login_enabled")),
            "secret_key": normalize_turnstile_value(source.get("turnstile_secret_key")),
            "site_key": normalize_turnstile_value(source.get("turnstile_site_key")),
            "mode": "admin_default",
        }

    public_config = build_public_turnstile_client_config(source)
    if public_config.get("mode") == "share_domain_independent":
        return {
            "enabled": bool(public_config.get("public_access_enabled")),
            "secret_key": normalize_turnstile_value(source.get("share_domain_turnstile_secret_key")),
            "site_key": normalize_turnstile_value(source.get("share_domain_turnstile_site_key")),
            "mode": "share_domain_independent",
        }

    return {
        "enabled": bool(public_config.get("public_access_enabled")),
        "secret_key": normalize_turnstile_value(source.get("turnstile_secret_key")),
        "site_key": normalize_turnstile_value(source.get("turnstile_site_key")),
        "mode": "shared_default",
    }


def load_site_settings() -> dict[str, Any]:
    with auth_lock:
        data = _read_json_file(SITE_SETTINGS_FILE, get_default_site_settings())
        defaults = get_default_site_settings()
        normalized = {
            "home_title": str(data.get("home_title") or defaults["home_title"]).strip()[:80] or defaults["home_title"],
            "home_intro": str(data.get("home_intro") or defaults["home_intro"]).strip()[:1200] or defaults["home_intro"],
            "share_domain_enabled": bool(data.get("share_domain_enabled", False)),
            "share_domain": "",
            "share_domain_turnstile_enabled": bool(data.get("share_domain_turnstile_enabled", False)),
            "share_domain_turnstile_site_key": normalize_turnstile_value(data.get("share_domain_turnstile_site_key")),
            "share_domain_turnstile_secret_key": normalize_turnstile_value(data.get("share_domain_turnstile_secret_key")),
            "turnstile_site_key": normalize_turnstile_value(data.get("turnstile_site_key")),
            "turnstile_secret_key": normalize_turnstile_value(data.get("turnstile_secret_key")),
            "turnstile_enabled_for_admin_login": bool(data.get("turnstile_enabled_for_admin_login", False)),
            "turnstile_enabled_for_public_access": bool(data.get("turnstile_enabled_for_public_access", False)),
            "all_email_sqlite_auto_sync_enabled": bool(data.get(
                "all_email_sqlite_auto_sync_enabled",
                defaults["all_email_sqlite_auto_sync_enabled"],
            )),
            "all_email_sqlite_sync_concurrency": normalize_int_setting(
                data.get("all_email_sqlite_sync_concurrency"),
                defaults["all_email_sqlite_sync_concurrency"],
                1,
                50,
            ),
            "all_email_sqlite_auto_sync_interval_minutes": normalize_int_setting(
                data.get("all_email_sqlite_auto_sync_interval_minutes"),
                defaults["all_email_sqlite_auto_sync_interval_minutes"],
                1,
                1440,
            ),
            "all_email_sqlite_retention_days": normalize_int_setting(
                data.get("all_email_sqlite_retention_days"),
                defaults["all_email_sqlite_retention_days"],
                1,
                3650,
            ),
            "network_proxy_enabled": bool(data.get("network_proxy_enabled", False)),
            "network_proxy_url": str(data.get("network_proxy_url") or "").strip()[:512],
            "proxy_fallback_enabled": bool(data.get(
                "proxy_fallback_enabled",
                defaults["proxy_fallback_enabled"],
            )),
            "proxy_fallback_threshold": normalize_int_setting(
                data.get("proxy_fallback_threshold"),
                defaults["proxy_fallback_threshold"],
                1,
                MAX_PROXY_FALLBACK_THRESHOLD,
            ),
            "keepalive_enabled": bool(data.get("keepalive_enabled", defaults["keepalive_enabled"])),
            "keepalive_interval_hours": normalize_int_setting(
                data.get("keepalive_interval_hours"),
                defaults["keepalive_interval_hours"],
                1,
                168,
            ),
            "updated_at": data.get("updated_at"),
        }

        try:
            normalized["admin_login_path"] = normalize_admin_login_path(data.get("admin_login_path"))
        except HTTPException:
            normalized["admin_login_path"] = defaults["admin_login_path"]

        try:
            normalized["share_domain"] = normalize_hostname(data.get("share_domain"))
        except HTTPException:
            normalized["share_domain"] = ""

        if not normalized["share_domain"]:
            normalized["share_domain_enabled"] = False
            normalized["share_domain_turnstile_enabled"] = False
        if not normalized["share_domain_turnstile_site_key"] or not normalized["share_domain_turnstile_secret_key"]:
            normalized["share_domain_turnstile_enabled"] = False
        if not normalized["turnstile_site_key"] or not normalized["turnstile_secret_key"]:
            normalized["turnstile_enabled_for_admin_login"] = False
            normalized["turnstile_enabled_for_public_access"] = False
        if normalized["share_domain_turnstile_enabled"]:
            normalized["turnstile_enabled_for_public_access"] = False

        return normalized


def save_site_settings(settings: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "home_title": str(settings.get("home_title") or DEFAULT_HOME_TITLE).strip()[:80] or DEFAULT_HOME_TITLE,
        "home_intro": str(settings.get("home_intro") or DEFAULT_HOME_INTRO).strip()[:1200] or DEFAULT_HOME_INTRO,
        "admin_login_path": normalize_admin_login_path(settings.get("admin_login_path")),
        "share_domain_enabled": bool(settings.get("share_domain_enabled", False)),
        "share_domain": normalize_hostname(settings.get("share_domain")),
        "share_domain_turnstile_enabled": bool(settings.get("share_domain_turnstile_enabled", False)),
        "share_domain_turnstile_site_key": normalize_turnstile_value(settings.get("share_domain_turnstile_site_key")),
        "share_domain_turnstile_secret_key": normalize_turnstile_value(settings.get("share_domain_turnstile_secret_key")),
        "turnstile_site_key": normalize_turnstile_value(settings.get("turnstile_site_key")),
        "turnstile_secret_key": normalize_turnstile_value(settings.get("turnstile_secret_key")),
        "turnstile_enabled_for_admin_login": bool(settings.get("turnstile_enabled_for_admin_login", False)),
        "turnstile_enabled_for_public_access": bool(settings.get("turnstile_enabled_for_public_access", False)),
        "all_email_sqlite_auto_sync_enabled": bool(settings.get("all_email_sqlite_auto_sync_enabled", True)),
        "all_email_sqlite_sync_concurrency": normalize_int_setting(
            settings.get("all_email_sqlite_sync_concurrency"),
            5,
            1,
            50,
        ),
        "all_email_sqlite_auto_sync_interval_minutes": normalize_int_setting(
            settings.get("all_email_sqlite_auto_sync_interval_minutes"),
            ALL_EMAIL_SQLITE_AUTO_SYNC_DEFAULT_INTERVAL_MINUTES,
            1,
            1440,
        ),
        "all_email_sqlite_retention_days": normalize_int_setting(
            settings.get("all_email_sqlite_retention_days"),
            ALL_EMAIL_SQLITE_RETENTION_DEFAULT_DAYS,
            1,
            3650,
        ),
        # 出站网络代理：enabled 为总开关，关闭时即使配置了地址也不生效
        "network_proxy_enabled": bool(settings.get("network_proxy_enabled", False)),
        "network_proxy_url": str(settings.get("network_proxy_url") or "").strip()[:512],
        "proxy_fallback_enabled": bool(settings.get("proxy_fallback_enabled", True)),
        "proxy_fallback_threshold": normalize_int_setting(
            settings.get("proxy_fallback_threshold"),
            DEFAULT_PROXY_FALLBACK_THRESHOLD,
            1,
            MAX_PROXY_FALLBACK_THRESHOLD,
        ),
        "keepalive_enabled": bool(settings.get("keepalive_enabled", KEEPALIVE_DEFAULT_ENABLED)),
        "keepalive_interval_hours": normalize_int_setting(
            settings.get("keepalive_interval_hours"),
            KEEPALIVE_DEFAULT_INTERVAL_HOURS,
            1,
            168,
        ),
        "updated_at": datetime.utcnow().isoformat(),
    }
    if not payload["share_domain"]:
        payload["share_domain_enabled"] = False
        payload["share_domain_turnstile_enabled"] = False
    if not payload["share_domain_turnstile_site_key"] or not payload["share_domain_turnstile_secret_key"]:
        payload["share_domain_turnstile_enabled"] = False
    if not payload["turnstile_site_key"] or not payload["turnstile_secret_key"]:
        payload["turnstile_enabled_for_admin_login"] = False
        payload["turnstile_enabled_for_public_access"] = False
    if payload["share_domain_turnstile_enabled"]:
        payload["turnstile_enabled_for_public_access"] = False

    with auth_lock:
        _write_json_file(SITE_SETTINGS_FILE, payload)
    # 保活周期修改后立即唤醒调度器重新计算，无需重启服务。
    keepalive_wakeup_event.set()
    return payload


# 读取出站代理配置：enabled 开关关闭或地址为空时返回空字符串（表示直连）
def get_network_proxy_url(settings: Optional[dict[str, Any]] = None) -> str:
    source = settings if isinstance(settings, dict) and "network_proxy_url" in settings else load_site_settings()
    if not source.get("network_proxy_enabled"):
        return ""
    return str(source.get("network_proxy_url") or "").strip()


def get_proxy_fallback_settings(settings: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """读取代理失败回退配置；旧设置文件自动获得默认值。"""
    source = settings if isinstance(settings, dict) and "proxy_fallback_threshold" in settings else load_site_settings()
    return {
        "enabled": bool(source.get("proxy_fallback_enabled", True)),
        "threshold": normalize_int_setting(
            source.get("proxy_fallback_threshold"),
            DEFAULT_PROXY_FALLBACK_THRESHOLD,
            1,
            MAX_PROXY_FALLBACK_THRESHOLD,
        ),
    }


def get_keepalive_settings(settings: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """读取账号 Token 保活配置。"""
    source = settings if isinstance(settings, dict) and "keepalive_interval_hours" in settings else load_site_settings()
    return {
        "enabled": bool(source.get("keepalive_enabled", KEEPALIVE_DEFAULT_ENABLED)),
        "interval_hours": normalize_int_setting(
            source.get("keepalive_interval_hours"),
            KEEPALIVE_DEFAULT_INTERVAL_HOURS,
            1,
            168,
        ),
    }


def get_effective_proxy_country(entry: dict[str, Any]) -> tuple[str, str]:
    """代理手动指定国家优先，否则使用最近一次探测结果。"""
    override = str(entry.get("country_override") or "").strip().upper()
    if override:
        country_code = override if len(override) == 2 else str(entry.get("country_code") or "").strip().upper()
        return str(entry.get("country") or "").strip() or override, country_code
    return (
        str(entry.get("country") or "").strip(),
        str(entry.get("country_code") or "").strip().upper(),
    )


def build_proxy_usage_map(accounts_data: dict[str, Any] | None = None) -> dict[str, list[str]]:
    """实时构建代理到邮箱列表的反查关系，避免缓存造成归属错误。"""
    source = accounts_data if isinstance(accounts_data, dict) else load_accounts_data()
    usage: dict[str, list[str]] = {}
    for email_id, account_data in source.items():
        if not isinstance(account_data, dict):
            continue
        proxy_url = str(account_data.get("proxy_url") or "").strip()
        if proxy_url:
            usage.setdefault(proxy_url, []).append(str(email_id))
    for emails in usage.values():
        emails.sort()
    return usage


def build_proxy_pool_payload() -> dict[str, Any]:
    """返回代理池页面所需的代理、设置和账号占用情况。"""
    accounts_data = load_accounts_data()
    usage = build_proxy_usage_map(accounts_data)
    entries: list[dict[str, Any]] = []
    for entry in proxy_pool_store.list():
        country, country_code = get_effective_proxy_country(entry)
        entries.append({
            **entry,
            "effective_country": country,
            "effective_country_code": country_code,
            "used_by": usage.get(str(entry.get("url") or ""), []),
        })

    entries.sort(key=lambda item: (
        0 if item.get("enabled") else 1,
        float(item.get("latency_ms") or 0) if item.get("latency_ms") else float("inf"),
        str(item.get("exit_ip") or ""),
        str(item.get("url") or ""),
    ))
    fallback_settings = get_proxy_fallback_settings()
    return {
        "proxies": entries,
        "count": len(entries),
        "enabled_count": sum(1 for item in entries if item.get("enabled")),
        "assigned_count": sum(1 for email_ids in usage.values() if email_ids),
        "fallback_enabled": fallback_settings["enabled"],
        "fallback_threshold": fallback_settings["threshold"],
    }


def find_same_group_proxy(
    email_id: str,
    accounts_data: dict[str, Any] | None = None,
) -> str:
    """变种邮箱必须继承同一绑定组已经保存的代理。"""
    source = accounts_data if isinstance(accounts_data, dict) else load_accounts_data()
    group_key = normalize_email_alias_key(email_id)
    for existing_email, account_data in source.items():
        if not isinstance(account_data, dict):
            continue
        existing_group = normalize_email_alias_key(account_data.get("proxy_group_key") or existing_email)
        if existing_group == group_key:
            proxy_url = str(account_data.get("proxy_url") or "").strip()
            if proxy_url:
                return proxy_url
    return ""


def _group_usage(accounts_data: dict[str, Any]) -> tuple[set[str], set[str], dict[str, str]]:
    """汇总当前每个邮箱组独占的代理 URL 与出口 IP。"""
    proxy_by_group: dict[str, str] = {}
    for email_id, account_data in accounts_data.items():
        if not isinstance(account_data, dict):
            continue
        proxy_url = str(account_data.get("proxy_url") or "").strip()
        if not proxy_url:
            continue
        group = normalize_email_alias_key(account_data.get("proxy_group_key") or email_id)
        proxy_by_group[group] = proxy_url

    used_urls: set[str] = set(proxy_by_group.values())
    used_ips: set[str] = set()
    for proxy_url in used_urls:
        entry = proxy_pool_store.get_by_url(proxy_url)
        exit_ip = str((entry or {}).get("exit_ip") or "").strip()
        if exit_ip:
            used_ips.add(exit_ip)
    return used_urls, used_ips, proxy_by_group


def get_active_proxy_reservations(exclude_email: str = "") -> list[dict[str, Any]]:
    """返回未过期的代理预留，供唯一性检查与分配共同使用。"""
    now = time.time()
    target_email = str(exclude_email or "").strip().lower()
    with account_proxy_lock:
        for email_id, reservation in list(proxy_binding_reservations.items()):
            if float(reservation.get("expires_at") or 0) <= now:
                proxy_binding_reservations.pop(email_id, None)
        return [
            dict(reservation)
            for email_id, reservation in proxy_binding_reservations.items()
            if email_id.lower() != target_email
        ]


def reserve_proxy_binding(email_id: str, proxy_url: str) -> str:
    """在校验网络前预留代理 URL 和出口 IP，防止并发请求拿到同一出口。"""
    normalized = normalize_proxy_url(proxy_url)
    with account_proxy_lock:
        ensure_proxy_binding_is_unique(email_id, normalized)
        entry = proxy_pool_store.get_by_url(normalized) or {}
        reservation_token = secrets.token_urlsafe(16)
        proxy_binding_reservations[str(email_id).strip().lower()] = {
            "email_id": str(email_id),
            "group_key": normalize_email_alias_key(email_id),
            "url": normalized,
            "exit_ip": str(entry.get("exit_ip") or "").strip(),
            "token": reservation_token,
            "expires_at": time.time() + PROXY_BINDING_RESERVATION_SECONDS,
        }
        return reservation_token


def release_proxy_binding(email_id: str, reservation_token: str) -> None:
    """释放注册期间预留的代理绑定。"""
    if not reservation_token:
        return
    normalized_email = str(email_id or "").strip().lower()
    with account_proxy_lock:
        reservation = proxy_binding_reservations.get(normalized_email)
        if reservation and reservation.get("token") == reservation_token:
            proxy_binding_reservations.pop(normalized_email, None)


def ensure_proxy_binding_is_unique(
    email_id: str,
    proxy_url: str,
    accounts_data: dict[str, Any] | None = None,
) -> None:
    """同一绑定组可共享代理，不同邮箱组不得共享代理 URL 或出口 IP。"""
    normalized = normalize_proxy_url(proxy_url)
    source = accounts_data if isinstance(accounts_data, dict) else load_accounts_data()
    target_group = normalize_email_alias_key(email_id)
    entry = proxy_pool_store.get_by_url(normalized) or {}
    target_ip = str(entry.get("exit_ip") or "").strip()

    for reservation in get_active_proxy_reservations(exclude_email=email_id):
        if reservation.get("group_key") == target_group:
            if str(reservation.get("url") or "") != normalized:
                raise HTTPException(status_code=409, detail="同一邮箱的变种邮箱必须使用同一个代理")
            continue
        if str(reservation.get("url") or "") == normalized:
            raise HTTPException(status_code=409, detail="该代理正在被其他邮箱注册预留")
        reserved_ip = str(reservation.get("exit_ip") or "").strip()
        if target_ip and reserved_ip and target_ip == reserved_ip:
            raise HTTPException(status_code=409, detail=f"该出口 IP {target_ip} 正在被其他邮箱注册预留")

    for existing_email, account_data in source.items():
        if not isinstance(account_data, dict):
            continue
        existing_proxy = str(account_data.get("proxy_url") or "").strip()
        if not existing_proxy:
            continue
        existing_group = normalize_email_alias_key(account_data.get("proxy_group_key") or existing_email)
        if existing_group == target_group:
            if str(existing_email).strip().lower() == str(email_id).strip().lower():
                continue
            if normalize_proxy_url(existing_proxy) != normalized:
                raise HTTPException(
                    status_code=409,
                    detail="同一邮箱的变种邮箱必须使用同一个代理",
                )
            continue
        if normalize_proxy_url(existing_proxy) == normalized:
            raise HTTPException(status_code=409, detail=f"该代理已被 {existing_email} 的邮箱组占用")
        existing_entry = proxy_pool_store.get_by_url(existing_proxy) or {}
        target_ips = {
            str(entry.get(field) or "").strip()
            for field in ("exit_ip", "previous_exit_ip")
            if str(entry.get(field) or "").strip()
        }
        existing_ips = {
            str(existing_entry.get(field) or "").strip()
            for field in ("exit_ip", "previous_exit_ip")
            if str(existing_entry.get(field) or "").strip()
        }
        duplicate_ip = next(iter(target_ips & existing_ips), "")
        if duplicate_ip:
            raise HTTPException(status_code=409, detail=f"该出口 IP {duplicate_ip} 已被 {existing_email} 的邮箱组占用")


def select_available_proxy(
    email_id: str,
    accounts_data: dict[str, Any] | None = None,
    exclude_url: str = "",
    country_code: str = "",
) -> dict[str, Any] | None:
    """按延迟、出口 IP 排序选择唯一代理，同国家回退可附加国家约束。"""
    source = accounts_data if isinstance(accounts_data, dict) else load_accounts_data()
    target_group = normalize_email_alias_key(email_id)
    used_urls: set[str] = set()
    used_ips: set[str] = set()
    for existing_email, account_data in source.items():
        if not isinstance(account_data, dict) or not account_data.get("proxy_url"):
            continue
        existing_group = normalize_email_alias_key(account_data.get("proxy_group_key") or existing_email)
        if existing_group == target_group:
            continue
        used_url = str(account_data.get("proxy_url") or "").strip()
        used_urls.add(used_url)
        used_entry = proxy_pool_store.get_by_url(used_url) or {}
        for ip_field in ("exit_ip", "previous_exit_ip"):
            used_ip = str(used_entry.get(ip_field) or "").strip()
            if used_ip:
                used_ips.add(used_ip)
    for reservation in get_active_proxy_reservations(exclude_email=email_id):
        if reservation.get("group_key") == target_group:
            continue
        reserved_url = str(reservation.get("url") or "").strip()
        if reserved_url:
            used_urls.add(reserved_url)
        reserved_ip = str(reservation.get("exit_ip") or "").strip()
        if reserved_ip:
            used_ips.add(reserved_ip)
    fallback_threshold = get_proxy_fallback_settings()["threshold"]
    normalized_exclude = normalize_proxy_url(exclude_url) if exclude_url else ""
    candidates: list[dict[str, Any]] = []

    for entry in proxy_pool_store.list():
        if not entry.get("enabled"):
            continue
        if int(entry.get("failure_count") or 0) >= fallback_threshold:
            continue
        url = str(entry.get("url") or "")
        if url == normalized_exclude or url in used_urls:
            continue
        exit_ip = str(entry.get("exit_ip") or "").strip()
        if not exit_ip or exit_ip in used_ips:
            continue
        _country, effective_code = get_effective_proxy_country(entry)
        if country_code and effective_code != country_code.upper():
            continue
        candidates.append(entry)

    candidates.sort(key=lambda item: (
        float(item.get("latency_ms") or 0) if item.get("latency_ms") else float("inf"),
        str(item.get("exit_ip") or ""),
        str(item.get("url") or ""),
    ))
    return dict(candidates[0]) if candidates else None


async def resolve_ip_country(exit_ip: str) -> tuple[str, str]:
    """通过公共 GeoIP 服务查询出口国家；查询失败只影响展示，不伪造结果。"""
    if not exit_ip:
        return "", ""
    endpoints = [
        (f"https://ipwho.is/{quote(exit_ip, safe='')}", "country", "country_code"),
        (f"https://ipapi.co/{quote(exit_ip, safe='')}/json/", "country_name", "country_code"),
    ]
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
        for url, country_field, code_field in endpoints:
            try:
                response = await client.get(url)
                response.raise_for_status()
                payload = response.json()
                if payload.get("success") is False:
                    continue
                country = str(payload.get(country_field) or "").strip()
                country_code = str(payload.get(code_field) or "").strip().upper()
                if country or country_code:
                    return country, country_code
            except (httpx.HTTPError, ValueError):
                continue
    return "", ""


async def probe_proxy_url(proxy_url: str) -> dict[str, Any]:
    """经代理获取出口 IP、国家与回显请求延迟。"""
    normalized = normalize_proxy_url(proxy_url)
    echo_endpoints = [
        ("https://api.ipify.org?format=json", "ip"),
        ("https://ip9.com.cn/get", "nested_ip"),
    ]
    exit_ip = ""
    latency_ms = 0
    last_error = ""
    try:
        async with httpx.AsyncClient(timeout=PROXY_PROBE_TIMEOUT_SECONDS, proxies=to_httpx_proxy_url(normalized)) as client:
            for endpoint, parser_kind in echo_endpoints:
                started_at = time.perf_counter()
                try:
                    response = await client.get(endpoint)
                    response.raise_for_status()
                    payload = response.json()
                    if parser_kind == "nested_ip":
                        candidate_ip = str((payload.get("data") or {}).get("ip") or "").strip()
                    else:
                        candidate_ip = str(payload.get("ip") or "").strip()
                    if candidate_ip:
                        exit_ip = candidate_ip
                        latency_ms = int((time.perf_counter() - started_at) * 1000)
                        break
                except (httpx.HTTPError, ValueError, AttributeError) as exc:
                    last_error = str(exc)

            # 部分代理只允许微软目标，回显失败时仍用真实微软域名验证代理隧道。
            if not exit_ip:
                try:
                    response = await client.get("https://login.microsoftonline.com/")
                    if response.status_code:
                        last_error = "代理隧道可用，但出口 IP 回显服务未返回结果"
                except httpx.HTTPError as exc:
                    last_error = str(exc)
    except (httpx.HTTPError, ValueError) as exc:
        last_error = str(exc)

    country, country_code = await resolve_ip_country(exit_ip)
    return {
        "url": normalized,
        "exit_ip": exit_ip,
        "country": country,
        "country_code": country_code,
        "latency_ms": latency_ms,
        "error": "" if exit_ip else last_error,
    }


async def probe_and_store_proxy(proxy_url: str) -> dict[str, Any]:
    """探测代理并把最新观测值保存到池中。"""
    normalized = normalize_proxy_url(proxy_url)
    # 探测只更新观测字段；已有条目的备注、国家覆盖和启停状态必须保留。
    entry = proxy_pool_store.get_by_url(normalized)
    if entry is None:
        entry, _created = proxy_pool_store.upsert(normalized)
    result = await probe_proxy_url(normalized)
    updated = proxy_pool_store.record_probe(
        entry["id"],
        result["exit_ip"],
        result["country"],
        result["country_code"],
        result["latency_ms"],
        result["error"],
    ) or entry
    resolve_proxy_exit_ip_conflicts(normalized, updated)
    updated = proxy_pool_store.get(entry["id"]) or updated
    return {
        **updated,
        "ok": bool(result["exit_ip"]) and not bool(result["error"]),
    }


async def prepare_requested_account_proxy(email_id: str, requested_proxy_url: str) -> str:
    """校验手动代理、刷新观测值，并确保不会与其他邮箱组共享出口。"""
    normalized = normalize_proxy_url(requested_proxy_url)
    result = await probe_and_store_proxy(normalized)
    if not result.get("exit_ip"):
        detail = str(result.get("last_error") or result.get("error") or "无法获取代理出口 IP")
        raise HTTPException(status_code=400, detail=f"代理不可用：{detail}")
    ensure_proxy_binding_is_unique(email_id, normalized)
    return normalized


def resolve_proxy_for_account(email_id: str, requested_proxy_url: Optional[str] = None) -> str:
    """选择账号级代理；已有变种邮箱优先复用原绑定。"""
    existing_proxy = find_same_group_proxy(email_id)
    if requested_proxy_url:
        normalized = normalize_proxy_url(requested_proxy_url)
        if existing_proxy and normalize_proxy_url(existing_proxy) != normalized:
            raise HTTPException(status_code=409, detail="同一邮箱的变种邮箱必须使用同一个代理")
        return normalized
    if existing_proxy:
        return normalize_proxy_url(existing_proxy)

    selected = select_available_proxy(email_id)
    if not selected:
        raise HTTPException(
            status_code=400,
            detail="代理池中没有可分配的唯一出口代理，请先添加并刷新代理，或至少保证一个可用出口",
        )
    return str(selected["url"])


def assign_missing_account_proxies() -> dict[str, Any]:
    """为历史账户补齐账号级代理，代理不足时保留未绑定状态并阻止直连。"""
    assigned: dict[str, str] = {}
    skipped: list[str] = []
    with account_data_mutation():
        accounts_data = load_accounts_data()
        changed = False
        for email_id in sorted(str(item) for item in accounts_data):
            account_data = accounts_data.get(email_id)
            if not isinstance(account_data, dict):
                continue
            current_proxy = str(account_data.get("proxy_url") or "").strip()
            if current_proxy:
                continue
            group_proxy = find_same_group_proxy(email_id, accounts_data)
            if group_proxy:
                proxy_url = group_proxy
            else:
                selected = select_available_proxy(email_id, accounts_data)
                if not selected:
                    skipped.append(email_id)
                    continue
                proxy_url = str(selected.get("url") or "")
            if not proxy_url:
                skipped.append(email_id)
                continue
            account_data["proxy_url"] = proxy_url
            account_data["proxy_group_key"] = normalize_email_alias_key(
                account_data.get("proxy_group_key") or email_id
            )
            account_data["proxy_assigned_at"] = datetime.utcnow().isoformat()
            accounts_data[email_id] = account_data
            assigned[email_id] = proxy_url
            changed = True
        if changed:
            save_accounts_data(accounts_data)
            clear_all_email_query_cache()
    if assigned:
        logger.info("已为 %s 个历史账户补齐账号级代理", len(assigned))
    if skipped:
        logger.warning("%s 个历史账户暂时没有唯一可用代理，已保持未绑定并阻止直连", len(skipped))
    return {
        "assigned": assigned,
        "assigned_count": len(assigned),
        "skipped": skipped,
        "skipped_count": len(skipped),
    }


def resolve_proxy_exit_ip_conflicts(proxy_url: str, entry: dict[str, Any]) -> list[dict[str, str]]:
    """探测到出口变化后，若与其它邮箱组冲突，立即把受影响组迁到同国家唯一代理。"""
    current_exit_ip = str(entry.get("exit_ip") or "").strip()
    if not current_exit_ip:
        return []
    _country, country_code = get_effective_proxy_country(entry)
    reassigned: list[dict[str, str]] = []

    with account_data_mutation():
        accounts_data = load_accounts_data()
        groups_bound_to_proxy = {
            normalize_email_alias_key(account_data.get("proxy_group_key") or member_email)
            for member_email, account_data in accounts_data.items()
            if isinstance(account_data, dict)
            and str(account_data.get("proxy_url") or "").strip() == proxy_url
        }
        if not groups_bound_to_proxy:
            return []

        changed = False
        for target_group in groups_bound_to_proxy:
            conflicting_email = ""
            for other_email, other_data in accounts_data.items():
                if not isinstance(other_data, dict):
                    continue
                other_group = normalize_email_alias_key(other_data.get("proxy_group_key") or other_email)
                if other_group == target_group or not other_data.get("proxy_url"):
                    continue
                other_url = str(other_data.get("proxy_url") or "").strip()
                other_entry = proxy_pool_store.get_by_url(other_url) or {}
                other_ips = {
                    str(other_entry.get(field) or "").strip()
                    for field in ("exit_ip", "previous_exit_ip")
                    if str(other_entry.get(field) or "").strip()
                }
                if current_exit_ip in other_ips:
                    conflicting_email = str(other_email)
                    break
            if not conflicting_email:
                continue

            members = [
                str(member_email)
                for member_email, member_data in accounts_data.items()
                if isinstance(member_data, dict)
                and normalize_email_alias_key(member_data.get("proxy_group_key") or member_email) == target_group
            ]
            representative = members[0] if members else ""
            if not representative or not country_code:
                continue
            fallback_entry = select_available_proxy(
                representative,
                accounts_data,
                exclude_url=proxy_url,
                country_code=country_code,
            )
            if not fallback_entry:
                logger.warning("代理 %s 的出口 %s 与 %s 冲突，但邮箱组 %s 暂无同国家代理可迁移", proxy_url, current_exit_ip, conflicting_email, target_group)
                continue

            fallback_url = str(fallback_entry.get("url") or "")
            fallback_at = datetime.utcnow().isoformat()
            for member_email in members:
                member_data = accounts_data.get(member_email)
                if not isinstance(member_data, dict):
                    continue
                member_data["proxy_url"] = fallback_url
                member_data["proxy_group_key"] = target_group
                member_data["proxy_fallback_from"] = proxy_url
                member_data["proxy_fallback_at"] = fallback_at
                member_data["proxy_conflict_with"] = conflicting_email
                accounts_data[member_email] = member_data
            reassigned.append({
                "group_key": target_group,
                "from_proxy": proxy_url,
                "to_proxy": fallback_url,
                "conflict_with": conflicting_email,
            })
            changed = True

        if changed:
            save_accounts_data(accounts_data)

    for item in reassigned:
        for member_email, member_data in load_accounts_data().items():
            if normalize_email_alias_key(member_data.get("proxy_group_key") or member_email) == item["group_key"]:
                clear_email_cache(str(member_email))
                imap_pool.close_all_connections(str(member_email))
    return reassigned


def handle_account_proxy_failure_sync(email_id: str, proxy_url: str, error: str = "") -> str:
    """记录失败，达到阈值后只回退到同国家且未被占用的代理。"""
    try:
        failed_entry = proxy_pool_store.record_failure(proxy_url, error)
    except ProxyValidationError:
        return ""
    if not failed_entry:
        return ""

    fallback_settings = get_proxy_fallback_settings()
    if not fallback_settings["enabled"]:
        return ""
    if int(failed_entry.get("failure_count") or 0) < fallback_settings["threshold"]:
        return ""

    normalized_failed = normalize_proxy_url(proxy_url)
    _country, country_code = get_effective_proxy_country(failed_entry)
    if not country_code:
        logger.warning("代理 %s 缺少可信国家码，已停止同国家回退以避免跨地区切换", proxy_url)
        return ""

    target_group = normalize_email_alias_key(email_id)
    group_members: list[str] = []
    fallback_url = ""
    with account_data_mutation():
        accounts_data = load_accounts_data()
        account_data = accounts_data.get(email_id)
        if not isinstance(account_data, dict):
            return ""
        current_proxy = str(account_data.get("proxy_url") or "").strip()
        if current_proxy and normalize_proxy_url(current_proxy) != normalized_failed:
            return current_proxy

        group_members = [
            str(member_email)
            for member_email, member_data in accounts_data.items()
            if isinstance(member_data, dict)
            and normalize_email_alias_key(member_data.get("proxy_group_key") or member_email) == target_group
        ]
        fallback_entry = select_available_proxy(
            email_id,
            accounts_data,
            exclude_url=normalized_failed,
            country_code=country_code,
        )
        if not fallback_entry:
            logger.warning("代理 %s 达到失败阈值，但 %s 暂无同国家唯一代理可回退", proxy_url, email_id)
            return ""

        fallback_url = str(fallback_entry["url"])
        fallback_at = datetime.utcnow().isoformat()
        for member_email in group_members:
            member_data = accounts_data.get(member_email)
            if not isinstance(member_data, dict):
                continue
            member_data["proxy_url"] = fallback_url
            member_data["proxy_group_key"] = target_group
            member_data["proxy_fallback_from"] = normalized_failed
            member_data["proxy_fallback_at"] = fallback_at
            accounts_data[member_email] = member_data
        save_accounts_data(accounts_data)

    for member_email in group_members:
        clear_email_cache(member_email)
        imap_pool.close_all_connections(member_email)
    logger.warning(
        "邮箱组 %s 的代理连续失败 %s 次，已将 %s 个变体从 %s 回退到 %s",
        target_group,
        failed_entry.get("failure_count"),
        len(group_members),
        proxy_url,
        fallback_url,
    )
    return fallback_url


async def handle_account_proxy_failure(email_id: str, proxy_url: str, error: str = "") -> str:
    """异步请求链路使用的代理失败处理入口。"""
    return await asyncio.to_thread(handle_account_proxy_failure_sync, email_id, proxy_url, error)


async def add_proxy_pool_items(text: str) -> dict[str, Any]:
    """批量解析代理文本并并发探测，单条失败不终止整批。"""
    pending_urls: list[str] = []
    skipped: list[str] = []
    failed: list[dict[str, str]] = []
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split("----")]
        try:
            normalized = normalize_proxy_url(parts[0])
            existing = proxy_pool_store.get_by_url(normalized)
            if existing:
                skipped.append(normalized)
                continue
            proxy_pool_store.upsert(
                normalized,
                parts[1] if len(parts) > 1 else "",
                parts[2] if len(parts) > 2 else "",
            )
        except ProxyValidationError as exc:
            failed.append({"value": parts[0], "error": str(exc)})
            continue
        pending_urls.append(normalized)

    semaphore = asyncio.Semaphore(4)

    async def probe_one(url: str) -> dict[str, Any]:
        async with semaphore:
            return await probe_and_store_proxy(url)

    probes = await asyncio.gather(*(probe_one(url) for url in pending_urls), return_exceptions=True)
    added: list[dict[str, Any]] = []
    for url, result in zip(pending_urls, probes):
        if isinstance(result, Exception):
            failed.append({"value": url, "error": str(result)})
        else:
            added.append(result)
    return {
        "added": added,
        "skipped": skipped,
        "failed": failed,
        "message": f"新增 {len(added)} 个，跳过 {len(skipped)} 个，失败 {len(failed)} 个",
    }


def require_account_proxy(credentials: AccountCredentials) -> str:
    """账号出站请求统一从凭证读取代理，绝不回落到站点全局代理。"""
    proxy_url = str(credentials.proxy_url or "").strip()
    if not proxy_url:
        raise HTTPException(status_code=400, detail="账户未配置账号级代理，已阻止直连")
    try:
        return normalize_proxy_url(proxy_url)
    except ProxyValidationError as exc:
        raise HTTPException(status_code=400, detail=f"账户代理地址非法：{exc}") from exc


def get_admin_login_path(settings: Optional[dict[str, Any]] = None) -> str:
    source = settings or load_site_settings()
    return normalize_admin_login_path(source.get("admin_login_path"))


def hash_password(password: str, salt_hex: str | None = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or "$" not in stored:
        return False
    salt_hex, expected = stored.split("$", 1)
    actual = hash_password(password, salt_hex).split("$", 1)[1]
    return hmac.compare_digest(actual, expected)


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def normalize_utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def parse_stored_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return normalize_utc_datetime(parsed) if parsed.tzinfo else parsed


def get_request_ip(request: Request) -> str:
    forwarded_for = request.headers.get("X-Forwarded-For", "") if TRUST_PROXY_HEADERS else ""
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return ""


def get_request_host(request: Request) -> str:
    forwarded_host = request.headers.get("X-Forwarded-Host", "") if TRUST_PROXY_HEADERS else ""
    if forwarded_host:
        return forwarded_host.split(",")[0].strip().lower()
    host = request.headers.get("host", "")
    if host:
        return host.strip().lower()
    return request.url.netloc.strip().lower()


def hosts_match(request_host: str, configured_host: str) -> bool:
    request_host = (request_host or "").strip().lower()
    configured_host = (configured_host or "").strip().lower()
    if not request_host or not configured_host:
        return False
    if ":" in configured_host:
        return request_host == configured_host
    return request_host.split(":", 1)[0] == configured_host


def is_share_domain_allowed_path(path: str) -> bool:
    if path in {"/", "/api/public/site-info", "/favicon.ico"}:
        return True
    return any(
        path == prefix or path.startswith(prefix + "/")
        for prefix in ("/open", "/api/open", "/static", "/icons")
    )


def get_request_origin(request: Request) -> str:
    forwarded_proto = request.headers.get("X-Forwarded-Proto", "") if TRUST_PROXY_HEADERS else ""
    scheme = request.url.scheme
    if forwarded_proto:
        scheme = forwarded_proto.split(",")[0].strip().lower() or scheme
    return f"{scheme}://{get_request_host(request)}"


def normalize_origin_value(value: str | None) -> str:
    if not value:
        return ""
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return ""
    scheme = (parsed.scheme or "").strip().lower()
    netloc = (parsed.netloc or "").strip().lower()
    if scheme not in {"http", "https"} or not netloc:
        return ""
    return f"{scheme}://{netloc}"


def get_browser_supplied_origin(request: Request) -> tuple[bool, str]:
    raw_origin = (request.headers.get("Origin") or "").strip()
    if raw_origin:
        if raw_origin.lower() == "null":
            return True, "null"
        return True, normalize_origin_value(raw_origin)

    raw_referer = (request.headers.get("Referer") or "").strip()
    if raw_referer:
        return True, normalize_origin_value(raw_referer)

    return False, ""


def validate_browser_origin(request: Request) -> JSONResponse | None:
    if extract_api_key_from_request(request):
        return None
    has_browser_origin, supplied_origin = get_browser_supplied_origin(request)
    if not has_browser_origin:
        return None
    if supplied_origin == get_request_origin(request).lower():
        return None
    return JSONResponse({"detail": "Cross-site browser requests are not allowed."}, status_code=403)


async def enforce_turnstile(request: Request, token: str | None, audience: str) -> None:
    site_settings = load_site_settings()
    runtime_config = resolve_turnstile_runtime_config(request, audience, site_settings)
    if not runtime_config.get("enabled"):
        return

    token_value = str(token or "").strip()
    if not token_value:
        raise HTTPException(status_code=400, detail="请先完成 Cloudflare Turnstile 验证")

    payload = {
        "secret": runtime_config.get("secret_key", ""),
        "response": token_value,
    }
    remote_ip = get_request_ip(request)
    if remote_ip:
        payload["remoteip"] = remote_ip

    try:
        # 出站请求统一走站点设置中配置的代理（未配置则直连）
        async with httpx.AsyncClient(timeout=10.0, proxies=to_httpx_proxy_url(get_network_proxy_url()) if get_network_proxy_url() else None) as client:
            response = await client.post(TURNSTILE_VERIFY_URL, data=payload)
            response.raise_for_status()
            verification = response.json()
    except httpx.HTTPError as exc:
        logger.warning("Turnstile verification request failed for %s: %s", audience, exc)
        raise HTTPException(status_code=502, detail="Cloudflare Turnstile 验证服务暂时不可用，请稍后重试")

    if not verification.get("success"):
        logger.info(
            "Turnstile verification rejected for %s: %s",
            audience,
            verification.get("error-codes") or [],
        )
        raise HTTPException(status_code=400, detail="Cloudflare Turnstile 验证失败，请刷新后重试")


def request_uses_https(request: Request | None) -> bool:
    if request is None:
        return False
    forwarded_proto = request.headers.get("X-Forwarded-Proto", "") if TRUST_PROXY_HEADERS else ""
    if forwarded_proto:
        return forwarded_proto.split(",")[0].strip().lower() == "https"
    return request.url.scheme == "https"


def get_request_public_base_url(request: Request) -> str:
    site_settings = load_site_settings()
    share_domain = site_settings.get("share_domain", "")
    if site_settings.get("share_domain_enabled") and share_domain:
        forwarded_proto = request.headers.get("X-Forwarded-Proto", "") if TRUST_PROXY_HEADERS else ""
        scheme = request.url.scheme
        if forwarded_proto:
            scheme = forwarded_proto.split(",")[0].strip().lower() or scheme
        return f"{scheme}://{share_domain}"

    forwarded_proto = request.headers.get("X-Forwarded-Proto", "") if TRUST_PROXY_HEADERS else ""
    forwarded_host = request.headers.get("X-Forwarded-Host", "") if TRUST_PROXY_HEADERS else ""
    forwarded_prefix = request.headers.get("X-Forwarded-Prefix", "") if TRUST_PROXY_HEADERS else ""
    host = ""

    if forwarded_host:
        host = forwarded_host.split(",")[0].strip()
    elif request.headers.get("host"):
        host = request.headers["host"].strip()
    else:
        host = request.url.netloc

    scheme = request.url.scheme
    if forwarded_proto:
        scheme = forwarded_proto.split(",")[0].strip().lower() or scheme

    prefix = ""
    if forwarded_prefix:
        prefix = "/" + forwarded_prefix.split(",")[0].strip().strip("/")
        if prefix == "/":
            prefix = ""

    return f"{scheme}://{host}{prefix}".rstrip("/")


def build_public_share_url(request: Request, email_id: str) -> str:
    base_url = get_request_public_base_url(request)
    return f"{base_url}/open/emails/{quote(email_id, safe='')}"


def get_public_share_cookie_name(email_id: str) -> str:
    email_hash = hashlib.sha256(email_id.lower().encode("utf-8")).hexdigest()[:16]
    return f"om_open_{email_hash}"


def build_public_share_record(email_id: str, meta: dict[str, Any], request: Request) -> dict[str, Any]:
    now = datetime.utcnow()
    expires_at = parse_stored_datetime(meta.get("expires_at"))
    status = "disabled"
    if bool(meta.get("enabled", False)):
        status = "expired" if expires_at and expires_at <= now else "active"

    return {
        "email_id": email_id,
        "enabled": bool(meta.get("enabled", False)),
        "status": status,
        "expires_mode": "fixed" if meta.get("expires_at") else "never",
        "expires_at": meta.get("expires_at"),
        "requires_password": bool(meta.get("password_hash")),
        "password_updated_at": meta.get("password_updated_at"),
        "updated_at": meta.get("updated_at"),
        "public_url": build_public_share_url(request, email_id),
    }


def get_public_share_meta(email_id: str) -> dict[str, Any]:
    data = load_public_shares_data()
    meta = data.get("shares", {}).get(email_id, {})
    return meta if isinstance(meta, dict) else {}


def is_public_share_active(meta: dict[str, Any]) -> bool:
    if not bool(meta.get("enabled", False)):
        return False
    expires_at = parse_stored_datetime(meta.get("expires_at"))
    return not expires_at or expires_at > datetime.utcnow()


def cleanup_expired_open_access() -> None:
    data = load_open_access_data()
    now = datetime.utcnow()
    now_ts = time.time()
    sessions = data.get("sessions", {})
    failed_attempts = data.get("failed_attempts", {})

    active_sessions = {
        token_hash: meta
        for token_hash, meta in sessions.items()
        if isinstance(meta, dict) and float(meta.get("expires_at_ts", 0)) > now_ts
    }

    active_failures = {}
    failure_window = timedelta(minutes=OPEN_ACCESS_FAILURE_WINDOW_MINUTES)
    for key, meta in failed_attempts.items():
        if not isinstance(meta, dict):
            continue
        blocked_until = parse_stored_datetime(meta.get("blocked_until"))
        last_failed_at = parse_stored_datetime(meta.get("last_failed_at"))
        if blocked_until and blocked_until > now:
            active_failures[key] = meta
            continue
        if last_failed_at and last_failed_at >= now - failure_window:
            active_failures[key] = meta

    if active_sessions != sessions or active_failures != failed_attempts:
        save_open_access_data({"sessions": active_sessions, "failed_attempts": active_failures})


def cleanup_expired_admin_login_attempts() -> None:
    data = load_admin_login_attempts_data()
    attempts = data.get("attempts", {})
    now_ts = time.time()
    failure_window_seconds = ADMIN_LOGIN_FAILURE_WINDOW_MINUTES * 60
    active_attempts = {
        attempt_key: meta
        for attempt_key, meta in attempts.items()
        if isinstance(meta, dict)
        and (
            float(meta.get("blocked_until_ts", 0) or 0) > now_ts
            or float(meta.get("last_failed_at_ts", 0) or 0) > (now_ts - failure_window_seconds)
        )
    }
    if active_attempts != attempts:
        save_admin_login_attempts_data({"attempts": active_attempts})


def get_admin_login_attempt_key(request: Request) -> str:
    return get_request_ip(request) or "unknown"


def clear_admin_login_failures(request: Request) -> None:
    data = load_admin_login_attempts_data()
    attempt_key = get_admin_login_attempt_key(request)
    if attempt_key in data.get("attempts", {}):
        del data["attempts"][attempt_key]
        save_admin_login_attempts_data(data)


def get_admin_login_block_state(request: Request) -> dict[str, Any] | None:
    cleanup_expired_admin_login_attempts()
    attempt_key = get_admin_login_attempt_key(request)
    meta = load_admin_login_attempts_data().get("attempts", {}).get(attempt_key)
    if not isinstance(meta, dict):
        return None
    if float(meta.get("blocked_until_ts", 0) or 0) <= time.time():
        return None
    return meta


def record_admin_login_failure(request: Request) -> dict[str, Any]:
    cleanup_expired_admin_login_attempts()
    data = load_admin_login_attempts_data()
    attempts = data.get("attempts", {})
    attempt_key = get_admin_login_attempt_key(request)
    now = datetime.utcnow()
    now_ts = time.time()
    failure_window_seconds = ADMIN_LOGIN_FAILURE_WINDOW_MINUTES * 60
    meta = attempts.get(attempt_key)
    meta = meta if isinstance(meta, dict) else {}

    count = int(meta.get("count", 0) or 0)
    if float(meta.get("last_failed_at_ts", 0) or 0) <= now_ts - failure_window_seconds:
        count = 0
    count += 1

    blocked_until_ts = 0.0
    blocked_until = None
    if count >= ADMIN_LOGIN_FAILURE_LIMIT:
        blocked_until_ts = now_ts + ADMIN_LOGIN_LOCKOUT_MINUTES * 60
        blocked_until = datetime.utcfromtimestamp(blocked_until_ts).isoformat()

    updated_meta = {
        "count": count,
        "ip": get_request_ip(request),
        "last_failed_at": now.isoformat(),
        "last_failed_at_ts": now_ts,
        "blocked_until": blocked_until,
        "blocked_until_ts": blocked_until_ts,
    }
    attempts[attempt_key] = updated_meta
    data["attempts"] = attempts
    save_admin_login_attempts_data(data)
    return updated_meta


def revoke_open_access_sessions(email_id: str) -> None:
    data = load_open_access_data()
    sessions = {
        token_hash: meta
        for token_hash, meta in data.get("sessions", {}).items()
        if not (isinstance(meta, dict) and meta.get("email_id") == email_id)
    }
    failed_attempts = {
        key: meta
        for key, meta in data.get("failed_attempts", {}).items()
        if not (isinstance(meta, dict) and meta.get("email_id") == email_id)
    }
    save_open_access_data({"sessions": sessions, "failed_attempts": failed_attempts})


def create_open_access_session(email_id: str, meta: dict[str, Any]) -> tuple[str, str]:
    cleanup_expired_open_access()
    now = datetime.utcnow()
    expires_at = now + timedelta(hours=OPEN_ACCESS_SESSION_TTL_HOURS)
    share_expires_at = parse_stored_datetime(meta.get("expires_at"))
    if share_expires_at and share_expires_at < expires_at:
        expires_at = share_expires_at

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    data = load_open_access_data()
    data.setdefault("sessions", {})[token_hash] = {
        "email_id": email_id,
        "created_at": now.isoformat(),
        "expires_at": expires_at.isoformat(),
        "expires_at_ts": expires_at.timestamp(),
    }
    save_open_access_data(data)
    return raw_token, expires_at.isoformat()


def get_open_access_attempt_key(email_id: str, request: Request) -> str:
    ip = get_request_ip(request) or "unknown"
    return hashlib.sha256(f"{email_id.lower()}|{ip}".encode("utf-8")).hexdigest()


def clear_open_access_failures(email_id: str, request: Request) -> None:
    data = load_open_access_data()
    attempt_key = get_open_access_attempt_key(email_id, request)
    if attempt_key in data.get("failed_attempts", {}):
        del data["failed_attempts"][attempt_key]
        save_open_access_data(data)


def get_open_access_block_state(email_id: str, request: Request) -> dict[str, Any] | None:
    cleanup_expired_open_access()
    data = load_open_access_data()
    attempt_key = get_open_access_attempt_key(email_id, request)
    meta = data.get("failed_attempts", {}).get(attempt_key)
    if not isinstance(meta, dict):
        return None
    blocked_until = parse_stored_datetime(meta.get("blocked_until"))
    if blocked_until and blocked_until > datetime.utcnow():
        return meta
    return None


def record_open_access_failure(email_id: str, request: Request) -> dict[str, Any]:
    cleanup_expired_open_access()
    now = datetime.utcnow()
    data = load_open_access_data()
    attempt_key = get_open_access_attempt_key(email_id, request)
    attempts = data.setdefault("failed_attempts", {})
    existing = attempts.get(attempt_key)
    failure_window = timedelta(minutes=OPEN_ACCESS_FAILURE_WINDOW_MINUTES)

    if not isinstance(existing, dict):
        count = 0
        first_failed_at = now
    else:
        first_failed_at = parse_stored_datetime(existing.get("first_failed_at")) or now
        if first_failed_at < now - failure_window:
            count = 0
            first_failed_at = now
        else:
            count = int(existing.get("count", 0) or 0)

    count += 1
    blocked_until = now + timedelta(minutes=OPEN_ACCESS_LOCKOUT_MINUTES) if count >= OPEN_ACCESS_FAILURE_LIMIT else None
    attempts[attempt_key] = {
        "email_id": email_id,
        "ip": get_request_ip(request),
        "count": count,
        "first_failed_at": first_failed_at.isoformat(),
        "last_failed_at": now.isoformat(),
        "blocked_until": blocked_until.isoformat() if blocked_until else None,
    }
    save_open_access_data(data)
    return attempts[attempt_key]


def get_open_access_session(request: Request, email_id: str) -> dict[str, Any] | None:
    cleanup_expired_open_access()
    raw_token = request.cookies.get(get_public_share_cookie_name(email_id))
    if not raw_token:
        return None

    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    sessions = load_open_access_data().get("sessions", {})
    meta = sessions.get(token_hash)
    if not isinstance(meta, dict):
        return None
    if meta.get("email_id") != email_id:
        return None
    if float(meta.get("expires_at_ts", 0)) <= time.time():
        return None
    return meta


def require_public_share_access(request: Request, email_id: str) -> dict[str, Any]:
    meta = get_public_share_meta(email_id)
    if not is_public_share_active(meta):
        raise HTTPException(status_code=404, detail="Public page unavailable")
    if meta.get("password_hash") and not get_open_access_session(request, email_id):
        raise HTTPException(status_code=401, detail="Access password required")
    return meta


def build_account_health_record(status: str, score: int, summary: str, detail: str = "", checked_at: str | None = None) -> dict[str, Any]:
    return {
        "status": status,
        "score": max(0, min(int(score), 100)),
        "summary": summary,
        "detail": detail,
        "checked_at": checked_at or datetime.utcnow().isoformat(),
    }


def get_account_health_record(email_id: str) -> dict[str, Any]:
    data = load_account_health_data()
    record = data.get("accounts", {}).get(email_id, {})
    if not isinstance(record, dict):
        return build_account_health_record("unchecked", 0, "未检查")
    return {
        "status": str(record.get("status") or "unchecked"),
        "score": max(0, min(int(record.get("score", 0) or 0), 100)),
        "summary": str(record.get("summary") or "未检查"),
        "detail": str(record.get("detail") or ""),
        "checked_at": record.get("checked_at"),
    }


def save_account_health_record(email_id: str, record: dict[str, Any]) -> None:
    data = load_account_health_data()
    data.setdefault("accounts", {})[email_id] = record
    save_account_health_data(data)


def remove_account_health_record(email_id: str) -> None:
    data = load_account_health_data()
    if email_id in data.get("accounts", {}):
        del data["accounts"][email_id]
        save_account_health_data(data)


def extract_api_key_from_request(request: Request) -> str | None:
    authorization = request.headers.get("Authorization", "")
    if authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if token:
            return token
    header_token = request.headers.get("X-API-Key", "").strip()
    return header_token or None


def build_api_key_public_record(key_id: str, meta: dict[str, Any]) -> dict[str, Any]:
    now = datetime.utcnow()
    expires_at = parse_stored_datetime(meta.get("expires_at"))
    max_requests = meta.get("max_requests")
    used_requests = int(meta.get("used_requests", 0) or 0)
    unlimited_requests = bool(meta.get("unlimited_requests", False))
    revoked_at = meta.get("revoked_at")
    remaining_requests = None
    if not unlimited_requests and max_requests is not None:
        remaining_requests = max(int(max_requests) - used_requests, 0)

    status = "active"
    if revoked_at:
        status = "revoked"
    elif expires_at and expires_at <= now:
        status = "expired"
    elif remaining_requests == 0 and not unlimited_requests:
        status = "exhausted"

    return {
        "id": key_id,
        "name": meta.get("name", ""),
        "prefix": meta.get("prefix", ""),
        "created_at": meta.get("created_at"),
        "expires_at": meta.get("expires_at"),
        "never_expires": bool(meta.get("never_expires", False)),
        "request_mode": "unlimited" if unlimited_requests else "fixed",
        "max_requests": max_requests,
        "used_requests": used_requests,
        "remaining_requests": remaining_requests,
        "last_used_at": meta.get("last_used_at"),
        "status": status,
        "revoked_at": revoked_at,
    }


def authenticate_api_key(request: Request, consume: bool = True) -> dict[str, Any]:
    raw_key = extract_api_key_from_request(request)
    if not raw_key:
        raise HTTPException(status_code=401, detail="API key required")

    key_hash = hash_api_key(raw_key)
    now = datetime.utcnow()
    data = load_api_keys_data()
    keys = data.get("keys", {})

    for key_id, meta in keys.items():
        if not isinstance(meta, dict) or meta.get("key_hash") != key_hash:
            continue

        public_record = build_api_key_public_record(key_id, meta)
        if public_record["status"] == "revoked":
            raise HTTPException(status_code=401, detail="API key has been revoked")
        if public_record["status"] == "expired":
            raise HTTPException(status_code=401, detail="API key has expired")
        if public_record["status"] == "exhausted":
            raise HTTPException(status_code=429, detail="API key request limit reached")

        if consume:
            meta["used_requests"] = int(meta.get("used_requests", 0) or 0) + 1
            meta["last_used_at"] = now.isoformat()
            keys[key_id] = meta
            usage_logs = data.get("usage_logs", [])
            now_iso = now.isoformat()
            log_id = secrets.token_hex(8)
            usage_logs.append(
                {
                    "id": log_id,
                    "key_id": key_id,
                    "key_name": meta.get("name", ""),
                    "path": request.url.path,
                    "method": request.method,
                    "used_at": now_iso,
                    "ip": get_request_ip(request),
                    "remaining_requests": None
                    if bool(meta.get("unlimited_requests", False))
                    else max(int(meta.get("max_requests", 0) or 0) - int(meta.get("used_requests", 0) or 0), 0),
                }
            )
            data["keys"] = keys
            data["usage_logs"] = usage_logs
            save_api_keys_data(data)
            request.state.api_log_id = log_id
            request.state.api_log_used_at = now_iso

        return {
            "auth_type": "api_key",
            "key_id": key_id,
            "key_name": meta.get("name", ""),
        }

    raise HTTPException(status_code=401, detail="Invalid API key")


def build_response_summary(path: str, method: str, body: dict) -> str:
    try:
        if not isinstance(body, dict):
            return ""

        # GET /emails/{id} — email list
        if "/emails/" in path and path.count("/") == 2:
            emails = body.get("emails", [])
            if isinstance(emails, list):
                senders = [e.get("from_email", "") for e in emails[:5] if isinstance(e, dict)]
                senders = [s for s in senders if s]
                total = body.get("total_emails") or len(emails)
                prefix = f"{total}封邮件"
                if senders:
                    return f"{prefix}: {', '.join(senders)}"[:300]
                return prefix

        # GET /emails/{id}/dual-view — dual view email list
        if path.endswith("/dual-view") and "/emails/" in path:
            all_emails = list(body.get("inbox_emails", [])) + list(body.get("junk_emails", []))
            senders = [e.get("from_email", "") for e in all_emails[:5] if isinstance(e, dict)]
            senders = [s for s in senders if s]
            inbox_total = body.get("inbox_total", 0)
            junk_total = body.get("junk_total", 0)
            prefix = f"收件箱{inbox_total}封, 垃圾箱{junk_total}封"
            if senders:
                return f"{prefix}: {', '.join(senders)}"[:300]
            return prefix

        # GET /emails/{id}/{msg_id} — single email detail
        if "/emails/" in path and path.count("/") == 3 and not path.endswith("/dual-view"):
            subject = body.get("subject", "")
            from_email = body.get("from_email", "")
            if subject or from_email:
                return f"邮件详情: {subject} — {from_email}"[:300]

        # GET /accounts — account list
        if path == "/accounts" and method == "GET" and "accounts" in body:
            accounts = body.get("accounts", [])
            if isinstance(accounts, list):
                emails = [a.get("email_id", "") for a in accounts[:5] if isinstance(a, dict)]
                emails = [e for e in emails if e]
                total = body.get("total_accounts") or len(accounts)
                prefix = f"{total}个账户"
                if emails:
                    return f"{prefix}: {', '.join(emails)}"[:300]
                return prefix

        # POST /accounts or /accounts/validate — single account
        if path in ("/accounts", "/accounts/validate") and method == "POST":
            email_id = body.get("email_id", "")
            message = body.get("message", "")
            if email_id:
                return f"账户: {email_id} — {message}"[:300] if message else f"账户: {email_id}"

        # GET /classifications
        if path == "/classifications":
            categories = body.get("categories", {})
            tags = body.get("tags", {})
            cat_count = len(categories) if isinstance(categories, dict) else 0
            tag_count = len(tags) if isinstance(tags, dict) else 0
            return f"{cat_count}个分类, {tag_count}个标签"

        # Fallback: short JSON
        text = json.dumps(body, ensure_ascii=False)[:200]
        return text if len(text) < 300 else text[:297] + "..."
    except Exception:
        return ""


def auth_is_configured() -> bool:
    settings = load_auth_settings()
    return bool(settings.get("admin_password_hash")) and bool(settings.get("agreement_accepted"))


def cleanup_expired_sessions() -> None:
    sessions = load_sessions()
    now_ts = time.time()
    active_sessions = {
        token_hash: meta
        for token_hash, meta in sessions.get("sessions", {}).items()
        if isinstance(meta, dict) and float(meta.get("expires_at_ts", 0)) > now_ts
    }
    if active_sessions != sessions.get("sessions", {}):
        save_sessions({"sessions": active_sessions})


def create_session_token() -> tuple[str, str]:
    cleanup_expired_sessions()
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires_at = datetime.utcnow() + timedelta(hours=SESSION_TTL_HOURS)
    sessions = load_sessions()
    sessions.setdefault("sessions", {})[token_hash] = {
        "created_at": datetime.utcnow().isoformat(),
        "expires_at": expires_at.isoformat(),
        "expires_at_ts": expires_at.timestamp(),
    }
    save_sessions(sessions)
    return raw_token, expires_at.isoformat()


def delete_session(raw_token: str | None) -> None:
    if not raw_token:
        return
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    sessions = load_sessions()
    if token_hash in sessions.get("sessions", {}):
        del sessions["sessions"][token_hash]
        save_sessions(sessions)


def is_authenticated_request(request: Request) -> bool:
    cleanup_expired_sessions()
    raw_token = request.cookies.get(SESSION_COOKIE)
    if not raw_token:
        return False
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    sessions = load_sessions().get("sessions", {})
    meta = sessions.get(token_hash)
    if not isinstance(meta, dict):
        return False
    return float(meta.get("expires_at_ts", 0)) > time.time()


def require_authenticated(request: Request, allow_api_key: bool = False) -> dict[str, Any]:
    if not auth_is_configured():
        raise HTTPException(status_code=403, detail="Admin password is not configured yet")
    if not is_authenticated_request(request):
        if allow_api_key and extract_api_key_from_request(request):
            return authenticate_api_key(request, consume=True)
        if allow_api_key:
            raise HTTPException(status_code=401, detail="Login required or use API key")
        raise HTTPException(status_code=401, detail="Login required")
    return {"auth_type": "session"}


def make_session_response(
    payload: dict[str, Any],
    raw_token: str | None = None,
    expires_at: str | None = None,
    request: Request | None = None,
) -> JSONResponse:
    response = JSONResponse(payload)
    if raw_token and expires_at:
        max_age = SESSION_TTL_HOURS * 60 * 60
        response.set_cookie(
            SESSION_COOKIE,
            raw_token,
            max_age=max_age,
            expires=max_age,
            httponly=True,
            samesite="lax",
            secure=request_uses_https(request),
            path="/",
        )
    return response


def persist_account_token_metadata(
    credentials: AccountCredentials,
    token_data: dict[str, Any],
    proxy_url: str,
) -> None:
    """保存轮换后的 refresh_token 与 access token 有效期，供保活和页面判断。"""
    rotated_refresh_token = str(token_data.get("refresh_token") or "").strip()
    if rotated_refresh_token:
        credentials.refresh_token = rotated_refresh_token
    expires_in = max(0, int(token_data.get("expires_in") or 0))
    now = datetime.now(timezone.utc)
    expires_at = (now + timedelta(seconds=expires_in)).isoformat() if expires_in else None
    credentials.token_refreshed_at = now.isoformat()
    credentials.access_token_expires_at = expires_at
    credentials.access_token_ttl_seconds = expires_in

    with account_data_mutation():
        accounts_data = load_accounts_data()
        account_data = accounts_data.get(str(credentials.email))
        if not isinstance(account_data, dict):
            return
        if rotated_refresh_token:
            account_data["refresh_token"] = rotated_refresh_token
        account_data["access_token_expires_at"] = expires_at
        account_data["access_token_ttl_seconds"] = expires_in
        account_data["token_refreshed_at"] = now.isoformat()
        account_data["token_last_proxy_url"] = proxy_url
        accounts_data[str(credentials.email)] = account_data
        save_accounts_data(accounts_data)


async def request_access_token_with_proxy(
    credentials: AccountCredentials,
    proxy_url: str,
) -> tuple[str, dict[str, Any], str]:
    """通过指定账号代理执行一次完整 token 刷新尝试。"""
    auth_method = normalize_account_auth_method(credentials.auth_method)
    base_request_data = {
        "client_id": credentials.client_id,
        "grant_type": "refresh_token",
        "refresh_token": credentials.refresh_token,
    }
    if auth_method == "graph":
        token_urls = [TOKEN_URL, COMMON_TOKEN_URL]
        request_attempts = [
            {**base_request_data, "scope": GRAPH_OAUTH_SCOPE},
            {**base_request_data, "scope": "offline_access openid profile email https://graph.microsoft.com/Mail.Read"},
            {**base_request_data, "scope": "offline_access https://graph.microsoft.com/.default"},
            dict(base_request_data),
        ]
    else:
        token_urls = [TOKEN_URL]
        request_attempts = [
            {**base_request_data, "scope": IMAP_OAUTH_SCOPE},
            dict(base_request_data),
        ]

    last_error_response: httpx.Response | None = None
    async with httpx.AsyncClient(timeout=30.0, proxies=to_httpx_proxy_url(proxy_url)) as client:
        for token_url in token_urls:
            for token_request_data in request_attempts:
                response = await client.post(token_url, data=token_request_data)
                if response.is_success:
                    token_data = response.json()
                    access_token = str(token_data.get("access_token") or "").strip()
                    if not access_token:
                        raise HTTPException(status_code=401, detail="Failed to obtain access token from response")
                    return access_token, token_data, token_url
                if response.status_code in PROXY_FAILURE_HTTP_STATUSES:
                    raise httpx.ProxyError(
                        f"代理隧道返回 HTTP {response.status_code}",
                        request=response.request,
                    )
                last_error_response = response
                detail = extract_graph_error_detail(response)
                logger.warning(
                    "Token attempt failed for %s via %s: HTTP %s %s",
                    credentials.email,
                    token_url,
                    response.status_code,
                    detail,
                )

    if last_error_response is not None:
        detail = extract_graph_error_detail(last_error_response)
        if last_error_response.status_code == 400:
            raise HTTPException(status_code=401, detail=detail or "Invalid refresh token or client credentials")
        raise HTTPException(status_code=401, detail=detail or "Authentication failed")
    raise HTTPException(status_code=401, detail="Authentication failed")


async def get_access_token(credentials: AccountCredentials) -> str:
    """所有账号的 OAuth 请求只走账号级代理，并在网络失败时同国家回退。"""
    proxy_url = require_account_proxy(credentials)
    for attempt in range(2):
        try:
            access_token, token_data, token_url = await request_access_token_with_proxy(credentials, proxy_url)
            # Token 成功只证明 HTTPS 代理可用，不能清零 IMAP / Graph 的连续失败计数。
            persist_account_token_metadata(credentials, token_data, proxy_url)
            logger.info(
                "Successfully obtained %s access token for %s via %s through account proxy",
                normalize_account_auth_method(credentials.auth_method),
                credentials.email,
                token_url,
            )
            return access_token
        except httpx.RequestError as exc:
            fallback_proxy = await handle_account_proxy_failure(
                str(credentials.email),
                proxy_url,
                str(exc),
            )
            if attempt == 0 and fallback_proxy and fallback_proxy != proxy_url:
                proxy_url = fallback_proxy
                credentials.proxy_url = fallback_proxy
                logger.warning("账户 %s 的 token 请求已切换到同国家代理 %s", credentials.email, fallback_proxy)
                continue
            logger.error("Request error getting access token for %s: %s", credentials.email, exc)
            raise HTTPException(status_code=500, detail="Network error during token acquisition")
        except HTTPException:
            raise
        except Exception as exc:
            logger.error("Unexpected error getting access token for %s: %s", credentials.email, exc)
            raise HTTPException(status_code=500, detail="Token acquisition failed")
    raise HTTPException(status_code=500, detail="Token acquisition failed")


def build_graph_headers(access_token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
    }


def extract_graph_error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text or "Graph API request failed"

    error = payload.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "Graph API request failed")
    return str(payload.get("message") or response.text or "Graph API request failed")


async def execute_graph_request(
    credentials: AccountCredentials,
    access_token: str,
    method: str,
    path: str,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """通过账号代理执行 Graph 请求，失败时可按阈值切换同国家代理重试一次。"""
    proxy_url = require_account_proxy(credentials)
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=30.0, proxies=to_httpx_proxy_url(proxy_url)) as client:
                response = await client.request(
                    method,
                    f"{GRAPH_API_BASE_URL}{path}",
                    headers=build_graph_headers(access_token),
                    params=params,
                    json=payload,
                )
                if response.status_code in PROXY_FAILURE_HTTP_STATUSES:
                    raise httpx.ProxyError(
                        f"代理隧道返回 HTTP {response.status_code}",
                        request=response.request,
                    )
                response.raise_for_status()
                proxy_pool_store.record_success(proxy_url)
                if not response.content:
                    return {}
                return response.json()
        except httpx.HTTPStatusError as exc:
            detail = extract_graph_error_detail(exc.response)
            logger.error(
                "Graph API HTTP %s error for %s: %s",
                exc.response.status_code,
                path,
                detail,
            )
            if exc.response.status_code in {401, 403}:
                raise HTTPException(status_code=401, detail=detail)
            if exc.response.status_code == 404:
                raise HTTPException(status_code=404, detail=detail)
            raise HTTPException(status_code=500, detail=detail)
        except httpx.RequestError as exc:
            fallback_proxy = await handle_account_proxy_failure(
                str(credentials.email),
                proxy_url,
                str(exc),
            )
            if attempt == 0 and fallback_proxy and fallback_proxy != proxy_url:
                proxy_url = fallback_proxy
                credentials.proxy_url = fallback_proxy
                logger.warning("账户 %s 的 Graph 请求已切换到同国家代理 %s", credentials.email, fallback_proxy)
                continue
            logger.error("Graph API request error for %s: %s", path, exc)
            raise HTTPException(status_code=500, detail="Network error during Graph API request")
    raise HTTPException(status_code=500, detail="Network error during Graph API request")


async def graph_api_get(
    access_token: str,
    path: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    credentials = account_request_context_var.get()
    if credentials is None:
        raise HTTPException(status_code=400, detail="Graph 请求缺少账号级代理上下文")
    return await execute_graph_request(credentials, access_token, "GET", path, params=params)


async def graph_api_patch(
    access_token: str,
    path: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    credentials = account_request_context_var.get()
    if credentials is None:
        raise HTTPException(status_code=400, detail="Graph 请求缺少账号级代理上下文")
    return await execute_graph_request(credentials, access_token, "PATCH", path, payload=payload)


def format_graph_email_address(address_payload: dict[str, Any] | None) -> str:
    if not isinstance(address_payload, dict):
        return ""
    email_address = address_payload.get("emailAddress")
    if not isinstance(email_address, dict):
        return ""
    address = str(email_address.get("address") or "").strip()
    name = str(email_address.get("name") or "").strip()
    if name and address:
        return f"{name} <{address}>"
    return address or name


def format_graph_recipients(recipients: list[dict[str, Any]] | None) -> str:
    if not isinstance(recipients, list):
        return ""
    values = [format_graph_email_address(recipient) for recipient in recipients]
    return ", ".join(value for value in values if value)


def build_graph_message_id(folder: str, graph_message_id: str) -> str:
    return f"graph:{folder}:{graph_message_id}"


def parse_graph_message_id(message_id: str) -> tuple[str, str] | None:
    if not message_id.startswith("graph:"):
        return None
    parts = message_id.split(":", 2)
    if len(parts) != 3 or not parts[2]:
        raise HTTPException(status_code=400, detail="Invalid Graph message_id format")
    return parts[1], parts[2]


def normalize_graph_folder_name(folder: str) -> tuple[str, str]:
    if folder == "junk":
        return "junkemail", "Junk"
    return "inbox", "INBOX"


def graph_message_to_email_item(message: dict[str, Any], folder_key: str) -> EmailItem:
    graph_message_id = str(message.get("id") or "").strip()
    if not graph_message_id:
        raise HTTPException(status_code=500, detail="Graph message is missing id")

    graph_folder_key, display_folder = normalize_graph_folder_name(folder_key)
    from_email = format_graph_email_address(message.get("from"))
    subject = str(message.get("subject") or "(No Subject)")
    received_at = str(message.get("receivedDateTime") or datetime.utcnow().isoformat())
    sender_initial = "?"
    match = re.search(r"([A-Za-z])", from_email)
    if match:
        sender_initial = match.group(1).upper()

    return EmailItem(
        message_id=build_graph_message_id(graph_folder_key, graph_message_id),
        folder=display_folder,
        subject=subject,
        from_email=from_email or "(Unknown Sender)",
        date=received_at,
        is_read=bool(message.get("isRead", False)),
        has_attachments=bool(message.get("hasAttachments", False)),
        sender_initial=sender_initial,
        sender_avatar_url=build_sender_avatar_url(from_email),
        to_email=format_graph_recipients(message.get("toRecipients")) or None,
    )


def strip_html_tags(content: str) -> str:
    if not content:
        return ""
    return html_lib.unescape(re.sub(r"<[^>]+>", " ", content)).strip()


async def evaluate_account_health(credentials: AccountCredentials) -> dict[str, Any]:
    missing_fields = [
        field_name
        for field_name, field_value in {
            "refresh_token": credentials.refresh_token,
            "client_id": credentials.client_id,
            "proxy_url": credentials.proxy_url,
        }.items()
        if not field_value
    ]
    if missing_fields:
        return build_account_health_record(
            "config_error",
            0,
            "账户配置不完整",
            f"缺少字段: {', '.join(missing_fields)}",
        )

    try:
        access_token = await get_access_token(credentials)
    except HTTPException as exc:
        return build_account_health_record(
            "auth_error",
            20,
            "OAuth 刷新失败",
            str(exc.detail),
        )
    except Exception as exc:
        return build_account_health_record(
            "auth_error",
            20,
            "OAuth 刷新失败",
            str(exc),
        )

    if normalize_account_auth_method(credentials.auth_method) == "graph":
        try:
            with account_request_context(credentials):
                await graph_api_get(
                    access_token,
                    "/me/mailFolders/inbox",
                    params={"$select": "id,displayName,totalItemCount"},
                )
            return build_account_health_record(
                "healthy",
                100,
                "OAuth 与 Graph 均正常",
            )
        except HTTPException as exc:
            logger.warning(f"Graph health probe failed for {credentials.email}: {exc.detail}")
            return build_account_health_record(
                "graph_error",
                60,
                "OAuth 正常，但 Graph API 请求失败",
                str(exc.detail),
            )
        except Exception as exc:
            logger.warning(f"Graph health probe failed for {credentials.email}: {exc}")
            return build_account_health_record(
                "graph_error",
                60,
                "OAuth 正常，但 Graph API 请求失败",
                str(exc),
            )

    def _probe_imap() -> dict[str, Any]:
        connection = None
        try:
            connection = imap_pool.get_connection(credentials.email, access_token, require_account_proxy(credentials))
            credentials.proxy_url = str(getattr(connection, "account_proxy_url", credentials.proxy_url))
            connection.noop()
            return build_account_health_record(
                "healthy",
                100,
                "OAuth 与 IMAP 均正常",
            )
        except Exception as exc:
            logger.warning(f"IMAP health probe failed for {credentials.email}: {exc}")
            return build_account_health_record(
                "imap_error",
                60,
                "OAuth 正常，但 IMAP 连接失败",
                str(exc),
            )
        finally:
            if connection is not None:
                try:
                    imap_pool.return_connection(credentials.email, connection)
                except Exception:
                    try:
                        connection.logout()
                    except Exception:
                        pass

    return await asyncio.to_thread(_probe_imap)


async def validate_account_credentials(credentials: AccountCredentials) -> dict[str, Any]:
    credentials.auth_method = normalize_account_auth_method(credentials.auth_method)
    credentials.category_key = normalize_account_category_key(credentials.category_key)
    credentials.tag_keys = normalize_account_tag_keys(credentials.tag_keys, credentials.tags)
    credentials.tags = list(credentials.tag_keys)
    record = await evaluate_account_health(credentials)
    if record.get("status") != "healthy":
        detail = str(record.get("detail") or record.get("summary") or "Account validation failed")
        status_code = 401 if record.get("status") == "auth_error" else 400
        raise HTTPException(status_code=status_code, detail=detail)
    return record


async def refresh_account_health(email_id: str) -> dict[str, Any]:
    credentials = await get_account_credentials(email_id)
    record = await evaluate_account_health(credentials)
    save_account_health_record(email_id, record)
    return record


async def refresh_all_account_health() -> dict[str, Any]:
    accounts_data = load_accounts_data()
    if not accounts_data:
        return {"total": 0, "checked": 0, "results": {}}

    results: dict[str, Any] = {}
    for email_id in accounts_data.keys():
        try:
            results[email_id] = await refresh_account_health(email_id)
        except HTTPException as exc:
            record = build_account_health_record("error", 10, "健康检查失败", str(exc.detail))
            save_account_health_record(email_id, record)
            results[email_id] = record
        except Exception as exc:
            record = build_account_health_record("error", 10, "健康检查失败", str(exc))
            save_account_health_record(email_id, record)
            results[email_id] = record

    return {
        "total": len(accounts_data),
        "checked": len(results),
        "results": results,
    }


def get_account_health_check_state() -> dict[str, Any]:
    with account_health_check_lock:
        return {
            "task_id": account_health_check_state.get("task_id"),
            "running": bool(account_health_check_state.get("running")),
            "cancelled": bool(account_health_check_state.get("cancelled")),
            "total": int(account_health_check_state.get("total", 0) or 0),
            "checked": int(account_health_check_state.get("checked", 0) or 0),
            "results": dict(account_health_check_state.get("results", {})),
            "started_at": account_health_check_state.get("started_at"),
            "completed_at": account_health_check_state.get("completed_at"),
            "error": str(account_health_check_state.get("error") or ""),
        }


def update_account_health_check_state(**payload: Any) -> dict[str, Any]:
    with account_health_check_lock:
        account_health_check_state.update(payload)
        return get_account_health_check_state()


async def run_account_health_check_task(task_id: str, account_ids: list[str]) -> None:
    results: dict[str, Any] = {}
    try:
        for index, email_id in enumerate(account_ids, start=1):
            try:
                results[email_id] = await refresh_account_health(email_id)
            except asyncio.CancelledError:
                raise
            except HTTPException as exc:
                record = build_account_health_record("error", 10, "健康检查失败", str(exc.detail))
                save_account_health_record(email_id, record)
                results[email_id] = record
            except Exception as exc:
                record = build_account_health_record("error", 10, "健康检查失败", str(exc))
                save_account_health_record(email_id, record)
                results[email_id] = record

            update_account_health_check_state(checked=index, results=dict(results))
    except asyncio.CancelledError:
        # 用户点击“取消检查”：保留已检查到的结果，标记为已取消后结束任务
        update_account_health_check_state(
            running=False,
            cancelled=True,
            completed_at=datetime.utcnow().isoformat(),
            error="",
            results=dict(results),
        )
        raise
    except Exception as exc:
        update_account_health_check_state(running=False, completed_at=datetime.utcnow().isoformat(), error=str(exc), results=dict(results))
        raise

    update_account_health_check_state(running=False, completed_at=datetime.utcnow().isoformat(), error="", results=dict(results))


def start_account_health_check() -> dict[str, Any]:
    global account_health_check_task
    with account_health_check_lock:
        task = account_health_check_task
        if task and not task.done() and account_health_check_state.get("running"):
            return get_account_health_check_state()

        task_id = secrets.token_urlsafe(12)
        # 先落状态再建任务，保证刷新页面时能立刻查到“正在检查”与总数
        account_ids = list(load_accounts_data().keys())
        started_at = datetime.utcnow().isoformat()
        account_health_check_state.update({
            "task_id": task_id,
            "running": bool(account_ids),
            "cancelled": False,
            "total": len(account_ids),
            "checked": 0,
            "results": {},
            "started_at": started_at,
            "completed_at": None if account_ids else started_at,
            "error": "",
        })
        if not account_ids:
            account_health_check_task = None
            return get_account_health_check_state()

        account_health_check_task = asyncio.create_task(run_account_health_check_task(task_id, account_ids))
        return get_account_health_check_state()


async def cancel_account_health_check() -> dict[str, Any]:
    """取消后台正在运行的健康检查任务，已检查过的账户结果予以保留。"""
    global account_health_check_task
    with account_health_check_lock:
        task = account_health_check_task

    if task and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning(f"Account health check task ended with error while cancelling: {exc}")

    with account_health_check_lock:
        account_health_check_task = None
        if account_health_check_state.get("running"):
            account_health_check_state.update({
                "running": False,
                "cancelled": True,
                "completed_at": datetime.utcnow().isoformat(),
            })
        return get_account_health_check_state()


keepalive_state: dict[str, Any] = {
    "running": False,
    "last_run_at": None,
    "next_run_at": None,
    "checked": 0,
    "failed": 0,
    "last_error": "",
}


def get_keepalive_runtime_state() -> dict[str, Any]:
    """返回保活调度状态，供设置页展示最近一次执行结果。"""
    with account_health_check_lock:
        return dict(keepalive_state)


async def refresh_account_token_for_keepalive(email_id: str) -> dict[str, Any]:
    """刷新一次 access token，并把可能轮换的 refresh token 持久化。"""
    credentials = await get_account_credentials(email_id)
    access_token = await get_access_token(credentials)
    return {
        "email_id": email_id,
        "ok": bool(access_token),
        "token_refreshed_at": datetime.utcnow().isoformat(),
    }


async def run_keepalive_once() -> dict[str, Any]:
    """逐个刷新所有账号的 Token，单账号失败不会中断其余账号。"""
    accounts_data = load_accounts_data()
    checked = 0
    failed = 0
    errors: dict[str, str] = {}
    with account_health_check_lock:
        keepalive_state.update({
            "running": True,
            "last_error": "",
        })
    try:
        for email_id in accounts_data:
            try:
                await refresh_account_token_for_keepalive(str(email_id))
                checked += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failed += 1
                errors[str(email_id)] = str(exc)
                logger.warning("Token keepalive failed for %s: %s", email_id, exc)
    finally:
        with account_health_check_lock:
            keepalive_state.update({
                "running": False,
                "last_run_at": datetime.utcnow().isoformat(),
                "checked": checked,
                "failed": failed,
                "last_error": "; ".join(f"{key}: {value}" for key, value in errors.items())[:1000],
            })
    return {
        "checked": checked,
        "failed": failed,
        "errors": errors,
        "state": get_keepalive_runtime_state(),
    }


def ensure_keepalive_schedule(settings: dict[str, Any], now: datetime | None = None) -> datetime | None:
    """仅在开关或间隔变化时重建截止时间，普通设置保存复用原计划。"""
    current_time = now or datetime.now(timezone.utc)
    interval_seconds = settings["interval_hours"] * 60 * 60
    signature = f"{settings['enabled']}:{settings['interval_hours']}"
    with account_health_check_lock:
        existing_signature = str(keepalive_state.get("schedule_signature") or "")
        existing_due_raw = keepalive_state.get("next_due_at")
        existing_due = normalize_timestamp_sort_value(existing_due_raw)
        if existing_signature != signature or not existing_due_raw:
            next_due_at = current_time + timedelta(seconds=interval_seconds) if settings["enabled"] else None
            keepalive_state["schedule_signature"] = signature
            keepalive_state["next_due_at"] = next_due_at.isoformat() if next_due_at else None
            keepalive_state["next_run_at"] = next_due_at.isoformat() if next_due_at else None
            return next_due_at
        if existing_due == datetime.min.replace(tzinfo=timezone.utc):
            return None
        return existing_due


async def run_keepalive_scheduler() -> None:
    """按固定截止时间保活；无关设置保存不会重置下一次执行时间。"""
    while True:
        settings = get_keepalive_settings()
        interval_seconds = settings["interval_hours"] * 60 * 60
        now = datetime.now(timezone.utc)
        next_due_at = ensure_keepalive_schedule(settings, now)

        if not settings["enabled"] or next_due_at is None:
            try:
                await asyncio.wait_for(keepalive_wakeup_event.wait(), timeout=60)
                keepalive_wakeup_event.clear()
            except asyncio.TimeoutError:
                pass
            continue

        wait_seconds = max(0.0, (next_due_at - now).total_seconds())
        if wait_seconds <= 0:
            await run_keepalive_once()
            next_due_at = datetime.now(timezone.utc) + timedelta(seconds=interval_seconds)
            with account_health_check_lock:
                keepalive_state["next_due_at"] = next_due_at.isoformat()
                keepalive_state["next_run_at"] = next_due_at.isoformat()
            continue

        try:
            await asyncio.wait_for(keepalive_wakeup_event.wait(), timeout=wait_seconds)
            keepalive_wakeup_event.clear()
        except asyncio.TimeoutError:
            pass


def start_keepalive_scheduler() -> None:
    global keepalive_task
    if keepalive_task and not keepalive_task.done():
        return
    keepalive_task = asyncio.create_task(run_keepalive_scheduler())


async def stop_keepalive_scheduler() -> None:
    global keepalive_task
    task = keepalive_task
    keepalive_task = None
    if not task or task.done():
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


# ============================================================================
# IMAP核心服务 - 邮件列表
# ============================================================================

async def list_graph_folder_emails(
    credentials: AccountCredentials,
    access_token: str,
    folder: str,
    page_size: int,
    page: int = 1,
    skip_override: int | None = None,
    top_override: int | None = None,
) -> tuple[list[EmailItem], int]:
    graph_folder_key, _display_name = normalize_graph_folder_name(folder)
    context_token = account_request_context_var.set(credentials)
    try:
        folder_meta = await graph_api_get(
            access_token,
            f"/me/mailFolders/{graph_folder_key}",
            params={"$select": "id,displayName,totalItemCount"},
        )
    finally:
        account_request_context_var.reset(context_token)

    params: dict[str, Any] = {
        "$select": "id,subject,from,toRecipients,receivedDateTime,isRead,hasAttachments",
        "$orderby": "receivedDateTime DESC",
        "$top": top_override if top_override is not None else page_size,
    }
    if skip_override is not None:
        params["$skip"] = skip_override
    elif page > 1:
        params["$skip"] = (page - 1) * page_size

    context_token = account_request_context_var.set(credentials)
    try:
        payload = await graph_api_get(
            access_token,
            f"/me/mailFolders/{graph_folder_key}/messages",
            params=params,
        )
    finally:
        account_request_context_var.reset(context_token)
    messages = payload.get("value", [])
    email_items = [graph_message_to_email_item(message, folder) for message in messages if isinstance(message, dict)]
    total_emails = int(folder_meta.get("totalItemCount", len(email_items)) or 0)
    return email_items, total_emails


async def list_graph_emails(
    credentials: AccountCredentials,
    folder: str,
    page: int,
    page_size: int,
    force_refresh: bool = False,
) -> EmailListResponse:
    cache_key = get_account_cache_key(credentials, folder, page, page_size)
    cached_result = get_cached_emails(cache_key, force_refresh)
    if cached_result:
        return cached_result

    access_token = await get_access_token(credentials)
    catalog = load_account_classifications_data()
    email_tag_map = load_email_tags_data().get("emails", {}).get(str(credentials.email), {})

    if folder in {"inbox", "junk"}:
        emails, total_emails = await list_graph_folder_emails(credentials, access_token, folder, page_size, page=page)
        emails = [
            apply_email_tag_details(str(credentials.email), email_item, catalog, email_tag_map)
            for email_item in emails
        ]
        result = EmailListResponse(
            email_id=credentials.email,
            folder_view=folder,
            page=page,
            page_size=page_size,
            total_emails=total_emails,
            emails=emails,
        )
        set_cached_emails(cache_key, result)
        return result

    fetch_limit = page * page_size
    inbox_task = list_graph_folder_emails(
        credentials,
        access_token,
        "inbox",
        page_size,
        page=1,
        skip_override=0,
        top_override=fetch_limit,
    )
    junk_task = list_graph_folder_emails(
        credentials,
        access_token,
        "junk",
        page_size,
        page=1,
        skip_override=0,
        top_override=fetch_limit,
    )
    (inbox_emails, inbox_total), (junk_emails, junk_total) = await asyncio.gather(inbox_task, junk_task)

    all_emails = inbox_emails + junk_emails
    all_emails.sort(key=lambda item: item.date, reverse=True)

    start_index = (page - 1) * page_size
    end_index = start_index + page_size
    paginated_emails = [
        apply_email_tag_details(str(credentials.email), email_item, catalog, email_tag_map)
        for email_item in all_emails[start_index:end_index]
    ]
    result = EmailListResponse(
        email_id=credentials.email,
        folder_view=folder,
        page=page,
        page_size=page_size,
        total_emails=inbox_total + junk_total,
        emails=paginated_emails,
    )
    set_cached_emails(cache_key, result)
    return result


async def list_emails(credentials: AccountCredentials, folder: str, page: int, page_size: int, force_refresh: bool = False) -> EmailListResponse:
    """获取邮件列表 - 优化版本"""
    if normalize_account_auth_method(credentials.auth_method) == "graph":
        return await list_graph_emails(credentials, folder, page, page_size, force_refresh)

    # 检查缓存
    cache_key = get_account_cache_key(credentials, folder, page, page_size)
    cached_result = get_cached_emails(cache_key, force_refresh)
    if cached_result:
        return cached_result

    access_token = await get_access_token(credentials)

    def _sync_list_emails():
        imap_client = None
        try:
            catalog = load_account_classifications_data()
            email_tag_map = load_email_tags_data().get("emails", {}).get(str(credentials.email), {})
            # 从连接池获取连接
            imap_client = imap_pool.get_connection(credentials.email, access_token, require_account_proxy(credentials))
            credentials.proxy_url = str(getattr(imap_client, "account_proxy_url", credentials.proxy_url))
            
            all_emails_data = []
            
            # 根据folder参数决定要获取的文件夹
            folders_to_check = []
            if folder == "inbox":
                folders_to_check = ["INBOX"]
            elif folder == "junk":
                folders_to_check = ["Junk"]
            else:  # folder == "all"
                folders_to_check = ["INBOX", "Junk"]
            
            for folder_name in folders_to_check:
                try:
                    # 选择文件夹
                    imap_client.select(f'"{folder_name}"', readonly=True)
                    
                    # 搜索所有邮件
                    status, messages = imap_client.search(None, "ALL")
                    if status != 'OK' or not messages or not messages[0]:
                        continue
                        
                    message_ids = messages[0].split()
                    
                    # 按日期排序所需的数据（邮件ID和日期）
                    # 为了避免获取所有邮件的日期，我们假设ID顺序与日期大致相关
                    message_ids.reverse() # 通常ID越大越新
                    
                    for msg_id in message_ids:
                        all_emails_data.append({
                            "message_id_raw": msg_id,
                            "folder": folder_name
                        })

                except Exception as e:
                    logger.warning(f"Failed to access folder {folder_name}: {e}")
                    continue
            
            # 对所有文件夹的邮件进行统一分页
            total_emails = len(all_emails_data)
            start_index = (page - 1) * page_size
            end_index = start_index + page_size
            paginated_email_meta = all_emails_data[start_index:end_index]

            email_items = []
            # 按文件夹分组批量获取
            paginated_email_meta.sort(key=lambda x: x['folder'])
            
            for folder_name, group in groupby(paginated_email_meta, key=lambda x: x['folder']):
                try:
                    imap_client.select(f'"{folder_name}"', readonly=True)
                    
                    msg_ids_to_fetch = [item['message_id_raw'] for item in group]
                    if not msg_ids_to_fetch:
                        continue

                    # 批量获取邮件头 - 优化获取字段
                    msg_id_sequence = b','.join(msg_ids_to_fetch)
                    # 只获取必要的头部信息，减少数据传输
                    status, msg_data = imap_client.fetch(msg_id_sequence, '(FLAGS BODY.PEEK[HEADER.FIELDS (SUBJECT DATE FROM TO MESSAGE-ID)])')

                    if status != 'OK':
                        continue
                    
                    # 解析批量获取的数据
                    for i in range(0, len(msg_data), 2):
                        header_data = msg_data[i][1]
                        
                        # 从返回的原始数据中解析出msg_id
                        # e.g., b'1 (BODY[HEADER.FIELDS (SUBJECT DATE FROM TO)] {..}'
                        match = re.match(rb'(\d+)\s+\(', msg_data[i][0])
                        if not match:
                            continue
                        fetched_msg_id = match.group(1)
                        flags_blob = msg_data[i][0] if isinstance(msg_data[i][0], bytes) else b""
                        is_read = b"\\Seen" in flags_blob

                        msg = email.message_from_bytes(header_data)
                        
                        subject = decode_header_value(msg.get('Subject', '(No Subject)'))
                        from_email = decode_header_value(msg.get('From', '(Unknown Sender)'))
                        to_email = decode_header_value(msg.get('To', ''))
                        date_str = msg.get('Date', '')
                        
                        try:
                            date_obj = parsedate_to_datetime(date_str) if date_str else datetime.now()
                            formatted_date = date_obj.isoformat()
                        except:
                            date_obj = datetime.now()
                            formatted_date = date_obj.isoformat()
                        
                        message_id = f"{folder_name}-{fetched_msg_id.decode()}"
                        
                        # 提取发件人首字母
                        sender_initial = "?"
                        if from_email:
                            # 尝试提取邮箱用户名的首字母
                            email_match = re.search(r'([a-zA-Z])', from_email)
                            if email_match:
                                sender_initial = email_match.group(1).upper()
                        
                        email_item = EmailItem(
                            message_id=message_id,
                            folder=folder_name,
                            subject=subject,
                            from_email=from_email,
                            date=formatted_date,
                            is_read=is_read,
                            has_attachments=False,  # 简化处理，实际需要检查邮件结构
                            sender_initial=sender_initial,
                            sender_avatar_url=build_sender_avatar_url(from_email),
                            to_email=to_email or None,
                        )
                        email_items.append(email_item)

                except Exception as e:
                    logger.warning(f"Failed to fetch bulk emails from {folder_name}: {e}")
                    continue

            # 按日期重新排序最终结果
            email_items.sort(key=lambda x: x.date, reverse=True)

            # 归还连接到池中
            imap_pool.return_connection(credentials.email, imap_client)

            result = EmailListResponse(
                email_id=credentials.email,
                folder_view=folder,
                page=page,
                page_size=page_size,
                total_emails=total_emails,
                emails=[
                    apply_email_tag_details(str(credentials.email), email_item, catalog, email_tag_map)
                    for email_item in email_items
                ]
            )

            # 设置缓存
            set_cached_emails(cache_key, result)

            return result

        except Exception as e:
            logger.error(f"Error listing emails: {e}")
            if imap_client:
                try:
                    # 如果出错，尝试归还连接或关闭
                    if hasattr(imap_client, 'state') and imap_client.state != 'LOGOUT':
                        imap_pool.return_connection(credentials.email, imap_client)
                    else:
                        # 连接已断开，从池中移除
                        pass
                except:
                    pass
            raise HTTPException(status_code=500, detail="Failed to retrieve emails")
    
    # 在线程池中运行同步代码
    return await asyncio.to_thread(_sync_list_emails)


# ============================================================================
# IMAP核心服务 - 邮件详情
# ============================================================================

async def get_graph_email_details(credentials: AccountCredentials, message_id: str) -> EmailDetailsResponse:
    parsed_message = parse_graph_message_id(message_id)
    if not parsed_message:
        raise HTTPException(status_code=400, detail="Invalid Graph message_id format")

    _folder_name, graph_message_id = parsed_message
    access_token = await get_access_token(credentials)
    context_token = account_request_context_var.set(credentials)
    try:
        payload = await graph_api_get(
            access_token,
            f"/me/messages/{quote(graph_message_id, safe='')}",
            params={
                "$select": "id,subject,from,toRecipients,receivedDateTime,body",
            },
        )
    finally:
        account_request_context_var.reset(context_token)

    body = payload.get("body") if isinstance(payload.get("body"), dict) else {}
    body_content = str(body.get("content") or "")
    content_type = str(body.get("contentType") or "").lower()
    body_html = body_content if content_type == "html" else None
    body_plain = body_content if content_type == "text" else None
    if body_html and not body_plain:
        body_plain = strip_html_tags(body_html)

    from_email = format_graph_email_address(payload.get("from"))
    to_email = format_graph_recipients(payload.get("toRecipients"))

    return apply_email_tag_details(str(credentials.email), EmailDetailsResponse(
        message_id=message_id,
        subject=str(payload.get("subject") or "(No Subject)"),
        from_email=from_email or "(Unknown Sender)",
        to_email=to_email or "(Unknown Recipient)",
        date=str(payload.get("receivedDateTime") or datetime.utcnow().isoformat()),
        sender_avatar_url=build_sender_avatar_url(from_email, size=256),
        body_plain=body_plain if body_plain else None,
        body_html=body_html if body_html else None,
    ))


async def mark_graph_email_as_read(credentials: AccountCredentials, message_id: str) -> None:
    parsed_message = parse_graph_message_id(message_id)
    if not parsed_message:
        raise HTTPException(status_code=400, detail="Invalid Graph message_id format")

    _folder_name, graph_message_id = parsed_message
    access_token = await get_access_token(credentials)
    context_token = account_request_context_var.set(credentials)
    try:
        await graph_api_patch(
            access_token,
            f"/me/messages/{quote(graph_message_id, safe='')}",
            {"isRead": True},
        )
    finally:
        account_request_context_var.reset(context_token)


async def mark_imap_email_as_read(credentials: AccountCredentials, message_id: str) -> None:
    try:
        folder_name, msg_id = message_id.split('-', 1)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid message_id format")

    access_token = await get_access_token(credentials)

    def _sync_mark_imap_email_as_read():
        imap_client = None
        try:
            imap_client = imap_pool.get_connection(credentials.email, access_token, require_account_proxy(credentials))
            credentials.proxy_url = str(getattr(imap_client, "account_proxy_url", credentials.proxy_url))
            imap_client.select(folder_name)
            status, _data = imap_client.store(msg_id, '+FLAGS.SILENT', r'(\Seen)')
            if status != 'OK':
                raise HTTPException(status_code=500, detail="Failed to mark email as read")
            imap_pool.return_connection(credentials.email, imap_client)
        except HTTPException:
            if imap_client:
                try:
                    imap_pool.return_connection(credentials.email, imap_client)
                except Exception:
                    pass
            raise
        except Exception as e:
            logger.error(f"Error marking email as read: {e}")
            if imap_client:
                try:
                    if hasattr(imap_client, 'state') and imap_client.state != 'LOGOUT':
                        imap_pool.return_connection(credentials.email, imap_client)
                except Exception:
                    pass
            raise HTTPException(status_code=500, detail="Failed to mark email as read")

    await asyncio.to_thread(_sync_mark_imap_email_as_read)


async def mark_email_as_read(credentials: AccountCredentials, message_id: str) -> None:
    """将邮件标记为已读，并清理该账户列表缓存。"""
    if normalize_account_auth_method(credentials.auth_method) == "graph":
        await mark_graph_email_as_read(credentials, message_id)
    else:
        await mark_imap_email_as_read(credentials, message_id)
    clear_email_cache(str(credentials.email))
    update_all_email_cached_read_state(str(credentials.email), message_id)
    await asyncio.to_thread(update_all_email_sqlite_read_state, str(credentials.email), message_id)


async def mark_email_as_read_after_view(credentials: AccountCredentials, message_id: str) -> None:
    try:
        await mark_email_as_read(credentials, message_id)
    except HTTPException as exc:
        logger.warning(
            "Failed to mark email as read for %s/%s: %s",
            credentials.email,
            message_id,
            exc.detail,
        )


async def get_email_details(credentials: AccountCredentials, message_id: str) -> EmailDetailsResponse:
    """获取邮件详细内容 - 优化版本"""
    account_email = str(credentials.email)
    # 命中正文缓存则直接返回，不再实时拉取（正文不可变；标签按当前状态实时套用）
    cached_body = await asyncio.to_thread(get_all_email_body_cache, account_email, message_id)
    if cached_body is not None:
        return apply_email_tag_details(account_email, build_email_details_from_body_cache(cached_body))

    if normalize_account_auth_method(credentials.auth_method) == "graph":
        details = await get_graph_email_details(credentials, message_id)
        await asyncio.to_thread(upsert_all_email_body_cache, account_email, details)
        return details

    # 解析复合message_id
    try:
        folder_name, msg_id = message_id.split('-', 1)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid message_id format")

    access_token = await get_access_token(credentials)

    def _sync_get_email_details():
        imap_client = None
        try:
            # 从连接池获取连接
            imap_client = imap_pool.get_connection(credentials.email, access_token, require_account_proxy(credentials))
            credentials.proxy_url = str(getattr(imap_client, "account_proxy_url", credentials.proxy_url))
            
            # 选择正确的文件夹
            imap_client.select(folder_name)
            
            # 只读取详情内容，不隐式设置 \Seen；打开详情后的已读状态由路由显式写入。
            status, msg_data = imap_client.fetch(msg_id, '(BODY.PEEK[])')
            
            if status != 'OK' or not msg_data:
                raise HTTPException(status_code=404, detail="Email not found")
            
            # 解析邮件
            raw_email = msg_data[0][1]
            msg = email.message_from_bytes(raw_email)
            
            # 提取基本信息
            subject = decode_header_value(msg.get('Subject', '(No Subject)'))
            from_email = decode_header_value(msg.get('From', '(Unknown Sender)'))
            to_email = decode_header_value(msg.get('To', '(Unknown Recipient)'))
            date_str = msg.get('Date', '')
            
            # 格式化日期
            try:
                if date_str:
                    date_obj = parsedate_to_datetime(date_str)
                    formatted_date = date_obj.isoformat()
                else:
                    formatted_date = datetime.now().isoformat()
            except:
                formatted_date = datetime.now().isoformat()
            
            # 提取邮件内容
            body_plain, body_html = extract_email_content(msg)

            # 归还连接到池中
            imap_pool.return_connection(credentials.email, imap_client)

            return apply_email_tag_details(str(credentials.email), EmailDetailsResponse(
                message_id=message_id,
                subject=subject,
                from_email=from_email,
                to_email=to_email,
                date=formatted_date,
                sender_avatar_url=build_sender_avatar_url(from_email, size=256),
                body_plain=body_plain if body_plain else None,
                body_html=body_html if body_html else None
            ))

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error getting email details: {e}")
            if imap_client:
                try:
                    # 如果出错，尝试归还连接
                    if hasattr(imap_client, 'state') and imap_client.state != 'LOGOUT':
                        imap_pool.return_connection(credentials.email, imap_client)
                except:
                    pass
            raise HTTPException(status_code=500, detail="Failed to retrieve email details")
    
    # 在线程池中运行同步代码
    details = await asyncio.to_thread(_sync_get_email_details)
    # 首次拉取后写入正文缓存，后续查看直接命中、不再实时拉取
    await asyncio.to_thread(upsert_all_email_body_cache, account_email, details)
    return details


# ============================================================================
# FastAPI应用和API端点
# ============================================================================

@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """
    FastAPI应用生命周期管理

    处理应用启动和关闭时的资源管理
    """
    # 应用启动
    logger.info("Starting Microsoft-Email-Manager...")
    logger.info(f"IMAP connection pool initialized with max_connections={MAX_CONNECTIONS}")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if ACCOUNTS_FILE.exists() and ACCOUNTS_FILE.is_dir():
        raise RuntimeError(f"Accounts path is a directory, expected a file: {ACCOUNTS_FILE}")
    if not ACCOUNTS_FILE.exists():
        ACCOUNTS_FILE.write_text("{}", encoding="utf-8")
        logger.info(f"Created empty accounts file at {ACCOUNTS_FILE}")
    if AUTH_FILE.exists() and AUTH_FILE.is_dir():
        raise RuntimeError(f"Auth path is a directory, expected a file: {AUTH_FILE}")
    if not AUTH_FILE.exists():
        _write_json_file(
            AUTH_FILE,
            {
                "admin_password_hash": "",
                "agreement_accepted": False,
                "agreement_accepted_at": None,
                "setup_mode": None,
                "updated_at": None,
            },
        )
    if SESSIONS_FILE.exists() and SESSIONS_FILE.is_dir():
        raise RuntimeError(f"Sessions path is a directory, expected a file: {SESSIONS_FILE}")
    if not SESSIONS_FILE.exists():
        _write_json_file(SESSIONS_FILE, {"sessions": {}})
    if API_KEYS_FILE.exists() and API_KEYS_FILE.is_dir():
        raise RuntimeError(f"API keys path is a directory, expected a file: {API_KEYS_FILE}")
    if not API_KEYS_FILE.exists():
        _write_json_file(API_KEYS_FILE, {"keys": {}, "usage_logs": []})
    if PUBLIC_SHARES_FILE.exists() and PUBLIC_SHARES_FILE.is_dir():
        raise RuntimeError(f"Public shares path is a directory, expected a file: {PUBLIC_SHARES_FILE}")
    if not PUBLIC_SHARES_FILE.exists():
        _write_json_file(PUBLIC_SHARES_FILE, {"shares": {}})
    if OPEN_ACCESS_SESSIONS_FILE.exists() and OPEN_ACCESS_SESSIONS_FILE.is_dir():
        raise RuntimeError(f"Open access sessions path is a directory, expected a file: {OPEN_ACCESS_SESSIONS_FILE}")
    if not OPEN_ACCESS_SESSIONS_FILE.exists():
        _write_json_file(OPEN_ACCESS_SESSIONS_FILE, {"sessions": {}, "failed_attempts": {}})
    if ADMIN_LOGIN_ATTEMPTS_FILE.exists() and ADMIN_LOGIN_ATTEMPTS_FILE.is_dir():
        raise RuntimeError(f"Admin login attempts path is a directory, expected a file: {ADMIN_LOGIN_ATTEMPTS_FILE}")
    if not ADMIN_LOGIN_ATTEMPTS_FILE.exists():
        _write_json_file(ADMIN_LOGIN_ATTEMPTS_FILE, {"attempts": {}})
    if ACCOUNT_HEALTH_FILE.exists() and ACCOUNT_HEALTH_FILE.is_dir():
        raise RuntimeError(f"Account health path is a directory, expected a file: {ACCOUNT_HEALTH_FILE}")
    if not ACCOUNT_HEALTH_FILE.exists():
        _write_json_file(ACCOUNT_HEALTH_FILE, {"accounts": {}})
    if ACCOUNT_CLASSIFICATIONS_FILE.exists() and ACCOUNT_CLASSIFICATIONS_FILE.is_dir():
        raise RuntimeError(f"Account classifications path is a directory, expected a file: {ACCOUNT_CLASSIFICATIONS_FILE}")
    if not ACCOUNT_CLASSIFICATIONS_FILE.exists():
        _write_json_file(ACCOUNT_CLASSIFICATIONS_FILE, ensure_builtin_classifications({}, get_effective_setup_mode(load_auth_settings()))[0])
    if EMAIL_TAGS_FILE.exists() and EMAIL_TAGS_FILE.is_dir():
        raise RuntimeError(f"Email tags path is a directory, expected a file: {EMAIL_TAGS_FILE}")
    if not EMAIL_TAGS_FILE.exists():
        _write_json_file(EMAIL_TAGS_FILE, {"emails": {}})
    if SITE_SETTINGS_FILE.exists() and SITE_SETTINGS_FILE.is_dir():
        raise RuntimeError(f"Site settings path is a directory, expected a file: {SITE_SETTINGS_FILE}")
    if not SITE_SETTINGS_FILE.exists():
        _write_json_file(SITE_SETTINGS_FILE, get_default_site_settings())
    if PROXY_POOL_FILE.exists() and PROXY_POOL_FILE.is_dir():
        raise RuntimeError(f"Proxy pool path is a directory, expected a file: {PROXY_POOL_FILE}")
    if not PROXY_POOL_FILE.exists():
        _write_json_file(PROXY_POOL_FILE, {"proxies": []})
    assign_missing_account_proxies()
    if ALL_EMAIL_SQLITE_FILE.exists() and ALL_EMAIL_SQLITE_FILE.is_dir():
        raise RuntimeError(f"All-email SQLite path is a directory, expected a file: {ALL_EMAIL_SQLITE_FILE}")
    initialize_all_email_sqlite()
    start_all_email_sqlite_auto_sync_scheduler()
    start_keepalive_scheduler()
    ICON_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cleanup_expired_sessions()
    cleanup_expired_open_access()
    cleanup_expired_admin_login_attempts()

    try:
        yield
    finally:
        # 应用关闭
        logger.info("Shutting down Microsoft-Email-Manager...")
        await stop_all_email_sqlite_auto_sync_scheduler()
        await stop_keepalive_scheduler()
        logger.info("Closing IMAP connection pool...")
        imap_pool.close_all_connections()
        logger.info("Application shutdown complete.")


app = FastAPI(
    title="Microsoft-Email-Manager API 服务",
    description="基于FastAPI和IMAP协议的高性能邮件管理系统",
    version="1.0.0",
    lifespan=lifespan
)


def get_cors_allow_origins() -> list[str]:
    raw_value = str(os.getenv("CORS_ALLOW_ORIGINS", "")).strip()
    if not raw_value:
        return []

    origins: list[str] = []
    for item in raw_value.split(","):
        candidate = item.strip()
        if not candidate:
            continue
        if candidate == "*":
            return ["*"]
        normalized = normalize_origin_value(candidate)
        if normalized:
            origins.append(normalized)
        else:
            logger.warning("Ignoring invalid CORS origin: %s", candidate)
    return origins


cors_allow_origins = get_cors_allow_origins()
if cors_allow_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_allow_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "X-API-Key", "Content-Type"],
    )

app.title = "Microsoft-Email-Manager API"
app.description = "Microsoft-Email-Manager 邮件管理后台服务"

@app.middleware("http")
async def site_access_middleware(request: Request, call_next):
    site_settings = load_site_settings()
    share_domain = site_settings.get("share_domain", "")
    share_domain_enabled = bool(site_settings.get("share_domain_enabled")) and bool(share_domain)
    request_host = get_request_host(request)
    path = request.url.path or "/"
    admin_path = get_admin_login_path(site_settings)

    if share_domain_enabled:
        on_share_domain = hosts_match(request_host, share_domain)
        if on_share_domain and not is_share_domain_allowed_path(path):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "This host only serves public share pages."}, status_code=404)
            return PlainTextResponse("Not Found", status_code=404)
        if not on_share_domain and (path == "/open" or path.startswith("/open/") or path == "/api/open" or path.startswith("/api/open/")):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Public share pages are restricted to the configured share domain."}, status_code=404)
            return PlainTextResponse("Not Found", status_code=404)

    if request.method not in SAFE_BROWSER_METHODS:
        csrf_violation = validate_browser_origin(request)
        if csrf_violation is not None:
            return csrf_violation

    if request.method in {"GET", "HEAD"} and (path == admin_path or path.startswith(admin_path + "/")):
        return html_file_response("index.html")

    return await call_next(request)


@app.middleware("http")
async def api_response_logging_middleware(request: Request, call_next):
    response = await call_next(request)

    if not getattr(request.state, "api_log_id", None):
        return response

    content_type = response.headers.get("content-type", "")
    if "json" not in content_type:
        return response

    body_bytes = b""
    try:
        async for chunk in response.body_iterator:
            if isinstance(chunk, str):
                body_bytes += chunk.encode("utf-8")
            else:
                body_bytes += chunk

        body = json.loads(body_bytes)
        summary = build_response_summary(request.url.path, request.method, body)
        if summary:
            log_id = request.state.api_log_id
            log_used_at = request.state.api_log_used_at
            data = load_api_keys_data()
            for entry in data.get("usage_logs", []):
                if entry.get("id") == log_id and entry.get("used_at") == log_used_at:
                    entry["response_summary"] = summary
                    break
            save_api_keys_data(data)
    except Exception:
        pass

    return Response(
        content=body_bytes,
        status_code=response.status_code,
        headers=dict(response.headers),
        media_type=response.media_type,
    )


# 挂载静态文件服务
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

@app.get("/api/auth/state")
async def auth_state(request: Request):
    settings = load_auth_settings()
    site_settings = load_site_settings()
    configured = auth_is_configured()
    return {
        "site_title": site_settings.get("home_title") or DEFAULT_HOME_TITLE,
        "admin_login_path": get_admin_login_path(site_settings),
        "configured": configured,
        "authenticated": is_authenticated_request(request) if configured else False,
        "agreement_required": True,
        "agreement_accepted": bool(settings.get("agreement_accepted", False)),
        "auth_mode": "setup" if not configured else "login",
        "turnstile": build_turnstile_client_config(site_settings),
    }


@app.post("/api/auth/setup")
async def auth_setup(payload: SetupPayload, request: Request):
    if auth_is_configured():
        raise HTTPException(status_code=409, detail="Admin password is already configured")
    if not payload.agreed_terms:
        raise HTTPException(status_code=400, detail="You must agree to the terms before continuing")
    setup_mode = normalize_setup_mode(payload.setup_mode)
    if not setup_mode:
        raise HTTPException(status_code=400, detail="Invalid setup mode")
    if setup_mode == "commercial":
        raise HTTPException(status_code=400, detail="商业授权版本暂未开放")
    admin_login_path = normalize_admin_login_path(payload.admin_login_path)
    save_auth_settings(
        {
            "admin_password_hash": hash_password(payload.password),
            "agreement_accepted": True,
            "agreement_accepted_at": datetime.utcnow().isoformat(),
            "setup_mode": setup_mode,
        }
    )
    reset_account_classifications_for_mode(setup_mode)
    site_settings = load_site_settings()
    save_site_settings(
        {
            **site_settings,
            "admin_login_path": admin_login_path,
        }
    )
    raw_token, expires_at = create_session_token()
    return make_session_response(
        {
            "ok": True,
            "configured": True,
            "admin_login_path": admin_login_path,
        },
        raw_token,
        expires_at,
        request,
    )


@app.post("/api/auth/login")
async def auth_login(payload: PasswordPayload, request: Request):
    settings = load_auth_settings()
    if not auth_is_configured():
        raise HTTPException(status_code=403, detail="Admin password is not configured yet")
    blocked_state = get_admin_login_block_state(request)
    if blocked_state:
        raise HTTPException(status_code=429, detail="Too many login attempts. Try again later.")
    await enforce_turnstile(request, payload.turnstile_token, "admin_login")
    if not verify_password(payload.password, settings.get("admin_password_hash")):
        failure_state = record_admin_login_failure(request)
        if failure_state.get("blocked_until"):
            raise HTTPException(status_code=429, detail="Too many login attempts. Try again later.")
        raise HTTPException(status_code=401, detail="Password is incorrect")
    clear_admin_login_failures(request)
    raw_token, expires_at = create_session_token()
    return make_session_response({"ok": True, "configured": True}, raw_token, expires_at, request)


@app.post("/api/auth/logout")
async def auth_logout(request: Request):
    delete_session(request.cookies.get(SESSION_COOKIE))
    response = JSONResponse({"ok": True})
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@app.get("/api/public/site-info")
async def get_public_site_info():
    site_settings = load_site_settings()
    return {
        "home_title": site_settings.get("home_title") or DEFAULT_HOME_TITLE,
        "home_intro": site_settings.get("home_intro") or DEFAULT_HOME_INTRO,
        "share_domain_enabled": bool(site_settings.get("share_domain_enabled", False)),
        "share_domain": site_settings.get("share_domain") or "",
    }


@app.get("/api/site-settings")
async def get_site_settings(request: Request):
    require_authenticated(request)
    site_settings = load_site_settings()
    admin_path = site_settings.get("admin_login_path") or DEFAULT_ADMIN_LOGIN_PATH
    return {
        **site_settings,
        "admin_login_url": f"{get_request_origin(request)}{admin_path}",
        "keepalive_state": get_keepalive_runtime_state(),
    }


@app.put("/api/site-settings")
async def update_site_settings(payload: SiteSettingsPayload, request: Request):
    require_authenticated(request)
    saved = save_site_settings(payload.dict())
    return {
        **saved,
        "admin_login_url": f"{get_request_origin(request)}{saved['admin_login_path']}",
        "keepalive_state": get_keepalive_runtime_state(),
    }


@app.get("/proxy-pool")
async def get_proxy_pool(request: Request):
    """读取代理池、账号占用关系和回退设置。"""
    require_authenticated(request)
    return build_proxy_pool_payload()


@app.post("/proxy-pool")
async def add_proxy_pool_entry(payload: ProxyPoolAddRequest, request: Request):
    """新增单个代理并立即获取出口 IP、国家与延迟。"""
    require_authenticated(request)
    try:
        normalized = normalize_proxy_url(payload.url)
        proxy_pool_store.upsert(normalized, payload.label or "", payload.country_override or "")
        result = await probe_and_store_proxy(normalized)
        assign_missing_account_proxies()
        return result
    except ProxyValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/proxy-pool/bulk")
async def add_proxy_pool_entries(payload: ProxyPoolBulkAddRequest, request: Request):
    """批量新增代理，每条独立探测，避免一个坏代理中断整批。"""
    require_authenticated(request)
    result = await add_proxy_pool_items(payload.text)
    result["account_assignment"] = assign_missing_account_proxies()
    return result


@app.put("/proxy-pool")
async def update_proxy_pool_entry(payload: ProxyPoolUpdateRequest, request: Request):
    """维护代理地址、备注、国家覆盖和启用状态。"""
    require_authenticated(request)
    current = proxy_pool_store.get(payload.id)
    if not current:
        raise HTTPException(status_code=404, detail="代理不存在")
    usage = build_proxy_usage_map()
    if usage.get(str(current.get("url") or "")) and normalize_proxy_url(payload.url) != normalize_proxy_url(current.get("url")):
        raise HTTPException(status_code=409, detail="该代理已被邮箱占用，不能直接修改地址；请先重新绑定相关邮箱")
    try:
        updated = proxy_pool_store.update(
            payload.id,
            payload.url,
            payload.label or "",
            payload.country_override or "",
            payload.enabled,
        )
        # “保存并探测”必须同步刷新新地址的出口信息，否则新 URL 无法参与分配。
        probed = await probe_and_store_proxy(str(updated.get("url") or payload.url))
        assign_missing_account_proxies()
        return probed
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ProxyValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/proxy-pool/toggle")
async def toggle_proxy_pool_entry(payload: ProxyPoolToggleRequest, request: Request):
    """快速启用或停用代理；停用只影响后续分配。"""
    require_authenticated(request)
    current = proxy_pool_store.get(payload.id)
    if not current:
        raise HTTPException(status_code=404, detail="代理不存在")
    return proxy_pool_store.update(
        payload.id,
        str(current.get("url") or ""),
        str(current.get("label") or ""),
        str(current.get("country_override") or ""),
        payload.enabled,
    )


@app.post("/proxy-pool/delete")
async def delete_proxy_pool_entry(payload: ProxyPoolIdRequest, request: Request):
    """删除未被邮箱占用的代理。"""
    require_authenticated(request)
    current = proxy_pool_store.get(payload.id)
    if not current:
        raise HTTPException(status_code=404, detail="代理不存在")
    used_by = build_proxy_usage_map().get(str(current.get("url") or ""), [])
    if used_by:
        raise HTTPException(status_code=409, detail=f"代理仍被 {len(used_by)} 个邮箱占用，不能删除")
    if not proxy_pool_store.remove(payload.id):
        raise HTTPException(status_code=404, detail="代理不存在")
    return {"ok": True, "id": payload.id}


@app.post("/proxy-pool/probe")
async def probe_single_proxy(payload: ProxyPoolIdRequest, request: Request):
    """重新探测单个代理。"""
    require_authenticated(request)
    current = proxy_pool_store.get(payload.id)
    if not current:
        raise HTTPException(status_code=404, detail="代理不存在")
    return await probe_and_store_proxy(str(current.get("url") or ""))


@app.post("/proxy-pool/probe-all")
async def probe_all_proxies(request: Request):
    """并发刷新全部代理的出口与延迟。"""
    require_authenticated(request)
    entries = proxy_pool_store.list()
    semaphore = asyncio.Semaphore(4)

    async def probe_one(entry: dict[str, Any]) -> dict[str, Any]:
        async with semaphore:
            return await probe_and_store_proxy(str(entry.get("url") or ""))

    results = await asyncio.gather(*(probe_one(entry) for entry in entries), return_exceptions=True)
    successful = 0
    failed = 0
    errors: list[str] = []
    for result in results:
        if isinstance(result, Exception):
            failed += 1
            errors.append(str(result))
        elif result.get("ok"):
            successful += 1
        else:
            failed += 1
            errors.append(str(result.get("last_error") or result.get("url") or "探测失败"))
    account_assignment = assign_missing_account_proxies()
    return {
        "total": len(entries),
        "successful": successful,
        "failed": failed,
        "errors": errors[:20],
        "account_assignment": account_assignment,
        "pool": build_proxy_pool_payload(),
    }


@app.get("/proxy-pool/settings")
async def get_proxy_pool_settings(request: Request):
    require_authenticated(request)
    settings = load_site_settings()
    return get_proxy_fallback_settings(settings)


@app.put("/proxy-pool/settings")
async def update_proxy_pool_settings(payload: ProxyFallbackSettingsPayload, request: Request):
    """保存代理不可用后的同国家回退开关与失败阈值。"""
    require_authenticated(request)
    settings = load_site_settings()
    saved = save_site_settings({
        **settings,
        "proxy_fallback_enabled": payload.enabled,
        "proxy_fallback_threshold": payload.threshold,
    })
    return get_proxy_fallback_settings(saved)


@app.get("/api/api-keys")
async def list_api_keys(request: Request):
    require_authenticated(request)
    data = load_api_keys_data()
    keys = [
        build_api_key_public_record(key_id, meta)
        for key_id, meta in data.get("keys", {}).items()
        if isinstance(meta, dict)
    ]
    keys.sort(key=lambda item: item.get("created_at") or "", reverse=True)

    usage_logs = data.get("usage_logs", [])
    usage_logs = [log for log in usage_logs if isinstance(log, dict)]
    usage_logs.sort(key=lambda item: item.get("used_at") or "", reverse=True)

    return {
        "keys": keys,
        "usage_logs": usage_logs[:120],
    }


@app.post("/api/api-keys")
async def create_api_key(payload: ApiKeyCreatePayload, request: Request):
    require_authenticated(request)

    now = datetime.utcnow()
    expires_mode = (payload.expires_mode or "never").strip().lower()
    request_mode = (payload.request_mode or "unlimited").strip().lower()

    if expires_mode not in {"never", "fixed"}:
        raise HTTPException(status_code=400, detail="expires_mode must be never or fixed")
    if request_mode not in {"unlimited", "fixed"}:
        raise HTTPException(status_code=400, detail="request_mode must be unlimited or fixed")

    expires_at: datetime | None = None
    if expires_mode == "fixed":
        if payload.expires_at is None:
            raise HTTPException(status_code=400, detail="expires_at is required when expires_mode=fixed")
        expires_at = normalize_utc_datetime(payload.expires_at)
        if expires_at <= now:
            raise HTTPException(status_code=400, detail="expires_at must be later than now")

    max_requests: int | None = None
    if request_mode == "fixed":
        if payload.max_requests is None:
            raise HTTPException(status_code=400, detail="max_requests is required when request_mode=fixed")
        max_requests = int(payload.max_requests)
        if max_requests < 1:
            raise HTTPException(status_code=400, detail="max_requests must be at least 1")

    raw_key = f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    key_id = secrets.token_hex(8)
    prefix = f"{raw_key[:12]}..."

    data = load_api_keys_data()
    data.setdefault("keys", {})[key_id] = {
        "name": payload.name.strip(),
        "prefix": prefix,
        "key_hash": hash_api_key(raw_key),
        "created_at": now.isoformat(),
        "expires_at": expires_at.isoformat() if expires_at else None,
        "never_expires": expires_mode == "never",
        "unlimited_requests": request_mode == "unlimited",
        "max_requests": max_requests,
        "used_requests": 0,
        "last_used_at": None,
        "revoked_at": None,
    }
    save_api_keys_data(data)

    return {
        "api_key": raw_key,
        "key": build_api_key_public_record(key_id, data["keys"][key_id]),
        "message": "API Key created successfully. This key is shown only once.",
    }


@app.delete("/api/api-keys/{key_id}")
async def revoke_api_key(key_id: str, request: Request):
    require_authenticated(request)
    data = load_api_keys_data()
    keys = data.get("keys", {})
    meta = keys.get(key_id)
    if not isinstance(meta, dict):
        raise HTTPException(status_code=404, detail="API key not found")

    meta["revoked_at"] = datetime.utcnow().isoformat()
    keys[key_id] = meta
    data["keys"] = keys
    save_api_keys_data(data)

    return {
        "ok": True,
        "key": build_api_key_public_record(key_id, meta),
        "message": "API key revoked successfully.",
    }


@app.delete("/api/api-keys/{key_id}/permanent")
async def delete_api_key(key_id: str, request: Request):
    require_authenticated(request)
    data = load_api_keys_data()
    keys = data.get("keys", {})
    meta = keys.get(key_id)
    if not isinstance(meta, dict):
        raise HTTPException(status_code=404, detail="API key not found")
    if not meta.get("revoked_at"):
        raise HTTPException(status_code=409, detail="Only revoked API keys can be deleted permanently")

    keys.pop(key_id, None)
    data["keys"] = keys
    usage_logs = data.get("usage_logs", [])
    data["usage_logs"] = [
        log for log in usage_logs
        if not isinstance(log, dict) or log.get("key_id") != key_id
    ]
    save_api_keys_data(data)

    return {
        "ok": True,
        "deleted_key_id": key_id,
        "message": "API key deleted permanently.",
    }


@app.get("/api/public-shares/{email_id}")
async def get_public_share_config(email_id: str, request: Request):
    require_authenticated(request)
    await get_account_credentials(email_id)
    meta = get_public_share_meta(email_id)
    return build_public_share_record(email_id, meta, request)


@app.put("/api/public-shares/{email_id}")
async def update_public_share_config(email_id: str, payload: PublicShareConfigPayload, request: Request):
    require_authenticated(request)
    await get_account_credentials(email_id)

    now = datetime.utcnow()
    expires_mode = (payload.expires_mode or "never").strip().lower()
    if expires_mode not in {"never", "fixed"}:
        raise HTTPException(status_code=400, detail="expires_mode must be never or fixed")
    if payload.clear_password and payload.access_password:
        raise HTTPException(status_code=400, detail="clear_password cannot be combined with access_password")

    expires_at: datetime | None = None
    if payload.enabled and expires_mode == "fixed":
        if payload.expires_at is None:
            raise HTTPException(status_code=400, detail="expires_at is required when expires_mode=fixed")
        expires_at = normalize_utc_datetime(payload.expires_at)
        if expires_at <= now:
            raise HTTPException(status_code=400, detail="expires_at must be later than now")

    new_password = (payload.access_password or "").strip()
    if new_password and len(new_password) < 8:
        raise HTTPException(status_code=400, detail="Access password must be at least 8 characters")

    data = load_public_shares_data()
    shares = data.setdefault("shares", {})
    existing_meta = shares.get(email_id, {})
    existing_meta = existing_meta if isinstance(existing_meta, dict) else {}

    password_hash = existing_meta.get("password_hash", "")
    password_updated_at = existing_meta.get("password_updated_at")
    password_changed = False

    if payload.clear_password:
        password_hash = ""
        password_updated_at = now.isoformat()
        password_changed = True
    elif new_password:
        password_hash = hash_password(new_password)
        password_updated_at = now.isoformat()
        password_changed = True

    shares[email_id] = {
        "enabled": bool(payload.enabled),
        "expires_at": expires_at.isoformat() if expires_at else None,
        "password_hash": password_hash,
        "password_updated_at": password_updated_at,
        "created_at": existing_meta.get("created_at") or now.isoformat(),
        "updated_at": now.isoformat(),
    }
    data["shares"] = shares
    save_public_shares_data(data)

    if not payload.enabled or password_changed:
        revoke_open_access_sessions(email_id)

    return build_public_share_record(email_id, shares[email_id], request)


@app.get("/api/open/emails/{email_id}/status")
async def get_open_email_status(email_id: str, request: Request):
    meta = get_public_share_meta(email_id)
    if not is_public_share_active(meta):
        raise HTTPException(status_code=404, detail="Public page unavailable")
    await get_account_credentials(email_id)
    site_settings = load_site_settings()

    return {
        "email_id": email_id,
        "status": "active",
        "expires_at": meta.get("expires_at"),
        "requires_password": bool(meta.get("password_hash")),
        "access_granted": not bool(meta.get("password_hash")) or bool(get_open_access_session(request, email_id)),
        "public_url": build_public_share_url(request, email_id),
        "turnstile": build_public_turnstile_client_config(site_settings),
    }


@app.post("/api/open/emails/{email_id}/access")
async def create_open_email_access(email_id: str, payload: PublicShareAccessPayload, request: Request):
    meta = get_public_share_meta(email_id)
    if not is_public_share_active(meta):
        raise HTTPException(status_code=404, detail="Public page unavailable")
    await get_account_credentials(email_id)

    if not meta.get("password_hash"):
        return {"ok": True, "requires_password": False}

    blocked_state = get_open_access_block_state(email_id, request)
    if blocked_state:
        raise HTTPException(status_code=429, detail="Too many password attempts. Try again later.")

    await enforce_turnstile(request, payload.turnstile_token, "public_access")
    if not verify_password(payload.password, meta.get("password_hash")):
        failure_state = record_open_access_failure(email_id, request)
        if parse_stored_datetime(failure_state.get("blocked_until")):
            raise HTTPException(status_code=429, detail="Too many password attempts. Try again later.")
        raise HTTPException(status_code=401, detail="Access password is incorrect")

    clear_open_access_failures(email_id, request)
    raw_token, expires_at = create_open_access_session(email_id, meta)
    response = JSONResponse(
        {
            "ok": True,
            "expires_at": expires_at,
            "access_granted": True,
        }
    )
    max_age = max(60, int((parse_stored_datetime(expires_at) - datetime.utcnow()).total_seconds()))
    response.set_cookie(
        get_public_share_cookie_name(email_id),
        raw_token,
        max_age=max_age,
        expires=max_age,
        httponly=True,
        samesite="lax",
        secure=request_uses_https(request),
        path="/",
    )
    return response


@app.get("/api/open/emails/{email_id}", response_model=EmailListResponse)
async def get_open_emails(
    request: Request,
    email_id: str,
    folder: str = Query("all", regex="^(inbox|junk|all)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    refresh: bool = Query(False, description="强制刷新缓存")
):
    require_public_share_access(request, email_id)
    credentials = await get_account_credentials(email_id)
    response = await list_emails(credentials, folder, page, page_size, refresh)
    return filter_email_list_response_by_recipient(response, credentials.email)


@app.get("/api/open/emails/{email_id}/{message_id}", response_model=EmailDetailsResponse)
async def get_open_email_detail(email_id: str, message_id: str, request: Request):
    require_public_share_access(request, email_id)
    credentials = await get_account_credentials(email_id)
    details = await get_email_details(credentials, message_id)
    if not email_matches_recipient(details, credentials.email):
        raise HTTPException(status_code=404, detail="Email not found")
    await mark_email_as_read_after_view(credentials, message_id)
    return details


@app.get("/accounts", response_model=AccountListResponse)
async def get_accounts(
    request: Request,
    page: int = Query(1, ge=1, description="页码，从1开始"),
    page_size: int = Query(10, ge=1, le=500, description="每页数量，范围1-500"),
    email_search: Optional[str] = Query(None, description="邮箱账号模糊搜索"),
    email_domain: Optional[str] = Query(None, description="按邮箱后缀精确过滤，例如 outlook.com"),
    tag_search: Optional[str] = Query(None, description="标签模糊搜索"),
    category_search: Optional[str] = Query(None, description="分类模糊搜索，可匹配中英文名称和 key"),
    category_key: Optional[str] = Query(None, description="按分类 key 精确过滤"),
    tag_key: Optional[str] = Query(None, description="按标签 key 精确过滤"),
    health_status: Optional[str] = Query(None, description="按健康状态分组过滤：healthy/degraded/error/unchecked"),
):
    """获取所有已加载的邮箱账户列表，支持分页和搜索"""
    require_authenticated(request, allow_api_key=True)
    return await get_all_accounts(page, page_size, email_search, email_domain, tag_search, category_search, category_key, tag_key, health_status)


@app.get("/classifications", response_model=ClassificationCatalogResponse)
async def get_classifications(request: Request):
    require_authenticated(request, allow_api_key=True)
    return get_classification_catalog_response()


@app.post("/classifications/categories", response_model=ClassificationOption)
async def create_category(payload: ClassificationCreateRequest, request: Request):
    require_authenticated(request, allow_api_key=True)
    return upsert_classification_item("categories", payload)


@app.post("/classifications/tags", response_model=ClassificationOption)
async def create_tag_definition(payload: ClassificationCreateRequest, request: Request):
    require_authenticated(request, allow_api_key=True)
    return upsert_classification_item("tags", payload)


@app.delete("/classifications/categories/{category_key}", response_model=ActionResponse)
async def delete_category(category_key: str, request: Request):
    require_authenticated(request, allow_api_key=True)
    normalized_key = build_classification_key(category_key)
    remove_classification_item("categories", normalized_key)
    remove_account_category_references(normalized_key)
    return ActionResponse(message="Category deleted successfully.", key=normalized_key)


@app.delete("/classifications/tags/{tag_key}", response_model=ActionResponse)
async def delete_tag_definition(tag_key: str, request: Request):
    require_authenticated(request, allow_api_key=True)
    normalized_key = build_classification_key(tag_key)
    remove_classification_item("tags", normalized_key)
    remove_tag_references(normalized_key)
    clear_email_cache()
    return ActionResponse(message="Tag deleted successfully.", key=normalized_key)


@app.post("/accounts/validate", response_model=AccountResponse)
async def validate_account(credentials: AccountCredentials, request: Request):
    """验证邮箱账户配置及其账号级代理。"""
    require_authenticated(request, allow_api_key=True)
    credentials.category_key = normalize_account_category_key(credentials.category_key)
    credentials.tag_keys = normalize_account_tag_keys(credentials.tag_keys, credentials.tags)
    credentials.tags = list(credentials.tag_keys)
    validate_catalog_references(credentials.category_key, credentials.tag_keys, load_account_classifications_data())

    if credentials.proxy_url:
        proxy_url = await prepare_requested_account_proxy(str(credentials.email), credentials.proxy_url)
        ensure_proxy_binding_is_unique(str(credentials.email), proxy_url)
    else:
        proxy_url = resolve_proxy_for_account(str(credentials.email))
    credentials.proxy_url = proxy_url
    credentials.proxy_group_key = normalize_email_alias_key(str(credentials.email))

    await validate_account_credentials(credentials)
    return AccountResponse(
        email_id=credentials.email,
        message="Account connection verified successfully."
    )


@app.post("/accounts", response_model=AccountResponse)
async def register_account(credentials: AccountCredentials, request: Request):
    """注册或更新邮箱账户，并原子绑定唯一账号级代理。"""
    require_authenticated(request, allow_api_key=True)
    try:
        credentials.auth_method = normalize_account_auth_method(credentials.auth_method)
        credentials.category_key = normalize_account_category_key(credentials.category_key)
        credentials.tag_keys = normalize_account_tag_keys(credentials.tag_keys, credentials.tags)
        credentials.tags = list(credentials.tag_keys)
        validate_catalog_references(credentials.category_key, credentials.tag_keys, load_account_classifications_data())

        # 注册先用预留占用代理；网络验证期间，回退和历史补齐不会拿到同一出口。
        reservation_token = ""
        try:
            async with account_registration_lock:
                if credentials.proxy_url:
                    proxy_url = await prepare_requested_account_proxy(str(credentials.email), credentials.proxy_url)
                else:
                    proxy_url = resolve_proxy_for_account(str(credentials.email))
                reservation_token = reserve_proxy_binding(str(credentials.email), proxy_url)
                credentials.proxy_url = proxy_url
                credentials.proxy_group_key = normalize_email_alias_key(str(credentials.email))

                health_record = await validate_account_credentials(credentials)
                ensure_proxy_binding_is_unique(str(credentials.email), proxy_url)
                await save_account_credentials(credentials.email, credentials)
                save_account_health_record(credentials.email, health_record)
        finally:
            release_proxy_binding(str(credentials.email), reservation_token)

        return AccountResponse(
            email_id=credentials.email,
            message="Account verified and saved successfully."
        )

    except HTTPException:
        raise
    except ProxyValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as e:
        logger.error(f"Error registering account: {e}")
        raise HTTPException(status_code=500, detail="Account registration failed")


@app.post("/accounts/health-check")
async def run_accounts_health_check(request: Request):
    require_authenticated(request, allow_api_key=True)
    return start_account_health_check()


@app.get("/accounts/health-check")
async def get_accounts_health_check_status(request: Request):
    require_authenticated(request, allow_api_key=True)
    return get_account_health_check_state()


@app.delete("/accounts/health-check")
async def cancel_accounts_health_check(request: Request):
    """取消后台正在运行的账户健康检查任务"""
    require_authenticated(request, allow_api_key=True)
    return await cancel_account_health_check()


@app.get("/accounts/{email_id}/credential-formats", response_model=AccountCredentialFormatsResponse)
async def get_account_credential_formats(email_id: str, request: Request):
    """获取邮箱账户的常用复制格式"""
    require_authenticated(request)
    credentials = await get_account_credentials(email_id)
    return AccountCredentialFormatsResponse(
        email_id=str(credentials.email),
        auth_method=normalize_account_auth_method(credentials.auth_method),
        client_id=credentials.client_id,
        graph_format=f"{credentials.email}----password----{credentials.client_id}----{credentials.refresh_token}",
        imap_legacy_format=f"{credentials.email}----placeholder_password----{credentials.refresh_token}----{credentials.client_id}",
    )


@app.get("/all-emails", response_model=AllEmailListResponse)
async def get_all_emails(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    search: Optional[str] = Query(None, max_length=200),
    date_from: Optional[str] = Query(None, max_length=40),
    date_to: Optional[str] = Query(None, max_length=40),
    category: Optional[str] = Query(None, max_length=100),
    tag: Optional[str] = Query(None, max_length=100),
    read_status: Optional[str] = Query(None, max_length=20),
    filter_aliases: bool = Query(True, description="仅返回收件人匹配所属账户的邮件（过滤别名邮件）"),
    refresh: bool = Query(False, description="强制刷新缓存"),
):
    """从 SQLite 本地索引获取全部账户邮件，按收件时间倒序聚合。"""
    require_authenticated(request, allow_api_key=True)
    return await list_all_account_emails(
        page,
        page_size,
        search,
        date_from,
        date_to,
        refresh,
        category,
        tag,
        read_status,
        filter_aliases,
    )


@app.post("/all-emails/refresh-sqlite", response_model=AllEmailSqliteRefreshStatusResponse)
async def refresh_all_emails_sqlite(
    request: Request,
    payload: Optional[AllEmailSqliteRefreshRequest] = None,
):
    """启动后台任务，按账户最新时间戳增量刷新全部邮件到 SQLite。"""
    require_authenticated(request, allow_api_key=True)
    sync_settings = get_all_email_sqlite_sync_settings()
    return await start_all_email_sqlite_refresh(
        concurrency=sync_settings["concurrency"],
        trigger="manual",
        retention_days=sync_settings["retention_days"],
    )


@app.get("/all-emails/refresh-sqlite/status", response_model=AllEmailSqliteRefreshStatusResponse)
async def get_all_emails_sqlite_refresh_status(request: Request):
    """获取全部邮件 SQLite 后台刷新状态。"""
    require_authenticated(request, allow_api_key=True)
    return get_all_email_sqlite_refresh_status()


@app.get("/emails/{email_id}", response_model=EmailListResponse)
async def get_emails(
    request: Request,
    email_id: str,
    folder: str = Query("all", regex="^(inbox|junk|all)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    refresh: bool = Query(False, description="强制刷新缓存"),
    filter_aliases: bool = Query(False, description="仅返回收件人匹配当前账户的邮件")
):
    """获取邮件列表"""
    require_authenticated(request, allow_api_key=True)
    credentials = await get_account_credentials(email_id)
    response = await list_emails(credentials, folder, page, page_size, refresh)
    if filter_aliases:
        return filter_email_list_response_by_recipient(response, credentials.email)
    return response


@app.get("/emails/{email_id}/dual-view")
async def get_dual_view_emails(
    request: Request,
    email_id: str,
    inbox_page: int = Query(1, ge=1),
    junk_page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100)
):
    require_authenticated(request, allow_api_key=True)
    """获取双栏视图邮件（收件箱和垃圾箱）"""
    credentials = await get_account_credentials(email_id)
    
    # 并行获取收件箱和垃圾箱邮件
    inbox_response = await list_emails(credentials, "inbox", inbox_page, page_size)
    junk_response = await list_emails(credentials, "junk", junk_page, page_size)
    
    return DualViewEmailResponse(
        email_id=email_id,
        inbox_emails=inbox_response.emails,
        junk_emails=junk_response.emails,
        inbox_total=inbox_response.total_emails,
        junk_total=junk_response.total_emails
    )


@app.put("/accounts/{email_id}/classification", response_model=AccountResponse)
async def update_account_classification(email_id: str, payload: UpdateAccountClassificationRequest, request: Request):
    """更新账户分类和标签"""
    require_authenticated(request, allow_api_key=True)
    try:
        # 检查账户是否存在
        credentials = await get_account_credentials(email_id)

        category_key = normalize_account_category_key(payload.category_key)
        tag_keys = normalize_account_tag_keys(payload.tag_keys, payload.tags)
        validate_catalog_references(category_key, tag_keys, load_account_classifications_data())

        credentials.category_key = category_key
        credentials.tag_keys = tag_keys
        credentials.tags = list(tag_keys)

        # 只更新分类字段，避免把同时轮换的 Token 或代理回退结果覆盖掉。
        with account_data_mutation():
            accounts = _read_json_file(ACCOUNTS_FILE, {})
            accounts = accounts if isinstance(accounts, dict) else {}
            account_data = accounts.get(email_id)
            if not isinstance(account_data, dict):
                raise HTTPException(status_code=404, detail=f"Account {email_id} not found")
            account_data["category_key"] = category_key
            account_data["tag_keys"] = tag_keys
            account_data.pop("tags", None)
            accounts[email_id] = account_data
            _write_json_file(ACCOUNTS_FILE, accounts)
        clear_all_email_query_cache()

        return AccountResponse(
            email_id=email_id,
            message="Account classification updated successfully."
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating account classification: {e}")
        raise HTTPException(status_code=500, detail="Failed to update account classification")


@app.put("/accounts/{email_id}/tags", response_model=AccountResponse)
async def update_account_tags_legacy(email_id: str, payload: UpdateAccountClassificationRequest, request: Request):
    return await update_account_classification(email_id, payload, request)

@app.get("/emails/{email_id}/{message_id}", response_model=EmailDetailsResponse)
async def get_email_detail(email_id: str, message_id: str, request: Request):
    require_authenticated(request, allow_api_key=True)
    """获取邮件详细内容"""
    credentials = await get_account_credentials(email_id)
    details = await get_email_details(credentials, message_id)
    await mark_email_as_read_after_view(credentials, message_id)
    return details


@app.put("/emails/{email_id}/{message_id}/tags", response_model=EmailTagUpdateResponse)
async def update_email_tags(email_id: str, message_id: str, payload: UpdateEmailTagsRequest, request: Request):
    require_authenticated(request, allow_api_key=True)
    await get_account_credentials(email_id)

    tag_keys = normalize_account_tag_keys(payload.tag_keys, payload.tags)
    catalog = load_account_classifications_data()
    validate_catalog_references(None, tag_keys, catalog)
    set_email_tag_keys(email_id, message_id, tag_keys)
    clear_all_email_query_cache()
    clear_email_cache(email_id)

    return EmailTagUpdateResponse(
        email_id=email_id,
        message_id=message_id,
        message="Email tags updated successfully.",
        tag_keys=tag_keys,
        tag_details=resolve_tag_options(tag_keys, catalog),
    )


def purge_account_related_data(email_id: str) -> bool:
    """删除邮箱账户及其关联数据（健康记录、公开分享、邮件标签、开放访问会话、SQLite 邮件与缓存）。

    返回 True 表示账户存在并已删除；False 表示 accounts.json 中不存在该账户。
    """
    with account_data_mutation():
        accounts = _read_json_file(ACCOUNTS_FILE, {})
        accounts = accounts if isinstance(accounts, dict) else {}
        if email_id not in accounts:
            return False
        del accounts[email_id]
        _write_json_file(ACCOUNTS_FILE, accounts)

    remove_account_health_record(email_id)
    public_shares_data = load_public_shares_data()
    if email_id in public_shares_data.get("shares", {}):
        del public_shares_data["shares"][email_id]
        save_public_shares_data(public_shares_data)
    email_tags_data = load_email_tags_data()
    if email_id in email_tags_data.get("emails", {}):
        del email_tags_data["emails"][email_id]
        save_email_tags_data(email_tags_data)
    revoke_open_access_sessions(email_id)
    # 删除该邮箱已同步到 SQLite 的邮件正文与索引，并清理内存中的邮件缓存
    delete_all_email_sqlite_account(email_id)
    clear_email_cache(email_id)
    clear_all_email_query_cache()
    return True


@app.delete("/accounts/{email_id}", response_model=AccountResponse)
async def delete_account(email_id: str, request: Request):
    """删除邮箱账户"""
    require_authenticated(request, allow_api_key=True)
    try:
        # 检查账户是否存在
        await get_account_credentials(email_id)

        if not purge_account_related_data(email_id):
            raise HTTPException(status_code=404, detail="Account not found")

        return AccountResponse(
            email_id=email_id,
            message="Account deleted successfully."
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting account: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete account")


@app.post("/accounts/batch-delete", response_model=AccountBatchDeleteResponse)
async def batch_delete_accounts(payload: AccountBatchDeleteRequest, request: Request):
    """批量删除邮箱账户，同时清理各账户接收的邮件等关联数据"""
    require_authenticated(request, allow_api_key=True)

    # 去重并保持前端传入顺序，避免同一账户重复删除
    email_ids = _dedupe_preserve_order([str(item or "").strip() for item in payload.email_ids if str(item or "").strip()])
    if not email_ids:
        raise HTTPException(status_code=400, detail="email_ids must not be empty")

    deleted: list[str] = []
    failed: dict[str, str] = {}
    for email_id in email_ids:
        try:
            if purge_account_related_data(email_id):
                deleted.append(email_id)
            else:
                failed[email_id] = "Account not found"
        except Exception as exc:
            logger.error(f"Error deleting account {email_id}: {exc}")
            failed[email_id] = str(exc)

    return AccountBatchDeleteResponse(
        requested=len(email_ids),
        deleted=deleted,
        failed=failed,
        message=f"已删除 {len(deleted)} 个邮箱账户" + (f"，{len(failed)} 个失败" if failed else ""),
    )


@app.get("/open/emails/{email_id}")
async def open_email_page(email_id: str):
    return html_file_response("open.html")

@app.get("/")
async def root(request: Request):
    """根路径：未初始化时进入安装页，初始化后显示网站主页"""
    site_settings = load_site_settings()
    share_domain = site_settings.get("share_domain", "")
    share_domain_enabled = bool(site_settings.get("share_domain_enabled")) and bool(share_domain)
    if share_domain_enabled and hosts_match(get_request_host(request), share_domain):
        if not auth_is_configured():
            return PlainTextResponse("Not Found", status_code=404)
        return html_file_response("home.html")
    if not auth_is_configured():
        return html_file_response("index.html")
    return html_file_response("home.html")

@app.delete("/cache/{email_id}")
async def clear_cache(email_id: str, request: Request):
    """清除指定邮箱的缓存"""
    require_authenticated(request, allow_api_key=True)
    clear_email_cache(email_id)
    clear_all_email_query_cache()
    return {"message": f"Cache cleared for {email_id}"}

@app.delete("/cache")
async def clear_all_cache(request: Request):
    """清除所有缓存"""
    require_authenticated(request, allow_api_key=True)
    clear_email_cache()
    clear_all_email_query_cache()
    return {"message": "All cache cleared"}

@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(STATIC_DIR / "assets" / "logo.png")


def build_domain_icon_svg(domain: str) -> bytes:
    label_source = (domain.split(".", 1)[0] or "?").strip()
    label = (label_source[:1] or "?").upper()
    safe_label = html_lib.escape(label)
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 128 128">
<rect width="128" height="128" rx="28" fill="#ffffff"/>
<rect x="1.5" y="1.5" width="125" height="125" rx="26.5" fill="none" stroke="#dbe1ea" stroke-width="3"/>
<text x="64" y="78" text-anchor="middle" font-size="58" font-family="Arial, sans-serif" font-weight="700" fill="#111111">{safe_label}</text>
</svg>"""
    return svg.encode("utf-8")


def get_domain_icon_cache_paths(domain: str, size: int) -> tuple[Path, Path]:
    cache_key = hashlib.sha256(f"{domain}:{size}".encode("utf-8")).hexdigest()[:24]
    return (
        ICON_CACHE_DIR / f"{cache_key}.bin",
        ICON_CACHE_DIR / f"{cache_key}.json",
    )


def resolve_local_domain_icon_path(domain: str) -> Path | None:
    normalized_domain = normalize_hostname(domain)
    if not normalized_domain:
        return None

    host = normalized_domain.split(":", 1)[0].strip().lower()
    for filename, suffixes in LOCAL_DOMAIN_ICON_RULES:
        if any(host == suffix or host.endswith("." + suffix) for suffix in suffixes):
            icon_path = ICON_ASSET_DIR / filename
            if icon_path.exists():
                return icon_path
    return None


async def fetch_remote_domain_icon(domain: str, size: int) -> tuple[bytes | None, str | None]:
    sources = [
        f"https://www.google.com/s2/favicons?sz={size}&domain_url={quote(f'https://{domain}', safe='')}",
        f"https://icons.duckduckgo.com/ip3/{quote(domain, safe='')}.ico",
    ]
    headers = {
        "User-Agent": "Microsoft-Email-Manager/1.0",
        "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    }
    # 出站请求统一走站点设置中配置的代理（未配置则直连）
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=False, headers=headers, proxies=to_httpx_proxy_url(get_network_proxy_url()) if get_network_proxy_url() else None) as client:
        for url in sources:
            try:
                response = await client.get(url)
            except httpx.HTTPError:
                continue

            content_type = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
            if response.status_code == 200 and response.content and (content_type.startswith("image/") or url.endswith(".ico")):
                return response.content, content_type or "image/x-icon"
    return None, None


@app.get("/icons/domain/{domain}", include_in_schema=False)
async def get_cached_domain_icon(domain: str, size: int = Query(128, ge=16, le=256)):
    normalized_domain = normalize_icon_domain(domain)
    if not normalized_domain:
        return Response(content=build_domain_icon_svg(domain), media_type="image/svg+xml")

    local_icon_path = resolve_local_domain_icon_path(normalized_domain)
    if local_icon_path is not None:
        return FileResponse(local_icon_path, media_type="image/svg+xml")

    cache_file, meta_file = get_domain_icon_cache_paths(normalized_domain, size)
    if cache_file.exists() and meta_file.exists():
        try:
            metadata = _read_json_file(meta_file, {"content_type": "image/png"})
            return FileResponse(cache_file, media_type=metadata.get("content_type") or "image/png")
        except Exception:
            logger.warning("Failed to read cached icon metadata for %s", normalized_domain)

    content, content_type = await fetch_remote_domain_icon(normalized_domain, size)
    if content and content_type:
        cache_file.write_bytes(content)
        _write_json_file(meta_file, {"content_type": content_type, "updated_at": datetime.utcnow().isoformat()})
        return FileResponse(cache_file, media_type=content_type)

    return Response(content=build_domain_icon_svg(normalized_domain), media_type="image/svg+xml")

@app.get("/api")
async def api_status(request: Request):
    auth_context = require_authenticated(request, allow_api_key=True)
    """API状态检查"""
    return {
        "message": "Microsoft-Email-Manager API 服务正在运行",
        "version": "1.0.0",
        "authentication": {
            "type": auth_context.get("auth_type"),
            "supports_session_cookie": True,
            "supports_api_key": True,
            "header_authorization": "Authorization: Bearer <API_KEY>",
            "header_alt": "X-API-Key: <API_KEY>",
        },
        "endpoints": {
            "auth_state": "GET /api/auth/state",
            "auth_setup": "POST /api/auth/setup",
            "auth_login": "POST /api/auth/login",
            "auth_logout": "POST /api/auth/logout",
            "list_api_keys": "GET /api/api-keys",
            "create_api_key": "POST /api/api-keys",
            "revoke_api_key": "DELETE /api/api-keys/{key_id}",
            "delete_api_key": "DELETE /api/api-keys/{key_id}/permanent",
            "get_accounts": "GET /accounts",
            "register_account": "POST /accounts",
            "get_classifications": "GET /classifications",
            "create_category": "POST /classifications/categories",
            "create_tag": "POST /classifications/tags",
            "update_account_classification": "PUT /accounts/{email_id}/classification",
            "get_emails": "GET /emails/{email_id}?refresh=true",
            "get_dual_view_emails": "GET /emails/{email_id}/dual-view",
            "get_email_detail": "GET /emails/{email_id}/{message_id}",
            "update_email_tags": "PUT /emails/{email_id}/{message_id}/tags",
            "clear_cache": "DELETE /cache/{email_id}",
            "clear_all_cache": "DELETE /cache"
        }
    }


# ============================================================================
# 启动配置
# ============================================================================

if __name__ == "__main__":
    import uvicorn

    # 启动配置
    HOST = "0.0.0.0"
    PORT = 8000

    logger.info(f"Starting Microsoft-Email-Manager on {HOST}:{PORT}")
    logger.info("Access the web interface at: http://localhost:8000")
    logger.info("Access the API documentation at: http://localhost:8000/docs")

    uvicorn.run(
        app,
        host=HOST,
        port=PORT,
        log_level="info",
        access_log=True
    )
