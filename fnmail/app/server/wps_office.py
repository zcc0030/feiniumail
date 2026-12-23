# -*- coding: utf-8 -*-
"""金山在线文档 / WPS 集成模块（三模式：个人版官方 Skill + WPS 365 开放平台 OAuth + WebOffice v3 回调）。

设计说明：
- 100% Python 3 标准库实现，零第三方依赖。
- 模式一（personal）：对接金山文档官方免费 Skill CLI（kdocs-cli v2.10.3，kdocs-app/kdocs-skill），
  面向普通 WPS 个人账号，无需 AppID/AppKey、无需回调地址、无需公网 IP、无需商业高级版许可。
- 模式二（kdocs）：对接 WPS 开放平台 v7 云文档（open.wps.cn / openapi.wps.cn，需 WPS 365 商业高级版租户权限），
  兼容旧版金山文档开放平台 v1（developer.kdocs.cn）。
- 模式三（weboffice）：对接 WPS WebOffice 开放平台 v3 回调协议（solution.wps.cn / open.wps.cn），
  文件原件与多版本历史均保留在 NAS 本地，通过 WPS-2 签名校验保护回调接口，
  支持三阶段保存、单阶段表单保存、重命名、版本历史与控制台探针（fnmailprobe1）。
- AppKey、AppSecret、Token、wps_sid 统一使用主密钥加密后存入 meta 表。
"""
import base64
import email.parser
import email.utils
import hashlib
import hmac
import io
import json
import mimetypes
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import google_office
import mailparser
import repo
import security

KDOCS_CLI_VERSION = "2.10.3"
KDOCS_CLI_CDN_BASE = "https://wpsai.wpscdn.cn/skillhub/pro/v2.10.3/releases/"
KDOCS_CLI_SHA256 = {
    "linux-amd64": "65911acfbdc4e89a98e166165260fd268a30a73e6b9f9320af2a2042f0d533af",
    "linux-arm64": "d2dd248d09f62bc405559009d232e8d9fc2e1464e7ff2ad1375f3179464cd343",
    "darwin-amd64": "1eca16089d7256752b187dabf1728d1d61bd82bc5bd912e1aecc5db6dc378a12",
    "darwin-arm64": "a95b4c9d8c29585fffdb71d215fd8196421e278f18a9c202d932a1557c871deb",
}
PERSONAL_TOKEN_META_KEY = "wps_personal_skill_token"
PERSONAL_UPLOAD_EXTS = (
    "doc", "docx", "xls", "xlsx", "ppt", "pptx", "pdf", "md", "txt",
    "html", "xml", "zip", "png", "jpg", "jpeg", "csv", "json",
    "dps", "et", "wps", "gif",
)

WPS365_AUTH_URL = "https://openapi.wps.cn/oauth2/auth"
WPS365_TOKEN_URL = "https://openapi.wps.cn/oauth2/token"
WPS365_API_BASE = "https://openapi.wps.cn/v7"
DEFAULT_WPS365_SCOPES = "kso.drive.readwrite,kso.file.readwrite"

LEGACY_KDOCS_AUTH_URL = "https://developer.kdocs.cn/h5/auth"
LEGACY_KDOCS_TOKEN_URL = "https://developer.kdocs.cn/api/v1/oauth2/access_token"
LEGACY_KDOCS_REFRESH_URL = "https://developer.kdocs.cn/api/v1/oauth2/refresh_token"
LEGACY_KDOCS_API_BASE = "https://developer.kdocs.cn/api/v1/openapi"
LEGACY_KDOCS_SCOPES = (
    "user_basic,access_personal_files,create_personal_files,"
    "download_personal_files,remove_personal_files"
)

KDOCS_AUTH_URL = LEGACY_KDOCS_AUTH_URL
KDOCS_TOKEN_URL = LEGACY_KDOCS_TOKEN_URL
KDOCS_REFRESH_URL = LEGACY_KDOCS_REFRESH_URL
KDOCS_API_BASE = LEGACY_KDOCS_API_BASE
DEFAULT_KDOCS_SCOPES = DEFAULT_WPS365_SCOPES
DEFAULT_KDOCS_FOLDER = u"FeiniuMail 在线编辑"
DEFAULT_WEBOFFICE_DOMAIN = "https://o.wpsgo.com"
DEFAULT_SAVE_SUBFOLDER = u"编辑保存"
PROBE_FILE_ID = "fnmailprobe1"
DEFAULT_USER_ID = "fnmail1"
DEFAULT_USER_NAME = u"肥牛邮箱用户"

CONFIG_META_KEY = "wps_office_config"
TOKEN_META_KEY = "wps_kdocs_token"
HTTP_TIMEOUT = 45
FILE_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,46}$")
UPLOAD_TOKEN_RE = re.compile(r"^[0-9a-f]{16,64}$")
BAD_WPS_NAME_RE = re.compile(r'[\\/|":*?<>`\x00-\x1f]')

_TOKEN_LOCK = threading.Lock()
_FS_LOCK = threading.Lock()
_CLI_INSTALL_LOCK = threading.Lock()
_PERSONAL_LOGIN_LOCK = threading.Lock()
_PERSONAL_LOGIN_STATE = {}

WPS_KINDS = {
    "w": {
        "kind": "w",
        "office_type": "w",
        "label": u"金山文字 (Writer)",
        "short_label": u"Writer",
        "icon": u"📘",
        "default_ext": "docx",
        "extensions": (
            "docx", "doc", "docm", "dot", "dotx", "dotm", "wps", "wpt",
            "odt", "rtf", "txt", "md", "markdown", "html", "htm", "xml",
        ),
    },
    "s": {
        "kind": "s",
        "office_type": "s",
        "label": u"金山表格 (Spreadsheet)",
        "short_label": u"Spreadsheet",
        "icon": u"📗",
        "default_ext": "xlsx",
        "extensions": (
            "xlsx", "xls", "xlsm", "xltx", "xlt", "xltm", "et", "ett",
            "ods", "fods", "csv", "tsv",
        ),
    },
    "p": {
        "kind": "p",
        "office_type": "p",
        "label": u"金山演示 (Presentation)",
        "short_label": u"Presentation",
        "icon": u"📙",
        "default_ext": "pptx",
        "extensions": (
            "pptx", "ppt", "pptm", "potx", "pot", "potm",
            "ppsx", "pps", "ppsm", "dps", "dpt", "odp",
        ),
    },
    "f": {
        "kind": "f",
        "office_type": "f",
        "label": u"金山 PDF",
        "short_label": u"PDF",
        "icon": u"📕",
        "default_ext": "pdf",
        "extensions": ("pdf", "ofd"),
    },
    "o": {
        "kind": "o",
        "office_type": "o",
        "label": u"金山智能文档",
        "short_label": u"智能文档",
        "icon": u"📄",
        "default_ext": "otl",
        "extensions": ("otl",),
    },
    "d": {
        "kind": "d",
        "office_type": "d",
        "label": u"金山多维表格",
        "short_label": u"多维表格",
        "icon": u"📊",
        "default_ext": "dbt",
        "extensions": ("dbt",),
    },
}

EXT_TO_WPS_KIND = {}
for _k, _meta in WPS_KINDS.items():
    for _ext in _meta["extensions"]:
        EXT_TO_WPS_KIND[_ext] = _k


class WpsOfficeError(Exception):
    def __init__(self, message, status=400, code=None):
        Exception.__init__(self, message)
        self.message = message
        self.status = int(status)
        self.code = code


# --------------------------------------------------------------------------- 文件名 / 类型


def _ext_of(filename):
    text = str(filename or "").strip()
    if "." not in text:
        return ""
    return text.rsplit(".", 1)[1].strip().lower()


def safe_wps_filename(name, fallback="document.docx"):
    text = google_office.safe_filename(name, fallback=fallback)
    text = BAD_WPS_NAME_RE.sub("_", text).strip() or fallback
    if len(text) > 200:
        stem, dot, ext = text.rpartition(".")
        if dot:
            text = stem[: 200 - len(ext) - 1] + "." + ext
        else:
            text = text[:200]
    return text


def detect_wps_kind(filename, content_type=""):
    ext = _ext_of(filename)
    if ext in EXT_TO_WPS_KIND:
        return EXT_TO_WPS_KIND[ext]
    ctype = str(content_type or "").split(";", 1)[0].strip().lower()
    if ctype == "application/pdf":
        return "f"
    if ctype in (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel",
        "text/csv",
        "text/tab-separated-values",
        "application/vnd.oasis.opendocument.spreadsheet",
    ):
        return "s"
    if ctype in (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.ms-powerpoint",
        "application/vnd.oasis.opendocument.presentation",
    ):
        return "p"
    if ctype in (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/msword",
        "application/rtf",
        "application/vnd.oasis.opendocument.text",
    ) or ctype.startswith("text/"):
        return "w"
    return ""


def _mime_for_filename(filename, fallback="application/octet-stream"):
    ctype = mimetypes.guess_type(str(filename or ""))[0]
    if ctype:
        return ctype
    ext = _ext_of(filename)
    mapping = {
        "wps": "application/vnd.ms-works",
        "wpt": "application/vnd.ms-works",
        "et": "application/vnd.ms-excel",
        "ett": "application/vnd.ms-excel",
        "dps": "application/vnd.ms-powerpoint",
        "dpt": "application/vnd.ms-powerpoint",
        "ofd": "application/ofd",
        "otl": "application/octet-stream",
        "dbt": "application/octet-stream",
    }
    return mapping.get(ext, fallback or "application/octet-stream")


def _export_formats_for(orig_filename, wps_kind, mode=""):
    ext = _ext_of(orig_filename) or WPS_KINDS.get(wps_kind, {}).get("default_ext", "bin")
    mime = _mime_for_filename(orig_filename)
    label_map = {
        "docx": u"Word 文档 (.docx)",
        "doc": u"Word 97-2003 (.doc)",
        "wps": u"WPS 文字 (.wps)",
        "xlsx": u"Excel 表格 (.xlsx)",
        "xls": u"Excel 97-2003 (.xls)",
        "et": u"WPS 表格 (.et)",
        "pptx": u"PowerPoint 演示 (.pptx)",
        "ppt": u"PowerPoint 97-2003 (.ppt)",
        "dps": u"WPS 演示 (.dps)",
        "pdf": u"PDF 文档 (.pdf)",
        "ofd": u"OFD 版式文档 (.ofd)",
        "csv": u"CSV 表格 (.csv)",
        "txt": u"纯文本 (.txt)",
        "md": u"Markdown (.md)",
    }
    formats = [{"ext": ext, "label": label_map.get(ext, u"原格式 (.%s)" % ext), "mime": mime}]
    if mode == "personal" and wps_kind == "w":
        seen = {ext}
        for alt_ext, alt_mime in (
            ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            ("pdf", "application/pdf"),
        ):
            if alt_ext not in seen:
                formats.append({"ext": alt_ext, "label": label_map[alt_ext], "mime": alt_mime})
                seen.add(alt_ext)
    return formats


def _build_download_name(orig_filename, target_ext="", custom_filename=""):
    raw_name = str(custom_filename or "").strip() or str(orig_filename or "document")
    cleaned = safe_wps_filename(raw_name, fallback="document")
    ext = str(target_ext or "").strip().lstrip(".").lower()
    if ext and _ext_of(cleaned) != ext:
        stem = cleaned.rsplit(".", 1)[0] if "." in cleaned else cleaned
        cleaned = safe_wps_filename("%s.%s" % (stem, ext), fallback="document." + ext)
    return cleaned


def _sha1_bytes(raw):
    return hashlib.sha1(raw or b"").hexdigest().lower()


def _normalize_http_url(url, default=""):
    text = str(url or "").strip().rstrip("/")
    if not text:
        return default
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise WpsOfficeError(u"地址必须是合法的 http:// 或 https:// URL", 400)
    return text


def _normalize_weboffice_callback_base(raw_url):
    text = str(raw_url or "").strip().rstrip("/")
    if not text:
        return ""
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise WpsOfficeError(u"公网回调基础地址必须是合法的 http:// 或 https:// URL", 400)
    path = (parsed.path or "").rstrip("/")
    for suffix in ("/api/wps/weboffice/v3/3rd", "/api/wps/weboffice", "/v3/3rd"):
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)]
            break
    return "%s://%s%s" % (parsed.scheme, parsed.netloc, path.rstrip("/"))


def _normalize_proxy_url(proxy_url):
    try:
        return google_office._normalize_proxy_url(proxy_url)
    except google_office.GoogleOfficeError as exc:
        raise WpsOfficeError(exc.message, exc.status)


# --------------------------------------------------------------------------- 配置与令牌


def _load_meta_json(ctx, key):
    raw = ctx.db.meta_get(key, "")
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _save_meta_json(ctx, key, obj):
    ctx.db.meta_set(key, json.dumps(obj, ensure_ascii=False))


def _decrypt_optional(ctx, blob):
    if not blob:
        return ""
    try:
        return security.decrypt_str(ctx.secret, blob)
    except Exception:
        return ""


def _normalize_oauth_redirect_uri(raw_url):
    text = str(raw_url or "").strip()
    if not text:
        return ""
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise WpsOfficeError(u"OAuth 回调地址必须是合法的 http:// 或 https:// URL", 400)
    return text


def _normalize_kdocs_scopes(raw_scopes, api_version="v7"):
    items = [s for s in re.split(r"[,\s]+", str(raw_scopes or "").strip()) if s]
    joined = ",".join(items)
    if api_version != "v1":
        if not joined or joined == LEGACY_KDOCS_SCOPES or "access_personal_files" in items:
            return DEFAULT_WPS365_SCOPES
        return joined
    if not joined or joined == DEFAULT_WPS365_SCOPES:
        return LEGACY_KDOCS_SCOPES
    return joined


def get_config(ctx):
    data = _load_meta_json(ctx, CONFIG_META_KEY)
    mode = str(data.get("mode") or "personal").strip().lower()
    if mode not in ("personal", "kdocs", "weboffice"):
        mode = "personal"
    api_ver = str(data.get("kdocs_api_version") or "v7").strip().lower()
    if api_ver not in ("v7", "v1"):
        api_ver = "v7"
    return {
        "mode": mode,
        "personal_cli_path": str(data.get("personal_cli_path") or "").strip(),
        "kdocs_api_version": api_ver,
        "kdocs_app_id": str(data.get("kdocs_app_id") or "").strip(),
        "kdocs_app_key": _decrypt_optional(ctx, data.get("kdocs_app_key_enc") or ""),
        "kdocs_folder_name": str(data.get("kdocs_folder_name") or DEFAULT_KDOCS_FOLDER).strip() or DEFAULT_KDOCS_FOLDER,
        "kdocs_scopes": _normalize_kdocs_scopes(data.get("kdocs_scopes"), api_version=api_ver),
        "kdocs_redirect_uri": str(data.get("kdocs_redirect_uri") or "").strip(),
        "weboffice_app_id": str(data.get("weboffice_app_id") or "").strip(),
        "weboffice_app_secret": _decrypt_optional(ctx, data.get("weboffice_app_secret_enc") or ""),
        "weboffice_callback_base": str(data.get("weboffice_callback_base") or "").strip().rstrip("/"),
        "weboffice_domain": str(data.get("weboffice_domain") or DEFAULT_WEBOFFICE_DOMAIN).strip().rstrip("/") or DEFAULT_WEBOFFICE_DOMAIN,
        "weboffice_jssdk_url": str(data.get("weboffice_jssdk_url") or "").strip(),
        "proxy_url": str(data.get("proxy_url") or "").strip(),
        "default_save_subfolder": str(data.get("default_save_subfolder") or DEFAULT_SAVE_SUBFOLDER).strip() or DEFAULT_SAVE_SUBFOLDER,
    }


def _get_token_record(ctx):
    data = _load_meta_json(ctx, TOKEN_META_KEY)
    return {
        "access_token": _decrypt_optional(ctx, data.get("access_token_enc") or ""),
        "refresh_token": _decrypt_optional(ctx, data.get("refresh_token_enc") or ""),
        "expires_at": int(data.get("expires_at") or 0),
        "user_name": str(data.get("user_name") or ""),
        "user_id": str(data.get("user_id") or ""),
        "drive_id": str(data.get("drive_id") or ""),
        "authorized_at": int(data.get("authorized_at") or 0),
    }


def _save_token_record(
    ctx,
    access_token,
    refresh_token,
    expires_at,
    user_name="",
    user_id="",
    drive_id="",
    authorized_at=None,
):
    _save_meta_json(
        ctx,
        TOKEN_META_KEY,
        {
            "access_token_enc": security.encrypt_str(ctx.secret, access_token) if access_token else "",
            "refresh_token_enc": security.encrypt_str(ctx.secret, refresh_token) if refresh_token else "",
            "expires_at": int(expires_at or 0),
            "user_name": str(user_name or ""),
            "user_id": str(user_id or ""),
            "drive_id": str(drive_id or ""),
            "authorized_at": int(authorized_at or time.time()),
        },
    )


def _get_personal_token_record(ctx):
    data = _load_meta_json(ctx, PERSONAL_TOKEN_META_KEY)
    return {
        "token": _decrypt_optional(ctx, data.get("token_enc") or ""),
        "wps_sid": _decrypt_optional(ctx, data.get("wps_sid_enc") or ""),
        "user_name": str(data.get("user_name") or ""),
        "user_id": str(data.get("user_id") or ""),
        "drive_id": str(data.get("drive_id") or ""),
        "auth_source": str(data.get("auth_source") or ""),
        "authorized_at": int(data.get("authorized_at") or 0),
    }


def _save_personal_token_record(
    ctx,
    token="",
    wps_sid="",
    user_name="",
    user_id="",
    drive_id="",
    auth_source="",
    authorized_at=None,
):
    _save_meta_json(
        ctx,
        PERSONAL_TOKEN_META_KEY,
        {
            "token_enc": security.encrypt_str(ctx.secret, token) if token else "",
            "wps_sid_enc": security.encrypt_str(ctx.secret, wps_sid) if wps_sid else "",
            "user_name": str(user_name or ""),
            "user_id": str(user_id or ""),
            "drive_id": str(drive_id or ""),
            "auth_source": str(auth_source or ""),
            "authorized_at": int(authorized_at if authorized_at is not None else time.time()),
        },
    )


def save_config(ctx, payload):
    payload = payload or {}
    current = _load_meta_json(ctx, CONFIG_META_KEY)
    mode = str(payload.get("mode") if "mode" in payload else (current.get("mode") or "personal")).strip().lower()
    if mode not in ("personal", "kdocs", "weboffice"):
        raise WpsOfficeError(u"不支持的金山文档模式：%s" % mode, 400)

    personal_cli_path = str(
        payload.get("personal_cli_path") if "personal_cli_path" in payload else (current.get("personal_cli_path") or "")
    ).strip()

    kdocs_api_version = str(
        payload.get("kdocs_api_version") if "kdocs_api_version" in payload else (current.get("kdocs_api_version") or "v7")
    ).strip().lower()
    if kdocs_api_version not in ("v7", "v1"):
        raise WpsOfficeError(u"不支持的金山文档接口版本：%s" % kdocs_api_version, 400)

    kdocs_app_id = str(payload.get("kdocs_app_id") if "kdocs_app_id" in payload else (current.get("kdocs_app_id") or "")).strip()
    kdocs_folder_name = str(
        payload.get("kdocs_folder_name") if "kdocs_folder_name" in payload else (current.get("kdocs_folder_name") or DEFAULT_KDOCS_FOLDER)
    ).strip() or DEFAULT_KDOCS_FOLDER
    kdocs_scopes = _normalize_kdocs_scopes(
        payload.get("kdocs_scopes") if "kdocs_scopes" in payload else current.get("kdocs_scopes"),
        api_version=kdocs_api_version,
    )
    kdocs_redirect_uri = _normalize_oauth_redirect_uri(
        payload.get("kdocs_redirect_uri") if "kdocs_redirect_uri" in payload else (current.get("kdocs_redirect_uri") or "")
    )

    wo_app_id = str(
        payload.get("weboffice_app_id") if "weboffice_app_id" in payload else (current.get("weboffice_app_id") or "")
    ).strip()
    wo_callback_base = _normalize_weboffice_callback_base(
        payload.get("weboffice_callback_base") if "weboffice_callback_base" in payload else (current.get("weboffice_callback_base") or "")
    )
    wo_domain = _normalize_http_url(
        payload.get("weboffice_domain") if "weboffice_domain" in payload else (current.get("weboffice_domain") or DEFAULT_WEBOFFICE_DOMAIN),
        default=DEFAULT_WEBOFFICE_DOMAIN,
    )
    wo_jssdk_url = str(
        payload.get("weboffice_jssdk_url") if "weboffice_jssdk_url" in payload else (current.get("weboffice_jssdk_url") or "")
    ).strip()
    if wo_jssdk_url:
        wo_jssdk_url = _normalize_http_url(wo_jssdk_url)

    proxy_url = _normalize_proxy_url(
        payload.get("proxy_url") if "proxy_url" in payload else (current.get("proxy_url") or "")
    )
    subfolder_raw = str(
        payload.get("default_save_subfolder") if "default_save_subfolder" in payload else (current.get("default_save_subfolder") or DEFAULT_SAVE_SUBFOLDER)
    ).strip() or DEFAULT_SAVE_SUBFOLDER
    try:
        subfolder_clean = "/".join(google_office._validate_nas_subfolder(subfolder_raw))
    except google_office.GoogleOfficeError as exc:
        raise WpsOfficeError(exc.message, exc.status)

    old_kdocs_app_id = str(current.get("kdocs_app_id") or "").strip()
    kdocs_key_enc = current.get("kdocs_app_key_enc") or ""
    if "kdocs_app_key" in payload and str(payload.get("kdocs_app_key") or "").strip():
        kdocs_key_enc = security.encrypt_str(ctx.secret, str(payload.get("kdocs_app_key")).strip())
    elif payload.get("clear_kdocs_app_key"):
        kdocs_key_enc = ""

    wo_secret_enc = current.get("weboffice_app_secret_enc") or ""
    if "weboffice_app_secret" in payload and str(payload.get("weboffice_app_secret") or "").strip():
        wo_secret_enc = security.encrypt_str(ctx.secret, str(payload.get("weboffice_app_secret")).strip())
    elif payload.get("clear_weboffice_app_secret"):
        wo_secret_enc = ""

    # 若变更了金山文档 APPID，清空旧 OAuth 令牌
    if old_kdocs_app_id and kdocs_app_id and old_kdocs_app_id != kdocs_app_id:
        ctx.db.meta_set(TOKEN_META_KEY, "")

    _save_meta_json(
        ctx,
        CONFIG_META_KEY,
        {
            "mode": mode,
            "personal_cli_path": personal_cli_path,
            "kdocs_api_version": kdocs_api_version,
            "kdocs_app_id": kdocs_app_id,
            "kdocs_app_key_enc": kdocs_key_enc,
            "kdocs_folder_name": kdocs_folder_name,
            "kdocs_scopes": kdocs_scopes,
            "kdocs_redirect_uri": kdocs_redirect_uri,
            "weboffice_app_id": wo_app_id,
            "weboffice_app_secret_enc": wo_secret_enc,
            "weboffice_callback_base": wo_callback_base,
            "weboffice_domain": wo_domain,
            "weboffice_jssdk_url": wo_jssdk_url,
            "proxy_url": proxy_url,
            "default_save_subfolder": subfolder_clean,
        },
    )

    if "personal_wps_sid" in payload or payload.get("clear_personal_wps_sid"):
        ptok = _get_personal_token_record(ctx)
        if ptok["token"] or ptok["authorized_at"]:
            new_sid = "" if payload.get("clear_personal_wps_sid") else str(payload.get("personal_wps_sid") or "").strip()
            if new_sid or payload.get("clear_personal_wps_sid"):
                _save_personal_token_record(
                    ctx,
                    token=ptok["token"],
                    wps_sid=new_sid,
                    user_name=ptok["user_name"],
                    user_id=ptok["user_id"],
                    drive_id=ptok["drive_id"],
                    auth_source=ptok["auth_source"],
                    authorized_at=ptok["authorized_at"],
                )

    if wo_app_id and wo_secret_enc:
        _ensure_probe_session(ctx)
    return public_status(ctx)


def disconnect(ctx, mode=""):
    target = str(mode or "").strip().lower()
    if target in ("", "kdocs"):
        ctx.db.meta_set(TOKEN_META_KEY, "")
    if target in ("", "personal"):
        ctx.db.meta_set(PERSONAL_TOKEN_META_KEY, "")
        _cancel_personal_login_proc(ctx)
        kr_dir = os.path.join(kdocs_cli_home(ctx), ".kdocs-cli")
        if os.path.isdir(kr_dir):
            shutil.rmtree(kr_dir, ignore_errors=True)
    return public_status(ctx)


def public_status(ctx):
    cfg = get_config(ctx)
    tok = _get_token_record(ctx)
    ptok = _get_personal_token_record(ctx)
    cli_path = _resolve_kdocs_cli_path(ctx)
    personal_cli_installed = bool(cli_path)
    personal_authorized = bool(ptok.get("token") or (ptok.get("authorized_at") and personal_cli_installed))
    kdocs_configured = bool(cfg["kdocs_app_id"] and cfg["kdocs_app_key"])
    kdocs_authorized = bool(kdocs_configured and (tok.get("refresh_token") or tok.get("access_token")))
    wo_configured = bool(cfg["weboffice_app_id"] and cfg["weboffice_app_secret"])
    mode = cfg["mode"]
    if mode == "personal":
        configured = personal_cli_installed
        ready = personal_authorized
        authorized = personal_authorized
        user_name = ptok.get("user_name") or ""
        user_id = ptok.get("user_id") or ""
    elif mode == "kdocs":
        configured = kdocs_configured
        ready = bool(kdocs_configured and kdocs_authorized)
        authorized = kdocs_authorized
        user_name = tok.get("user_name") or ""
        user_id = tok.get("user_id") or ""
    else:
        configured = wo_configured
        ready = wo_configured
        authorized = False
        user_name = ""
        user_id = ""
    return {
        "mode": mode,
        "configured": bool(configured),
        "ready": bool(ready),
        "authorized": bool(authorized),
        "personal_cli_installed": personal_cli_installed,
        "personal_cli_version": KDOCS_CLI_VERSION,
        "personal_cli_path": cfg["personal_cli_path"],
        "personal_cli_resolved": os.path.basename(cli_path) if cli_path else "",
        "personal_authorized": personal_authorized,
        "personal_has_sid": bool(ptok.get("wps_sid")),
        "personal_auth_source": ptok.get("auth_source") or "",
        "personal_user_name": ptok.get("user_name") or "",
        "personal_user_id": ptok.get("user_id") or "",
        "kdocs_configured": kdocs_configured,
        "kdocs_authorized": kdocs_authorized,
        "kdocs_api_version": cfg["kdocs_api_version"],
        "kdocs_redirect_uri": cfg["kdocs_redirect_uri"],
        "weboffice_configured": wo_configured,
        "user_name": user_name,
        "user_id": user_id,
        "kdocs_app_id": cfg["kdocs_app_id"],
        "has_kdocs_app_key": bool(cfg["kdocs_app_key"]),
        "kdocs_folder_name": cfg["kdocs_folder_name"],
        "kdocs_scopes": cfg["kdocs_scopes"],
        "weboffice_app_id": cfg["weboffice_app_id"],
        "has_weboffice_app_secret": bool(cfg["weboffice_app_secret"]),
        "weboffice_callback_base": cfg["weboffice_callback_base"],
        "weboffice_gateway_url": (cfg["weboffice_callback_base"] + "/api/wps/weboffice") if cfg["weboffice_callback_base"] else "",
        "weboffice_domain": cfg["weboffice_domain"],
        "weboffice_jssdk_url": cfg["weboffice_jssdk_url"],
        "probe_file_id": PROBE_FILE_ID,
        "proxy_url": cfg["proxy_url"],
        "default_save_subfolder": cfg["default_save_subfolder"],
    }


# --------------------------------------------------------------------------- HTTP 工具


def _http_request(ctx, method, url, headers=None, data=None, timeout=HTTP_TIMEOUT):
    cfg = get_config(ctx)
    proxy_url = cfg.get("proxy_url") or ""
    handlers = []
    if proxy_url:
        handlers.append(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, data=data, headers=dict(headers or {}), method=method.upper())
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(resp.getcode() or 200), dict(resp.info().items()), resp.read()
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read()
        except Exception:
            pass
        return int(exc.code or 500), dict(exc.headers.items()) if exc.headers else {}, body
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
        hint = u"（当前未配置代理，如网络受限可在设置中填写 HTTP 代理）" if not proxy_url else u"（当前代理：%s）" % proxy_url
        raise WpsOfficeError(u"无法连接金山文档服务器：%s %s" % (exc, hint), 502)


def _decode_json_bytes(raw):
    if not raw:
        return {}
    try:
        obj = json.loads(raw.decode("utf-8", errors="replace"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _raise_kdocs_error(status, raw, fallback=u"金山文档接口调用失败"):
    data = _decode_json_bytes(raw)
    msg = str(data.get("msg") or data.get("message") or data.get("error") or data.get("result") or "").strip()
    code = data.get("code")
    if status == 401 or code in (20001, 20002, 20003, 40001, 40100, 10001):
        raise WpsOfficeError(u"金山文档授权已失效（%s），请重新授权绑定" % (msg or code or status), 401)
    if msg:
        detail = u"%s（%s）" % (fallback, msg)
    elif raw:
        detail = u"%s（HTTP %s）" % (fallback, status)
    else:
        detail = u"%s（HTTP %s）" % (fallback, status)
    raise WpsOfficeError(detail, 502 if status >= 500 else 400)


# --------------------------------------------------------------------------- 模式一：金山文档个人版（官方 kdocs-cli Skill）


def kdocs_cli_home(ctx):
    return os.path.join(ctx.data_dir, "kdocs_cli_home")


def kdocs_cli_bin_dir(ctx):
    return os.path.join(ctx.data_dir, "bin")


def _ctx_login_key(ctx):
    return os.path.realpath(ctx.data_dir)


def _resolve_kdocs_cli_path(ctx):
    cfg = get_config(ctx)
    custom = str(cfg.get("personal_cli_path") or "").strip()
    if custom and os.path.isfile(custom) and os.access(custom, os.X_OK):
        return custom
    managed = os.path.join(kdocs_cli_bin_dir(ctx), "kdocs-cli")
    if os.path.isfile(managed) and os.access(managed, os.X_OK):
        return managed
    found = shutil.which("kdocs-cli")
    if found and os.path.isfile(found) and os.access(found, os.X_OK):
        return found
    return ""


def _detect_kdocs_cli_platform():
    sys_name = sys.platform.lower()
    if sys_name.startswith("linux"):
        os_key = "linux"
    elif sys_name == "darwin":
        os_key = "darwin"
    else:
        raise WpsOfficeError(u"当前操作系统（%s）暂不支持自动下载 kdocs-cli，请在高级选项中手动指定可执行文件路径" % sys.platform, 400)
    machine = (platform.machine() or "").strip().lower()
    if machine in ("x86_64", "amd64"):
        arch_key = "amd64"
    elif machine in ("aarch64", "arm64"):
        arch_key = "arm64"
    else:
        raise WpsOfficeError(u"当前 CPU 架构（%s）暂不支持自动下载 kdocs-cli，请在高级选项中手动指定可执行文件路径" % machine, 400)
    return "%s-%s" % (os_key, arch_key)


def ensure_kdocs_cli(ctx, force=False):
    with _CLI_INSTALL_LOCK:
        if not force:
            existing = _resolve_kdocs_cli_path(ctx)
            if existing:
                return existing
        plat = _detect_kdocs_cli_platform()
        expected_sha = KDOCS_CLI_SHA256.get(plat) or ""
        if not expected_sha:
            raise WpsOfficeError(u"未找到 %s 平台对应的官方 kdocs-cli 校验摘要" % plat, 400)
        archive_name = "kdocs-cli-%s-%s.tar.gz" % (KDOCS_CLI_VERSION, plat)
        url = KDOCS_CLI_CDN_BASE + archive_name
        status, _, raw = _http_request(ctx, "GET", url, timeout=max(HTTP_TIMEOUT, 180))
        if status != 200 or not raw:
            raise WpsOfficeError(u"下载官方 kdocs-cli 组件失败（HTTP %s），可检查网络/代理或在高级选项手动指定路径" % status, 502)
        actual_sha = hashlib.sha256(raw).hexdigest().lower()
        if not hmac.compare_digest(actual_sha, expected_sha.lower()):
            raise WpsOfficeError(u"官方 kdocs-cli 安装包 SHA256 校验失败，已中止安装", 502)

        bin_bytes = None
        try:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    base = os.path.basename(member.name.replace("\\", "/"))
                    if base == "kdocs-cli":
                        fh = tf.extractfile(member)
                        if fh is not None:
                            bin_bytes = fh.read()
                        break
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise WpsOfficeError(u"解压官方 kdocs-cli 安装包失败：%s" % exc, 502)
        if not bin_bytes:
            raise WpsOfficeError(u"官方 kdocs-cli 安装包中未找到 kdocs-cli 可执行文件", 502)

        bin_dir = kdocs_cli_bin_dir(ctx)
        os.makedirs(bin_dir, mode=0o755, exist_ok=True)
        target_bin = os.path.join(bin_dir, "kdocs-cli")
        _write_atomic(target_bin, bin_bytes)
        os.chmod(target_bin, 0o755)
        return target_bin


def _build_kdocs_cli_env(ctx, token="", wps_sid=""):
    cfg = get_config(ctx)
    cli_home = kdocs_cli_home(ctx)
    os.makedirs(cli_home, mode=0o700, exist_ok=True)
    env = os.environ.copy()
    env["HOME"] = cli_home
    env["XDG_CONFIG_HOME"] = os.path.join(cli_home, ".config")
    env["XDG_DATA_HOME"] = os.path.join(cli_home, ".local", "share")
    env["NO_COLOR"] = "1"
    env.pop("KINGSOFT_DOCS_TOKEN", None)
    env.pop("WPS_SID", None)
    if token:
        env["KINGSOFT_DOCS_TOKEN"] = str(token)
    if wps_sid:
        env["WPS_SID"] = str(wps_sid)
    proxy_url = cfg.get("proxy_url") or ""
    if proxy_url:
        env["HTTP_PROXY"] = proxy_url
        env["HTTPS_PROXY"] = proxy_url
        env["http_proxy"] = proxy_url
        env["https_proxy"] = proxy_url
    return env


def _sanitize_cli_secret_text(text, token="", wps_sid=""):
    out = str(text or "")
    for secret_val in (token, wps_sid):
        if secret_val and len(secret_val) >= 6:
            out = out.replace(secret_val, "***")
    return out


def _parse_kdocs_cli_json(text):
    raw = str(text or "").strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except Exception:
        pass
    for idx, ch in enumerate(raw):
        if ch in ("{", "["):
            try:
                return json.loads(raw[idx:])
            except Exception:
                continue
    return {}


def _raise_kdocs_cli_error(code, msg, fallback=u"金山文档个人版操作失败"):
    code_str = str(code or "").strip()
    msg_str = str(msg or "").strip()
    low = msg_str.lower()
    if code_str == "400006" or "invalid token" in low or "unauthorized" in low or "token expired" in low or u"未登录" in msg_str or u"令牌无效" in msg_str or u"授权已失效" in msg_str:
        raise WpsOfficeError(u"金山文档个人版授权无效或已过期（%s），请重新一键登录或粘贴最新 Token" % (msg_str or code_str or "400006"), 401)
    if code_str == "403001" or u"企业账户" in msg_str or u"企业账号" in msg_str or "enterprise" in low:
        raise WpsOfficeError(u"金山文档官方 Skill 仅支持普通 WPS 个人账号，不支持企业/组织账号（%s）。请切换个人账号登录，或改用模式二/模式三。" % (msg_str or code_str), 403)
    if code_str.startswith("429") or "rate limit" in low or u"频繁" in msg_str:
        raise WpsOfficeError(u"金山文档接口请求过于频繁，请稍后重试（%s）" % (msg_str or code_str), 429)
    detail = u"%s（%s）" % (fallback, msg_str or code_str) if (msg_str or code_str) else fallback
    raise WpsOfficeError(detail, 502)


def _run_kdocs_cli(ctx, args, json_payload=None, stdin_text=None, token="", wps_sid="", timeout=120, parse_json=True):
    cli_path = _resolve_kdocs_cli_path(ctx)
    if not cli_path:
        raise WpsOfficeError(u"尚未安装官方 kdocs-cli 组件，请在「金山文档设置 → 模式一」点击一键安装", 400)
    cmd = [cli_path] + list(args)
    tmp_path = ""
    try:
        if json_payload is not None:
            fd, tmp_path = tempfile.mkstemp(prefix="fnmail_kdocs_", suffix=".json")
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            with os.fdopen(fd, "wb") as fh:
                fh.write(json.dumps(json_payload, ensure_ascii=False).encode("utf-8"))
            cmd.extend(["--file", tmp_path])
        env = _build_kdocs_cli_env(ctx, token=token, wps_sid=wps_sid)
        stdin_bytes = stdin_text.encode("utf-8") if stdin_text is not None else None
        try:
            proc = subprocess.run(
                cmd,
                env=env,
                input=stdin_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                shell=False,
            )
        except subprocess.TimeoutExpired:
            raise WpsOfficeError(u"调用金山文档个人版组件超时（%ds），请稍后重试" % int(timeout), 504)
        except OSError as exc:
            raise WpsOfficeError(u"启动 kdocs-cli 失败：%s" % exc, 502)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    out_text = _sanitize_cli_secret_text((proc.stdout or b"").decode("utf-8", errors="replace"), token=token, wps_sid=wps_sid)
    err_text = _sanitize_cli_secret_text((proc.stderr or b"").decode("utf-8", errors="replace"), token=token, wps_sid=wps_sid)
    if proc.returncode != 0:
        err_obj = _parse_kdocs_cli_json(err_text) or _parse_kdocs_cli_json(out_text)
        if isinstance(err_obj, dict) and (err_obj.get("code") or err_obj.get("msg") or err_obj.get("message") or err_obj.get("error")):
            _raise_kdocs_cli_error(
                err_obj.get("code"),
                err_obj.get("msg") or err_obj.get("message") or err_obj.get("error"),
            )
        snippet = (err_text or out_text).strip().splitlines()
        msg = snippet[0][:240] if snippet else (u"exit %d" % proc.returncode)
        _raise_kdocs_cli_error(proc.returncode, msg)

    if not parse_json:
        return out_text.strip()

    obj = _parse_kdocs_cli_json(out_text)
    if isinstance(obj, dict) and "code" in obj:
        code_val = obj.get("code")
        if code_val not in (0, None, "0"):
            _raise_kdocs_cli_error(code_val, obj.get("msg") or obj.get("message") or obj.get("error"))
        if "data" in obj and isinstance(obj.get("data"), (dict, list)):
            return obj["data"]
    return obj


def _cancel_personal_login_proc(ctx):
    key = _ctx_login_key(ctx)
    with _PERSONAL_LOGIN_LOCK:
        st = _PERSONAL_LOGIN_STATE.pop(key, None)
    if st and st.get("proc") is not None:
        proc = st["proc"]
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass


def _personal_discover_user(ctx, token="", wps_sid=""):
    res = _run_kdocs_cli(
        ctx,
        ["drive", "list-my-files"],
        json_payload={"page_size": 5},
        token=token,
        wps_sid=wps_sid,
        timeout=45,
    )
    user_name = ""
    user_id = ""
    drive_id = ""
    if isinstance(res, dict):
        drive_id = str(res.get("drive_id") or "").strip()
        items = res.get("items") or res.get("files") or []
    elif isinstance(res, list):
        items = res
    else:
        items = []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            if not drive_id and item.get("drive_id"):
                drive_id = str(item.get("drive_id")).strip()
            cb = item.get("created_by")
            if isinstance(cb, dict):
                if not user_name and cb.get("name"):
                    user_name = str(cb.get("name")).strip()
                if not user_id and cb.get("id"):
                    user_id = str(cb.get("id")).strip()
            if user_name and drive_id:
                break
    return {
        "user_name": user_name or u"WPS 个人用户",
        "user_id": user_id,
        "drive_id": drive_id,
    }


def _complete_personal_login_from_keyring(ctx):
    ptok = _get_personal_token_record(ctx)
    info = _personal_discover_user(ctx, token="", wps_sid=ptok["wps_sid"])
    _save_personal_token_record(
        ctx,
        token="",
        wps_sid=ptok["wps_sid"],
        user_name=info["user_name"],
        user_id=info["user_id"],
        drive_id=info["drive_id"],
        auth_source="browser_login",
        authorized_at=int(time.time()),
    )
    return public_status(ctx)


def start_personal_browser_login(ctx):
    cli_path = ensure_kdocs_cli(ctx)
    _cancel_personal_login_proc(ctx)
    env = _build_kdocs_cli_env(ctx)
    try:
        proc = subprocess.Popen(
            [cli_path, "auth", "login", "--oauth-timeout", "300000"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=1,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )
    except OSError as exc:
        raise WpsOfficeError(u"启动金山文档浏览器登录失败：%s" % exc, 502)

    key = _ctx_login_key(ctx)
    st = {
        "proc": proc,
        "auth_url": "",
        "output_lines": [],
        "started_at": time.time(),
    }
    with _PERSONAL_LOGIN_LOCK:
        _PERSONAL_LOGIN_STATE[key] = st

    url_re = re.compile(r"https://[^\s\"'<>]+")

    def _reader():
        try:
            for line in iter(proc.stdout.readline, ""):
                clean = str(line or "").strip()
                if not clean:
                    continue
                with _PERSONAL_LOGIN_LOCK:
                    if len(st["output_lines"]) < 100:
                        st["output_lines"].append(clean)
                    if not st["auth_url"]:
                        matches = url_re.findall(clean)
                        for m in matches:
                            if "mcp-center.wps.cn" in m or "kdocs-auth" in m:
                                st["auth_url"] = m
                                break
                        if not st["auth_url"] and matches:
                            st["auth_url"] = matches[0]
        except Exception:
            pass
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass

    t = threading.Thread(target=_reader, daemon=True)
    t.start()

    deadline = time.time() + 5.0
    while time.time() < deadline:
        with _PERSONAL_LOGIN_LOCK:
            auth_url = st["auth_url"]
        if auth_url or proc.poll() is not None:
            break
        time.sleep(0.1)

    rc = proc.poll()
    if rc is not None:
        with _PERSONAL_LOGIN_LOCK:
            _PERSONAL_LOGIN_STATE.pop(key, None)
            lines = list(st["output_lines"])
        if rc == 0:
            status = _complete_personal_login_from_keyring(ctx)
            return {"status": "authorized", "wps": status}
        detail = lines[-1][:240] if lines else (u"exit %d" % rc)
        raise WpsOfficeError(u"发起金山文档个人版登录失败（%s）" % detail, 502)

    with _PERSONAL_LOGIN_LOCK:
        auth_url = st["auth_url"]
    return {
        "status": "pending",
        "auth_url": auth_url,
        "message": u"请在新窗口使用普通 WPS 个人账号确认授权，完成后本页将自动绑定",
    }


def poll_personal_browser_login(ctx):
    key = _ctx_login_key(ctx)
    with _PERSONAL_LOGIN_LOCK:
        st = _PERSONAL_LOGIN_STATE.get(key)
    if st is None:
        status = public_status(ctx)
        if status.get("personal_authorized"):
            return {"status": "authorized", "wps": status}
        return {"status": "idle", "wps": status}

    proc = st["proc"]
    rc = proc.poll()
    if rc is None:
        if time.time() - st["started_at"] > 310:
            _cancel_personal_login_proc(ctx)
            return {"status": "error", "error": u"浏览器登录已超时（5 分钟），请重试或改用手动粘贴 Token"}
        with _PERSONAL_LOGIN_LOCK:
            auth_url = st["auth_url"]
        return {"status": "pending", "auth_url": auth_url}

    with _PERSONAL_LOGIN_LOCK:
        _PERSONAL_LOGIN_STATE.pop(key, None)
        lines = list(st["output_lines"])

    if rc == 0:
        try:
            status = _complete_personal_login_from_keyring(ctx)
            return {"status": "authorized", "wps": status}
        except WpsOfficeError as exc:
            return {"status": "error", "error": exc.message}

    detail = lines[-1][:240] if lines else (u"exit %d" % rc)
    if u"企业" in detail or "403001" in detail:
        detail = u"金山文档官方 Skill 仅支持普通 WPS 个人账号，不支持企业/组织账号"
    return {"status": "error", "error": u"浏览器登录未完成：%s" % detail}


def save_personal_skill_token(ctx, payload):
    payload = payload or {}
    token = str(payload.get("token") or "").strip()
    clear_sid = bool(payload.get("clear_wps_sid"))
    has_sid_field = "wps_sid" in payload
    new_sid_input = str(payload.get("wps_sid") or "").strip()
    folder_name = str(payload.get("kdocs_folder_name") or "").strip()

    ptok = _get_personal_token_record(ctx)
    if clear_sid:
        final_sid = ""
    elif has_sid_field and new_sid_input:
        final_sid = new_sid_input
    else:
        final_sid = ptok["wps_sid"]

    if folder_name:
        save_config(ctx, {"mode": "personal", "kdocs_folder_name": folder_name})

    if token:
        ensure_kdocs_cli(ctx)
        _run_kdocs_cli(
            ctx,
            ["auth", "set-token", "-"],
            stdin_text=token + "\n",
            timeout=30,
            parse_json=False,
        )
        info = _personal_discover_user(ctx, token=token, wps_sid=final_sid)
        _save_personal_token_record(
            ctx,
            token=token,
            wps_sid=final_sid,
            user_name=info["user_name"],
            user_id=info["user_id"],
            drive_id=info["drive_id"],
            auth_source="manual_token",
            authorized_at=int(time.time()),
        )
        save_config(ctx, {"mode": "personal"})
        return public_status(ctx)

    if not (ptok["token"] or ptok["authorized_at"]):
        raise WpsOfficeError(u"请粘贴从「金山文档Skill」复制的个人 Token", 400)
    _save_personal_token_record(
        ctx,
        token=ptok["token"],
        wps_sid=final_sid,
        user_name=ptok["user_name"],
        user_id=ptok["user_id"],
        drive_id=ptok["drive_id"],
        auth_source=ptok["auth_source"],
        authorized_at=ptok["authorized_at"],
    )
    return public_status(ctx)


def _require_personal_auth(ctx):
    if not _resolve_kdocs_cli_path(ctx):
        raise WpsOfficeError(u"尚未安装官方 kdocs-cli 组件，请先在「金山文档设置 → 模式一」点击安装并登录", 400)
    ptok = _get_personal_token_record(ctx)
    if not (ptok["token"] or ptok["authorized_at"]):
        raise WpsOfficeError(u"尚未授权金山文档个人版账号，请先一键登录或粘贴个人 Skill Token", 401)
    return ptok


def _normalize_personal_upload_name(filename):
    safe = safe_wps_filename(filename)
    ext = _ext_of(safe)
    remap = {"htm": "html", "markdown": "md", "tsv": "csv"}
    if ext in remap:
        stem = safe.rsplit(".", 1)[0] if "." in safe else safe
        safe = safe_wps_filename("%s.%s" % (stem, remap[ext]), fallback="document." + remap[ext])
        ext = remap[ext]
    if ext not in PERSONAL_UPLOAD_EXTS:
        raise WpsOfficeError(
            u"金山文档个人版官方 Skill 暂不支持上传 .%s 格式（支持：doc/docx/xls/xlsx/ppt/pptx/pdf/md/txt/html/xml/zip/png/jpg/csv/json/dps/et/wps/gif）。可先使用本地预览，或切换模式二/模式三。"
            % (ext or "未知"),
            400,
        )
    return safe


def _personal_upload_file(ctx, filename, raw_bytes, folder_name=""):
    tok = _require_personal_auth(ctx)
    upload_name = _normalize_personal_upload_name(filename)
    base_payload = {
        "name": upload_name,
        "content_base64": base64.b64encode(raw_bytes or b"").decode("ascii"),
    }
    res = None
    if folder_name:
        payload_with_dir = dict(base_payload)
        payload_with_dir["parent_path"] = [folder_name]
        try:
            res = _run_kdocs_cli(
                ctx,
                ["drive", "upload-new-file", "--timeout", "180000"],
                json_payload=payload_with_dir,
                token=tok["token"],
                wps_sid=tok["wps_sid"],
                timeout=210,
            )
        except WpsOfficeError as exc:
            if exc.status in (401, 403):
                raise
            res = None
    if res is None:
        res = _run_kdocs_cli(
            ctx,
            ["drive", "upload-new-file", "--timeout", "180000"],
            json_payload=base_payload,
            token=tok["token"],
            wps_sid=tok["wps_sid"],
            timeout=210,
        )
    if not isinstance(res, dict):
        raise WpsOfficeError(u"金山文档个人云盘上传返回异常", 502)
    file_id = str(res.get("id") or res.get("file_id") or "").strip()
    edit_url = str(res.get("link_url") or "").strip()
    if not edit_url and res.get("link_id"):
        edit_url = "https://www.kdocs.cn/l/" + str(res["link_id"]).strip()
    if not file_id:
        raise WpsOfficeError(u"金山文档个人云盘上传后未返回文件 ID", 502)
    return file_id, edit_url, upload_name


def _personal_get_edit_url(ctx, file_id):
    tok = _require_personal_auth(ctx)
    info = _run_kdocs_cli(
        ctx,
        ["drive", "get-file-info"],
        json_payload={"file_id": file_id},
        token=tok["token"],
        wps_sid=tok["wps_sid"],
        timeout=45,
    )
    edit_url = ""
    if isinstance(info, dict):
        edit_url = str(info.get("link_url") or "").strip()
        if not edit_url and info.get("link_id"):
            edit_url = "https://www.kdocs.cn/l/" + str(info["link_id"]).strip()
    if not edit_url:
        link_res = _run_kdocs_cli(
            ctx,
            ["drive", "get-file-link"],
            json_payload={"file_id": file_id},
            token=tok["token"],
            wps_sid=tok["wps_sid"],
            timeout=45,
        )
        if isinstance(link_res, dict):
            edit_url = str(link_res.get("link_url") or "").strip()
    if not edit_url:
        raise WpsOfficeError(u"未能获取金山文档个人云盘在线编辑链接", 502)
    return edit_url, {}


def _personal_export_word_url(ctx, file_id, fmt="docx"):
    tok = _require_personal_auth(ctx)
    res = _run_kdocs_cli(
        ctx,
        ["wps", "export"],
        json_payload={"file_id": file_id, "format": fmt},
        token=tok["token"],
        wps_sid=tok["wps_sid"],
        timeout=90,
    )
    if not isinstance(res, dict):
        return ""
    inner = res.get("data") if isinstance(res.get("data"), dict) else {}
    url = str(res.get("url") or res.get("download_url") or inner.get("url") or inner.get("download_url") or "").strip()
    if url:
        return url
    task_id = str(res.get("task_id") or inner.get("task_id") or "").strip()
    if not task_id:
        return ""
    task_type = str(res.get("task_type") or inner.get("task_type") or "normal_export").strip()
    for _ in range(20):
        time.sleep(1.0)
        qres = _run_kdocs_cli(
            ctx,
            ["wps", "query-export"],
            json_payload={"format": "pdf", "task_id": task_id, "task_type": task_type},
            token=tok["token"],
            wps_sid=tok["wps_sid"],
            timeout=45,
        )
        if not isinstance(qres, dict):
            continue
        qinner = qres.get("data") if isinstance(qres.get("data"), dict) else {}
        qurl = str(qres.get("url") or qres.get("download_url") or qinner.get("url") or qinner.get("download_url") or "").strip()
        qstatus = str(qres.get("status") or qinner.get("status") or "").strip().lower()
        if qurl and qstatus in ("", "finished", "done", "success", "ok"):
            return qurl
        if qstatus in ("failed", "error"):
            return ""
    return ""


def _looks_like_html_login(raw_bytes, headers):
    hdr_lower = {str(k).lower(): str(v).lower() for k, v in (headers or {}).items()}
    ctype = hdr_lower.get("content-type") or ""
    if "text/html" in ctype:
        return True
    head = (raw_bytes or b"")[:512].lstrip().lower()
    return head.startswith((b"<!doctype html", b"<html", b"<head", b"<script"))


def _personal_download_bytes(ctx, file_id, cur_filename="", wps_kind="", target_ext=""):
    tok = _require_personal_auth(ctx)
    want_ext = (target_ext or _ext_of(cur_filename) or "").strip().lower()

    # 路径 1：文字文档优先尝试免 Cookie 的 wps.export / query-export 签名地址
    if wps_kind == "w" and want_ext in ("docx", "pdf"):
        try:
            exp_url = _personal_export_word_url(ctx, file_id, fmt=want_ext)
            if exp_url:
                candidates = [{}]
                if tok["token"]:
                    candidates.append({"Authorization": "Bearer " + tok["token"]})
                for hdrs in candidates:
                    st, rhdrs, raw = _http_request(ctx, "GET", exp_url, headers=hdrs, timeout=max(HTTP_TIMEOUT, 180))
                    if st == 200 and raw and not _looks_like_html_login(raw, rhdrs):
                        return raw
        except WpsOfficeError as exc:
            if exc.status in (401, 403):
                raise

    # 路径 2：drive.download_file + wps_sid / 直链 / Bearer 多候选尝试
    try:
        dl_res = _run_kdocs_cli(
            ctx,
            ["drive", "download-file"],
            json_payload={"file_id": file_id, "with_hash": True},
            token=tok["token"],
            wps_sid=tok["wps_sid"],
            timeout=60,
        )
        dl_url = ""
        if isinstance(dl_res, dict):
            inner = dl_res.get("data") if isinstance(dl_res.get("data"), dict) else {}
            dl_url = str(dl_res.get("url") or inner.get("url") or "").strip()
        if dl_url:
            candidates = []
            if tok["wps_sid"]:
                sid = tok["wps_sid"]
                candidates.append({
                    "Cookie": "wps_sid=%s; csrf=%s" % (sid, sid),
                    "Referer": "https://365.kdocs.cn/",
                    "Origin": "https://365.kdocs.cn",
                })
            candidates.append({})
            if tok["token"]:
                candidates.append({"Authorization": "Bearer " + tok["token"]})
            for hdrs in candidates:
                st, rhdrs, raw = _http_request(ctx, "GET", dl_url, headers=hdrs, timeout=max(HTTP_TIMEOUT, 180))
                if st == 200 and raw and not _looks_like_html_login(raw, rhdrs):
                    return raw
    except WpsOfficeError as exc:
        if exc.status == 401:
            raise

    # 路径 3：纯文本 / Markdown 回退 drive.read_file
    if want_ext in ("md", "markdown", "txt"):
        fmt = "markdown" if want_ext in ("md", "markdown") else "plain"
        payload = {"file_id": file_id, "format": fmt}
        for _ in range(10):
            rres = _run_kdocs_cli(
                ctx,
                ["drive", "read-file"],
                json_payload=payload,
                token=tok["token"],
                wps_sid=tok["wps_sid"],
                timeout=60,
            )
            if not isinstance(rres, dict):
                break
            if str(rres.get("status") or "").lower() == "pending" and rres.get("task_id"):
                payload = {"file_id": file_id, "format": fmt, "task_id": rres["task_id"]}
                time.sleep(1.0)
                continue
            text_val = rres.get("content")
            if text_val is None:
                text_val = rres.get("markdown") if fmt == "markdown" else rres.get("text")
            if isinstance(text_val, str):
                return text_val.encode("utf-8")
            break

    raise WpsOfficeError(
        u"下载金山文档个人云盘文件失败：此文件类型的云盘下载链接需要浏览器会话 wps_sid（Word/PDF 文字文档已自动尝试免 Cookie 导出）。"
        u"请在「金山文档设置 → 模式一 → 高级选项」选填 wps_sid 后重试，或直接在已打开的金山文档编辑窗口中点击「文件 → 下载」。",
        403,
    )


# --------------------------------------------------------------------------- 模式二：WPS 365 / 金山文档 OAuth & API


def _build_kso1_headers(app_id, app_secret, method, full_url, content_type="", body_bytes=b""):
    parsed = urllib.parse.urlparse(full_url)
    uri = parsed.path or "/"
    if parsed.query:
        uri = "%s?%s" % (uri, parsed.query)
    kso_date = email.utils.formatdate(usegmt=True)
    body_sha = hashlib.sha256(body_bytes).hexdigest().lower() if body_bytes else ""
    sign_raw = "KSO-1" + method.upper() + uri + (content_type or "") + kso_date + body_sha
    sig = hmac.new(str(app_secret).encode("utf-8"), sign_raw.encode("utf-8"), hashlib.sha256).hexdigest().lower()
    return {
        "X-Kso-Date": kso_date,
        "X-Kso-Authorization": "KSO-1 %s:%s" % (app_id, sig),
    }


def _needs_kso1_retry(status, raw):
    if status not in (400, 401, 403):
        return False
    text = (raw or b"").decode("utf-8", errors="replace").lower()
    return any(tok in text for tok in ("kso-1", "x-kso", "signature", "sign", u"签名"))


def _raise_wps365_error(status, raw, fallback=u"金山文档接口调用失败"):
    data = _decode_json_bytes(raw)
    msg = str(
        data.get("msg")
        or data.get("message")
        or data.get("error_description")
        or data.get("error")
        or ""
    ).strip()
    code = data.get("code")
    raw_lower = (raw or b"").decode("utf-8", errors="replace").lower()
    if status == 401 or code in (100013, 100014, 100050, 401000001) or "expired" in msg.lower():
        raise WpsOfficeError(u"金山文档授权已失效或过期（%s），请重新授权绑定" % (msg or code or status), 401)
    if status == 403 or str(code or "").startswith("403") or code in (100030, 100031):
        if "interface_company_doc" in raw_lower or "errprivileges" in raw_lower:
            raise WpsOfficeError(
                u"%s：当前 WPS 开放平台应用/账号未开通付费「WPS 365 商业高级版」租户权限（%s）。"
                u"普通个人账号无法在 open.wps.cn 解锁 v7 云文档接口；建议直接在「金山文档设置」切换至"
                u"「模式一：金山文档个人版（官方 Skill · 免开发配置）」，无需企业授权或 AppID/回调配置即可免费使用。"
                % (fallback, msg or code or status),
                403,
            )
        raise WpsOfficeError(
            u"%s：权限不足（%s）。请在 WPS 开放平台确认：①「开发配置 → 权限管理」已开通用户授权（user）类型的 kso.drive.readwrite 与 kso.file.readwrite；"
            u"② 已在「应用发布 → 版本管理」创建并发布版本使权限生效；③ 若刚修改过权限，请在设置中断开后重新授权。"
            u"（若为普通个人 WPS 账号提示 interface_company_doc，请直接切换到「模式一：金山文档个人版（官方 Skill）」）"
            % (fallback, msg or code or status),
            403,
        )
    if msg:
        detail = u"%s（%s）" % (fallback, msg)
    else:
        detail = u"%s（HTTP %s）" % (fallback, status)
    raise WpsOfficeError(detail, 502 if status >= 500 else 400)


def _wps365_api_request(ctx, token, method, path_or_url, json_body=None, timeout=HTTP_TIMEOUT):
    cfg = _require_kdocs_config(ctx)
    full_url = (WPS365_API_BASE + path_or_url) if path_or_url.startswith("/") else path_or_url
    body_bytes = json.dumps(json_body, ensure_ascii=False).encode("utf-8") if json_body is not None else None
    ctype = "application/json" if body_bytes is not None else ""
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    if ctype:
        headers["Content-Type"] = ctype
    status, _, raw = _http_request(ctx, method, full_url, headers=headers, data=body_bytes, timeout=timeout)
    if _needs_kso1_retry(status, raw):
        kso_headers = _build_kso1_headers(
            cfg["kdocs_app_id"],
            cfg["kdocs_app_key"],
            method,
            full_url,
            content_type=ctype,
            body_bytes=body_bytes or b"",
        )
        retry_headers = dict(headers)
        retry_headers.update(kso_headers)
        status, _, raw = _http_request(ctx, method, full_url, headers=retry_headers, data=body_bytes, timeout=timeout)
    return status, raw, _decode_json_bytes(raw)


def _require_kdocs_config(ctx):
    cfg = get_config(ctx)
    if not cfg["kdocs_app_id"] or not cfg["kdocs_app_key"]:
        raise WpsOfficeError(u"请先在「金山文档设置」中填写 APPID 和 APPKEY", 400)
    return cfg


def build_web_auth_url(ctx, redirect_uri=""):
    cfg = _require_kdocs_config(ctx)
    cb = _normalize_oauth_redirect_uri(redirect_uri or cfg.get("kdocs_redirect_uri") or "")
    if not cb:
        raise WpsOfficeError(u"缺少 OAuth 回调地址（redirect_uri）", 400)
    state = ctx.issue_action_ticket("wps_oauth", cb, ttl=900)
    if cfg["kdocs_api_version"] == "v1":
        query = urllib.parse.urlencode(
            {
                "app_id": cfg["kdocs_app_id"],
                "scope": cfg["kdocs_scopes"],
                "redirect_uri": cb,
                "state": state,
            }
        )
        auth_url = "%s?%s" % (KDOCS_AUTH_URL, query)
    else:
        query = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": cfg["kdocs_app_id"],
                "redirect_uri": cb,
                "scope": cfg["kdocs_scopes"],
                "state": state,
            }
        )
        auth_url = "%s?%s" % (WPS365_AUTH_URL, query)
    return {
        "auth_url": auth_url,
        "redirect_uri": cb,
        "state": state,
    }


def _parse_code_input(code_or_url, redirect_uri="", state=""):
    raw = str(code_or_url or "").strip()
    parsed_code = raw
    parsed_state = str(state or "").strip()
    url_base = ""
    if raw.startswith("http://") or raw.startswith("https://"):
        u = urllib.parse.urlparse(raw)
        qs = urllib.parse.parse_qs(u.query)
        err = (qs.get("error") or [""])[0]
        if err:
            raise WpsOfficeError(u"金山文档授权被拒绝或失败：%s" % err, 400)
        parsed_code = (qs.get("code") or [""])[0].strip()
        if not parsed_state:
            parsed_state = (qs.get("state") or [""])[0].strip()
        if u.path and u.path != "/":
            url_base = "%s://%s%s" % (u.scheme, u.netloc, u.path)
        else:
            url_base = "%s://%s" % (u.scheme, u.netloc)
    if not parsed_code:
        raise WpsOfficeError(u"未能从输入中解析出授权码（code）", 400)
    return parsed_code, parsed_state, url_base


def _fetch_kdocs_user_basic(ctx, access_token):
    url = "%s/user/basic?%s" % (KDOCS_API_BASE, urllib.parse.urlencode({"access_token": access_token}))
    status, _, raw = _http_request(ctx, "GET", url, headers={"Accept": "application/json"})
    if status != 200:
        return "", ""
    data = _decode_json_bytes(raw)
    if data.get("code") not in (0, None):
        return "", ""
    user = data.get("data") or {}
    uid_obj = user.get("id") or {}
    user_id = str((uid_obj.get("open_id") or uid_obj.get("union_id") or "") if isinstance(uid_obj, dict) else uid_obj)
    nickname = str(user.get("nickname") or user.get("name") or "")
    return nickname, user_id


def _extract_drive_items(data):
    payload = data.get("data")
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        items = payload.get("items") or payload.get("drives")
        if isinstance(items, list):
            return items
    return []


def _wps365_discover_drive_and_user(ctx, token):
    status, raw, data = _wps365_api_request(ctx, token, "GET", "/drives?allotee_type=user&page_size=20")
    items = _extract_drive_items(data) if (status == 200 and data.get("code") in (0, None)) else []
    if not items and status == 200 and data.get("code") in (0, None):
        status, raw, data = _wps365_api_request(ctx, token, "GET", "/drives?page_size=20")
        if status == 200 and data.get("code") in (0, None):
            items = _extract_drive_items(data)
    if status != 200 or data.get("code") not in (0, None):
        _raise_wps365_error(status, raw, u"获取 WPS 个人云盘信息失败")
    chosen = None
    for item in items:
        if isinstance(item, dict) and str(item.get("allotee_type") or "").strip().lower() == "user" and item.get("id"):
            chosen = item
            break
    if chosen is None:
        for item in items:
            if isinstance(item, dict) and item.get("id"):
                chosen = item
                break
    if chosen is None:
        return "", "", ""
    drive_id = str(chosen.get("id") or "").strip()
    creator = chosen.get("created_by") or {}
    if not isinstance(creator, dict):
        creator = {}
    user_name = str(creator.get("name") or chosen.get("name") or "").strip()
    user_id = str(chosen.get("allotee_id") or creator.get("id") or "").strip()
    return drive_id, user_name, user_id


def _wps365_get_personal_drive_id(ctx, token, refresh=False):
    tok = _get_token_record(ctx)
    if not refresh and tok.get("drive_id"):
        return tok["drive_id"]
    drive_id, uname, uid = _wps365_discover_drive_and_user(ctx, token)
    if not drive_id:
        raise WpsOfficeError(
            u"未找到当前账号的 WPS 个人云盘（drive_id），请确认已开通 kso.drive.readwrite（user）权限并已发布应用版本",
            400,
        )
    cur_name = tok.get("user_name") or ""
    if uname and (not cur_name or cur_name in (u"WPS 云文档账号", u"金山文档账号")):
        cur_name = uname
    _save_token_record(
        ctx,
        access_token=tok.get("access_token") or token,
        refresh_token=tok.get("refresh_token") or "",
        expires_at=tok.get("expires_at") or (int(time.time()) + 3600),
        user_name=cur_name or u"WPS 云文档账号",
        user_id=tok.get("user_id") or uid,
        drive_id=drive_id,
        authorized_at=tok.get("authorized_at") or int(time.time()),
    )
    return drive_id


def exchange_auth_code(ctx, code_or_url, redirect_uri="", state="", verify_state=True, from_callback=False):
    cfg = _require_kdocs_config(ctx)
    code, actual_state, url_base = _parse_code_input(code_or_url, redirect_uri=redirect_uri, state=state)
    effective_redirect = str(redirect_uri or "").strip()
    if verify_state:
        ticket_payload = ctx.check_action_ticket(actual_state, "wps_oauth") if actual_state else None
        if not ticket_payload:
            raise WpsOfficeError(u"授权 state 校验失败或已过期，请重新发起金山文档授权", 400)
        ticket_target = str(ticket_payload.get("t") or "").strip()
        if not from_callback and effective_redirect and ticket_target and effective_redirect != ticket_target:
            raise WpsOfficeError(u"授权 state 与回调地址不匹配，请重新发起金山文档授权", 400)
        if ticket_target:
            effective_redirect = ticket_target
    if not effective_redirect:
        effective_redirect = url_base or cfg.get("kdocs_redirect_uri") or ""

    if cfg["kdocs_api_version"] == "v1":
        query = urllib.parse.urlencode(
            {
                "code": code,
                "app_id": cfg["kdocs_app_id"],
                "app_key": cfg["kdocs_app_key"],
            }
        )
        status, _, raw = _http_request(
            ctx,
            "GET",
            "%s?%s" % (KDOCS_TOKEN_URL, query),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        data = _decode_json_bytes(raw)
        if status != 200 or data.get("code") not in (0, None):
            _raise_kdocs_error(status, raw, u"换取金山文档访问令牌失败")
        tok_data = data.get("data") or {}
        access_token = str(tok_data.get("access_token") or "").strip()
        refresh_token = str(tok_data.get("refresh_token") or "").strip()
        expires_in = int(tok_data.get("expires_in") or 86400)
        if not access_token:
            raise WpsOfficeError(u"金山文档返回数据中缺少 access_token", 400)
        nickname, user_id = _fetch_kdocs_user_basic(ctx, access_token)
        _save_token_record(
            ctx,
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=int(time.time()) + expires_in,
            user_name=nickname or u"金山文档账号",
            user_id=user_id,
        )
        return public_status(ctx)

    form_body = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "client_id": cfg["kdocs_app_id"],
            "client_secret": cfg["kdocs_app_key"],
            "code": code,
            "redirect_uri": effective_redirect,
        }
    ).encode("utf-8")
    status, _, raw = _http_request(
        ctx,
        "POST",
        WPS365_TOKEN_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        data=form_body,
    )
    data = _decode_json_bytes(raw)
    if status != 200 or ("code" in data and data.get("code") not in (0, None)):
        _raise_wps365_error(status, raw, u"换取金山文档访问令牌失败")
    tok_obj = data.get("data") if isinstance(data.get("data"), dict) and data.get("data").get("access_token") else data
    access_token = str(tok_obj.get("access_token") or "").strip()
    refresh_token = str(tok_obj.get("refresh_token") or "").strip()
    expires_in = int(tok_obj.get("expires_in") or 7200)
    if not access_token:
        raise WpsOfficeError(u"金山文档返回数据中缺少 access_token", 400)
    drive_id, user_name, user_id = "", "", ""
    try:
        drive_id, user_name, user_id = _wps365_discover_drive_and_user(ctx, access_token)
    except WpsOfficeError:
        pass
    _save_token_record(
        ctx,
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=int(time.time()) + expires_in,
        user_name=user_name or u"WPS 云文档账号",
        user_id=user_id,
        drive_id=drive_id,
    )
    return public_status(ctx)


def get_valid_kdocs_token(ctx):
    cfg = _require_kdocs_config(ctx)
    with _TOKEN_LOCK:
        tok = _get_token_record(ctx)
        now = int(time.time())
        if tok["access_token"] and tok["expires_at"] > now + 120:
            return tok["access_token"]
        if not tok["refresh_token"]:
            if tok["access_token"]:
                return tok["access_token"]
            raise WpsOfficeError(u"尚未授权绑定金山文档账号，请先完成 OAuth 授权", 401)
        if cfg["kdocs_api_version"] == "v1":
            url = "%s?%s" % (KDOCS_REFRESH_URL, urllib.parse.urlencode({"app_id": cfg["kdocs_app_id"]}))
            body = json.dumps({"app_key": cfg["kdocs_app_key"], "refresh_token": tok["refresh_token"]}).encode("utf-8")
            status, _, raw = _http_request(
                ctx,
                "POST",
                url,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                data=body,
            )
            data = _decode_json_bytes(raw)
            if status != 200 or data.get("code") not in (0, None):
                _raise_kdocs_error(status, raw, u"刷新金山文档令牌失败")
            tok_data = data.get("data") or {}
            access_token = str(tok_data.get("access_token") or "").strip()
            refresh_token = str(tok_data.get("refresh_token") or tok["refresh_token"]).strip()
            expires_in = int(tok_data.get("expires_in") or 86400)
        else:
            form_body = urllib.parse.urlencode(
                {
                    "grant_type": "refresh_token",
                    "client_id": cfg["kdocs_app_id"],
                    "client_secret": cfg["kdocs_app_key"],
                    "refresh_token": tok["refresh_token"],
                }
            ).encode("utf-8")
            status, _, raw = _http_request(
                ctx,
                "POST",
                WPS365_TOKEN_URL,
                headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                data=form_body,
            )
            data = _decode_json_bytes(raw)
            if status != 200 or ("code" in data and data.get("code") not in (0, None)):
                _raise_wps365_error(status, raw, u"刷新金山文档令牌失败")
            tok_obj = data.get("data") if isinstance(data.get("data"), dict) and data.get("data").get("access_token") else data
            access_token = str(tok_obj.get("access_token") or "").strip()
            refresh_token = str(tok_obj.get("refresh_token") or tok["refresh_token"]).strip()
            expires_in = int(tok_obj.get("expires_in") or 7200)
        if not access_token:
            raise WpsOfficeError(u"刷新金山文档令牌返回空 access_token", 401)
        _save_token_record(
            ctx,
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=now + expires_in,
            user_name=tok["user_name"],
            user_id=tok["user_id"],
            drive_id=tok.get("drive_id") or "",
            authorized_at=tok["authorized_at"] or now,
        )
        return access_token


def _build_multipart_form_upload(filename, content_type, raw_bytes, fields=None):
    boundary = "fnmail_wps_" + secrets.token_hex(12)
    safe_name = safe_wps_filename(filename).replace('"', "_")
    chunks = []
    for k, v in (fields or []):
        clean_k = str(k or "").replace('"', "_")
        chunks.append(
            (
                "--%s\r\n"
                'Content-Disposition: form-data; name="%s"\r\n\r\n'
                "%s\r\n" % (boundary, clean_k, str(v if v is not None else ""))
            ).encode("utf-8")
        )
    chunks.append(
        (
            "--%s\r\n"
            'Content-Disposition: form-data; name="file"; filename="%s"\r\n'
            "Content-Type: %s\r\n\r\n" % (boundary, safe_name, content_type or "application/octet-stream")
        ).encode("utf-8")
    )
    chunks.append(raw_bytes)
    chunks.append(("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    return b"".join(chunks), "multipart/form-data; boundary=%s" % boundary


def _build_multipart_upload(filename, content_type, raw_bytes, folder_name=""):
    fields = [("parent_path", folder_name)] if folder_name else []
    return _build_multipart_form_upload(filename, content_type, raw_bytes, fields=fields)


def _normalize_kv_items(raw_items):
    pairs = []
    if isinstance(raw_items, dict):
        for k, v in raw_items.items():
            pairs.append((str(k), str(v if v is not None else "")))
    elif isinstance(raw_items, list):
        for item in raw_items:
            if isinstance(item, dict) and item.get("name"):
                pairs.append((str(item["name"]), str(item.get("value") if item.get("value") is not None else "")))
    return pairs


def _wps365_store_upload(ctx, store_req, filename, content_type, raw_bytes):
    up_url = str(store_req.get("url") or "").strip()
    if not up_url:
        return
    up_method = str(store_req.get("method") or "PUT").strip().upper()
    up_headers = {k: v for k, v in _normalize_kv_items(store_req.get("headers"))}
    form_fields = _normalize_kv_items(store_req.get("body_params"))
    if up_method == "POST" and form_fields:
        body, ctype = _build_multipart_form_upload(filename, content_type, raw_bytes, fields=form_fields)
        up_headers["Content-Type"] = ctype
        st, _, _ = _http_request(
            ctx,
            "POST",
            up_url,
            headers=up_headers,
            data=body,
            timeout=max(HTTP_TIMEOUT, 180),
        )
    else:
        if not any(k.lower() == "content-type" for k in up_headers):
            up_headers["Content-Type"] = content_type or "application/octet-stream"
        st, _, _ = _http_request(
            ctx,
            up_method,
            up_url,
            headers=up_headers,
            data=raw_bytes,
            timeout=max(HTTP_TIMEOUT, 180),
        )
    if not (200 <= st < 300):
        raise WpsOfficeError(u"上传附件内容至金山云存储失败（HTTP %s）" % st, 502)


def _wps365_upload_file(ctx, token, filename, content_type, raw_bytes, folder_name=""):
    drive_id = _wps365_get_personal_drive_id(ctx, token)
    safe_name = safe_wps_filename(filename)
    sha256_hex = hashlib.sha256(raw_bytes).hexdigest().lower()
    base_payload = {
        "name": safe_name,
        "size": len(raw_bytes),
        "hashes": [{"type": "sha256", "sum": sha256_hex}],
        "on_name_conflict": "rename",
        "upload_scene": "normal_upload",
    }
    req_payload = dict(base_payload)
    used_folder = bool(folder_name)
    if used_folder:
        req_payload["parent_path"] = [folder_name]
        req_payload["on_parent_path_conflict"] = "rename"

    refreshed_drive = False
    retried_root = False
    while True:
        req_path = "/drives/%s/files/0/request_upload" % urllib.parse.quote(drive_id, safe="")
        status, raw, data = _wps365_api_request(ctx, token, "POST", req_path, json_body=req_payload)
        if status == 404 and not refreshed_drive:
            refreshed_drive = True
            drive_id = _wps365_get_personal_drive_id(ctx, token, refresh=True)
            continue
        if status == 400 and used_folder and not retried_root:
            retried_root = True
            req_payload = dict(base_payload)
            continue
        if status != 200 or data.get("code") not in (0, None):
            _raise_wps365_error(status, raw, u"请求金山云文档上传地址失败")
        break

    up_data = data.get("data") or {}
    upload_id = str(up_data.get("upload_id") or "").strip()
    store_req = up_data.get("store_request") or {}
    if not upload_id:
        raise WpsOfficeError(u"金山云文档未返回有效的 upload_id", 502)

    if isinstance(store_req, dict) and store_req.get("url"):
        _wps365_store_upload(ctx, store_req, safe_name, content_type, raw_bytes)

    commit_path = "/drives/%s/files/0/commit_upload" % urllib.parse.quote(drive_id, safe="")
    c_status, c_raw, c_resp = _wps365_api_request(
        ctx, token, "POST", commit_path, json_body={"upload_id": upload_id}
    )
    if c_status != 200 or c_resp.get("code") not in (0, None):
        _raise_wps365_error(c_status, c_raw, u"提交金山云文档上传完成失败")
    c_data = c_resp.get("data") or {}
    file_id = str(c_data.get("id") or "").strip()
    real_drive_id = str(c_data.get("drive_id") or drive_id).strip()
    if not file_id:
        raise WpsOfficeError(u"金山云文档上传完成后未返回文件 ID", 502)
    link_url = str(c_data.get("link_url") or "").strip()
    if not link_url and c_data.get("link_id"):
        link_url = "https://www.kdocs.cn/l/" + str(c_data["link_id"]).strip()
    return "%s:%s" % (real_drive_id, file_id), link_url


def _split_wps365_ref(ctx, token, wps_file_id):
    ref = str(wps_file_id or "").strip()
    if ":" in ref:
        d_id, f_id = ref.split(":", 1)
        return d_id.strip(), f_id.strip()
    return _wps365_get_personal_drive_id(ctx, token), ref


def _wps365_get_edit_url(ctx, token, wps_file_id):
    d_id, f_id = _split_wps365_ref(ctx, token, wps_file_id)
    path = "/drives/%s/files/%s/meta?with_permission=true" % (
        urllib.parse.quote(d_id, safe=""),
        urllib.parse.quote(f_id, safe=""),
    )
    status, raw, data = _wps365_api_request(ctx, token, "GET", path)
    if status != 200 or data.get("code") not in (0, None):
        _raise_wps365_error(status, raw, u"获取金山云文档在线编辑链接失败")
    m_data = data.get("data") or {}
    edit_url = str(m_data.get("link_url") or "").strip()
    if not edit_url and m_data.get("link_id"):
        edit_url = "https://www.kdocs.cn/l/" + str(m_data["link_id"]).strip()
    if not edit_url:
        raise WpsOfficeError(u"金山云文档未返回有效的在线编辑地址（link_url）", 502)
    return edit_url, {}


def _wps365_download_bytes(ctx, token, wps_file_id):
    d_id, f_id = _split_wps365_ref(ctx, token, wps_file_id)
    path = "/drives/%s/files/%s/download" % (
        urllib.parse.quote(d_id, safe=""),
        urllib.parse.quote(f_id, safe=""),
    )
    status, raw, data = _wps365_api_request(ctx, token, "GET", path)
    if status != 200 or data.get("code") not in (0, None):
        _raise_wps365_error(status, raw, u"获取金山云文档最新内容下载地址失败")
    dl_url = str((data.get("data") or {}).get("url") or "").strip()
    if not dl_url:
        raise WpsOfficeError(u"金山云文档未返回有效的文件下载地址", 502)
    d_status, _, file_bytes = _http_request(ctx, "GET", dl_url, timeout=max(HTTP_TIMEOUT, 180))
    if d_status != 200:
        raise WpsOfficeError(u"从金山云存储下载文件失败（HTTP %s）" % d_status, 502)
    return file_bytes


def _wps365_delete_file(ctx, token, wps_file_id):
    d_id, f_id = _split_wps365_ref(ctx, token, wps_file_id)
    path = "/drives/%s/files/%s/delete" % (
        urllib.parse.quote(d_id, safe=""),
        urllib.parse.quote(f_id, safe=""),
    )
    status, raw, data = _wps365_api_request(ctx, token, "POST", path, json_body={})
    if status in (200, 204, 404):
        return
    if data.get("code") in (0, 400000103, 403410005, 404000001):
        return
    _raise_wps365_error(status, raw, u"删除金山云端副本失败")


def _use_wps365_v7(cfg, wps_file_id=""):
    if wps_file_id and ":" in str(wps_file_id):
        return True
    if wps_file_id and cfg.get("kdocs_api_version") == "v1":
        return False
    return cfg.get("kdocs_api_version") != "v1"


def _kdocs_upload_file(ctx, token, filename, content_type, raw_bytes, folder_name=""):
    body, ctype = _build_multipart_upload(filename, content_type, raw_bytes, folder_name=folder_name)
    qs = urllib.parse.urlencode({"access_token": token})
    endpoints = (
        "%s/personal/files/upload?%s" % (KDOCS_API_BASE, qs),
        "%s/personal/files?%s" % (KDOCS_API_BASE, qs),
    )
    last_status, last_raw = 0, b""
    for idx, url in enumerate(endpoints):
        status, _, raw = _http_request(
            ctx,
            "POST",
            url,
            headers={"Content-Type": ctype, "Accept": "application/json"},
            data=body,
            timeout=max(HTTP_TIMEOUT, 120),
        )
        last_status, last_raw = status, raw
        if idx == 0 and status in (404, 405):
            continue
        data = _decode_json_bytes(raw)
        if status == 200 and data.get("code") in (0, None):
            id_obj = (data.get("data") or {}).get("id") or {}
            if isinstance(id_obj, dict):
                file_token = str(id_obj.get("open_id") or id_obj.get("union_id") or "").strip()
            else:
                file_token = str(id_obj or "").strip()
            if file_token:
                return file_token
        _raise_kdocs_error(status, raw, u"上传附件至金山文档云盘失败")
    _raise_kdocs_error(last_status, last_raw, u"上传附件至金山文档云盘失败")


def _kdocs_get_edit_url(ctx, token, file_token):
    fid = urllib.parse.quote(str(file_token), safe="-_")
    url = "%s/personal/files/%s/url/with_edit_token?%s" % (
        KDOCS_API_BASE,
        fid,
        urllib.parse.urlencode({"access_token": token}),
    )
    status, _, raw = _http_request(ctx, "GET", url, headers={"Accept": "application/json"})
    data = _decode_json_bytes(raw)
    if status != 200 or data.get("code") not in (0, None):
        _raise_kdocs_error(status, raw, u"获取金山文档在线编辑链接失败")
    payload = data.get("data") or {}
    edit_url = str(payload.get("url") or "").strip()
    if not edit_url:
        raise WpsOfficeError(u"金山文档未返回有效的编辑地址", 502)
    return edit_url, (payload.get("token") or {})


def _kdocs_download_bytes(ctx, token, file_token):
    fid = urllib.parse.quote(str(file_token), safe="-_")
    url = "%s/personal/files/%s/download?%s" % (
        KDOCS_API_BASE,
        fid,
        urllib.parse.urlencode({"access_token": token}),
    )
    status, _, raw = _http_request(ctx, "GET", url, headers={"Accept": "application/json"})
    data = _decode_json_bytes(raw)
    if status != 200 or data.get("code") not in (0, None):
        _raise_kdocs_error(status, raw, u"获取金山文档最新内容下载地址失败")
    dl_url = str((data.get("data") or {}).get("url") or "").strip()
    if not dl_url:
        raise WpsOfficeError(u"金山文档未返回有效的文件下载地址", 502)
    d_status, _, file_bytes = _http_request(ctx, "GET", dl_url, timeout=max(HTTP_TIMEOUT, 180))
    if d_status != 200:
        raise WpsOfficeError(u"从金山云存储下载文件失败（HTTP %s）" % d_status, 502)
    return file_bytes


def _kdocs_delete_file(ctx, token, file_token):
    fid = urllib.parse.quote(str(file_token), safe="-_")
    url = "%s/personal/files/%s?%s" % (
        KDOCS_API_BASE,
        fid,
        urllib.parse.urlencode({"access_token": token}),
    )
    status, _, raw = _http_request(ctx, "DELETE", url, headers={"Accept": "application/json"})
    if status in (200, 204, 404):
        return
    data = _decode_json_bytes(raw)
    if status == 200 and data.get("code") in (0, None):
        return
    _raise_kdocs_error(status, raw, u"将金山云端副本移入回收站失败")


# --------------------------------------------------------------------------- 模式 B：WPS WebOffice 本地存储与回调


def weboffice_root(ctx):
    return os.path.join(ctx.data_dir, "wps_weboffice")


def _validate_file_id(file_id):
    fid = str(file_id or "").strip()
    if not FILE_ID_RE.match(fid):
        raise WpsOfficeError(u"无效的 WPS 文件标识", 400, code=40004)
    return fid


def _wo_file_dir(ctx, file_id):
    fid = _validate_file_id(file_id)
    root = os.path.realpath(weboffice_root(ctx))
    target = os.path.realpath(os.path.join(root, fid))
    if not target.startswith(root + os.sep):
        raise WpsOfficeError(u"非法的 WPS 文件路径", 400, code=40004)
    return target


def _write_atomic(path, raw_bytes):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(raw_bytes)
    os.replace(tmp, path)


def _load_wo_meta(file_dir):
    meta_path = os.path.join(file_dir, "meta.json")
    if not os.path.isfile(meta_path):
        return None
    try:
        with open(meta_path, "r", encoding="utf-8") as fh:
            obj = json.load(fh)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _save_wo_meta(file_dir, meta):
    meta_path = os.path.join(file_dir, "meta.json")
    _write_atomic(meta_path, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))


def _store_new_weboffice_file(ctx, file_id, filename, raw_bytes):
    file_dir = _wo_file_dir(ctx, file_id)
    os.makedirs(os.path.join(file_dir, "versions"), exist_ok=True)
    os.makedirs(os.path.join(file_dir, "pending"), exist_ok=True)
    now = int(time.time())
    sha1 = _sha1_bytes(raw_bytes)
    clean_name = safe_wps_filename(filename, fallback="document.docx")
    _write_atomic(os.path.join(file_dir, "current.bin"), raw_bytes)
    _write_atomic(os.path.join(file_dir, "versions", "v1.bin"), raw_bytes)
    meta = {
        "id": file_id,
        "name": clean_name,
        "version": 1,
        "size": len(raw_bytes),
        "sha1": sha1,
        "create_time": now,
        "modify_time": now,
        "creator_id": DEFAULT_USER_ID,
        "modifier_id": DEFAULT_USER_ID,
        "versions": [
            {
                "version": 1,
                "name": clean_name,
                "size": len(raw_bytes),
                "sha1": sha1,
                "create_time": now,
                "modify_time": now,
                "creator_id": DEFAULT_USER_ID,
                "modifier_id": DEFAULT_USER_ID,
            }
        ],
    }
    _save_wo_meta(file_dir, meta)
    return meta


def _commit_new_weboffice_version(ctx, file_id, raw_bytes, new_name=""):
    with _FS_LOCK:
        file_dir = _wo_file_dir(ctx, file_id)
        meta = _load_wo_meta(file_dir)
        if meta is None:
            raise WpsOfficeError(u"文件不存在", 404, code=40004)
        now = int(time.time())
        next_ver = int(meta.get("version") or 1) + 1
        sha1 = _sha1_bytes(raw_bytes)
        cur_name = safe_wps_filename(new_name, fallback=meta.get("name") or "document.docx") if new_name else (meta.get("name") or "document.docx")
        _write_atomic(os.path.join(file_dir, "current.bin"), raw_bytes)
        _write_atomic(os.path.join(file_dir, "versions", "v%d.bin" % next_ver), raw_bytes)
        meta["name"] = cur_name
        meta["version"] = next_ver
        meta["size"] = len(raw_bytes)
        meta["sha1"] = sha1
        meta["modify_time"] = now
        meta["modifier_id"] = DEFAULT_USER_ID
        versions = list(meta.get("versions") or [])
        versions.insert(
            0,
            {
                "version": next_ver,
                "name": cur_name,
                "size": len(raw_bytes),
                "sha1": sha1,
                "create_time": now,
                "modify_time": now,
                "creator_id": DEFAULT_USER_ID,
                "modifier_id": DEFAULT_USER_ID,
            },
        )
        meta["versions"] = versions[:50]
        _save_wo_meta(file_dir, meta)

        ctx.db.execute(
            """
            UPDATE wps_sessions
            SET cur_filename=?, version=?, file_size=?, file_sha1=?, updated_at=?
            WHERE mode='weboffice' AND wps_file_id=?
            """,
            (cur_name, next_ver, len(raw_bytes), sha1, now, file_id),
        )
        return _wo_public_file_info(meta)


def _wo_public_file_info(meta):
    return {
        "id": str(meta["id"]),
        "name": str(meta["name"]),
        "version": int(meta.get("version") or 1),
        "size": int(meta.get("size") or 0),
        "create_time": int(meta.get("create_time") or 0),
        "modify_time": int(meta.get("modify_time") or 0),
        "creator_id": str(meta.get("creator_id") or DEFAULT_USER_ID),
        "modifier_id": str(meta.get("modifier_id") or DEFAULT_USER_ID),
    }


def _build_minimal_docx_bytes():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>FeiniuMail WPS WebOffice Callback Probe</w:t></w:r></w:p></w:body>"
            "</w:document>",
        )
    return buf.getvalue()


def _ensure_probe_session(ctx):
    file_dir = _wo_file_dir(ctx, PROBE_FILE_ID)
    meta = _load_wo_meta(file_dir)
    if meta is None or not os.path.isfile(os.path.join(file_dir, "current.bin")):
        meta = _store_new_weboffice_file(ctx, PROBE_FILE_ID, u"肥牛邮箱回调调试探针.docx", _build_minimal_docx_bytes())
    row = ctx.db.query_one(
        "SELECT id FROM wps_sessions WHERE mode='weboffice' AND wps_file_id=?",
        (PROBE_FILE_ID,),
    )
    if row is None:
        now = int(time.time())
        ctx.db.execute(
            """
            INSERT INTO wps_sessions(
                mode, message_id, part_index, account_id, orig_filename, cur_filename,
                source_mime, wps_kind, wps_file_id, edit_url, preview_url,
                local_rel_path, version, file_size, file_sha1, created_at, updated_at
            ) VALUES ('weboffice', 0, 0, 0, ?, ?, ?, 'w', ?, '', '', ?, ?, ?, ?, ?, ?)
            """,
            (
                meta["name"],
                meta["name"],
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                PROBE_FILE_ID,
                PROBE_FILE_ID + "/current.bin",
                meta["version"],
                meta["size"],
                meta["sha1"],
                now,
                now,
            ),
        )
    return meta


def _ensure_wo_file_exists(ctx, file_id):
    fid = _validate_file_id(file_id)
    if fid == PROBE_FILE_ID:
        return _wo_file_dir(ctx, fid), _ensure_probe_session(ctx)
    file_dir = _wo_file_dir(ctx, fid)
    meta = _load_wo_meta(file_dir)
    if meta is None or not os.path.isfile(os.path.join(file_dir, "current.bin")):
        raise WpsOfficeError(u"文件不存在", 404, code=40004)
    return file_dir, meta


def _hdr(headers, name):
    target = name.lower()
    for k, v in (headers or {}).items():
        if str(k).lower() == target:
            return str(v or "").strip()
    return ""


def verify_weboffice_signature(ctx, method, raw_path_with_query, headers, body):
    cfg = get_config(ctx)
    app_id = cfg["weboffice_app_id"]
    app_secret = cfg["weboffice_app_secret"]
    if not app_id or not app_secret:
        raise WpsOfficeError(u"WPS WebOffice 尚未配置 AppID / AppSecret", 403, code=40003)

    auth_hdr = _hdr(headers, "Authorization")
    if not auth_hdr.startswith("WPS-2:"):
        raise WpsOfficeError(u"缺少 WPS-2 签名请求头", 403, code=40003)
    parts = auth_hdr.split(":", 2)
    if len(parts) != 3:
        raise WpsOfficeError(u"WPS-2 签名格式错误", 403, code=40003)
    _, req_app_id, req_sig = parts
    if not hmac.compare_digest(req_app_id.strip(), app_id):
        raise WpsOfficeError(u"WPS-2 AppID 不匹配", 403, code=40003)

    date_hdr = _hdr(headers, "Date")
    ctype_hdr = _hdr(headers, "Content-Type")
    md5_hdr = _hdr(headers, "Content-Md5").lower()
    if not date_hdr or not md5_hdr:
        raise WpsOfficeError(u"缺少 Date 或 Content-Md5 请求头", 403, code=40003)

    body_bytes = body or b""
    md5_ok = False
    if body_bytes:
        expected_md5 = hashlib.md5(body_bytes).hexdigest().lower()
        md5_ok = hmac.compare_digest(md5_hdr, expected_md5)
    else:
        raw_uri = str(raw_path_with_query or "")
        path_only = raw_uri.split("?", 1)[0]
        candidates = {raw_uri, path_only}
        idx = raw_uri.find("/v3/3rd/")
        if idx >= 0:
            candidates.add(raw_uri[idx:])
            candidates.add(path_only[path_only.find("/v3/3rd/"):])
        # 部分反向代理或调试器也会对空串计算 MD5
        candidates.add("")
        for cand in candidates:
            if hmac.compare_digest(md5_hdr, hashlib.md5(cand.encode("utf-8")).hexdigest().lower()):
                md5_ok = True
                break
    if not md5_ok:
        raise WpsOfficeError(u"WPS-2 Content-Md5 校验失败", 403, code=40003)

    sig_ok = False
    for ctype_cand in (ctype_hdr, ""):
        expected = hashlib.sha1((app_secret + md5_hdr + ctype_cand + date_hdr).encode("utf-8")).hexdigest().lower()
        if hmac.compare_digest(req_sig.strip().lower(), expected):
            sig_ok = True
            break
    if not sig_ok:
        raise WpsOfficeError(u"WPS-2 Authorization 签名校验失败", 403, code=40003)


def _cb_base_url(ctx, req_base_url=""):
    cfg = get_config(ctx)
    if cfg["weboffice_callback_base"]:
        return cfg["weboffice_callback_base"].rstrip("/")
    return str(req_base_url or "").strip().rstrip("/")


def cb_file_info(ctx, file_id):
    _, meta = _ensure_wo_file_exists(ctx, file_id)
    return {"code": 0, "message": "", "data": _wo_public_file_info(meta)}, 200


def cb_file_download(ctx, file_id, req_base_url=""):
    _, meta = _ensure_wo_file_exists(ctx, file_id)
    fid = str(meta["id"])
    ticket = ctx.issue_action_ticket("wps_cb_dl", fid, ttl=3600)
    base = _cb_base_url(ctx, req_base_url)
    dl_url = "%s/api/wps/weboffice/raw/%s?_wt=%s" % (
        base,
        urllib.parse.quote(fid, safe=""),
        urllib.parse.quote(ticket, safe=""),
    )
    return {
        "code": 0,
        "message": "",
        "data": {
            "url": dl_url,
            "digest": str(meta.get("sha1") or ""),
            "digest_type": "sha1",
        },
    }, 200


def cb_raw_download(ctx, file_id, ticket, version=None):
    fid = _validate_file_id(file_id)
    target = ("%s:%d" % (fid, int(version))) if version is not None else fid
    if not ticket or not ctx.check_action_ticket(ticket, "wps_cb_dl", target=target):
        raise WpsOfficeError(u"下载凭证无效或已过期", 403, code=40003)
    file_dir, meta = _ensure_wo_file_exists(ctx, fid)
    if version is not None:
        v_path = os.path.join(file_dir, "versions", "v%d.bin" % int(version))
        if not os.path.isfile(v_path):
            raise WpsOfficeError(u"指定版本不存在", 404, code=40004)
        bin_path = v_path
    else:
        bin_path = os.path.join(file_dir, "current.bin")
    with open(bin_path, "rb") as fh:
        raw = fh.read()
    filename = str(meta.get("name") or (fid + ".bin"))
    return raw, filename, _mime_for_filename(filename)


def cb_file_permission(ctx, file_id):
    _ensure_wo_file_exists(ctx, file_id)
    return {
        "code": 0,
        "message": "",
        "data": {
            "user_id": DEFAULT_USER_ID,
            "read": 1,
            "update": 1,
            "download": 1,
            "rename": 1,
            "history": 1,
            "copy": 1,
            "print": 1,
            "saveas": 1,
            "comment": 1,
        },
    }, 200


def cb_users(ctx, user_ids):
    ids = [str(uid).strip() for uid in (user_ids or []) if str(uid).strip()]
    if not ids:
        ids = [DEFAULT_USER_ID]
    tok = _get_token_record(ctx)
    display_name = tok.get("user_name") or DEFAULT_USER_NAME
    return {
        "code": 0,
        "message": "",
        "data": [{"id": uid, "name": display_name} for uid in ids],
    }, 200


def cb_upload_prepare(ctx, file_id):
    _ensure_wo_file_exists(ctx, file_id)
    return {"code": 0, "message": "", "data": {"digest_types": ["sha1"]}}, 200


def cb_upload_address(ctx, file_id, payload, req_base_url=""):
    _, meta = _ensure_wo_file_exists(ctx, file_id)
    fid = str(meta["id"])
    upload_token = secrets.token_hex(16)
    ticket = ctx.issue_action_ticket("wps_cb_put", "%s:%s" % (fid, upload_token), ttl=3600)
    base = _cb_base_url(ctx, req_base_url)
    put_url = "%s/api/wps/weboffice/put/%s/%s?_wt=%s" % (
        base,
        urllib.parse.quote(fid, safe=""),
        upload_token,
        urllib.parse.quote(ticket, safe=""),
    )
    return {
        "code": 0,
        "message": "",
        "data": {
            "url": put_url,
            "method": "PUT",
            "send_back_params": {
                "upload_token": upload_token,
                "name": str((payload or {}).get("name") or meta["name"]),
            },
        },
    }, 200


def cb_put_binary(ctx, file_id, upload_token, ticket, raw_bytes):
    fid = _validate_file_id(file_id)
    ut = str(upload_token or "").strip().lower()
    if not UPLOAD_TOKEN_RE.match(ut):
        raise WpsOfficeError(u"无效的上传令牌", 400, code=40005)
    if not ticket or not ctx.check_action_ticket(ticket, "wps_cb_put", target="%s:%s" % (fid, ut)):
        raise WpsOfficeError(u"上传凭证无效或已过期", 403, code=40003)
    file_dir, _ = _ensure_wo_file_exists(ctx, fid)
    pending_path = os.path.join(file_dir, "pending", ut + ".bin")
    _write_atomic(pending_path, raw_bytes or b"")
    return {"code": 0, "message": "", "data": {"size": len(raw_bytes or b"")}}, 200


def cb_upload_complete(ctx, file_id, payload):
    payload = payload or {}
    file_dir, meta = _ensure_wo_file_exists(ctx, file_id)
    fid = str(meta["id"])
    sb = payload.get("send_back_params") or {}
    req_obj = payload.get("request") or {}
    ut = str(sb.get("upload_token") or "").strip().lower()
    if not UPLOAD_TOKEN_RE.match(ut):
        raise WpsOfficeError(u"缺少有效的 upload_token", 400, code=40005)
    pending_path = os.path.join(file_dir, "pending", ut + ".bin")
    if not os.path.isfile(pending_path):
        raise WpsOfficeError(u"未找到对应的待提交文件数据", 400, code=40005)
    with open(pending_path, "rb") as fh:
        raw_bytes = fh.read()
    try:
        os.remove(pending_path)
    except OSError:
        pass
    new_name = str(req_obj.get("name") or sb.get("name") or "").strip()
    info = _commit_new_weboffice_version(ctx, fid, raw_bytes, new_name=new_name)
    return {"code": 0, "message": "", "data": info}, 200


def _parse_multipart_form(content_type_header, raw_body):
    hdr = ("Content-Type: %s\r\nMIME-Version: 1.0\r\n\r\n" % (content_type_header or "")).encode("latin-1", errors="ignore")
    msg = email.parser.BytesParser().parsebytes(hdr + (raw_body or b""))
    fields = {}
    file_bytes = None
    file_name = ""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_maintype() == "multipart":
                continue
            name = part.get_param("name", header="content-disposition") or ""
            fname = part.get_filename()
            payload = part.get_payload(decode=True) or b""
            if name == "file" or fname:
                file_bytes = payload
                if fname:
                    file_name = str(fname)
            elif name:
                fields[name] = payload.decode("utf-8", errors="replace").strip()
    return fields, file_bytes, file_name


def cb_upload_single_phase(ctx, file_id, content_type_header, raw_body):
    _, meta = _ensure_wo_file_exists(ctx, file_id)
    fid = str(meta["id"])
    fields, file_bytes, part_filename = _parse_multipart_form(content_type_header, raw_body)
    if file_bytes is None:
        raise WpsOfficeError(u"未在表单中找到 file 文件内容", 400, code=40005)
    new_name = str(fields.get("name") or part_filename or "").strip()
    info = _commit_new_weboffice_version(ctx, fid, file_bytes, new_name=new_name)
    return {"code": 0, "message": "", "data": info}, 200


def cb_rename(ctx, file_id, payload):
    new_name = str((payload or {}).get("name") or "").strip()
    if not new_name:
        raise WpsOfficeError(u"文件名不能为空", 400, code=40005)
    clean_name = safe_wps_filename(new_name, fallback="document")
    with _FS_LOCK:
        file_dir, meta = _ensure_wo_file_exists(ctx, file_id)
        now = int(time.time())
        meta["name"] = clean_name
        meta["modify_time"] = now
        meta["modifier_id"] = DEFAULT_USER_ID
        _save_wo_meta(file_dir, meta)
        ctx.db.execute(
            "UPDATE wps_sessions SET cur_filename=?, updated_at=? WHERE mode='weboffice' AND wps_file_id=?",
            (clean_name, now, str(meta["id"])),
        )
    return {"code": 0, "message": ""}, 200


def cb_versions(ctx, file_id):
    _, meta = _ensure_wo_file_exists(ctx, file_id)
    fid = str(meta["id"])
    histories = []
    for item in (meta.get("versions") or []):
        histories.append(
            {
                "id": fid,
                "name": str(item.get("name") or meta["name"]),
                "version": int(item.get("version") or 1),
                "size": int(item.get("size") or 0),
                "create_time": int(item.get("create_time") or meta["create_time"]),
                "modify_time": int(item.get("modify_time") or meta["modify_time"]),
                "creator_id": str(item.get("creator_id") or DEFAULT_USER_ID),
                "modifier_id": str(item.get("modifier_id") or DEFAULT_USER_ID),
            }
        )
    return {"code": 0, "message": "", "data": {"histories": histories}}, 200


def cb_version_info(ctx, file_id, version):
    file_dir, meta = _ensure_wo_file_exists(ctx, file_id)
    ver = int(version)
    v_path = os.path.join(file_dir, "versions", "v%d.bin" % ver)
    if not os.path.isfile(v_path):
        raise WpsOfficeError(u"指定版本不存在", 404, code=40004)
    found = None
    for item in (meta.get("versions") or []):
        if int(item.get("version") or 0) == ver:
            found = item
            break
    if found is None:
        found = meta
    return {
        "code": 0,
        "message": "",
        "data": {
            "id": str(meta["id"]),
            "name": str(found.get("name") or meta["name"]),
            "version": ver,
            "size": int(os.path.getsize(v_path)),
            "create_time": int(found.get("create_time") or meta["create_time"]),
            "modify_time": int(found.get("modify_time") or meta["modify_time"]),
            "creator_id": str(found.get("creator_id") or DEFAULT_USER_ID),
            "modifier_id": str(found.get("modifier_id") or DEFAULT_USER_ID),
        },
    }, 200


def cb_version_download(ctx, file_id, version, req_base_url=""):
    file_dir, meta = _ensure_wo_file_exists(ctx, file_id)
    ver = int(version)
    v_path = os.path.join(file_dir, "versions", "v%d.bin" % ver)
    if not os.path.isfile(v_path):
        raise WpsOfficeError(u"指定版本不存在", 404, code=40004)
    fid = str(meta["id"])
    ticket = ctx.issue_action_ticket("wps_cb_dl", "%s:%d" % (fid, ver), ttl=3600)
    base = _cb_base_url(ctx, req_base_url)
    dl_url = "%s/api/wps/weboffice/raw/%s?version=%d&_wt=%s" % (
        base,
        urllib.parse.quote(fid, safe=""),
        ver,
        urllib.parse.quote(ticket, safe=""),
    )
    return {"code": 0, "message": "", "data": {"url": dl_url}}, 200


# --------------------------------------------------------------------------- 统一会话 API


def _get_session_row(ctx, session_id):
    row = ctx.db.query_one("SELECT * FROM wps_sessions WHERE id=?", (int(session_id),))
    if row is None:
        raise WpsOfficeError(u"未找到对应的金山文档会话记录", 404)
    return dict(row)


def _build_weboffice_urls(cfg, office_type, file_id, wo_token):
    domain = (cfg.get("weboffice_domain") or DEFAULT_WEBOFFICE_DOMAIN).rstrip("/")
    app_id = cfg.get("weboffice_app_id") or ""
    qs = urllib.parse.urlencode(
        {
            "_w_appid": app_id,
            "_w_tokentype": "0",
            "fnmail_tk": wo_token,
        }
    )
    url = "%s/office/%s/%s?%s" % (domain, office_type, urllib.parse.quote(file_id, safe=""), qs)
    return url, url


def _format_session_response(ctx, row, reused=False, kdocs_token_obj=None):
    cfg = get_config(ctx)
    row_dict = dict(row)
    kind_meta = WPS_KINDS.get(row_dict["wps_kind"], WPS_KINDS["w"])
    cur_name = row_dict.get("cur_filename") or row_dict["orig_filename"]
    formats = _export_formats_for(cur_name, row_dict["wps_kind"], mode=row_dict["mode"])
    def_ext = formats[0]["ext"]
    sid = int(row_dict["id"])
    dl_ticket = ctx.issue_action_ticket("wps_dl", str(sid), ttl=3600)
    wo_token = ""
    if row_dict["mode"] == "weboffice":
        wo_token = ctx.issue_action_ticket("wps_wo_ui", row_dict["wps_file_id"], ttl=3600)
        edit_url, preview_url = _build_weboffice_urls(cfg, kind_meta["office_type"], row_dict["wps_file_id"], wo_token)
        row_dict["edit_url"] = edit_url
        row_dict["preview_url"] = preview_url
    return {
        "reused": bool(reused),
        "mode": row_dict["mode"],
        "session": {
            "id": sid,
            "mode": row_dict["mode"],
            "message_id": int(row_dict["message_id"]),
            "part_index": int(row_dict["part_index"]),
            "account_id": int(row_dict["account_id"]),
            "orig_filename": row_dict["orig_filename"],
            "cur_filename": cur_name,
            "wps_kind": row_dict["wps_kind"],
            "wps_kind_label": kind_meta["label"],
            "wps_icon": kind_meta["icon"],
            "office_type": kind_meta["office_type"],
            "wps_file_id": row_dict["wps_file_id"],
            "edit_url": row_dict["edit_url"],
            "preview_url": row_dict["preview_url"],
            "version": int(row_dict.get("version") or 1),
            "file_size": int(row_dict.get("file_size") or 0),
            "created_at": int(row_dict.get("created_at") or 0),
            "updated_at": int(row_dict.get("updated_at") or 0),
        },
        "export_formats": formats,
        "default_export_ext": def_ext,
        "default_export_filename": cur_name,
        "download_ticket": dl_ticket,
        "default_save_subfolder": cfg["default_save_subfolder"],
        "weboffice_app_id": cfg["weboffice_app_id"] if row_dict["mode"] == "weboffice" else "",
        "weboffice_jssdk_url": cfg["weboffice_jssdk_url"] if row_dict["mode"] == "weboffice" else "",
        "weboffice_token": wo_token,
        "kdocs_edit_token": kdocs_token_obj or {},
    }


def open_or_create_session(ctx, message_id, part_index, force_new=False):
    cfg = get_config(ctx)
    mode = cfg["mode"]
    mid = int(message_id)
    pidx = int(part_index)
    token = ""

    if mode == "weboffice":
        if not cfg["weboffice_app_id"] or not cfg["weboffice_app_secret"]:
            raise WpsOfficeError(u"请先在「金山文档设置」中配置 WebOffice AppID 和 AppSecret", 400)
    elif mode == "personal":
        _require_personal_auth(ctx)
    else:
        token = get_valid_kdocs_token(ctx)

    msg_row = repo.get_message(ctx, mid)
    if msg_row is None:
        raise WpsOfficeError(u"原邮件不存在或已被删除", 404)

    if not force_new:
        existing = ctx.db.query_one(
            """
            SELECT * FROM wps_sessions
            WHERE mode=? AND message_id=? AND part_index=?
            ORDER BY updated_at DESC, id DESC LIMIT 1
            """,
            (mode, mid, pidx),
        )
        if existing is not None:
            ex = dict(existing)
            if mode == "weboffice":
                file_dir = _wo_file_dir(ctx, ex["wps_file_id"])
                wo_meta = _load_wo_meta(file_dir)
                if wo_meta is not None and os.path.isfile(os.path.join(file_dir, "current.bin")):
                    now = int(time.time())
                    ctx.db.execute("UPDATE wps_sessions SET updated_at=? WHERE id=?", (now, int(ex["id"])))
                    ex["updated_at"] = now
                    return _format_session_response(ctx, ex, reused=True)
            elif mode == "personal":
                try:
                    edit_url, tok_obj = _personal_get_edit_url(ctx, ex["wps_file_id"])
                    now = int(time.time())
                    ctx.db.execute(
                        "UPDATE wps_sessions SET edit_url=?, preview_url=?, updated_at=? WHERE id=?",
                        (edit_url, edit_url, now, int(ex["id"])),
                    )
                    ex["edit_url"] = edit_url
                    ex["preview_url"] = edit_url
                    ex["updated_at"] = now
                    return _format_session_response(ctx, ex, reused=True, kdocs_token_obj=tok_obj)
                except WpsOfficeError as exc:
                    if exc.status in (401, 403):
                        raise
                    # 云端文件可能已被用户删除，自动重新上传创建新会话
            else:
                use_v7 = _use_wps365_v7(cfg)
                if _use_wps365_v7(cfg, ex["wps_file_id"]) == use_v7:
                    try:
                        if use_v7:
                            edit_url, tok_obj = _wps365_get_edit_url(ctx, token, ex["wps_file_id"])
                        else:
                            edit_url, tok_obj = _kdocs_get_edit_url(ctx, token, ex["wps_file_id"])
                        now = int(time.time())
                        ctx.db.execute(
                            "UPDATE wps_sessions SET edit_url=?, preview_url=?, updated_at=? WHERE id=?",
                            (edit_url, edit_url, now, int(ex["id"])),
                        )
                        ex["edit_url"] = edit_url
                        ex["preview_url"] = edit_url
                        ex["updated_at"] = now
                        return _format_session_response(ctx, ex, reused=True, kdocs_token_obj=tok_obj)
                    except WpsOfficeError as exc:
                        if exc.status in (401, 403):
                            raise
                        # 云端文件可能已被用户删除，自动重新上传创建新会话

    raw_eml = ctx.blobs.read(msg_row.get("eml_path"))
    if not raw_eml:
        raise WpsOfficeError(u"邮件原文缺失，无法读取附件", 404)
    part = mailparser.part_payload_safe(raw_eml, pidx)
    if part is None:
        raise WpsOfficeError(u"附件不存在", 404)

    filename = safe_wps_filename(part.get("filename") or u"附件.docx")
    cur_filename = filename
    source_mime = str(part.get("content_type") or _mime_for_filename(filename)).split(";", 1)[0].strip().lower()
    raw_bytes = part.get("data") or b""
    wps_kind = detect_wps_kind(filename, source_mime)
    if not wps_kind:
        raise WpsOfficeError(u"暂不支持在金山在线文档中打开此格式（%s）" % filename, 400)

    now = int(time.time())
    sha1 = _sha1_bytes(raw_bytes)
    kdocs_token_obj = None

    if mode == "weboffice":
        file_id = "fm" + secrets.token_hex(12)
        wo_meta = _store_new_weboffice_file(ctx, file_id, filename, raw_bytes)
        local_rel = file_id + "/current.bin"
        wo_token = ctx.issue_action_ticket("wps_wo_ui", file_id, ttl=3600)
        edit_url, preview_url = _build_weboffice_urls(cfg, WPS_KINDS[wps_kind]["office_type"], file_id, wo_token)
        version = int(wo_meta["version"])
        fsize = int(wo_meta["size"])
    elif mode == "personal":
        file_id, edit_url, cur_filename = _personal_upload_file(
            ctx, filename, raw_bytes, folder_name=cfg["kdocs_folder_name"]
        )
        if not edit_url:
            edit_url, kdocs_token_obj = _personal_get_edit_url(ctx, file_id)
        preview_url = edit_url
        local_rel = ""
        version = 1
        fsize = len(raw_bytes)
    elif _use_wps365_v7(cfg):
        file_id, edit_url = _wps365_upload_file(ctx, token, filename, source_mime, raw_bytes, folder_name=cfg["kdocs_folder_name"])
        if not edit_url:
            edit_url, kdocs_token_obj = _wps365_get_edit_url(ctx, token, file_id)
        preview_url = edit_url
        local_rel = ""
        version = 1
        fsize = len(raw_bytes)
    else:
        file_id = _kdocs_upload_file(ctx, token, filename, source_mime, raw_bytes, folder_name=cfg["kdocs_folder_name"])
        edit_url, kdocs_token_obj = _kdocs_get_edit_url(ctx, token, file_id)
        preview_url = edit_url
        local_rel = ""
        version = 1
        fsize = len(raw_bytes)

    cur = ctx.db.execute(
        """
        INSERT INTO wps_sessions(
            mode, message_id, part_index, account_id, orig_filename, cur_filename,
            source_mime, wps_kind, wps_file_id, edit_url, preview_url,
            local_rel_path, version, file_size, file_sha1, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            mode,
            mid,
            pidx,
            int(msg_row.get("account_id") or 0),
            filename,
            cur_filename,
            source_mime,
            wps_kind,
            file_id,
            edit_url,
            preview_url,
            local_rel,
            version,
            fsize,
            sha1,
            now,
            now,
        ),
    )
    row = _get_session_row(ctx, cur.lastrowid)
    return _format_session_response(ctx, row, reused=False, kdocs_token_obj=kdocs_token_obj)


def get_session_detail(ctx, session_id, check_remote=False):
    row = _get_session_row(ctx, session_id)
    tok_obj = None
    if row["mode"] == "personal" and check_remote:
        edit_url, tok_obj = _personal_get_edit_url(ctx, row["wps_file_id"])
        now = int(time.time())
        ctx.db.execute(
            "UPDATE wps_sessions SET edit_url=?, preview_url=?, updated_at=? WHERE id=?",
            (edit_url, edit_url, now, int(row["id"])),
        )
        row["edit_url"] = edit_url
        row["preview_url"] = edit_url
        row["updated_at"] = now
    elif row["mode"] == "kdocs" and check_remote:
        cfg = get_config(ctx)
        token = get_valid_kdocs_token(ctx)
        if _use_wps365_v7(cfg, row["wps_file_id"]):
            edit_url, tok_obj = _wps365_get_edit_url(ctx, token, row["wps_file_id"])
        else:
            edit_url, tok_obj = _kdocs_get_edit_url(ctx, token, row["wps_file_id"])
        now = int(time.time())
        ctx.db.execute(
            "UPDATE wps_sessions SET edit_url=?, preview_url=?, updated_at=? WHERE id=?",
            (edit_url, edit_url, now, int(row["id"])),
        )
        row["edit_url"] = edit_url
        row["preview_url"] = edit_url
        row["updated_at"] = now
    return _format_session_response(ctx, row, reused=True, kdocs_token_obj=tok_obj)


def export_session_file(ctx, session_id, export_ext="", custom_filename=""):
    row = _get_session_row(ctx, session_id)
    cur_name = row.get("cur_filename") or row["orig_filename"]
    out_filename = _build_download_name(cur_name, target_ext=export_ext, custom_filename=custom_filename)
    out_mime = _mime_for_filename(out_filename)

    if row["mode"] == "weboffice":
        file_dir, _ = _ensure_wo_file_exists(ctx, row["wps_file_id"])
        bin_path = os.path.join(file_dir, "current.bin")
        with open(bin_path, "rb") as fh:
            raw = fh.read()
        return raw, out_filename, out_mime

    if row["mode"] == "personal":
        raw = _personal_download_bytes(
            ctx,
            row["wps_file_id"],
            cur_filename=cur_name,
            wps_kind=row["wps_kind"],
            target_ext=export_ext,
        )
        return raw, out_filename, out_mime

    cfg = get_config(ctx)
    token = get_valid_kdocs_token(ctx)
    if _use_wps365_v7(cfg, row["wps_file_id"]):
        raw = _wps365_download_bytes(ctx, token, row["wps_file_id"])
    else:
        raw = _kdocs_download_bytes(ctx, token, row["wps_file_id"])
    return raw, out_filename, out_mime


def stage_session_for_mail(ctx, session_id, export_ext="", custom_filename=""):
    raw_bytes, out_filename, export_mime = export_session_file(
        ctx, session_id, export_ext=export_ext, custom_filename=custom_filename
    )
    folder = google_office.staged_dir(ctx)
    os.makedirs(folder, exist_ok=True)
    staged_id = secrets.token_hex(16)
    bin_path = os.path.join(folder, staged_id + ".bin")
    meta_path = os.path.join(folder, staged_id + ".json")

    _write_atomic(bin_path, raw_bytes)
    meta = {
        "staged_id": staged_id,
        "filename": out_filename,
        "content_type": export_mime,
        "size": len(raw_bytes),
        "created_at": int(time.time()),
    }
    _write_atomic(meta_path, json.dumps(meta, ensure_ascii=False).encode("utf-8"))
    return meta


def save_session_to_nas(ctx, session_id, export_ext="", subfolder="", custom_filename="", overwrite=False):
    cfg = get_config(ctx)
    try:
        parts = google_office._validate_nas_subfolder(subfolder or cfg["default_save_subfolder"])
    except google_office.GoogleOfficeError as exc:
        raise WpsOfficeError(exc.message, exc.status)

    raw_bytes, out_filename, _export_mime = export_session_file(
        ctx, session_id, export_ext=export_ext, custom_filename=custom_filename
    )
    nas_root = os.path.realpath(ctx.blobs.root)
    target_dir = os.path.realpath(os.path.join(nas_root, *parts))
    if target_dir != nas_root and not target_dir.startswith(nas_root + os.sep):
        raise WpsOfficeError(u"目标保存目录超出 NAS 共享目录范围", 400)
    os.makedirs(target_dir, exist_ok=True)

    if overwrite:
        target_path = os.path.join(target_dir, out_filename)
        final_name = out_filename
    else:
        target_path, final_name = google_office._dedupe_target_path(target_dir, out_filename)

    tmp_path = target_path + ".fnmail.tmp"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(raw_bytes)
        os.replace(tmp_path, target_path)
    except OSError as exc:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise WpsOfficeError(u"保存到 NAS 失败：%s" % exc, 500)

    real_target = os.path.realpath(target_path)
    rel_path = os.path.relpath(real_target, nas_root).replace(os.sep, "/")
    return {
        "ok": True,
        "path": real_target,
        "rel_path": rel_path,
        "filename": final_name,
        "size": len(raw_bytes),
        "mailbox_root": nas_root,
    }


def delete_session(ctx, session_id):
    row = _get_session_row(ctx, session_id)
    if row["mode"] == "weboffice":
        fid = str(row["wps_file_id"] or "")
        if fid and fid != PROBE_FILE_ID:
            try:
                fdir = _wo_file_dir(ctx, fid)
                if os.path.isdir(fdir):
                    shutil.rmtree(fdir, ignore_errors=True)
            except WpsOfficeError:
                pass
    elif row["mode"] == "personal":
        ctx.db.execute("DELETE FROM wps_sessions WHERE id=?", (int(row["id"]),))
        return {
            "ok": True,
            "remote_kept": True,
            "message": u"已移除本地会话记录（金山个人云盘官方 Skill 为保护用户数据不提供远程删除接口，云盘副本仍保留在你的金山文档中）",
        }
    else:
        try:
            cfg = get_config(ctx)
            token = get_valid_kdocs_token(ctx)
            if _use_wps365_v7(cfg, row["wps_file_id"]):
                _wps365_delete_file(ctx, token, row["wps_file_id"])
            else:
                _kdocs_delete_file(ctx, token, row["wps_file_id"])
        except WpsOfficeError as exc:
            if exc.status != 401:
                raise
    ctx.db.execute("DELETE FROM wps_sessions WHERE id=?", (int(row["id"]),))
    return {"ok": True}


def cleanup_temp_files(ctx, max_age=7 * 86400):
    root = weboffice_root(ctx)
    if not os.path.isdir(root):
        return
    cutoff = time.time() - max(3600, int(max_age))
    try:
        for fid in os.listdir(root):
            pending_dir = os.path.join(root, fid, "pending")
            if not os.path.isdir(pending_dir):
                continue
            for fname in os.listdir(pending_dir):
                fpath = os.path.join(pending_dir, fname)
                if not os.path.isfile(fpath):
                    continue
                try:
                    if os.path.getmtime(fpath) < cutoff:
                        os.remove(fpath)
                except OSError:
                    continue
    except OSError:
        pass
