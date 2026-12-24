# -*- coding: utf-8 -*-
"""FeiniuMail HTTP 服务：REST API + 静态前端。

启动参数（由 cmd/main 传入，禁止硬编码路径）：
    --host / --port / --data-dir / --etc-dir / --app-dir / --log-file
"""
import argparse
import base64
import collections
import glob
import gzip
import json
import mimetypes
import os
import re
import socket
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import blobstore  # noqa: E402
import db  # noqa: E402
import google_office  # noqa: E402
import htmlsanitize  # noqa: E402
import mailfetch  # noqa: E402
import mailparser  # noqa: E402
import mailsend  # noqa: E402
import providers  # noqa: E402
import repo  # noqa: E402
import scheduler  # noqa: E402
import security  # noqa: E402
import wps_office  # noqa: E402

APP_NAME = u"肥牛邮箱"
APP_VERSION = "1.4.3"
COOKIE_NAME = "fnmail_session"
# HTTP 请求体上限。写信时附件以 base64 随 JSON 提交，体积约为原始大小的 4/3，
# 因此该值必须留出余量：100 MB 附件 -> 约 133 MB，此处取 150 MB。
# 调整时需与 mailsend.MAX_TOTAL_ATTACHMENT 保持一致。
MAX_BODY = 150 * 1024 * 1024

# 附件在线预览依赖浏览器按正确的 MIME 类型加载模块化脚本、Worker 与字体
# （pdf.js 用 .mjs，部分引擎用 .wasm，PDF 的 CJK 回退字体用 .woff2），而系统自带
# 的 mimetypes 表未必认识这些后缀，这里显式补齐，否则响应头会退化成
# application/octet-stream，被 nosniff 拦下。
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("font/woff", ".woff")
mimetypes.add_type("font/ttf", ".ttf")
mimetypes.add_type("font/otf", ".otf")


# --------------------------------------------------------------------------- 上下文


class ApiError(Exception):
    def __init__(self, message, status=400):
        Exception.__init__(self, message)
        self.message = message
        self.status = status


class AppContext(object):
    def __init__(self, args):
        self.host = args.host
        self.port = int(args.port)
        self.data_dir = os.path.abspath(args.data_dir)
        self.etc_dir = os.path.abspath(args.etc_dir)
        self.app_dir = os.path.abspath(args.app_dir)
        self.log_file = args.log_file
        self.version = APP_VERSION
        self.started = int(time.time())

        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(os.path.join(self.data_dir, "tmp"), exist_ok=True)

        self.db = db.Database(os.path.join(self.data_dir, "fnmail.db"))
        legacy_mailbox = os.path.join(self.data_dir, "mailbox")
        mailbox_root, shared_mode = resolve_mailbox_root(
            self.app_dir, self.data_dir, getattr(args, "mailbox_dir", "") or ""
        )
        self.blobs = blobstore.BlobStore(
            mailbox_root, fallback_roots=[legacy_mailbox], shared_mode=shared_mode
        )
        self.secret = self._load_secret()
        self.login_limiter = security.LoginRateLimiter()
        self._log_lock = threading.Lock()
        self.sync_state = {}
        self.sync_manager = None
        self.www_dir = self._resolve_www()
        try:
            os.chmod(self.data_dir, 0o700)
        except OSError:
            pass

        self._migrate_legacy_mailbox(legacy_mailbox, shared_mode)
        self._dedup_legacy_duplicates()
        self._backfill_synced_uids()

    def _migrate_legacy_mailbox(self, legacy_mailbox, shared_mode):
        if not shared_mode:
            return
        try:
            moved = self.blobs.migrate_from(legacy_mailbox)
            if moved:
                self.log("info", "system", u"已将 %d 封历史邮件归档自动迁移至共享目录 %s" % (moved, self.blobs.root))
        except Exception as exc:
            self.log("warn", "system", u"迁移旧版邮件归档时遇到异常（仍支持原地回退读取）：%s" % exc)

    def _dedup_legacy_duplicates(self):
        """一次性清理历史遗留的重复邮件（同一文件夹、同一 Message-ID）。"""
        if self.db.meta_get("dedup_message_id_v1"):
            return
        try:
            removed = repo.dedup_messages_by_message_id(self)
        except Exception as exc:
            self.log("warn", "system", u"合并历史重复邮件失败：%s" % exc)
            return
        self.db.meta_set("dedup_message_id_v1", "1")
        if removed:
            self.log("info", "system", u"已合并历史重复邮件 %d 封" % removed)

    def _backfill_synced_uids(self):
        try:
            repo.backfill_synced_uids(self)
        except Exception as exc:
            self.log("warn", "system", u"初始化远端邮件墓碑索引失败：%s" % exc)

    def cleanup_message_exports(self, message_id):
        """删除邮件时同步清理曾经导出到共享目录供默认应用打开的临时文件。"""
        import shutil

        prefix = "%s_" % int(message_id)
        for root in (export_root(self), legacy_export_root(self)):
            if not root or not os.path.isdir(root):
                continue
            try:
                for entry in os.listdir(root):
                    if entry.startswith(prefix):
                        shutil.rmtree(os.path.join(root, entry), ignore_errors=True)
            except OSError:
                pass

    def cleanup_temp_exports(self, max_age=86400):
        """定期清理超过 24 小时未访问的『用默认应用打开』临时导出缓存。"""
        import shutil

        cutoff = time.time() - max(3600, int(max_age))
        for root in (export_root(self), legacy_export_root(self)):
            if not root or not os.path.isdir(root):
                continue
            try:
                for entry in os.listdir(root):
                    sub = os.path.join(root, entry)
                    if not os.path.isdir(sub):
                        continue
                    try:
                        newest = os.path.getmtime(sub)
                        for fname in os.listdir(sub):
                            fpath = os.path.join(sub, fname)
                            newest = max(newest, os.path.getmtime(fpath))
                        if newest < cutoff:
                            shutil.rmtree(sub, ignore_errors=True)
                    except OSError:
                        continue
            except OSError:
                pass
        staged_root = google_office.staged_dir(self)
        if os.path.isdir(staged_root):
            try:
                for fname in os.listdir(staged_root):
                    fpath = os.path.join(staged_root, fname)
                    if not os.path.isfile(fpath):
                        continue
                    try:
                        if os.path.getmtime(fpath) < cutoff:
                            os.remove(fpath)
                    except OSError:
                        continue
            except OSError:
                pass
        wps_office.cleanup_temp_files(self, max_age=max_age * 7)

    # --- 初始化 ---
    def _load_secret(self):
        path = os.path.join(self.data_dir, "master.key")
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    raw = base64.b64decode(fh.read().strip())
                if len(raw) >= 32:
                    return raw
            except Exception:
                pass
        secret = security.new_secret()
        security.secure_write(path, base64.b64encode(secret).decode("ascii"), 0o600)
        return secret

    def _resolve_www(self):
        candidates = [
            os.path.join(self.app_dir, "www"),
            os.path.join(os.path.dirname(self.app_dir), "www"),
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "www"),
        ]
        for path in candidates:
            path = os.path.abspath(path)
            if os.path.isdir(path):
                return path
        return os.path.abspath(candidates[0])

    # --- 口令 ---
    @property
    def setup_required(self):
        return not (self.db.meta_get("password_hash") or "")

    @property
    def password_version(self):
        return int(self.db.meta_get("password_version", "0") or 0)

    def set_password(self, password):
        self.db.meta_set("password_hash", security.hash_password(password))
        self.db.meta_set("password_version", str(self.password_version + 1))

    def verify_password(self, password):
        return security.verify_password(password or "", self.db.meta_get("password_hash") or "")

    def issue_token(self):
        return security.issue_session(self.secret, self.password_version)

    def check_token(self, token):
        return security.verify_session(self.secret, token or "", self.password_version)

    def issue_media_ticket(self, message_id):
        return security.issue_media_ticket(self.secret, self.password_version, message_id)

    def check_media_ticket(self, ticket, message_id):
        return security.verify_media_ticket(self.secret, ticket or "", self.password_version, message_id)

    def issue_action_ticket(self, purpose, target="", ttl=security.ACTION_TICKET_TTL):
        return security.issue_action_ticket(self.secret, self.password_version, purpose, target=target, ttl=ttl)

    def check_action_ticket(self, ticket, purpose, target=None):
        return security.verify_action_ticket(self.secret, ticket or "", self.password_version, purpose, target=target)

    # --- 日志 ---
    def _maybe_rotate_logfile(self, max_bytes=10 * 1024 * 1024):
        if not self.log_file or not os.path.isfile(self.log_file):
            return
        try:
            if os.path.getsize(self.log_file) < max_bytes:
                return
            import shutil

            shutil.copyfile(self.log_file, self.log_file + ".1")
            os.truncate(self.log_file, 0)
        except OSError:
            pass

    def log(self, level, source, message):
        line = "%s [%s] %s: %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), level, source, message)
        with self._log_lock:
            self._maybe_rotate_logfile()
            try:
                print(line, flush=True)
            except Exception:
                pass
        try:
            repo.add_log(self, level, source, message)
        except Exception:
            pass


# --------------------------------------------------------------------------- 工具


def json_dumps(obj):
    return json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")


def check_port(port):
    """端口可用性探测，被占用时尽量返回占用进程信息（需 /proc）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", int(port)))
        return True, ""
    except OSError:
        return False, port_owner(port)
    finally:
        try:
            sock.close()
        except Exception:
            pass


def port_owner(port):
    hexport = "%04X" % int(port)
    inodes = set()
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                next(fh, None)
                for line in fh:
                    parts = line.split()
                    if len(parts) > 9 and parts[1].endswith(":" + hexport) and parts[3] == "0A":
                        inodes.add(parts[9])
        except OSError:
            continue
    if not inodes:
        return ""
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                fds = os.listdir("/proc/%s/fd" % pid)
            except OSError:
                continue
            for fd in fds:
                try:
                    target = os.readlink("/proc/%s/fd/%s" % (pid, fd))
                except OSError:
                    continue
                if target.startswith("socket:[") and target[8:-1] in inodes:
                    try:
                        with open("/proc/%s/comm" % pid, "r", encoding="utf-8", errors="ignore") as fh:
                            name = fh.read().strip()
                    except OSError:
                        name = "unknown"
                    return "%s (PID %s)" % (name, pid)
    except OSError:
        pass
    return ""


# 静态资源统一带 X-Content-Type-Options: nosniff，类型给错浏览器会直接拒绝执行，
# 而 mimetypes 对下面这些扩展名的支持随 Python 版本变化（.mjs 要到 3.11 才有），
# 因此在猜测结果之上再做一层固定映射。
MIME_OVERRIDES = {
    ".mjs": "text/javascript",
    ".js": "text/javascript",
    ".wasm": "application/wasm",
    ".map": "application/json",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
}

# 内嵌的前端库（www/vendor）体积较大，允许浏览器缓存；前端加载时带 ?v=<版本号>，
# 升级后 URL 随之改变，缓存会自然失效。
VENDOR_MAX_AGE = 604800

_GZIP_CACHE = collections.OrderedDict()
_GZIP_CACHE_LOCK = threading.Lock()
_GZIP_CACHE_LIMIT = 16
_GZIP_STATIC_MAX_SIZE = 20 * 1024 * 1024
_STREAM_CHUNK = 64 * 1024


def guess_static_mime(path):
    ext = os.path.splitext(path)[1].lower()
    ctype = MIME_OVERRIDES.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"
    if (ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml")) and "charset=" not in ctype:
        ctype += "; charset=utf-8"
    return ctype


def is_compressible_mime(content_type):
    base = (content_type or "").split(";", 1)[0].strip().lower()
    return base.startswith("text/") or base in (
        "application/javascript",
        "application/x-javascript",
        "application/json",
        "image/svg+xml",
        "application/xml",
    )


def get_cached_gzip(target, st):
    key = (target, int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size))
    with _GZIP_CACHE_LOCK:
        cached = _GZIP_CACHE.get(key)
        if cached is not None:
            _GZIP_CACHE.move_to_end(key)
            return cached
    with open(target, "rb") as fh:
        raw = fh.read()
    compressed = gzip.compress(raw, compresslevel=6)
    with _GZIP_CACHE_LOCK:
        stale_keys = [k for k in _GZIP_CACHE if k[0] == target]
        for k in stale_keys:
            _GZIP_CACHE.pop(k, None)
        _GZIP_CACHE[key] = compressed
        while len(_GZIP_CACHE) > _GZIP_CACHE_LIMIT:
            _GZIP_CACHE.popitem(last=False)
    return compressed


def parse_byte_range(range_header, total_size):
    """解析单段 HTTP Range: bytes=start-end。
    返回 None（无 Range 或忽略多段）、'unsatisfiable'（越界需返回 416）或 (start, end) 闭区间。
    """
    if not range_header:
        return None
    header = range_header.strip()
    if not header.lower().startswith("bytes="):
        return None
    spec = header[6:].strip()
    if not spec or "," in spec:
        return None
    start_str, sep, end_str = spec.partition("-")
    if not sep:
        return None
    try:
        if start_str == "":
            if not end_str:
                return "unsatisfiable"
            suffix = int(end_str)
            if suffix <= 0 or total_size <= 0:
                return "unsatisfiable"
            start = max(0, total_size - suffix)
            end = total_size - 1
            return (start, end)
        start = int(start_str)
        if total_size <= 0 or start < 0 or start >= total_size:
            return "unsatisfiable"
        if end_str == "":
            end = total_size - 1
        else:
            raw_end = int(end_str)
            if raw_end < start:
                return "unsatisfiable"
            end = min(raw_end, total_size - 1)
        return (start, end)
    except ValueError:
        return None


def content_disposition(filename, inline=False):
    filename = filename or "attachment"
    try:
        ascii_name = filename.encode("ascii", "ignore").decode("ascii") or "attachment"
    except Exception:
        ascii_name = "attachment"
    ascii_name = ascii_name.replace('"', "_").replace("\\", "_")
    disposition = "inline" if inline else "attachment"
    return "%s; filename=\"%s\"; filename*=UTF-8''%s" % (disposition, ascii_name, quote(filename))


# --------------------------------------------------------------------------- 附件导出
#
# 邮件附件平时只存在于 .eml 内部，没有独立的文件路径，系统无法用默认应用打开它。
# 这里在用户点「用系统默认应用打开」时把附件落到应用声明的共享目录里，再把真实
# 路径交给前端的 fnOS SDK openFile()。共享目录由 config/resource 的 data-share
# 声明，安装后位于 <应用根目录>/shares/ 下。

EXPORT_SHARE_NAME = "fnmail/mailbox"


def _share_candidates(app_dir):
    app_root = os.path.dirname(os.path.abspath(app_dir))
    candidates = [
        os.path.join(app_root, "shares", *EXPORT_SHARE_NAME.split("/")),
        os.path.join(app_root, "shares", EXPORT_SHARE_NAME.split("/")[-1]),
    ]
    candidates.extend(sorted(glob.glob("/vol*/@appshare/" + EXPORT_SHARE_NAME)))
    return candidates


def resolve_mailbox_root(app_dir, data_dir, explicit_dir=""):
    """优先使用飞牛 config/resource 声明的共享目录 fnmail/mailbox 保存 .eml 归档；非飞牛环境回退到 data_dir/mailbox。"""
    if explicit_dir:
        return os.path.abspath(explicit_dir), True
    for base in _share_candidates(app_dir):
        if os.path.isdir(base):
            return os.path.abspath(base), True
    return os.path.join(os.path.abspath(data_dir), "mailbox"), False


def export_root(ctx):
    """『用默认应用打开』临时落盘目录（使用隐藏子目录 .open_cache，避免污染归档根目录）。"""
    for base in _share_candidates(ctx.app_dir):
        if os.path.isdir(base):
            return os.path.join(base, ".open_cache")
    return os.path.join(ctx.blobs.root, ".open_cache")


def legacy_export_root(ctx):
    for base in _share_candidates(ctx.app_dir):
        if os.path.isdir(base):
            return os.path.join(base, "attachments")
    return None


def safe_filename(name):
    """把附件名收敛成一个安全的单层文件名。"""
    name = os.path.basename((name or "").replace("\\", "/")).strip()
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip(". ")
    return (name or "attachment")[:120]


# --------------------------------------------------------------------------- 数据装配


def account_public(row):
    return repo.account_for_client(None, row)


def build_bootstrap(ctx):
    accounts = repo.list_accounts(ctx)
    folders = repo.list_folders(ctx)
    states = {}
    for account in accounts:
        raw = repo.get_account(ctx, account["id"])
        states[str(account["id"])] = ctx.sync_manager.state(account["id"], raw)
    return {
        "app": {
            "name": APP_NAME,
            "version": ctx.version,
            "port": ctx.port,
            "data_dir": ctx.data_dir,
            "mailbox_dir": ctx.blobs.root,
            "started": ctx.started,
        },
        "accounts": accounts,
        "folders": folders,
        "unread": repo.unread_summary(ctx),
        "groups": repo.list_groups(ctx),
        "providers": providers.PROVIDERS,
        "google": google_office.public_status(ctx),
        "wps": wps_office.public_status(ctx),
        "sync": states,
        "now": int(time.time()),
    }


def message_detail(ctx, message_id):
    row = ctx.db.query_one(
        """
        SELECT m.*, f.name AS folder_name, f.kind AS folder_kind, a.email AS account_email
        FROM messages m
        LEFT JOIN folders f ON f.id = m.folder_id
        LEFT JOIN accounts a ON a.id = m.account_id
        WHERE m.id = ?
        """,
        (int(message_id),),
    )
    if row is None:
        raise ApiError(u"邮件不存在或已被删除", 404)
    row["to_list"] = _loads(row.pop("to_addrs", "[]"))
    row["cc_list"] = _loads(row.pop("cc_addrs", "[]"))
    row["bcc_list"] = _loads(row.pop("bcc_addrs", "[]"))
    row["from"] = {"name": row.get("from_name") or "", "addr": row.get("from_addr") or ""}

    parsed = parse_message_cached(ctx, row)
    attach_rows = repo.list_attachments(ctx, row["id"])
    detail = {
        "id": row["id"],
        "account_id": row["account_id"],
        "folder_id": row["folder_id"],
        "folder_name": row.get("folder_name") or "",
        "folder_kind": row.get("folder_kind") or "",
        "account_email": row.get("account_email") or "",
        "subject": row.get("subject") or "",
        "from": row["from"],
        "to": row["to_list"],
        "cc": row["cc_list"],
        "bcc": row["bcc_list"],
        "reply_to": row.get("reply_to") or "",
        "date_ts": row.get("date_ts") or 0,
        "size": row.get("size") or 0,
        "is_read": row.get("is_read") or 0,
        "is_starred": row.get("is_starred") or 0,
        "is_draft": row.get("is_draft") or 0,
        "message_id": row.get("message_id") or "",
        "media_token": ctx.issue_media_ticket(row["id"]),
        "attachments": attach_rows,
        "has_eml": bool(parsed),
        "has_html": False,
        "text": "",
        "quote_html": "",
        "preview": row.get("body_preview") or "",
        "remote_images": 0,
    }
    if parsed:
        detail["has_html"] = bool(parsed.get("html"))
        detail["text"] = parsed.get("text") or ""
        detail["in_reply_to"] = parsed.get("in_reply_to") or ""
        detail["references"] = parsed.get("references") or ""
        if parsed.get("html"):
            _fragment, remote = htmlsanitize.sanitize_mail_html(
                parsed["html"], allow_images=False, message_id=row["id"]
            )
            quote_frag, _ = htmlsanitize.sanitize_mail_html(
                parsed["html"], allow_images=False, for_quote=True
            )
            detail["quote_html"] = quote_frag
            detail["remote_images"] = len(remote)
            detail["remote_image_list"] = remote[:20]
        if row.get("is_draft"):
            detail["draft"] = {
                "to": detail["to"],
                "cc": detail["cc"],
                "bcc": detail["bcc"],
                "subject": detail["subject"],
                "text": detail["text"],
                "html": parsed.get("html") or "",
                "attachments": [
                    {
                        "ref_message_id": row["id"],
                        "part_index": item["part_index"],
                        "filename": item["filename"],
                        "content_type": item["content_type"],
                        "size": item["size"],
                    }
                    for item in attach_rows
                ],
            }
    return detail


def render_body(ctx, message_id, allow_images, url_suffix):
    row = repo.get_message(ctx, message_id)
    if row is None:
        raise ApiError(u"邮件不存在或已被删除", 404)
    parsed = parse_message_cached(ctx, row)
    if not parsed:
        raise ApiError(u"邮件原文缺失，可能已被手动删除", 404)
    cid_map = {}
    for item in repo.list_attachments(ctx, row["id"]):
        if item.get("content_id"):
            cid_map[item["content_id"].strip().lower()] = item["part_index"]
    if parsed.get("html"):
        fragment, _remote = htmlsanitize.sanitize_mail_html(
            parsed["html"],
            allow_images=allow_images,
            cid_map=cid_map,
            message_id=row["id"],
            url_suffix=url_suffix,
        )
    else:
        fragment = htmlsanitize.text_to_fragment(parsed.get("text") or u"（此邮件没有正文内容）")
    return htmlsanitize.build_document(fragment, row.get("subject") or u"邮件正文")


def _loads(text, default=None):
    try:
        return json.loads(text) if text else (default if default is not None else [])
    except Exception:
        return default if default is not None else []


# --------------------------------------------------------------------------- 解析缓存

# 打开一封邮件会先后请求「详情」与「正文」两个接口，各自解析一次邮件原文。
# 大附件邮件的 MIME 遍历开销明显，这里缓存解析结果，避免同一封邮件重复解析；
# 带过期时间是为了让草稿等被改写过的邮件不会长期返回旧内容。
_PARSE_CACHE = collections.OrderedDict()
_PARSE_CACHE_LOCK = threading.Lock()
_PARSE_CACHE_LIMIT = 6
_PARSE_CACHE_TTL = 120


def parse_message_cached(ctx, row):
    """读取并解析邮件原文，结果在同一次阅读的多个请求之间复用。"""
    if not row or not row.get("eml_path"):
        return None
    key = (int(row["id"]), row.get("eml_path") or "", int(row.get("size") or 0))
    now = time.time()
    with _PARSE_CACHE_LOCK:
        cached = _PARSE_CACHE.get(key)
        if cached is not None:
            if now - cached[0] < _PARSE_CACHE_TTL:
                _PARSE_CACHE.move_to_end(key)
                return cached[1]
            _PARSE_CACHE.pop(key, None)
    raw = ctx.blobs.read(row.get("eml_path"))
    if not raw:
        return None
    parsed = mailparser.parse_message(raw)
    with _PARSE_CACHE_LOCK:
        _PARSE_CACHE[key] = (time.time(), parsed)
        while len(_PARSE_CACHE) > _PARSE_CACHE_LIMIT:
            _PARSE_CACHE.popitem(last=False)
    return parsed


# --------------------------------------------------------------------------- 路由


ROUTES = []


def route(method, pattern, auth=True, media_auth=False, csrf=True):
    compiled = re.compile("^" + pattern + "$")

    def decorator(fn):
        ROUTES.append((method, compiled, auth, media_auth, csrf, fn))
        return fn

    return decorator


class Request(object):
    def __init__(self, handler, method, path, query, body, token):
        self.handler = handler
        self.method = method
        self.path = path
        self.query = query
        self.body = body
        self.token = token
        self.params = {}

    def client_ip(self):
        addr = getattr(self.handler, "client_address", None)
        return str(addr[0]) if addr and len(addr) > 0 else "unknown"

    # --- 请求参数 ---
    def json(self):
        if not self.body:
            return {}
        try:
            data = json.loads(self.body.decode("utf-8"))
        except Exception:
            raise ApiError(u"请求数据格式错误（不是合法的 JSON）")
        if not isinstance(data, dict):
            raise ApiError(u"请求数据格式错误（应为对象）")
        return data

    def param(self, name, default=None):
        if name in self.params:
            return self.params[name]
        values = self.query.get(name)
        return values[0] if values else default

    def int_param(self, name, default=None):
        value = self.param(name)
        if value is None or value == "":
            return default
        try:
            return int(value)
        except (TypeError, ValueError):
            raise ApiError(u"参数 %s 必须是整数" % name)

    def require_int(self, name):
        value = self.int_param(name)
        if value is None:
            raise ApiError(u"缺少参数 %s" % name)
        return value

    # --- 响应 ---
    def send_json(self, obj, status=200):
        self.handler.send_bytes(json_dumps(obj), "application/json; charset=utf-8", status)

    def send_error_json(self, message, status=400):
        self.handler.send_bytes(json_dumps({"error": message}), "application/json; charset=utf-8", status)


# --------------------------------------------------------------------------- 会话


@route("GET", r"/api/session", auth=False)
def api_session_state(ctx, req, params):
    token = req.token
    authenticated = bool(token and ctx.check_token(token))
    req.send_json(
        {
            "setup_required": ctx.setup_required,
            "authenticated": authenticated,
            "app": {"name": APP_NAME, "version": ctx.version, "port": ctx.port},
            "now": int(time.time()),
        }
    )


@route("POST", r"/api/session/setup", auth=False)
def api_session_setup(ctx, req, params):
    if not ctx.setup_required:
        raise ApiError(u"访问口令已经设置过了，请直接登录", 409)
    payload = req.json()
    password = (payload.get("password") or "").strip()
    if len(password) < 6:
        raise ApiError(u"口令至少需要 6 位")
    ctx.set_password(password)
    token = ctx.issue_token()
    req.handler.set_cookie(token)
    ctx.log("info", "auth", u"首次访问口令已设置")
    req.send_json({"ok": True, "token": token})


@route("POST", r"/api/session/login", auth=False)
def api_session_login(ctx, req, params):
    if ctx.setup_required:
        raise ApiError(u"尚未设置访问口令", 409)
    ip = req.client_ip()
    wait_sec = ctx.login_limiter.check(ip)
    if wait_sec > 0:
        raise ApiError(u"口令错误次数过多，请 %d 秒后再试" % wait_sec, 429)
    payload = req.json()
    password = payload.get("password") or ""
    if not ctx.verify_password(password):
        locked = ctx.login_limiter.record_failure(ip)
        ctx.log("warn", "auth", u"登录失败：口令错误（来源 %s）" % ip)
        if locked:
            raise ApiError(u"口令连续错误次数过多，已临时锁定 %d 秒" % locked, 429)
        raise ApiError(u"口令不正确", 401)
    ctx.login_limiter.reset(ip)
    token = ctx.issue_token()
    req.handler.set_cookie(token)
    req.send_json({"ok": True, "token": token})


@route("POST", r"/api/session/logout", auth=False)
def api_session_logout(ctx, req, params):
    req.handler.clear_cookie()
    req.send_json({"ok": True})


@route("POST", r"/api/password")
def api_change_password(ctx, req, params):
    ip = req.client_ip()
    wait_sec = ctx.login_limiter.check(ip)
    if wait_sec > 0:
        raise ApiError(u"口令错误次数过多，请 %d 秒后再试" % wait_sec, 429)
    payload = req.json()
    old = payload.get("old_password") or ""
    new = (payload.get("new_password") or "").strip()
    if not ctx.verify_password(old):
        locked = ctx.login_limiter.record_failure(ip)
        if locked:
            raise ApiError(u"原口令连续错误次数过多，已临时锁定 %d 秒" % locked, 429)
        raise ApiError(u"原口令不正确", 401)
    if len(new) < 6:
        raise ApiError(u"新口令至少需要 6 位")
    ctx.login_limiter.reset(ip)
    ctx.set_password(new)
    token = ctx.issue_token()
    req.handler.set_cookie(token)
    ctx.log("info", "auth", u"访问口令已修改，旧会话已失效")
    req.send_json({"ok": True, "token": token})


# --------------------------------------------------------------------------- 概览


@route("GET", r"/api/bootstrap")
def api_bootstrap(ctx, req, params):
    req.send_json(build_bootstrap(ctx))


@route("GET", r"/api/providers")
def api_providers(ctx, req, params):
    req.send_json({"providers": providers.PROVIDERS})


@route("GET", r"/api/env")
def api_env(ctx, req, params):
    req.send_json(
        {
            "app": {"name": APP_NAME, "version": ctx.version, "port": ctx.port},
            "python": sys.version.split()[0],
            "data_dir": ctx.data_dir,
            "www_dir": ctx.www_dir,
            "mailbox_dir": ctx.blobs.root,
            "db_path": ctx.db.path,
            "started": ctx.started,
        }
    )


@route("GET", r"/api/port-check", auth=True)
def api_port_check(ctx, req, params):
    port = req.int_param("port")
    if port is None:
        port = ctx.port
    if port < 1 or port > 65535:
        raise ApiError(u"端口号必须在 1-65535 之间")
    free, owner = check_port(port)
    current = int(port) == int(ctx.port)
    if free:
        message = u"端口 %d 可用" % port
    elif current:
        message = u"端口 %d 正被本应用使用（FeiniuMail 服务端口）" % port
    elif owner:
        message = u"端口 %d 已被占用（占用进程：%s）" % (port, owner)
    else:
        message = u"端口 %d 已被占用" % port
    req.send_json(
        {
            "port": port,
            "free": bool(free),
            "is_current": current,
            "owner": owner,
            "message": message,
        }
    )


# --------------------------------------------------------------------------- 账号


@route("GET", r"/api/accounts")
def api_accounts(ctx, req, params):
    req.send_json({"accounts": repo.list_accounts(ctx)})


@route("POST", r"/api/accounts")
def api_account_create(ctx, req, params):
    payload = req.json()
    if not (payload.get("email") or "").strip():
        raise ApiError(u"请填写邮箱地址")
    payload, provider_id = providers.apply_preset(payload)
    account_id = repo.create_account(ctx, payload)
    ctx.log("info", "account", u"新增账号 %s" % payload.get("email"))
    if payload.get("sync_enabled", True) and ctx.sync_manager:
        ctx.sync_manager.trigger(account_id, manual=True)
    req.send_json({"ok": True, "id": account_id, "provider": provider_id})


@route("GET", r"/api/accounts/(?P<account_id>\d+)")
def api_account_get(ctx, req, params):
    row = repo.get_account(ctx, params["account_id"])
    if row is None:
        raise ApiError(u"账号不存在", 404)
    data = account_public(row)
    if ctx.sync_manager:
        data["sync"] = ctx.sync_manager.state(row["id"], row)
    req.send_json({"account": data})


@route("PUT", r"/api/accounts/(?P<account_id>\d+)")
def api_account_update(ctx, req, params):
    account_id = int(params["account_id"])
    payload = req.json()
    if repo.get_account(ctx, account_id) is None:
        raise ApiError(u"账号不存在", 404)
    repo.update_account(ctx, account_id, payload)
    ctx.log("info", "account", u"更新账号配置 #%d" % account_id)
    req.send_json({"ok": True, "id": account_id})


@route("DELETE", r"/api/accounts/(?P<account_id>\d+)")
def api_account_delete(ctx, req, params):
    account_id = int(params["account_id"])
    purge = req.param("purge") == "1"
    if repo.get_account(ctx, account_id) is None:
        raise ApiError(u"账号不存在", 404)
    repo.delete_account(ctx, account_id, purge=purge)
    ctx.log("info", "account", u"删除账号 #%d（含本地邮件）" % account_id)
    req.send_json({"ok": True})


@route("POST", r"/api/accounts/(?P<account_id>\d+)/sync")
def api_account_sync(ctx, req, params):
    account_id = int(params["account_id"])
    if repo.get_account(ctx, account_id) is None:
        raise ApiError(u"账号不存在", 404)
    started = ctx.sync_manager.trigger(account_id, manual=True) if ctx.sync_manager else False
    req.send_json({"ok": True, "started": started, "state": ctx.sync_manager.state(account_id)})


@route("GET", r"/api/accounts/(?P<account_id>\d+)/sync")
def api_account_sync_state(ctx, req, params):
    account_id = int(params["account_id"])
    row = repo.get_account(ctx, account_id)
    if row is None:
        raise ApiError(u"账号不存在", 404)
    req.send_json({"state": ctx.sync_manager.state(account_id, row)})


@route("POST", r"/api/accounts/(?P<account_id>\d+)/test")
def api_account_test_saved(ctx, req, params):
    account_id = int(params["account_id"])
    row = repo.get_account(ctx, account_id)
    if row is None:
        raise ApiError(u"账号不存在", 404)
    # 不带出已加密的密码字段，未显式填写时由后端回退到已保存的凭据
    payload = {key: value for key, value in row.items() if key not in ("in_password", "out_password")}
    payload["id"] = account_id
    payload.update(req.json())
    result = {}
    try:
        result["incoming"] = mailfetch.test_incoming(ctx, payload)
    except Exception as exc:
        result["incoming_error"] = mailfetch.friendly_error(exc)
    if (payload.get("out_host") or "").strip():
        try:
            result["outgoing"] = mailsend.test_smtp(ctx, payload)
        except Exception as exc:
            result["outgoing_error"] = mailfetch.friendly_error(exc)
    req.send_json({"ok": not (result.get("incoming_error") or result.get("outgoing_error")), **result})


@route("POST", r"/api/accounts/test-incoming", auth=True)
def api_test_incoming(ctx, req, params):
    payload = req.json()
    payload, _provider = providers.apply_preset(payload)
    try:
        message = mailfetch.test_incoming(ctx, payload)
    except Exception as exc:
        raise ApiError(mailfetch.friendly_error(exc))
    req.send_json({"ok": True, "message": message})


@route("POST", r"/api/accounts/test-outgoing")
def api_test_outgoing(ctx, req, params):
    payload = req.json()
    payload, _provider = providers.apply_preset(payload)
    try:
        message = mailsend.test_smtp(ctx, payload)
    except Exception as exc:
        raise ApiError(mailfetch.friendly_error(exc))
    req.send_json({"ok": True, "message": message})


# --------------------------------------------------------------------------- 文件夹


@route("GET", r"/api/folders")
def api_folders(ctx, req, params):
    req.send_json({"folders": repo.list_folders(ctx, account_id=req.int_param("account_id"))})


@route("POST", r"/api/folders")
def api_folder_create(ctx, req, params):
    payload = req.json()
    account_id = payload.get("account_id")
    if not account_id:
        raise ApiError(u"缺少账号")
    name = (payload.get("name") or "").strip()
    try:
        folder_id = repo.create_folder(ctx, int(account_id), name, kind="custom")
    except ValueError as exc:
        raise ApiError(str(exc))
    req.send_json({"ok": True, "id": folder_id})


@route("PUT", r"/api/folders/(?P<folder_id>\d+)")
def api_folder_update(ctx, req, params):
    payload = req.json()
    name = (payload.get("name") or "").strip()
    if not name:
        raise ApiError(u"文件夹名称不能为空")
    if repo.get_folder(ctx, params["folder_id"]) is None:
        raise ApiError(u"文件夹不存在", 404)
    try:
        repo.rename_folder(ctx, params["folder_id"], name)
    except ValueError as exc:
        raise ApiError(str(exc))
    req.send_json({"ok": True})


@route("DELETE", r"/api/folders/(?P<folder_id>\d+)")
def api_folder_delete(ctx, req, params):
    try:
        ok = repo.delete_folder(ctx, params["folder_id"])
    except ValueError as exc:
        raise ApiError(str(exc))
    if not ok:
        raise ApiError(u"文件夹不存在", 404)
    req.send_json({"ok": True})


@route("POST", r"/api/folders/(?P<folder_id>\d+)/empty")
def api_folder_empty(ctx, req, params):
    count = repo.empty_folder(ctx, params["folder_id"])
    ctx.log("info", "folder", u"清空文件夹 #%s，删除 %d 封邮件" % (params["folder_id"], count))
    req.send_json({"ok": True, "deleted": count})


# --------------------------------------------------------------------------- 邮件


@route("GET", r"/api/messages")
def api_messages(ctx, req, params):
    result = repo.list_messages(
        ctx,
        folder_id=req.int_param("folder_id"),
        account_id=req.int_param("account_id"),
        kind=req.param("kind"),
        query=req.param("q"),
        filter_by=req.param("filter", "all"),
        page=req.int_param("page", 1),
        size=req.int_param("size", 50),
    )
    req.send_json(result)


@route("GET", r"/api/messages/(?P<message_id>\d+)")
def api_message_get(ctx, req, params):
    req.send_json({"message": message_detail(ctx, params["message_id"])})


SAFE_INLINE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/gif",
    "image/webp",
    "image/bmp",
    "image/avif",
    "image/x-icon",
    "image/vnd.microsoft.icon",
    "application/pdf",
}
PART_SANDBOX_CSP = (
    "sandbox; default-src 'none'; img-src 'self' data: blob:; media-src 'self' data: blob:; style-src 'unsafe-inline'"
)


@route("GET", r"/api/messages/(?P<message_id>\d+)/body", auth=True, media_auth=True)
def api_message_body(ctx, req, params):
    allow_images = req.param("images") == "1"
    mid = params["message_id"]
    mt = (req.param("_mt") or "").strip()
    if not mt or not ctx.check_media_ticket(mt, mid):
        mt = ctx.issue_media_ticket(mid)
    suffix = "?inline=1&_mt=%s" % quote(mt)
    document = render_body(ctx, mid, allow_images, suffix)
    img_src = "'self' data: http: https:" if allow_images else "'self' data:"
    csp = "default-src 'none'; img-src %s; style-src 'unsafe-inline'; font-src data:; form-action 'none'; base-uri 'none'" % img_src
    req.handler.send_bytes(
        document,
        "text/html; charset=utf-8",
        extra_headers={"Content-Security-Policy": csp},
    )


@route("GET", r"/api/messages/(?P<message_id>\d+)/raw", auth=True, media_auth=True)
def api_message_raw(ctx, req, params):
    row = repo.get_message(ctx, params["message_id"])
    if row is None:
        raise ApiError(u"邮件不存在", 404)
    raw = ctx.blobs.read(row.get("eml_path"))
    if not raw:
        raise ApiError(u"邮件原文缺失", 404)
    name = "%s.eml" % (row.get("subject") or ("message-%s" % row["id"]))[:80]
    req.handler.send_bytes(
        raw,
        "message/rfc822",
        extra_headers={
            "Content-Disposition": content_disposition(name, inline=False),
            "Content-Security-Policy": PART_SANDBOX_CSP,
        },
        allow_range=True,
    )


@route("GET", r"/api/messages/(?P<message_id>\d+)/parts/(?P<index>\d+)", auth=True, media_auth=True)
def api_message_part(ctx, req, params):
    row = repo.get_message(ctx, params["message_id"])
    if row is None:
        raise ApiError(u"邮件不存在", 404)
    raw = ctx.blobs.read(row.get("eml_path"))
    if not raw:
        raise ApiError(u"邮件原文缺失", 404)
    part = mailparser.part_payload_safe(raw, int(params["index"]))
    if part is None:
        raise ApiError(u"附件不存在", 404)
    want_inline = req.param("inline") == "1"
    raw_ctype = (part["content_type"] or "application/octet-stream").split(";", 1)[0].strip().lower()
    fetch_dest = (req.handler.headers.get("Sec-Fetch-Dest") or "").strip().lower()
    is_safe_inline = (
        raw_ctype in SAFE_INLINE_TYPES
        or raw_ctype.startswith(("audio/", "video/"))
        or (raw_ctype == "image/svg+xml" and fetch_dest == "image")
    )
    inline = bool(want_inline and is_safe_inline)
    out_ctype = raw_ctype or "application/octet-stream"
    if not inline and raw_ctype in ("text/html", "application/xhtml+xml", "text/javascript", "application/javascript", "image/svg+xml"):
        out_ctype = "application/octet-stream"
    headers = {
        "Content-Disposition": content_disposition(part["filename"], inline=inline),
        "Content-Security-Policy": PART_SANDBOX_CSP,
    }
    req.handler.send_bytes(part["data"], out_ctype, extra_headers=headers, allow_range=True)


@route("POST", r"/api/messages/(?P<message_id>\d+)/parts/(?P<index>\d+)/export")
def api_message_part_export(ctx, req, params):
    """把附件落成一个真实文件，返回它的绝对路径，供系统用默认应用打开。"""
    row = repo.get_message(ctx, params["message_id"])
    if row is None:
        raise ApiError(u"邮件不存在", 404)
    raw = ctx.blobs.read(row.get("eml_path"))
    if not raw:
        raise ApiError(u"邮件原文缺失", 404)
    part = mailparser.part_payload_safe(raw, int(params["index"]))
    if part is None:
        raise ApiError(u"附件不存在", 404)

    name = safe_filename(part["filename"])
    folder = os.path.join(export_root(ctx), "%s_%s" % (row["id"], params["index"]))
    try:
        os.makedirs(folder, exist_ok=True)
        target = os.path.join(folder, name)
        with open(target, "wb") as fh:
            fh.write(part["data"])
    except OSError as exc:
        raise ApiError(u"导出附件失败：%s" % exc, 500)
    req.send_json({"path": os.path.realpath(target), "name": name, "size": len(part["data"])})


@route("POST", r"/api/messages/(?P<message_id>\d+)/read")
def api_message_read(ctx, req, params):
    payload = req.json()
    is_read = payload.get("is_read", True)
    repo.mark_read(ctx, params["message_id"], bool(is_read))
    req.send_json({"ok": True})


@route("POST", r"/api/messages/(?P<message_id>\d+)/star")
def api_message_star(ctx, req, params):
    payload = req.json()
    is_starred = payload.get("is_starred", True)
    repo.mark_starred(ctx, params["message_id"], bool(is_starred))
    req.send_json({"ok": True})


@route("POST", r"/api/messages/(?P<message_id>\d+)/move")
def api_message_move(ctx, req, params):
    payload = req.json()
    folder_id = payload.get("folder_id")
    if not folder_id:
        raise ApiError(u"缺少目标文件夹")
    if repo.get_folder(ctx, folder_id) is None:
        raise ApiError(u"目标文件夹不存在", 404)
    try:
        repo.move_message(ctx, params["message_id"], folder_id)
    except ValueError as exc:
        raise ApiError(str(exc))
    req.send_json({"ok": True})


@route("POST", r"/api/messages/(?P<message_id>\d+)/delete")
def api_message_delete(ctx, req, params):
    row = repo.get_message(ctx, params["message_id"])
    if row is None:
        raise ApiError(u"邮件不存在", 404)
    folder = repo.get_folder(ctx, row["folder_id"])
    purge = req.param("purge") == "1" or bool(folder and folder.get("kind") == "trash")
    if not repo.delete_message(ctx, params["message_id"], purge=purge):
        raise ApiError(u"邮件不存在", 404)
    req.send_json({"ok": True, "purged": purge})


@route("POST", r"/api/messages/batch")
def api_messages_batch(ctx, req, params):
    payload = req.json()
    action = payload.get("action") or ""
    try:
        count = repo.batch_update(ctx, payload.get("ids") or [], action, folder_id=payload.get("folder_id"))
    except ValueError as exc:
        raise ApiError(str(exc))
    ctx.log("info", "message", u"批量操作 %s，影响 %d 封" % (action, count))
    req.send_json({"ok": True, "affected": count})


@route("POST", r"/api/messages/send")
def api_message_send(ctx, req, params):
    payload = req.json()
    account_id = payload.get("account_id")
    if not account_id:
        raise ApiError(u"请先选择发件账号")
    try:
        result = mailsend.send_mail(ctx, int(account_id), payload)
    except mailsend.SendError as exc:
        ctx.log("error", "smtp", u"发信失败：%s" % exc)
        raise ApiError(str(exc))
    # 必须在发信真正成功之后才物理删除原草稿，防止发信失败导致草稿与引用附件双双丢失
    draft_id = payload.get("draft_id")
    if draft_id:
        existing = repo.get_message(ctx, draft_id)
        if existing is not None and existing.get("is_draft"):
            repo.delete_message(ctx, existing["id"], purge=True)
    req.send_json(result)


@route("POST", r"/api/drafts")
def api_draft_save(ctx, req, params):
    payload = req.json()
    account_id = payload.get("account_id")
    if not account_id:
        raise ApiError(u"请先选择账号")
    try:
        result = mailsend.save_draft(ctx, int(account_id), payload, draft_id=payload.get("draft_id"))
    except mailsend.SendError as exc:
        raise ApiError(str(exc))
    req.send_json(result)


@route("GET", r"/api/drafts/(?P<message_id>\d+)")
def api_draft_get(ctx, req, params):
    try:
        payload = mailsend.draft_to_payload(ctx, params["message_id"])
    except mailsend.SendError as exc:
        raise ApiError(str(exc), 404)
    req.send_json({"draft": payload})


# --------------------------------------------------------------------------- 通讯录


@route("GET", r"/api/contacts")
def api_contacts(ctx, req, params):
    contacts = repo.list_contacts(
        ctx,
        query=req.param("q"),
        group=req.param("group"),
        favorite=(req.param("favorite") == "1"),
    )
    req.send_json({"contacts": contacts, "groups": repo.list_groups(ctx)})


@route("POST", r"/api/contacts")
def api_contact_create(ctx, req, params):
    payload = req.json()
    if not (payload.get("email") or "").strip() and not (payload.get("name") or "").strip():
        raise ApiError(u"请至少填写姓名或邮箱")
    contact_id = repo.create_contact(ctx, payload)
    req.send_json({"ok": True, "id": contact_id})


@route("PUT", r"/api/contacts/(?P<contact_id>\d+)")
def api_contact_update(ctx, req, params):
    payload = req.json()
    if repo.get_contact(ctx, params["contact_id"]) is None:
        raise ApiError(u"联系人不存在", 404)
    repo.update_contact(ctx, params["contact_id"], payload)
    req.send_json({"ok": True})


@route("DELETE", r"/api/contacts/(?P<contact_id>\d+)")
def api_contact_delete(ctx, req, params):
    repo.delete_contact(ctx, params["contact_id"])
    req.send_json({"ok": True})


@route("POST", r"/api/contacts/batch")
def api_contacts_batch(ctx, req, params):
    payload = req.json()
    action = payload.get("action")
    if action != "delete":
        raise ApiError(u"不支持的批量操作")
    count = repo.delete_contacts(ctx, payload.get("ids") or [])
    req.send_json({"ok": True, "affected": count})


@route("POST", r"/api/contacts/import")
def api_contacts_import(ctx, req, params):
    payload = req.json()
    rows = payload.get("contacts")
    if not isinstance(rows, list):
        raise ApiError(u"导入数据格式不正确，应为联系人数组")
    if len(rows) > 5000:
        raise ApiError(u"单次最多导入 5000 个联系人，请分批导入")
    result = repo.import_contacts(ctx, rows)
    ctx.log(
        "info",
        "contact",
        u"导入通讯录：新增 %d，更新 %d，跳过 %d" % (result["added"], result["updated"], result["skipped"]),
    )
    req.send_json(dict({"ok": True}, **result))


@route("POST", r"/api/contacts/harvest")
def api_contacts_harvest(ctx, req, params):
    payload = req.json()
    result = repo.harvest_contacts_from_mail(ctx, account_id=payload.get("account_id"))
    ctx.log("info", "contact", u"从邮件中收集联系人：新增 %d，已存在 %d" % (result["added"], result["skipped"]))
    req.send_json({"ok": True, **result})


@route("GET", r"/api/contact-groups")
def api_contact_groups(ctx, req, params):
    req.send_json({"groups": repo.list_groups(ctx)})


@route("POST", r"/api/contact-groups")
def api_contact_group_create(ctx, req, params):
    payload = req.json()
    try:
        group_id = repo.create_group(ctx, payload.get("name"))
    except ValueError as exc:
        raise ApiError(str(exc))
    req.send_json({"ok": True, "id": group_id})


@route("PUT", r"/api/contact-groups/(?P<group_id>\d+)")
def api_contact_group_update(ctx, req, params):
    payload = req.json()
    try:
        ok = repo.rename_group(ctx, params["group_id"], payload.get("name"))
    except ValueError as exc:
        raise ApiError(str(exc))
    if not ok:
        raise ApiError(u"分组不存在", 404)
    req.send_json({"ok": True})


@route("DELETE", r"/api/contact-groups/(?P<group_id>\d+)")
def api_contact_group_delete(ctx, req, params):
    if not repo.delete_group(ctx, params["group_id"]):
        raise ApiError(u"分组不存在", 404)
    req.send_json({"ok": True})


# --------------------------------------------------------------------------- 日志


@route("GET", r"/api/logs")
def api_logs(ctx, req, params):
    limit = req.int_param("limit", 200) or 200
    req.send_json({"logs": repo.list_logs(ctx, limit=min(1000, max(1, limit)))})


# --------------------------------------------------------------------------- Google 在线 Office


def _google_oauth_html(ok, message):
    import html as _html

    safe_msg = _html.escape(str(message or ""))
    title = u"Google 授权成功" if ok else u"Google 授权失败"
    color = "#16a34a" if ok else "#dc2626"
    payload_json = json.dumps({"type": "fnmail-google-auth", "ok": bool(ok), "message": str(message or "")})
    return (
        u'<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>%s</title>'
        u'<style>body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;'
        u'display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;'
        u'background:#f5f7fb;color:#1f2937}.card{background:#fff;padding:28px 32px;border-radius:12px;'
        u'box-shadow:0 8px 28px rgba(15,23,42,.08);max-width:440px;text-align:center}'
        u'h2{margin:0 0 12px;color:%s}p{margin:0 0 18px;font-size:14px;line-height:1.6}'
        u'button{border:0;background:#2563eb;color:#fff;padding:8px 18px;border-radius:8px;cursor:pointer}</style>'
        u'</head><body><div class="card"><h2>%s</h2><p>%s</p>'
        u'<button onclick="window.close()">关闭窗口</button></div>'
        u'<script>try{if(window.opener){window.opener.postMessage(%s,window.location.origin);}}'
        u'catch(e){}%s</script></body></html>'
        % (
            title,
            color,
            title,
            safe_msg,
            payload_json,
            "setTimeout(function(){try{window.close();}catch(e){}},1200);" if ok else "",
        )
    ).encode("utf-8")


@route("GET", r"/api/google/status")
def api_google_status(ctx, req, params):
    req.send_json({"google": google_office.public_status(ctx)})


@route("POST", r"/api/google/config")
def api_google_config(ctx, req, params):
    payload = req.json()
    try:
        status = google_office.save_config(ctx, payload)
    except google_office.GoogleOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    ctx.log("info", "google", u"已更新 Google 在线 Office 配置")
    req.send_json({"ok": True, "google": status})


@route("POST", r"/api/google/disconnect")
def api_google_disconnect(ctx, req, params):
    status = google_office.disconnect(ctx)
    ctx.log("info", "google", u"已断开 Google 账号授权")
    req.send_json({"ok": True, "google": status})


@route("POST", r"/api/google/oauth/device/start")
def api_google_device_start(ctx, req, params):
    try:
        res = google_office.start_device_flow(ctx)
    except google_office.GoogleOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    req.send_json(res)


@route("POST", r"/api/google/oauth/device/poll")
def api_google_device_poll(ctx, req, params):
    payload = req.json()
    try:
        res = google_office.poll_device_flow(ctx, payload.get("device_code") or "")
    except google_office.GoogleOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    if res.get("status") == "authorized":
        ctx.log("info", "google", u"Google 设备码授权成功：%s" % (res.get("google", {}).get("user_email") or ""))
    req.send_json(res)


@route("POST", r"/api/google/oauth/web/start")
def api_google_web_start(ctx, req, params):
    payload = req.json()
    try:
        res = google_office.build_web_auth_url(ctx, payload.get("redirect_uri") or "")
    except google_office.GoogleOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    req.send_json(res)


@route("POST", r"/api/google/oauth/web/exchange")
def api_google_web_exchange(ctx, req, params):
    payload = req.json()
    try:
        status = google_office.exchange_auth_code(
            ctx,
            payload.get("code_or_url") or payload.get("code") or "",
            redirect_uri=payload.get("redirect_uri") or "",
            state=payload.get("state") or "",
            verify_state=bool(payload.get("verify_state", True)),
        )
    except google_office.GoogleOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    ctx.log("info", "google", u"Google 授权码绑定成功：%s" % (status.get("user_email") or ""))
    req.send_json({"ok": True, "google": status})


@route("GET", r"/api/google/oauth/callback", auth=False)
def api_google_oauth_callback(ctx, req, params):
    err = (req.param("error") or "").strip()
    if err:
        html_bytes = _google_oauth_html(False, u"Google 授权未完成：%s" % err)
        req.handler.send_bytes(html_bytes, "text/html; charset=utf-8", 400)
        return
    code = (req.param("code") or "").strip()
    state = (req.param("state") or "").strip()
    proto = (req.handler.headers.get("X-Forwarded-Proto") or "http").split(",", 1)[0].strip().lower()
    if proto not in ("http", "https"):
        proto = "http"
    host = (req.handler.headers.get("Host") or ("127.0.0.1:%d" % ctx.port)).strip()
    redirect_uri = "%s://%s/api/google/oauth/callback" % (proto, host)
    try:
        status = google_office.exchange_auth_code(ctx, code, redirect_uri=redirect_uri, state=state, verify_state=True)
    except google_office.GoogleOfficeError as exc:
        req.handler.send_bytes(_google_oauth_html(False, exc.message), "text/html; charset=utf-8", 400)
        return
    email_label = status.get("user_email") or u"Google 账号"
    ctx.log("info", "google", u"Google OAuth 回调授权成功：%s" % email_label)
    req.handler.send_bytes(
        _google_oauth_html(True, u"已成功绑定 %s，正在返回肥牛邮箱…" % email_label),
        "text/html; charset=utf-8",
        200,
    )


@route("POST", r"/api/messages/(?P<message_id>\d+)/parts/(?P<index>\d+)/google-open")
def api_google_open_part(ctx, req, params):
    payload = req.json() if req.body else {}
    try:
        res = google_office.open_or_create_session(
            ctx,
            int(params["message_id"]),
            int(params["index"]),
            force_new=bool(payload.get("force_new")),
        )
    except google_office.GoogleOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    req.send_json(res)


@route("GET", r"/api/google/sessions/(?P<session_id>\d+)")
def api_google_session_get(ctx, req, params):
    try:
        res = google_office.get_session_detail(ctx, int(params["session_id"]), check_remote=(req.param("sync") == "1"))
    except google_office.GoogleOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    req.send_json(res)


@route("GET", r"/api/google/sessions/(?P<session_id>\d+)/download", auth=False)
def api_google_session_download(ctx, req, params):
    sid = params["session_id"]
    authed = bool(req.token and ctx.check_token(req.token))
    if not authed:
        gt = (req.param("_gt") or "").strip()
        authed = bool(gt and ctx.check_action_ticket(gt, "google_dl", str(sid)))
    if not authed:
        raise ApiError(u"登录状态或下载票据已失效，请刷新页面重试", 401)
    try:
        raw, out_name, out_mime = google_office.export_session_file(
            ctx,
            int(sid),
            export_ext=req.param("format") or "",
            custom_filename=req.param("filename") or "",
        )
    except google_office.GoogleOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    req.handler.send_bytes(
        raw,
        out_mime,
        extra_headers={
            "Content-Disposition": content_disposition(out_name, inline=False),
            "Content-Security-Policy": PART_SANDBOX_CSP,
        },
    )


@route("POST", r"/api/google/sessions/(?P<session_id>\d+)/stage-mail")
def api_google_session_stage_mail(ctx, req, params):
    payload = req.json() if req.body else {}
    try:
        res = google_office.stage_session_for_mail(
            ctx,
            int(params["session_id"]),
            export_ext=payload.get("format") or "",
            custom_filename=payload.get("filename") or "",
        )
    except google_office.GoogleOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    req.send_json(res)


@route("POST", r"/api/google/sessions/(?P<session_id>\d+)/save-nas")
def api_google_session_save_nas(ctx, req, params):
    payload = req.json() if req.body else {}
    try:
        res = google_office.save_session_to_nas(
            ctx,
            int(params["session_id"]),
            export_ext=payload.get("format") or "",
            subfolder=payload.get("subfolder") or "",
            custom_filename=payload.get("filename") or "",
            overwrite=bool(payload.get("overwrite")),
        )
    except google_office.GoogleOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    ctx.log("info", "google", u"已将 Google 在线编辑文档保存到 NAS：%s" % res.get("rel_path"))
    req.send_json(res)


@route("DELETE", r"/api/google/sessions/(?P<session_id>\d+)")
def api_google_session_delete(ctx, req, params):
    try:
        res = google_office.delete_cloud_session(ctx, int(params["session_id"]))
    except google_office.GoogleOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    req.send_json(res)


# --------------------------------------------------------------------------- 金山在线文档 / WPS


def _wps_oauth_html(ok, message):
    import html as _html

    safe_msg = _html.escape(str(message or ""))
    title = u"金山文档授权成功" if ok else u"金山文档授权失败"
    color = "#16a34a" if ok else "#dc2626"
    payload_json = json.dumps({"type": "fnmail-wps-auth", "ok": bool(ok), "message": str(message or "")})
    return (
        u'<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>%s</title>'
        u'<style>body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;'
        u'display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;'
        u'background:#f5f7fb;color:#1f2937}.card{background:#fff;padding:28px 32px;border-radius:12px;'
        u'box-shadow:0 8px 28px rgba(15,23,42,.08);max-width:440px;text-align:center}'
        u'h2{margin:0 0 12px;color:%s}p{margin:0 0 18px;font-size:14px;line-height:1.6}'
        u'button{border:0;background:#2563eb;color:#fff;padding:8px 18px;border-radius:8px;cursor:pointer}</style>'
        u'</head><body><div class="card"><h2>%s</h2><p>%s</p>'
        u'<button onclick="window.close()">关闭窗口</button></div>'
        u'<script>try{if(window.opener){window.opener.postMessage(%s,window.location.origin);}}'
        u'catch(e){}try{if(window.BroadcastChannel){var bc=new BroadcastChannel("fnmail-wps-auth");bc.postMessage(%s);bc.close();}}catch(e){}%s</script></body></html>'
        % (
            title,
            color,
            title,
            safe_msg,
            payload_json,
            payload_json,
            "setTimeout(function(){try{window.close();}catch(e){}},1200);" if ok else "",
        )
    ).encode("utf-8")


def _req_origin_url(req):
    proto = (req.handler.headers.get("X-Forwarded-Proto") or "http").split(",", 1)[0].strip() or "http"
    host = (req.handler.headers.get("X-Forwarded-Host") or req.handler.headers.get("Host") or "").split(",", 1)[0].strip()
    return "%s://%s" % (proto, host) if host else ""


def _wps_cb_error(req, exc):
    code = getattr(exc, "code", None)
    if code is None:
        code = 40004 if exc.status == 404 else (40003 if exc.status == 403 else 40005)
    req.send_json({"code": int(code), "message": exc.message}, status=exc.status)


def _wps_verify_cb(ctx, req):
    headers = {k: v for k, v in req.handler.headers.items()}
    wps_office.verify_weboffice_signature(ctx, req.method, req.handler.path, headers, req.body)


@route("GET", r"/api/wps/status")
def api_wps_status(ctx, req, params):
    req.send_json({"wps": wps_office.public_status(ctx)})


@route("POST", r"/api/wps/config")
def api_wps_config(ctx, req, params):
    payload = req.json()
    try:
        status = wps_office.save_config(ctx, payload)
    except wps_office.WpsOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    ctx.log("info", "wps", u"已更新金山在线文档配置（模式：%s）" % status.get("mode"))
    req.send_json({"ok": True, "wps": status})


@route("POST", r"/api/wps/disconnect")
def api_wps_disconnect(ctx, req, params):
    payload = req.json() if req.body else {}
    target_mode = (payload or {}).get("mode") or ""
    status = wps_office.disconnect(ctx, mode=target_mode)
    ctx.log("info", "wps", u"已断开金山文档授权（%s）" % (target_mode or "all"))
    req.send_json({"ok": True, "wps": status})


@route("POST", r"/api/wps/personal/cli/install")
def api_wps_personal_cli_install(ctx, req, params):
    payload = req.json() if req.body else {}
    force = bool((payload or {}).get("force"))
    try:
        cli_path = wps_office.ensure_kdocs_cli(ctx, force=force)
    except wps_office.WpsOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    ctx.log("info", "wps", u"已安装官方 kdocs-cli 组件：%s" % os.path.basename(cli_path))
    req.send_json({"ok": True, "cli_path": os.path.basename(cli_path), "wps": wps_office.public_status(ctx)})


@route("POST", r"/api/wps/personal/login/start")
def api_wps_personal_login_start(ctx, req, params):
    try:
        res = wps_office.start_personal_browser_login(ctx)
    except wps_office.WpsOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    ctx.log("info", "wps", u"已发起金山文档个人版浏览器登录")
    req.send_json(res)


@route("POST", r"/api/wps/personal/login/poll")
def api_wps_personal_login_poll(ctx, req, params):
    try:
        res = wps_office.poll_personal_browser_login(ctx)
    except wps_office.WpsOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    if res.get("status") == "authorized":
        ctx.log("info", "wps", u"金山文档个人版浏览器登录绑定成功：%s" % ((res.get("wps") or {}).get("personal_user_name") or ""))
    req.send_json(res)


@route("POST", r"/api/wps/personal/token")
def api_wps_personal_token(ctx, req, params):
    payload = req.json()
    try:
        status = wps_office.save_personal_skill_token(ctx, payload)
    except wps_office.WpsOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    ctx.log("info", "wps", u"金山文档个人版 Token / 高级参数已更新：%s" % (status.get("personal_user_name") or ""))
    req.send_json({"ok": True, "wps": status})


@route("POST", r"/api/wps/oauth/web/start")
def api_wps_web_start(ctx, req, params):
    payload = req.json()
    try:
        res = wps_office.build_web_auth_url(ctx, payload.get("redirect_uri") or "")
    except wps_office.WpsOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    req.send_json(res)


@route("POST", r"/api/wps/oauth/web/exchange")
def api_wps_web_exchange(ctx, req, params):
    payload = req.json()
    try:
        status = wps_office.exchange_auth_code(
            ctx,
            payload.get("code_or_url") or payload.get("code") or "",
            redirect_uri=payload.get("redirect_uri") or "",
            state=payload.get("state") or "",
            verify_state=bool(payload.get("verify_state", True)),
        )
    except wps_office.WpsOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    ctx.log("info", "wps", u"金山文档授权码绑定成功：%s" % (status.get("user_name") or ""))
    req.send_json({"ok": True, "wps": status})


@route("GET", r"/api/wps/oauth/callback", auth=False)
def api_wps_oauth_callback(ctx, req, params):
    err = req.param("error") or ""
    if err:
        req.handler.send_bytes(_wps_oauth_html(False, u"金山文档授权未完成：%s" % err), "text/html; charset=utf-8", 400)
        return
    code = req.param("code") or ""
    state = req.param("state") or ""
    redirect_uri = "%s/api/wps/oauth/callback" % _req_origin_url(req)
    try:
        status = wps_office.exchange_auth_code(
            ctx, code, redirect_uri=redirect_uri, state=state, verify_state=True, from_callback=True
        )
    except wps_office.WpsOfficeError as exc:
        req.handler.send_bytes(_wps_oauth_html(False, exc.message), "text/html; charset=utf-8", 400)
        return
    name_label = status.get("user_name") or u"金山文档账号"
    ctx.log("info", "wps", u"金山文档 OAuth 回调授权成功：%s" % name_label)
    req.handler.send_bytes(
        _wps_oauth_html(True, u"已成功绑定 %s，正在返回肥牛邮箱…" % name_label),
        "text/html; charset=utf-8",
        200,
    )


@route("POST", r"/api/messages/(?P<message_id>\d+)/parts/(?P<index>\d+)/wps-open")
def api_wps_open_part(ctx, req, params):
    payload = req.json()
    try:
        res = wps_office.open_or_create_session(
            ctx,
            int(params["message_id"]),
            int(params["index"]),
            force_new=bool(payload.get("force_new")),
        )
    except wps_office.WpsOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    req.send_json(res)


@route("GET", r"/api/wps/sessions/(?P<session_id>\d+)")
def api_wps_session_get(ctx, req, params):
    try:
        res = wps_office.get_session_detail(ctx, int(params["session_id"]), check_remote=(req.param("sync") == "1"))
    except wps_office.WpsOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    req.send_json(res)


@route("GET", r"/api/wps/sessions/(?P<session_id>\d+)/download", auth=False)
def api_wps_session_download(ctx, req, params):
    sid = int(params["session_id"])
    authed = bool(req.token and ctx.check_token(req.token))
    if not authed:
        wt = (req.param("_wt") or "").strip()
        authed = bool(wt and ctx.check_action_ticket(wt, "wps_dl", str(sid)))
    if not authed:
        raise ApiError(u"登录状态已失效或下载凭证无效", 401)
    try:
        raw, out_name, out_mime = wps_office.export_session_file(
            ctx,
            sid,
            export_ext=req.param("format") or "",
            custom_filename=req.param("filename") or "",
        )
    except wps_office.WpsOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    req.handler.send_bytes(
        raw,
        out_mime or "application/octet-stream",
        extra_headers={
            "Content-Disposition": content_disposition(out_name, inline=False),
            "Content-Security-Policy": PART_SANDBOX_CSP,
        },
    )


@route("POST", r"/api/wps/sessions/(?P<session_id>\d+)/stage-mail")
def api_wps_session_stage_mail(ctx, req, params):
    payload = req.json()
    try:
        res = wps_office.stage_session_for_mail(
            ctx,
            int(params["session_id"]),
            export_ext=payload.get("format") or "",
            custom_filename=payload.get("filename") or "",
        )
    except wps_office.WpsOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    req.send_json(res)


@route("POST", r"/api/wps/sessions/(?P<session_id>\d+)/save-nas")
def api_wps_session_save_nas(ctx, req, params):
    payload = req.json()
    try:
        res = wps_office.save_session_to_nas(
            ctx,
            int(params["session_id"]),
            export_ext=payload.get("format") or "",
            subfolder=payload.get("subfolder") or "",
            custom_filename=payload.get("filename") or "",
            overwrite=bool(payload.get("overwrite")),
        )
    except wps_office.WpsOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    ctx.log("info", "wps", u"已将金山在线文档保存到 NAS：%s" % res.get("rel_path"))
    req.send_json(res)


@route("DELETE", r"/api/wps/sessions/(?P<session_id>\d+)")
def api_wps_session_delete(ctx, req, params):
    try:
        res = wps_office.delete_session(ctx, int(params["session_id"]))
    except wps_office.WpsOfficeError as exc:
        raise ApiError(exc.message, exc.status)
    req.send_json(res)


# --- WPS WebOffice v3 回调协议（服务端直连，以 WPS-2 签名或签名票据鉴权） ---


@route("GET", r"/api/wps/weboffice/v3/3rd/files/(?P<file_id>[A-Za-z0-9]+)", auth=False, csrf=False)
def api_wps_cb_file_info(ctx, req, params):
    try:
        _wps_verify_cb(ctx, req)
        payload, status = wps_office.cb_file_info(ctx, params["file_id"])
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json(payload, status=status)


@route("GET", r"/api/wps/weboffice/v3/3rd/files/(?P<file_id>[A-Za-z0-9]+)/download", auth=False, csrf=False)
def api_wps_cb_file_download(ctx, req, params):
    try:
        _wps_verify_cb(ctx, req)
        payload, status = wps_office.cb_file_download(ctx, params["file_id"], req_base_url=_req_origin_url(req))
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json(payload, status=status)


@route("GET", r"/api/wps/weboffice/v3/3rd/files/(?P<file_id>[A-Za-z0-9]+)/permission", auth=False, csrf=False)
def api_wps_cb_file_permission(ctx, req, params):
    try:
        _wps_verify_cb(ctx, req)
        payload, status = wps_office.cb_file_permission(ctx, params["file_id"])
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json(payload, status=status)


@route("GET", r"/api/wps/weboffice/v3/3rd/users", auth=False, csrf=False)
def api_wps_cb_users(ctx, req, params):
    try:
        _wps_verify_cb(ctx, req)
        user_ids = req.query.get("user_ids") or []
        payload, status = wps_office.cb_users(ctx, user_ids)
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json(payload, status=status)


@route("GET", r"/api/wps/weboffice/v3/3rd/files/(?P<file_id>[A-Za-z0-9]+)/upload/prepare", auth=False, csrf=False)
def api_wps_cb_upload_prepare(ctx, req, params):
    try:
        _wps_verify_cb(ctx, req)
        payload, status = wps_office.cb_upload_prepare(ctx, params["file_id"])
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json(payload, status=status)


@route("POST", r"/api/wps/weboffice/v3/3rd/files/(?P<file_id>[A-Za-z0-9]+)/upload/address", auth=False, csrf=False)
def api_wps_cb_upload_address(ctx, req, params):
    try:
        _wps_verify_cb(ctx, req)
        body_obj = req.json()
        payload, status = wps_office.cb_upload_address(ctx, params["file_id"], body_obj, req_base_url=_req_origin_url(req))
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json(payload, status=status)


@route("POST", r"/api/wps/weboffice/v3/3rd/files/(?P<file_id>[A-Za-z0-9]+)/upload/complete", auth=False, csrf=False)
def api_wps_cb_upload_complete(ctx, req, params):
    try:
        _wps_verify_cb(ctx, req)
        body_obj = req.json()
        payload, status = wps_office.cb_upload_complete(ctx, params["file_id"], body_obj)
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json(payload, status=status)


@route("POST", r"/api/wps/weboffice/v3/3rd/files/(?P<file_id>[A-Za-z0-9]+)/upload", auth=False, csrf=False)
def api_wps_cb_upload_single(ctx, req, params):
    try:
        _wps_verify_cb(ctx, req)
        ctype = req.handler.headers.get("Content-Type") or ""
        payload, status = wps_office.cb_upload_single_phase(ctx, params["file_id"], ctype, req.body)
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json(payload, status=status)


@route("PUT", r"/api/wps/weboffice/v3/3rd/files/(?P<file_id>[A-Za-z0-9]+)/name", auth=False, csrf=False)
def api_wps_cb_rename(ctx, req, params):
    try:
        _wps_verify_cb(ctx, req)
        body_obj = req.json()
        payload, status = wps_office.cb_rename(ctx, params["file_id"], body_obj)
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json(payload, status=status)


@route("GET", r"/api/wps/weboffice/v3/3rd/files/(?P<file_id>[A-Za-z0-9]+)/versions", auth=False, csrf=False)
def api_wps_cb_versions(ctx, req, params):
    try:
        _wps_verify_cb(ctx, req)
        payload, status = wps_office.cb_versions(ctx, params["file_id"])
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json(payload, status=status)


@route("GET", r"/api/wps/weboffice/v3/3rd/files/(?P<file_id>[A-Za-z0-9]+)/versions/(?P<version>\d+)", auth=False, csrf=False)
def api_wps_cb_version_info(ctx, req, params):
    try:
        _wps_verify_cb(ctx, req)
        payload, status = wps_office.cb_version_info(ctx, params["file_id"], int(params["version"]))
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json(payload, status=status)


@route("GET", r"/api/wps/weboffice/v3/3rd/files/(?P<file_id>[A-Za-z0-9]+)/versions/(?P<version>\d+)/download", auth=False, csrf=False)
def api_wps_cb_version_download(ctx, req, params):
    try:
        _wps_verify_cb(ctx, req)
        payload, status = wps_office.cb_version_download(ctx, params["file_id"], int(params["version"]), req_base_url=_req_origin_url(req))
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json(payload, status=status)


@route("POST", r"/api/wps/weboffice/v3/3rd/notify", auth=False, csrf=False)
def api_wps_cb_notify(ctx, req, params):
    try:
        _wps_verify_cb(ctx, req)
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json({"code": 0, "message": ""})


@route("GET", r"/api/wps/weboffice/raw/(?P<file_id>[A-Za-z0-9]+)", auth=False, csrf=False)
def api_wps_cb_raw_download(ctx, req, params):
    ver_str = (req.param("version") or "").strip()
    version = int(ver_str) if ver_str.isdigit() else None
    ticket = (req.param("_wt") or "").strip()
    try:
        raw, fname, mime = wps_office.cb_raw_download(ctx, params["file_id"], ticket, version=version)
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.handler.send_bytes(
        raw,
        mime or "application/octet-stream",
        extra_headers={
            "Content-Disposition": content_disposition(fname, inline=False),
            "Content-Security-Policy": PART_SANDBOX_CSP,
        },
    )


@route("PUT", r"/api/wps/weboffice/put/(?P<file_id>[A-Za-z0-9]+)/(?P<upload_token>[0-9a-f]+)", auth=False, csrf=False)
def api_wps_cb_put_binary(ctx, req, params):
    ticket = (req.param("_wt") or "").strip()
    try:
        payload, status = wps_office.cb_put_binary(ctx, params["file_id"], params["upload_token"], ticket, req.body)
    except wps_office.WpsOfficeError as exc:
        _wps_cb_error(req, exc)
        return
    req.send_json(payload, status=status)


# --------------------------------------------------------------------------- HTTP


class Handler(BaseHTTPRequestHandler):
    server_version = "FeiniuMail/" + APP_VERSION
    protocol_version = "HTTP/1.1"
    ctx = None

    # --- 基础 ---
    def log_message(self, fmt, *args):  # 屏蔽默认的每请求日志
        return

    def finish(self):
        try:
            if self.ctx is not None:
                self.ctx.db.close()
        except Exception:
            pass
        BaseHTTPRequestHandler.finish(self)

    def _token(self):
        header = self.headers.get("Authorization") or ""
        if header.lower().startswith("bearer "):
            return header[7:].strip()
        cookie = self.headers.get("Cookie") or ""
        for chunk in cookie.split(";"):
            name, _, value = chunk.strip().partition("=")
            if name == COOKIE_NAME:
                return value
        return ""

    def _check_csrf(self):
        """对状态修改请求实施同源与防伪头校验，阻断跨站表单 CSRF。"""
        origin = (self.headers.get("Origin") or "").strip()
        host = (self.headers.get("Host") or "").strip()
        if origin and origin.lower() != "null" and host:
            parsed_origin = urlparse(origin)
            if (parsed_origin.netloc or "").lower() != host.lower():
                return False, u"跨站请求已被拦截（Origin 不匹配）"
        auth_hdr = (self.headers.get("Authorization") or "").strip().lower()
        has_bearer = auth_hdr.startswith("bearer ")
        has_xreq = bool((self.headers.get("X-Requested-With") or "").strip())
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if not (has_bearer or has_xreq or ctype == "application/json"):
            return False, u"缺少安全校验请求头，已拒绝跨站请求"
        return True, ""

    def set_cookie(self, token):
        self._cookie = "%s=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=%d" % (
            COOKIE_NAME,
            token,
            security.SESSION_TTL,
        )

    def clear_cookie(self):
        self._cookie = "%s=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0" % COOKIE_NAME

    def _accepts_gzip(self):
        enc = (self.headers.get("Accept-Encoding") or "").lower()
        if "gzip" not in enc:
            return False
        for item in enc.split(","):
            parts = [p.strip() for p in item.split(";")]
            if parts[0] == "gzip":
                for param in parts[1:]:
                    if param.startswith("q="):
                        try:
                            if float(param[2:]) <= 0:
                                return False
                        except ValueError:
                            pass
                return True
        return False

    def _write_common_headers(self, content_type, content_length, cache_control="no-store", extra_headers=None):
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(content_length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", cache_control)
        cookie = getattr(self, "_cookie", None)
        if cookie:
            self.send_header("Set-Cookie", cookie)
            self._cookie = None
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)

    def send_bytes(self, data, content_type, status=200, extra_headers=None, cache_control="no-store", allow_range=False):
        if isinstance(data, str):
            data = data.encode("utf-8")
        headers = dict(extra_headers or {})
        total_size = len(data)

        if allow_range and status == 200:
            range_Header = self.headers.get("Range")
            parsed_range = parse_byte_range(range_Header, total_size)
            if parsed_range == "unsatisfiable":
                headers["Content-Range"] = "bytes */%d" % total_size
                headers["Accept-Ranges"] = "bytes"
                self.send_response(416)
                self._write_common_headers(content_type, 0, cache_control=cache_control, extra_headers=headers)
                self.end_headers()
                return
            if isinstance(parsed_range, tuple):
                start, end = parsed_range
                chunk = data[start : end + 1]
                headers["Content-Range"] = "bytes %d-%d/%d" % (start, end, total_size)
                headers["Accept-Ranges"] = "bytes"
                self.send_response(206)
                self._write_common_headers(content_type, len(chunk), cache_control=cache_control, extra_headers=headers)
                self.end_headers()
                if self.command != "HEAD":
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                return

        compressible = status == 200 and is_compressible_mime(content_type) and "Content-Encoding" not in headers
        if compressible and "Vary" not in headers:
            headers["Vary"] = "Accept-Encoding"
        use_gzip = compressible and total_size >= 1024 and self._accepts_gzip()
        if use_gzip:
            data = gzip.compress(data, compresslevel=6)
            headers["Content-Encoding"] = "gzip"
        elif allow_range and status == 200:
            headers["Accept-Ranges"] = "bytes"

        self.send_response(status)
        self._write_common_headers(content_type, len(data), cache_control=cache_control, extra_headers=headers)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def send_redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        cookie = getattr(self, "_cookie", None)
        if cookie:
            self.send_header("Set-Cookie", cookie)
            self._cookie = None
        self.end_headers()

    # --- 分发 ---
    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method):
        ctx = self.ctx
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > MAX_BODY:
            self._send_error(u"请求体过大", 413)
            return
        body = self.rfile.read(length) if length else b""
        token = self._token()

        if path.startswith("/api/"):
            self._handle_api(ctx, method, path, query, body, token)
            return
        self._handle_static(method, path)

    def _handle_api(self, ctx, method, path, query, body, token):
        allowed = []
        for route_method, pattern, needs_auth, media_auth, csrf, handler in ROUTES:
            match = pattern.match(path)
            if not match:
                continue
            if route_method != method:
                allowed.append(route_method)
                continue
            if csrf and method in ("POST", "PUT", "DELETE"):
                ok_csrf, csrf_msg = self._check_csrf()
                if not ok_csrf:
                    self._send_error(csrf_msg, 403)
                    return
            params = {key: value for key, value in match.groupdict().items()}
            if needs_auth:
                payload = ctx.check_token(token)
                if payload is None and media_auth and "message_id" in params:
                    mt = (query.get("_mt") or [""])[0]
                    payload = ctx.check_media_ticket(mt, params["message_id"])
                if payload is None:
                    self._send_error(
                        u"访问口令未设置，请先完成初始化" if ctx.setup_required else u"登录状态已失效，请重新登录",
                        401 if not ctx.setup_required else 428,
                    )
                    return
            request = Request(self, method, path, query, body, token)
            request.params = params
            try:
                handler(ctx, request, request.params)
            except ApiError as exc:
                self._send_error(exc.message, exc.status)
            except BrokenPipeError:
                pass
            except Exception as exc:
                ctx.log("error", "api", u"%s %s 处理失败：%s" % (method, path, traceback.format_exc(limit=3)))
                self._send_error(u"服务器内部错误：%s" % exc, 500)
            return
        if allowed:
            self._send_error(u"请求方法不被支持：%s" % method, 405)
            return
        self._send_error(u"接口不存在：%s" % path, 404)

    def _send_error(self, message, status=400):
        self.send_bytes(json_dumps({"error": message}), "application/json; charset=utf-8", status)

    # --- 静态资源 ---
    def _static_target(self, rel):
        """在 www 目录与 ui 目录中查找静态资源，返回绝对路径或 None。"""
        ctx = self.ctx
        roots = [ctx.www_dir, os.path.join(ctx.app_dir, "ui")]
        for root in roots:
            root = os.path.normpath(root)
            target = os.path.normpath(os.path.join(root, rel))
            if target != root and not target.startswith(root + os.sep):
                continue
            if os.path.isfile(target):
                return target
        return None

    def _stream_file_slice(self, target, start, length):
        remaining = int(length)
        if remaining <= 0:
            return
        with open(target, "rb") as fh:
            if start > 0:
                fh.seek(start)
            while remaining > 0:
                chunk = fh.read(min(_STREAM_CHUNK, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    break
                remaining -= len(chunk)

    def _handle_static(self, method, path):
        ctx = self.ctx
        if method != "GET":
            self._send_error(u"不支持的请求方法", 405)
            return
        if path in ("/", "/index.html"):
            rel = "index.html"
        elif path == "/favicon.ico":
            rel = "images/icon_64.png"
        else:
            rel = path.lstrip("/")
        target = self._static_target(rel)
        if target is None and not os.path.splitext(rel)[1]:
            target = self._static_target("index.html")
        if target is None:
            self._send_error(u"页面不存在：%s" % path, 404)
            return

        ctype = guess_static_mime(target)
        # 内嵌预览引擎与它依赖的运行时资源（pdf worker / cmaps / 字体、各 Office worker
        # 等）合计十几 MB，且只在版本发布时变化，让浏览器缓存一周，免得每次点开附件都重新
        # 下载一遍。页面本身和其他资源仍然禁止缓存。
        cache_control = (
            "public, max-age=%d" % VENDOR_MAX_AGE
            if rel.startswith("vendor/") or rel.startswith("file-viewer/")
            else "no-store"
        )

        if os.path.basename(target) == "index.html":
            try:
                with open(target, "rb") as fh:
                    data = fh.read()
            except OSError:
                self._send_error(u"读取资源失败", 500)
                return
            # 页面里的 __FNMAIL_VERSION__ 换成当前版本号，用于给静态资源与预览引擎 URL 带上版本。
            data = data.replace(b"__FNMAIL_VERSION__", ctx.version.encode("utf-8"))
            self.send_bytes(data, ctype, cache_control="no-store")
            return

        try:
            st = os.stat(target)
        except OSError:
            self._send_error(u"读取资源失败", 500)
            return
        total_size = int(st.st_size)

        parsed_range = parse_byte_range(self.headers.get("Range"), total_size)
        if parsed_range == "unsatisfiable":
            self.send_response(416)
            self._write_common_headers(
                ctype,
                0,
                cache_control=cache_control,
                extra_headers={"Content-Range": "bytes */%d" % total_size, "Accept-Ranges": "bytes"},
            )
            self.end_headers()
            return
        if isinstance(parsed_range, tuple):
            start, end = parsed_range
            part_len = end - start + 1
            self.send_response(206)
            self._write_common_headers(
                ctype,
                part_len,
                cache_control=cache_control,
                extra_headers={
                    "Content-Range": "bytes %d-%d/%d" % (start, end, total_size),
                    "Accept-Ranges": "bytes",
                },
            )
            self.end_headers()
            if self.command != "HEAD":
                try:
                    self._stream_file_slice(target, start, part_len)
                except OSError:
                    pass
            return

        compressible = is_compressible_mime(ctype)
        extra_headers = {}
        if compressible:
            extra_headers["Vary"] = "Accept-Encoding"
        if compressible and 1024 <= total_size <= _GZIP_STATIC_MAX_SIZE and self._accepts_gzip():
            try:
                compressed = get_cached_gzip(target, st)
            except OSError:
                self._send_error(u"读取资源失败", 500)
                return
            extra_headers["Content-Encoding"] = "gzip"
            self.send_response(200)
            self._write_common_headers(ctype, len(compressed), cache_control=cache_control, extra_headers=extra_headers)
            self.end_headers()
            if self.command != "HEAD":
                try:
                    self.wfile.write(compressed)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            return

        extra_headers["Accept-Ranges"] = "bytes"
        self.send_response(200)
        self._write_common_headers(ctype, total_size, cache_control=cache_control, extra_headers=extra_headers)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self._stream_file_slice(target, 0, total_size)
            except OSError:
                pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, ctx):
        ThreadingHTTPServer.__init__(self, address, handler)
        self.ctx = ctx


# --------------------------------------------------------------------------- 入口


def parse_args(argv):
    parser = argparse.ArgumentParser(description="FeiniuMail 服务")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=7300)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--etc-dir", required=True)
    parser.add_argument("--app-dir", required=True)
    parser.add_argument("--mailbox-dir", default="")
    parser.add_argument("--log-file", default="")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv if argv is not None else sys.argv[1:])
    ctx = AppContext(args)
    Handler.ctx = ctx

    ctx.log(
        "info",
        "server",
        u"FeiniuMail %s 启动：host=%s port=%s data=%s www=%s python=%s"
        % (APP_VERSION, ctx.host, ctx.port, ctx.data_dir, ctx.www_dir, sys.version.split()[0]),
    )

    ctx.sync_manager = scheduler.SyncManager(ctx)
    ctx.sync_manager.start()
    ctx.log("info", "scheduler", u"后台收信调度已启动")

    server = Server((ctx.host, ctx.port), Handler, ctx)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            ctx.sync_manager.stop()
        except Exception:
            pass
        ctx.log("info", "server", u"FeiniuMail 服务已退出")
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
