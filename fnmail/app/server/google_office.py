# -*- coding: utf-8 -*-
"""Google 在线 Office 套件（Docs / Sheets / Slides）集成模块。

设计说明：
- 100% Python 3 标准库实现，零第三方依赖。
- OAuth 2.0 作用域严格限定为单一非敏感最小权限 `drive.file`，既避免 Google
  混合作用域触发默认未勾选的细粒度复选框，也确保仅能访问本应用创建的文件。
- 同时支持 Device Flow（TV / 受限设备客户端，无需回调地址，适配局域网 IP）
  与 Authorization Code Flow（Web 自动回调 / 桌面应用 http://127.0.0.1 粘贴链接）。
- Client Secret、Access Token 与 Refresh Token 统一使用主密钥加密后存入 meta 表。
"""
import json
import mimetypes
import os
import re
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

import mailparser
import repo
import security

OAUTH_DEVICE_CODE_URL = "https://oauth2.googleapis.com/device/code"
OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
OAUTH_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"
DRIVE_ABOUT_URL = "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress,displayName)"
DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"
DRIVE_UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"
GOOGLE_SCOPES = "https://www.googleapis.com/auth/drive.file"
HTTP_TIMEOUT = 45

CONFIG_META_KEY = "google_oauth_config"
TOKEN_META_KEY = "google_oauth_token"
DEFAULT_DRIVE_FOLDER = u"FeiniuMail 在线编辑"
DEFAULT_SAVE_SUBFOLDER = u"编辑保存"
STAGED_ID_RE = re.compile(r"^[0-9a-f]{32}$")
SAFE_BAD_CHARS_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

GOOGLE_KINDS = {
    "doc": {
        "kind": "doc",
        "label": u"Google 文档 (Docs)",
        "short_label": u"Docs",
        "icon": u"📘",
        "google_mime": "application/vnd.google-apps.document",
        "url_segment": "document",
        "default_ext": "docx",
        "extensions": (
            "docx", "doc", "docm", "dot", "dotx", "dotm",
            "odt", "rtf", "txt", "md", "markdown", "html", "htm", "pdf",
        ),
        "preserve_exts": ("odt", "rtf", "txt"),
    },
    "sheet": {
        "kind": "sheet",
        "label": u"Google 表格 (Sheets)",
        "short_label": u"Sheets",
        "icon": u"📊",
        "google_mime": "application/vnd.google-apps.spreadsheet",
        "url_segment": "spreadsheets",
        "default_ext": "xlsx",
        "extensions": (
            "xlsx", "xls", "xlsm", "xltx", "xlt", "xltm",
            "ods", "fods", "csv", "tsv",
        ),
        "preserve_exts": ("ods", "csv", "tsv"),
    },
    "slide": {
        "kind": "slide",
        "label": u"Google 幻灯片 (Slides)",
        "short_label": u"Slides",
        "icon": u"📙",
        "google_mime": "application/vnd.google-apps.presentation",
        "url_segment": "presentation",
        "default_ext": "pptx",
        "extensions": (
            "pptx", "ppt", "pptm", "potx", "pot", "potm",
            "ppsx", "pps", "ppsm", "odp",
        ),
        "preserve_exts": ("odp",),
    },
}

EXPORT_FORMATS = {
    "doc": [
        {
            "ext": "docx",
            "label": u"Word 文档 (.docx)",
            "mime": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        },
        {
            "ext": "pdf",
            "label": u"PDF 文档 (.pdf)",
            "mime": "application/pdf",
        },
        {
            "ext": "odt",
            "label": u"OpenDocument 文本 (.odt)",
            "mime": "application/vnd.oasis.opendocument.text",
        },
        {
            "ext": "rtf",
            "label": u"富文本格式 (.rtf)",
            "mime": "application/rtf",
        },
        {
            "ext": "txt",
            "label": u"纯文本 (.txt)",
            "mime": "text/plain",
        },
    ],
    "sheet": [
        {
            "ext": "xlsx",
            "label": u"Excel 表格 (.xlsx)",
            "mime": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        },
        {
            "ext": "pdf",
            "label": u"PDF 文档 (.pdf)",
            "mime": "application/pdf",
        },
        {
            "ext": "ods",
            "label": u"OpenDocument 表格 (.ods)",
            "mime": "application/vnd.oasis.opendocument.spreadsheet",
        },
        {
            "ext": "csv",
            "label": u"CSV 逗号分隔 (.csv)",
            "mime": "text/csv",
        },
        {
            "ext": "tsv",
            "label": u"TSV 制表符分隔 (.tsv)",
            "mime": "text/tab-separated-values",
        },
    ],
    "slide": [
        {
            "ext": "pptx",
            "label": u"PowerPoint 演示文稿 (.pptx)",
            "mime": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        },
        {
            "ext": "pdf",
            "label": u"PDF 文档 (.pdf)",
            "mime": "application/pdf",
        },
        {
            "ext": "odp",
            "label": u"OpenDocument 演示文稿 (.odp)",
            "mime": "application/vnd.oasis.opendocument.presentation",
        },
        {
            "ext": "txt",
            "label": u"纯文本讲稿 (.txt)",
            "mime": "text/plain",
        },
    ],
}

_EXT_TO_KIND = {}
for _kind_key, _meta in GOOGLE_KINDS.items():
    for _ext in _meta["extensions"]:
        _EXT_TO_KIND[_ext] = _kind_key

_MIME_HINTS = (
    ("application/vnd.openxmlformats-officedocument.presentationml", "slide"),
    ("application/vnd.ms-powerpoint", "slide"),
    ("application/vnd.oasis.opendocument.presentation", "slide"),
    ("application/vnd.openxmlformats-officedocument.spreadsheetml", "sheet"),
    ("application/vnd.ms-excel", "sheet"),
    ("application/vnd.oasis.opendocument.spreadsheet", "sheet"),
    ("text/csv", "sheet"),
    ("text/tab-separated-values", "sheet"),
    ("application/vnd.openxmlformats-officedocument.wordprocessingml", "doc"),
    ("application/msword", "doc"),
    ("application/vnd.oasis.opendocument.text", "doc"),
    ("application/rtf", "doc"),
    ("text/rtf", "doc"),
    ("application/pdf", "doc"),
    ("text/plain", "doc"),
    ("text/markdown", "doc"),
    ("text/html", "doc"),
)


class GoogleOfficeError(Exception):
    def __init__(self, message, status=400):
        super(GoogleOfficeError, self).__init__(message)
        self.message = message
        self.status = int(status)


# --------------------------------------------------------------------------- 格式工具


def _ext_of(filename):
    text = str(filename or "").strip()
    if "." not in text:
        return ""
    return text.rsplit(".", 1)[1].lower()


def _base_of(filename):
    text = os.path.basename(str(filename or "").strip())
    if "." in text:
        base = text.rsplit(".", 1)[0].strip()
        if base:
            return base
    return text or "document"


def safe_filename(name, fallback="document"):
    raw = os.path.basename(str(name or "").replace("\\", "/").strip())
    raw = SAFE_BAD_CHARS_RE.sub("_", raw).strip(" .")
    if not raw or raw in (".", ".."):
        raw = fallback
    if len(raw) > 180:
        stem, dot, ext = raw.rpartition(".")
        if dot and len(ext) <= 16:
            raw = stem[: 179 - len(ext)] + "." + ext
        else:
            raw = raw[:180]
    return raw


def detect_google_kind(filename, content_type=""):
    ext = _ext_of(filename)
    if ext in _EXT_TO_KIND:
        return _EXT_TO_KIND[ext]
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype:
        for prefix, kind in _MIME_HINTS:
            if ctype.startswith(prefix):
                return kind
    return None


def default_export_ext(google_kind, orig_filename=""):
    meta = GOOGLE_KINDS.get(google_kind)
    if not meta:
        return "pdf"
    ext = _ext_of(orig_filename)
    if ext in meta["preserve_exts"]:
        return ext
    return meta["default_ext"]


def get_export_format(google_kind, export_ext=""):
    formats = EXPORT_FORMATS.get(google_kind) or []
    if not formats:
        raise GoogleOfficeError(u"不支持的 Google 文档类型：%s" % google_kind)
    wanted = str(export_ext or "").strip().lstrip(".").lower()
    if not wanted:
        return formats[0]
    for item in formats:
        if item["ext"] == wanted:
            return item
    raise GoogleOfficeError(u"不支持导出为 .%s 格式" % wanted)


def build_export_filename(orig_filename, target_ext, custom_filename=""):
    ext = str(target_ext or "").strip().lstrip(".").lower()
    candidate = str(custom_filename or "").strip()
    if candidate:
        cleaned = safe_filename(candidate, fallback=_base_of(orig_filename))
        if ext and not cleaned.lower().endswith("." + ext):
            cleaned = _base_of(cleaned) + "." + ext
        return safe_filename(cleaned, fallback=("document." + ext if ext else "document"))
    base = safe_filename(_base_of(orig_filename), fallback="document")
    return "%s.%s" % (base, ext) if ext else base


def _build_urls_for_file(google_kind, file_id):
    meta = GOOGLE_KINDS.get(google_kind) or GOOGLE_KINDS["doc"]
    segment = meta["url_segment"]
    fid = urllib.parse.quote(str(file_id), safe="-_")
    return (
        "https://docs.google.com/%s/d/%s/edit" % (segment, fid),
        "https://docs.google.com/%s/d/%s/preview" % (segment, fid),
    )


def _guess_source_mime(filename, content_type=""):
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype and ctype != "application/octet-stream":
        return ctype
    guessed, _ = mimetypes.guess_type(filename or "")
    return guessed or "application/octet-stream"


# --------------------------------------------------------------------------- 配置与凭据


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
    ctx.db.meta_set(key, json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def _decrypt_optional(ctx, blob):
    if not blob:
        return ""
    try:
        return security.decrypt_str(ctx.secret, blob)
    except Exception:
        return ""


def _parse_client_json(raw_json):
    if not raw_json:
        return "", ""
    if isinstance(raw_json, dict):
        obj = raw_json
    else:
        try:
            obj = json.loads(str(raw_json))
        except Exception as exc:
            raise GoogleOfficeError(u"client_secret JSON 解析失败：%s" % exc)
    section = obj.get("installed") or obj.get("web") or obj
    if not isinstance(section, dict):
        raise GoogleOfficeError(u"client_secret JSON 格式不正确，未找到 installed 或 web 字段")
    return str(section.get("client_id") or "").strip(), str(section.get("client_secret") or "").strip()


def _normalize_proxy_url(proxy_url):
    val = str(proxy_url or "").strip()
    if not val:
        return ""
    if not (val.startswith("http://") or val.startswith("https://")):
        raise GoogleOfficeError(u"代理地址格式无效，请以 http:// 或 https:// 开头（例如 http://192.168.1.2:7890）")
    return val


def get_config(ctx):
    data = _load_meta_json(ctx, CONFIG_META_KEY)
    return {
        "client_id": str(data.get("client_id") or "").strip(),
        "client_secret": _decrypt_optional(ctx, data.get("client_secret_enc") or ""),
        "has_client_secret": bool(data.get("client_secret_enc")),
        "proxy_url": str(data.get("proxy_url") or "").strip(),
        "drive_folder_name": str(data.get("drive_folder_name") or DEFAULT_DRIVE_FOLDER).strip() or DEFAULT_DRIVE_FOLDER,
        "drive_folder_id": str(data.get("drive_folder_id") or "").strip(),
        "default_save_subfolder": str(data.get("default_save_subfolder") or DEFAULT_SAVE_SUBFOLDER).strip()
        or DEFAULT_SAVE_SUBFOLDER,
    }


def _update_cached_folder_id(ctx, folder_id):
    data = _load_meta_json(ctx, CONFIG_META_KEY)
    data["drive_folder_id"] = str(folder_id or "").strip()
    _save_meta_json(ctx, CONFIG_META_KEY, data)


def _get_token_record(ctx):
    data = _load_meta_json(ctx, TOKEN_META_KEY)
    return {
        "access_token": _decrypt_optional(ctx, data.get("access_token_enc") or ""),
        "refresh_token": _decrypt_optional(ctx, data.get("refresh_token_enc") or ""),
        "expires_at": int(data.get("expires_at") or 0),
        "user_email": str(data.get("user_email") or "").strip(),
        "scope": str(data.get("scope") or "").strip(),
        "authorized_at": int(data.get("authorized_at") or 0),
    }


def _save_token_record(ctx, access_token, refresh_token, expires_at, user_email="", scope="", authorized_at=None):
    now = int(time.time())
    payload = {
        "access_token_enc": security.encrypt_str(ctx.secret, access_token or ""),
        "refresh_token_enc": security.encrypt_str(ctx.secret, refresh_token or ""),
        "expires_at": int(expires_at or 0),
        "user_email": str(user_email or "").strip(),
        "scope": str(scope or "").strip(),
        "authorized_at": int(authorized_at if authorized_at is not None else now),
    }
    _save_meta_json(ctx, TOKEN_META_KEY, payload)


def save_config(ctx, payload):
    payload = payload if isinstance(payload, dict) else {}
    existing = _load_meta_json(ctx, CONFIG_META_KEY)
    prev_client_id = str(existing.get("client_id") or "").strip()
    prev_folder_name = str(existing.get("drive_folder_name") or DEFAULT_DRIVE_FOLDER).strip() or DEFAULT_DRIVE_FOLDER

    json_cid, json_secret = "", ""
    if payload.get("client_json"):
        json_cid, json_secret = _parse_client_json(payload.get("client_json"))

    if "client_id" in payload:
        client_id = str(payload.get("client_id") or "").strip() or json_cid
    else:
        client_id = json_cid or prev_client_id

    secret_enc = str(existing.get("client_secret_enc") or "")
    if payload.get("clear_secret"):
        secret_enc = ""
    elif payload.get("client_secret"):
        secret_enc = security.encrypt_str(ctx.secret, str(payload.get("client_secret")).strip())
    elif json_secret:
        secret_enc = security.encrypt_str(ctx.secret, json_secret)

    if "proxy_url" in payload:
        proxy_url = _normalize_proxy_url(payload.get("proxy_url"))
    else:
        proxy_url = str(existing.get("proxy_url") or "").strip()

    if "drive_folder_name" in payload:
        drive_folder_name = str(payload.get("drive_folder_name") or "").strip() or DEFAULT_DRIVE_FOLDER
    else:
        drive_folder_name = prev_folder_name

    if "default_save_subfolder" in payload:
        raw_sub = str(payload.get("default_save_subfolder") or "").strip() or DEFAULT_SAVE_SUBFOLDER
        _validate_nas_subfolder(raw_sub)
        default_save_subfolder = raw_sub
    else:
        default_save_subfolder = str(existing.get("default_save_subfolder") or DEFAULT_SAVE_SUBFOLDER).strip() or DEFAULT_SAVE_SUBFOLDER

    drive_folder_id = str(existing.get("drive_folder_id") or "").strip()
    if client_id != prev_client_id or drive_folder_name != prev_folder_name:
        drive_folder_id = ""

    _save_meta_json(
        ctx,
        CONFIG_META_KEY,
        {
            "client_id": client_id,
            "client_secret_enc": secret_enc,
            "proxy_url": proxy_url,
            "drive_folder_name": drive_folder_name,
            "drive_folder_id": drive_folder_id,
            "default_save_subfolder": default_save_subfolder,
        },
    )
    if client_id != prev_client_id:
        ctx.db.meta_set(TOKEN_META_KEY, "")
    return public_status(ctx)


def disconnect(ctx):
    ctx.db.meta_set(TOKEN_META_KEY, "")
    _update_cached_folder_id(ctx, "")
    return public_status(ctx)


def _has_drive_scope(scope_text):
    if not scope_text:
        return True
    parts = set(str(scope_text).split())
    return bool(
        "https://www.googleapis.com/auth/drive.file" in parts
        or "https://www.googleapis.com/auth/drive" in parts
    )


def public_status(ctx):
    cfg = get_config(ctx)
    tok = _get_token_record(ctx)
    now = int(time.time())
    has_valid_access = bool(tok["access_token"] and tok["expires_at"] > now + 30)
    authorized = bool((tok["refresh_token"] or has_valid_access) and _has_drive_scope(tok["scope"]))
    return {
        "configured": bool(cfg["client_id"]),
        "has_client_secret": bool(cfg["has_client_secret"]),
        "client_id": cfg["client_id"],
        "proxy_url": cfg["proxy_url"],
        "drive_folder_name": cfg["drive_folder_name"],
        "default_save_subfolder": cfg["default_save_subfolder"],
        "authorized": authorized,
        "user_email": tok["user_email"] if authorized else "",
        "authorized_at": tok["authorized_at"] if authorized else 0,
    }


# --------------------------------------------------------------------------- HTTP 客户端


def _http_request(ctx, method, url, headers=None, data=None, timeout=HTTP_TIMEOUT):
    """发送可配置 HTTP/HTTPS 代理的请求，返回 (status_code, lower_headers_dict, raw_bytes)。"""
    cfg = get_config(ctx) if ctx is not None else {}
    proxy_url = cfg.get("proxy_url") or ""
    if proxy_url:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        )
    else:
        opener = urllib.request.build_opener()

    req_headers = dict(headers or {})
    if "User-Agent" not in req_headers:
        req_headers["User-Agent"] = "FeiniuMail-GoogleOffice/1.2"
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
    try:
        with opener.open(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.getcode() or 200), resp_headers, resp.read()
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read()
        except Exception:
            pass
        resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return int(exc.code or 500), resp_headers, body
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise GoogleOfficeError(
            u"无法连接 Google 服务（%s）。若 NAS 位于国内网络环境，请在 Google Office 设置中填写可用的 HTTP 代理地址，例如 http://192.168.1.2:7890"
            % reason,
            502,
        )


def _decode_json_bytes(raw):
    if not raw:
        return {}
    try:
        obj = json.loads(raw.decode("utf-8", "replace"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _extract_error_info(raw):
    data = _decode_json_bytes(raw)
    err = data.get("error")
    err_desc = str(data.get("error_description") or "")
    reason = ""
    message = ""
    if isinstance(err, dict):
        message = str(err.get("message") or "")
        items = err.get("errors") or []
        if items and isinstance(items[0], dict):
            reason = str(items[0].get("reason") or "")
    elif isinstance(err, str):
        reason = err
        message = err_desc or err
    if not message:
        message = err_desc or (raw.decode("utf-8", "replace")[:200] if raw else "")
    return reason, message


def _raise_http_error(status, raw, fallback=u"Google 接口调用失败"):
    reason, message = _extract_error_info(raw)
    lower_all = (reason + " " + message).lower()
    if "accessnotconfigured" in lower_all or "drive api has not been used" in lower_all:
        raise GoogleOfficeError(
            u"Google Drive API 尚未启用，请前往 Google Cloud Console → API 和服务 → 库，搜索并启用「Google Drive API」后重试。",
            502,
        )
    if reason == "invalid_client" or "invalid_client" in lower_all:
        raise GoogleOfficeError(u"Google Client ID 或 Client Secret 不正确，请检查 OAuth 凭据配置。", 400)
    if reason == "invalid_grant" or "invalid_grant" in lower_all:
        raise GoogleOfficeError(u"Google 授权已过期或被撤销，请重新授权连接 Google 账号。", 401)
    if reason == "unauthorized_client":
        raise GoogleOfficeError(
            u"当前 OAuth 客户端类型不支持设备码授权，请改用「浏览器跳转 / 粘贴回调授权」，或在 Google Cloud 创建「电视和输入受限设备 (TVs and Limited Input devices)」类型客户端。",
            400,
        )
    if status == 401:
        raise GoogleOfficeError(u"Google 登录状态已失效，请重新授权。", 401)
    if status == 403 and ("insufficient authentication scopes" in lower_all or reason.lower() == "insufficientpermissions"):
        raise GoogleOfficeError(
            u"Google 账号尚未授予云端硬盘权限（drive.file）：请点击「断开授权」后重新授权，并在 Google 授权页务必勾选「查看、编辑、创建和删除您通过此应用使用的特定 Google 云端硬盘文件」后再点继续。",
            403,
        )
    if status == 403 and reason.lower() == "insufficientfilepermissions":
        raise GoogleOfficeError(u"当前 Google 账号对该云端文档无编辑权限，请点击「重新上传原附件」。", 403)
    if message:
        raise GoogleOfficeError(u"%s（HTTP %d：%s）" % (fallback, status, message[:240]), 502 if status >= 500 else 400)
    raise GoogleOfficeError(u"%s（HTTP %d）" % (fallback, status), 502 if status >= 500 else 400)


# --------------------------------------------------------------------------- OAuth 2.0


def _require_client_config(ctx):
    cfg = get_config(ctx)
    if not cfg["client_id"]:
        raise GoogleOfficeError(u"尚未配置 Google OAuth Client ID，请先完成设置", 400)
    return cfg


def _fetch_user_email(ctx, access_token):
    if not access_token:
        return ""
    try:
        status, _, raw = _http_request(
            ctx,
            "GET",
            DRIVE_ABOUT_URL,
            headers={"Authorization": "Bearer " + access_token},
            timeout=15,
        )
        if status == 200:
            data = _decode_json_bytes(raw)
            email = str((data.get("user") or {}).get("emailAddress") or "").strip()
            if email:
                return email
    except Exception:
        pass
    try:
        status, _, raw = _http_request(
            ctx,
            "GET",
            OAUTH_USERINFO_URL,
            headers={"Authorization": "Bearer " + access_token},
            timeout=15,
        )
        if status == 200:
            data = _decode_json_bytes(raw)
            return str(data.get("email") or "").strip()
    except Exception:
        pass
    return ""


def _save_token_response(ctx, token_data, existing_refresh="", existing_email=""):
    now = int(time.time())
    access_token = str(token_data.get("access_token") or "").strip()
    if not access_token:
        raise GoogleOfficeError(u"Google 未返回有效的 access_token", 502)
    granted_scope = str(token_data.get("scope") or "").strip()
    if granted_scope and not _has_drive_scope(granted_scope):
        raise GoogleOfficeError(
            u"Google 授权未包含云端硬盘权限（drive.file）。请在 Google 授权确认页面勾选「查看、编辑、创建和删除您通过此应用使用的特定 Google 云端硬盘文件」后再点继续。",
            400,
        )
    refresh_token = str(token_data.get("refresh_token") or "").strip() or existing_refresh
    expires_in = int(token_data.get("expires_in") or 3600)
    scope = granted_scope or GOOGLE_SCOPES
    user_email = existing_email or _fetch_user_email(ctx, access_token)
    _save_token_record(
        ctx,
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=now + max(60, expires_in),
        user_email=user_email,
        scope=scope,
    )
    return access_token


def start_device_flow(ctx):
    cfg = _require_client_config(ctx)
    form = urllib.parse.urlencode({"client_id": cfg["client_id"], "scope": GOOGLE_SCOPES}).encode("utf-8")
    status, _, raw = _http_request(
        ctx,
        "POST",
        OAUTH_DEVICE_CODE_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=form,
    )
    if status != 200:
        _raise_http_error(status, raw, u"发起 Google 设备码授权失败")
    data = _decode_json_bytes(raw)
    device_code = str(data.get("device_code") or "").strip()
    user_code = str(data.get("user_code") or "").strip()
    verify_url = str(data.get("verification_url") or data.get("verification_uri") or "https://www.google.com/device").strip()
    if not device_code or not user_code:
        raise GoogleOfficeError(u"Google 未返回有效的设备授权码", 502)
    return {
        "device_code": device_code,
        "user_code": user_code,
        "verification_url": verify_url,
        "expires_in": int(data.get("expires_in") or 1800),
        "interval": max(2, int(data.get("interval") or 5)),
    }


def poll_device_flow(ctx, device_code):
    cfg = _require_client_config(ctx)
    code = str(device_code or "").strip()
    if not code:
        raise GoogleOfficeError(u"缺少 device_code 参数")
    fields = {
        "client_id": cfg["client_id"],
        "device_code": code,
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
    }
    if cfg["client_secret"]:
        fields["client_secret"] = cfg["client_secret"]
    form = urllib.parse.urlencode(fields).encode("utf-8")
    status, _, raw = _http_request(
        ctx,
        "POST",
        OAUTH_TOKEN_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=form,
    )
    if status == 200:
        token_data = _decode_json_bytes(raw)
        _save_token_response(ctx, token_data)
        return {"status": "authorized", "google": public_status(ctx)}
    reason, _ = _extract_error_info(raw)
    if reason == "authorization_pending":
        return {"status": "pending"}
    if reason == "slow_down":
        return {"status": "slow_down"}
    if reason == "expired_token":
        raise GoogleOfficeError(u"设备授权码已过期，请重新点击获取授权码", 400)
    if reason == "access_denied":
        raise GoogleOfficeError(u"你已在 Google 页面拒绝了本次授权请求", 400)
    _raise_http_error(status, raw, u"检查设备码授权状态失败")


def build_web_auth_url(ctx, redirect_uri=""):
    cfg = _require_client_config(ctx)
    target_redirect = str(redirect_uri or "").strip() or "http://127.0.0.1"
    state = ctx.issue_action_ticket("google_oauth_state", target_redirect, ttl=1800)
    params = {
        "client_id": cfg["client_id"],
        "redirect_uri": target_redirect,
        "response_type": "code",
        "scope": GOOGLE_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return {
        "auth_url": OAUTH_AUTH_URL + "?" + urllib.parse.urlencode(params),
        "redirect_uri": target_redirect,
        "state": state,
    }


def _parse_code_input(code_or_url, redirect_uri="", state=""):
    text = str(code_or_url or "").strip()
    parsed_redirect = str(redirect_uri or "").strip()
    parsed_state = str(state or "").strip()
    if text.startswith("http://") or text.startswith("https://"):
        parsed = urllib.parse.urlparse(text)
        qs = urllib.parse.parse_qs(parsed.query)
        if qs.get("error"):
            raise GoogleOfficeError(u"Google 授权未完成：%s" % qs["error"][0], 400)
        code = (qs.get("code") or [""])[0].strip()
        if not code:
            raise GoogleOfficeError(u"粘贴的回调链接中未包含 code 参数，请确认复制了跳转后的完整地址栏链接")
        if not parsed_state:
            parsed_state = (qs.get("state") or [""])[0].strip()
        if not parsed_redirect:
            path = parsed.path or ""
            if path == "/":
                path = ""
            parsed_redirect = "%s://%s%s" % (parsed.scheme, parsed.netloc, path)
        return code, parsed_redirect, parsed_state
    return text, (parsed_redirect or "http://127.0.0.1"), parsed_state


def exchange_auth_code(ctx, code_or_url, redirect_uri="", state="", verify_state=True):
    cfg = _require_client_config(ctx)
    code, target_redirect, parsed_state = _parse_code_input(code_or_url, redirect_uri=redirect_uri, state=state)
    if not code:
        raise GoogleOfficeError(u"请填写 Google 授权码或跳转后的完整回调链接")
    if verify_state:
        if not parsed_state:
            raise GoogleOfficeError(u"缺少安全校验参数 state，请重新发起授权并粘贴完整回调链接", 400)
        verified = ctx.check_action_ticket(parsed_state, "google_oauth_state", target=None)
        if verified is None:
            raise GoogleOfficeError(u"授权校验参数 state 无效或已过期，请重新点击生成授权链接", 400)
        ticket_redirect = str(verified.get("t") or "").strip()
        if ticket_redirect and not redirect_uri:
            target_redirect = ticket_redirect
        elif ticket_redirect and target_redirect and target_redirect.rstrip("/") != ticket_redirect.rstrip("/"):
            raise GoogleOfficeError(u"回调地址与发起授权时不一致，请重新发起授权", 400)

    fields = {
        "client_id": cfg["client_id"],
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": target_redirect,
    }
    if cfg["client_secret"]:
        fields["client_secret"] = cfg["client_secret"]
    form = urllib.parse.urlencode(fields).encode("utf-8")
    status, _, raw = _http_request(
        ctx,
        "POST",
        OAUTH_TOKEN_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=form,
    )
    if status != 200:
        _raise_http_error(status, raw, u"兑换 Google 授权令牌失败")
    token_data = _decode_json_bytes(raw)
    _save_token_response(ctx, token_data)
    return public_status(ctx)


def get_valid_access_token(ctx):
    tok = _get_token_record(ctx)
    now = int(time.time())
    if tok["access_token"] and tok["expires_at"] > now + 60:
        return tok["access_token"]
    if not tok["refresh_token"]:
        raise GoogleOfficeError(u"尚未授权连接 Google 账号，请先完成 OAuth 授权", 401)
    cfg = _require_client_config(ctx)
    fields = {
        "client_id": cfg["client_id"],
        "refresh_token": tok["refresh_token"],
        "grant_type": "refresh_token",
    }
    if cfg["client_secret"]:
        fields["client_secret"] = cfg["client_secret"]
    form = urllib.parse.urlencode(fields).encode("utf-8")
    status, _, raw = _http_request(
        ctx,
        "POST",
        OAUTH_TOKEN_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=form,
    )
    if status != 200:
        _raise_http_error(status, raw, u"刷新 Google 授权令牌失败")
    token_data = _decode_json_bytes(raw)
    return _save_token_response(
        ctx,
        token_data,
        existing_refresh=tok["refresh_token"],
        existing_email=tok["user_email"],
    )


# --------------------------------------------------------------------------- Drive v3 会话


def _drive_auth_headers(token, extra=None):
    hdrs = {"Authorization": "Bearer " + token}
    if extra:
        hdrs.update(extra)
    return hdrs


def _escape_drive_q(value):
    return str(value or "").replace("\\", "\\\\").replace("'", "\\'")


def ensure_drive_folder(ctx, token):
    cfg = get_config(ctx)
    folder_id = cfg["drive_folder_id"]
    if folder_id:
        url = "%s/%s?fields=id,trashed" % (DRIVE_FILES_URL, urllib.parse.quote(folder_id, safe="-_"))
        status, _, raw = _http_request(ctx, "GET", url, headers=_drive_auth_headers(token))
        if status == 200:
            info = _decode_json_bytes(raw)
            if info.get("id") and not info.get("trashed"):
                return str(info["id"])

    folder_name = cfg["drive_folder_name"]
    q = "mimeType='application/vnd.google-apps.folder' and name='%s' and trashed=false" % _escape_drive_q(folder_name)
    search_url = "%s?%s" % (
        DRIVE_FILES_URL,
        urllib.parse.urlencode({"q": q, "fields": "files(id,name)", "pageSize": 5}),
    )
    status, _, raw = _http_request(ctx, "GET", search_url, headers=_drive_auth_headers(token))
    if status == 200:
        files = _decode_json_bytes(raw).get("files") or []
        if files and files[0].get("id"):
            found_id = str(files[0]["id"])
            _update_cached_folder_id(ctx, found_id)
            return found_id
    elif status in (401, 403):
        _raise_http_error(status, raw, u"查询 Google Drive 专用目录失败")

    meta_bytes = json.dumps(
        {"name": folder_name, "mimeType": "application/vnd.google-apps.folder"},
        ensure_ascii=False,
    ).encode("utf-8")
    status, _, raw = _http_request(
        ctx,
        "POST",
        DRIVE_FILES_URL + "?fields=id,name",
        headers=_drive_auth_headers(token, {"Content-Type": "application/json; charset=UTF-8"}),
        data=meta_bytes,
    )
    if status not in (200, 201):
        _raise_http_error(status, raw, u"创建 Google Drive 专用目录失败")
    created_id = str(_decode_json_bytes(raw).get("id") or "").strip()
    if not created_id:
        raise GoogleOfficeError(u"创建 Google Drive 目录未返回 ID", 502)
    _update_cached_folder_id(ctx, created_id)
    return created_id


def _build_multipart_related(metadata, raw_bytes, source_mime):
    boundary = "fnmail_google_" + secrets.token_hex(12)
    meta_json = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
    safe_mime = (source_mime or "application/octet-stream").replace("\r", "").replace("\n", "")
    body = (
        ("--%s\r\n" % boundary).encode("ascii")
        + b"Content-Type: application/json; charset=UTF-8\r\n\r\n"
        + meta_json
        + ("\r\n--%s\r\n" % boundary).encode("ascii")
        + ("Content-Type: %s\r\n\r\n" % safe_mime).encode("ascii")
        + raw_bytes
        + ("\r\n--%s--\r\n" % boundary).encode("ascii")
    )
    return body, "multipart/related; boundary=%s" % boundary


def _get_session_row(ctx, session_id):
    row = ctx.db.query_one("SELECT * FROM google_sessions WHERE id=?", (int(session_id),))
    if row is None:
        raise GoogleOfficeError(u"未找到对应的 Google 在线编辑会话", 404)
    return dict(row)


def _format_session_response(ctx, row, reused=False, remote=None):
    kind = row["google_kind"]
    kind_meta = GOOGLE_KINDS.get(kind) or GOOGLE_KINDS["doc"]
    default_ext = default_export_ext(kind, row["orig_filename"])
    download_ticket = ctx.issue_action_ticket("google_dl", str(row["id"]), ttl=4 * 3600)
    session = {
        "id": int(row["id"]),
        "message_id": int(row["message_id"]),
        "part_index": int(row["part_index"]),
        "account_id": int(row["account_id"]),
        "orig_filename": row["orig_filename"],
        "source_mime": row["source_mime"],
        "google_kind": kind,
        "google_kind_label": kind_meta["label"],
        "google_short_label": kind_meta["short_label"],
        "google_icon": kind_meta["icon"],
        "google_mime": row["google_mime"],
        "google_file_id": row["google_file_id"],
        "edit_url": row["edit_url"],
        "preview_url": row["preview_url"],
        "created_at": int(row["created_at"] or 0),
        "updated_at": int(row["updated_at"] or 0),
    }
    if remote:
        session["remote_name"] = remote.get("name") or row["orig_filename"]
        session["remote_modified_time"] = remote.get("modifiedTime") or ""
        session["remote_trashed"] = bool(remote.get("trashed"))
    return {
        "session": session,
        "reused": bool(reused),
        "export_formats": EXPORT_FORMATS.get(kind) or [],
        "default_export_ext": default_ext,
        "default_export_filename": build_export_filename(row["orig_filename"], default_ext),
        "download_ticket": download_ticket,
        "default_save_subfolder": get_config(ctx)["default_save_subfolder"],
    }


def _fetch_remote_file_meta(ctx, token, file_id):
    url = "%s/%s?fields=id,name,mimeType,trashed,modifiedTime,webViewLink" % (
        DRIVE_FILES_URL,
        urllib.parse.quote(str(file_id), safe="-_"),
    )
    status, _, raw = _http_request(ctx, "GET", url, headers=_drive_auth_headers(token))
    if status == 404:
        return None
    if status != 200:
        _raise_http_error(status, raw, u"获取 Google 云端文档状态失败")
    return _decode_json_bytes(raw)


def open_or_create_session(ctx, message_id, part_index, force_new=False):
    msg_row = repo.get_message(ctx, int(message_id))
    if msg_row is None:
        raise GoogleOfficeError(u"原邮件不存在或已被删除", 404)
    eml_bytes = ctx.blobs.read(msg_row.get("eml_path"))
    if not eml_bytes:
        raise GoogleOfficeError(u"邮件原文缺失，无法读取附件", 404)
    part = mailparser.part_payload_safe(eml_bytes, int(part_index))
    if part is None:
        raise GoogleOfficeError(u"附件不存在", 404)

    filename = safe_filename(part.get("filename") or "attachment")
    source_mime = _guess_source_mime(filename, part.get("content_type") or "")
    google_kind = detect_google_kind(filename, source_mime)
    if not google_kind:
        raise GoogleOfficeError(u"暂不支持用 Google 在线 Office 打开此格式（%s）" % filename, 400)

    token = get_valid_access_token(ctx)
    now = int(time.time())

    if not force_new:
        existing = ctx.db.query_one(
            """
            SELECT * FROM google_sessions
            WHERE message_id=? AND part_index=?
            ORDER BY updated_at DESC, id DESC
            LIMIT 1
            """,
            (int(message_id), int(part_index)),
        )
        if existing is not None:
            existing_dict = dict(existing)
            remote = _fetch_remote_file_meta(ctx, token, existing_dict["google_file_id"])
            if remote and not remote.get("trashed"):
                ctx.db.execute("UPDATE google_sessions SET updated_at=? WHERE id=?", (now, int(existing_dict["id"])))
                existing_dict["updated_at"] = now
                return _format_session_response(ctx, existing_dict, reused=True, remote=remote)

    kind_meta = GOOGLE_KINDS[google_kind]
    folder_id = ensure_drive_folder(ctx, token)
    upload_meta = {
        "name": _base_of(filename),
        "mimeType": kind_meta["google_mime"],
        "parents": [folder_id],
    }
    body, ctype = _build_multipart_related(upload_meta, part.get("data") or b"", source_mime)
    upload_url = DRIVE_UPLOAD_URL + "?uploadType=multipart&fields=id,name,mimeType,modifiedTime,webViewLink"
    status, _, raw = _http_request(
        ctx,
        "POST",
        upload_url,
        headers=_drive_auth_headers(token, {"Content-Type": ctype}),
        data=body,
        timeout=max(HTTP_TIMEOUT, 120),
    )
    if status not in (200, 201):
        _raise_http_error(status, raw, u"上传附件并转换为 Google 在线文档失败")
    remote = _decode_json_bytes(raw)
    file_id = str(remote.get("id") or "").strip()
    if not file_id:
        raise GoogleOfficeError(u"Google Drive 未返回新文档 ID", 502)

    edit_url, preview_url = _build_urls_for_file(google_kind, file_id)
    cur = ctx.db.execute(
        """
        INSERT INTO google_sessions(
            message_id, part_index, account_id, orig_filename, source_mime,
            google_kind, google_mime, google_file_id, edit_url, preview_url,
            created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            int(message_id),
            int(part_index),
            int(msg_row.get("account_id") or 0),
            filename,
            source_mime,
            google_kind,
            kind_meta["google_mime"],
            file_id,
            edit_url,
            preview_url,
            now,
            now,
        ),
    )
    row = _get_session_row(ctx, cur.lastrowid)
    return _format_session_response(ctx, row, reused=False, remote=remote)


def get_session_detail(ctx, session_id, check_remote=False):
    row = _get_session_row(ctx, session_id)
    remote = None
    if check_remote:
        token = get_valid_access_token(ctx)
        remote = _fetch_remote_file_meta(ctx, token, row["google_file_id"])
        if remote is None or remote.get("trashed"):
            raise GoogleOfficeError(u"该云端文档已被删除或移入 Google Drive 回收站，请点击「重新上传原附件」", 404)
        now = int(time.time())
        ctx.db.execute("UPDATE google_sessions SET updated_at=? WHERE id=?", (now, int(row["id"])))
        row["updated_at"] = now
    return _format_session_response(ctx, row, reused=True, remote=remote)


def export_session_file(ctx, session_id, export_ext="", custom_filename=""):
    row = _get_session_row(ctx, session_id)
    kind = row["google_kind"]
    target_ext = export_ext or default_export_ext(kind, row["orig_filename"])
    fmt = get_export_format(kind, target_ext)
    out_filename = build_export_filename(row["orig_filename"], fmt["ext"], custom_filename=custom_filename)

    token = get_valid_access_token(ctx)
    fid = urllib.parse.quote(str(row["google_file_id"]), safe="-_")
    export_url = "%s/%s/export?mimeType=%s" % (DRIVE_FILES_URL, fid, urllib.parse.quote(fmt["mime"], safe=""))
    status, _, raw = _http_request(
        ctx,
        "GET",
        export_url,
        headers=_drive_auth_headers(token),
        timeout=max(HTTP_TIMEOUT, 120),
    )
    if status == 200:
        return raw, out_filename, fmt["mime"]

    reason, message = _extract_error_info(raw)
    if status == 403 and ("exportsizelimitexceeded" in (reason + " " + message).lower()):
        meta_url = "%s/%s?fields=exportLinks" % (DRIVE_FILES_URL, fid)
        m_status, _, m_raw = _http_request(ctx, "GET", meta_url, headers=_drive_auth_headers(token))
        if m_status == 200:
            links = _decode_json_bytes(m_raw).get("exportLinks") or {}
            direct_url = links.get(fmt["mime"])
            if direct_url:
                d_status, _, d_raw = _http_request(
                    ctx,
                    "GET",
                    direct_url,
                    headers=_drive_auth_headers(token),
                    timeout=max(HTTP_TIMEOUT, 180),
                )
                if d_status == 200:
                    return d_raw, out_filename, fmt["mime"]
                _raise_http_error(d_status, d_raw, u"通过大文件直链导出 Google 文档失败")
    _raise_http_error(status, raw, u"导出 Google 云端文档失败")


# --------------------------------------------------------------------------- 回流：邮件暂存 & NAS 落盘


def staged_dir(ctx):
    return os.path.join(ctx.data_dir, "tmp", "staged")


def stage_session_for_mail(ctx, session_id, export_ext="", custom_filename=""):
    raw_bytes, out_filename, export_mime = export_session_file(
        ctx, session_id, export_ext=export_ext, custom_filename=custom_filename
    )
    folder = staged_dir(ctx)
    os.makedirs(folder, exist_ok=True)
    staged_id = secrets.token_hex(16)
    bin_path = os.path.join(folder, staged_id + ".bin")
    meta_path = os.path.join(folder, staged_id + ".json")

    tmp_bin = bin_path + ".tmp"
    with open(tmp_bin, "wb") as fh:
        fh.write(raw_bytes)
    os.replace(tmp_bin, bin_path)

    meta = {
        "staged_id": staged_id,
        "filename": out_filename,
        "content_type": export_mime,
        "size": len(raw_bytes),
        "created_at": int(time.time()),
    }
    tmp_meta = meta_path + ".tmp"
    with open(tmp_meta, "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False)
    os.replace(tmp_meta, meta_path)
    return meta


def resolve_staged_attachment(ctx, staged_id):
    sid = str(staged_id or "").strip().lower()
    if not STAGED_ID_RE.match(sid):
        raise GoogleOfficeError(u"无效的暂存附件标识", 400)
    folder = os.path.realpath(staged_dir(ctx))
    bin_path = os.path.realpath(os.path.join(folder, sid + ".bin"))
    meta_path = os.path.realpath(os.path.join(folder, sid + ".json"))
    if not (bin_path.startswith(folder + os.sep) and meta_path.startswith(folder + os.sep)):
        raise GoogleOfficeError(u"非法的暂存附件路径", 400)
    if not os.path.isfile(bin_path) or not os.path.isfile(meta_path):
        raise GoogleOfficeError(u"暂存的编辑附件已过期或不存在，请重新从 Google Office 导出", 404)
    with open(meta_path, "r", encoding="utf-8") as fh:
        meta = json.load(fh)
    with open(bin_path, "rb") as fh:
        raw = fh.read()
    return raw, meta


def _validate_nas_subfolder(subfolder):
    text = str(subfolder or "").replace("\\", "/").strip()
    if not text:
        text = DEFAULT_SAVE_SUBFOLDER
    if text.startswith("/"):
        raise GoogleOfficeError(u"保存子目录必须是相对目录名（例如「编辑保存」），不能以 / 开头", 400)
    parts = [p.strip() for p in text.split("/") if p.strip()]
    if not parts:
        raise GoogleOfficeError(u"保存子目录不能为空", 400)
    cleaned = []
    for idx, part in enumerate(parts):
        if part in (".", "..") or part.startswith("."):
            raise GoogleOfficeError(u"保存子目录不能包含隐藏目录或上级路径（%s）" % part, 400)
        if SAFE_BAD_CHARS_RE.search(part):
            raise GoogleOfficeError(u"保存子目录包含非法字符（%s）" % part, 400)
        if idx == 0 and part.isdigit():
            raise GoogleOfficeError(u"顶层子目录不能为纯数字（避免与邮箱 .eml 归档目录冲突），请换用其他目录名", 400)
        cleaned.append(part)
    return cleaned


def _dedupe_target_path(target_dir, filename):
    candidate = os.path.join(target_dir, filename)
    if not os.path.exists(candidate):
        return candidate, filename
    stem, dot, ext = filename.rpartition(".")
    if not dot:
        stem, ext = filename, ""
    for n in range(1, 1000):
        name_n = ("%s (%d).%s" % (stem, n, ext)) if dot else ("%s (%d)" % (stem, n))
        cand_n = os.path.join(target_dir, name_n)
        if not os.path.exists(cand_n):
            return cand_n, name_n
    name_fallback = ("%s_%d.%s" % (stem, int(time.time()), ext)) if dot else ("%s_%d" % (stem, int(time.time())))
    return os.path.join(target_dir, name_fallback), name_fallback


def save_session_to_nas(ctx, session_id, export_ext="", subfolder="", custom_filename="", overwrite=False):
    parts = _validate_nas_subfolder(subfolder or get_config(ctx)["default_save_subfolder"])
    raw_bytes, out_filename, _export_mime = export_session_file(
        ctx, session_id, export_ext=export_ext, custom_filename=custom_filename
    )
    nas_root = os.path.realpath(ctx.blobs.root)
    target_dir = os.path.realpath(os.path.join(nas_root, *parts))
    if target_dir != nas_root and not target_dir.startswith(nas_root + os.sep):
        raise GoogleOfficeError(u"目标保存目录超出 NAS 共享目录范围", 400)
    os.makedirs(target_dir, exist_ok=True)

    if overwrite:
        target_path = os.path.join(target_dir, out_filename)
        final_name = out_filename
    else:
        target_path, final_name = _dedupe_target_path(target_dir, out_filename)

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
        raise GoogleOfficeError(u"保存到 NAS 失败：%s" % exc, 500)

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


def delete_cloud_session(ctx, session_id):
    row = _get_session_row(ctx, session_id)
    try:
        token = get_valid_access_token(ctx)
        url = "%s/%s" % (DRIVE_FILES_URL, urllib.parse.quote(str(row["google_file_id"]), safe="-_"))
        status, _, raw = _http_request(ctx, "DELETE", url, headers=_drive_auth_headers(token))
        if status not in (200, 204, 404):
            _raise_http_error(status, raw, u"删除 Google 云端副本失败")
    except GoogleOfficeError as exc:
        # 若只是授权失效，仍允许清理本地会话记录；但如果是明确网络/权限错误，直接向上抛出让用户知道
        if exc.status != 401:
            raise
    ctx.db.execute("DELETE FROM google_sessions WHERE id=?", (int(row["id"]),))
    return {"ok": True}
