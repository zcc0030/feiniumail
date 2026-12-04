# -*- coding: utf-8 -*-
"""邮件原文（.eml）落盘存储。

邮件原文是唯一数据源：数据库只保存索引，正文与附件在读取时按需从 .eml 解析，
避免同一份内容重复存储。
"""
import hashlib
import os
import re
import secrets
import shutil
import time

_SAFE = re.compile(r"[^0-9A-Za-z._\u4e00-\u9fff-]+")
_MIN_VALID_TS = 315532800  # 1980-01-01，排除异常 0 或纪元初时间戳


def safe_name(text, fallback="item", limit=80):
    text = (text or "").strip()
    text = _SAFE.sub("_", text)
    text = text.strip("._")
    if not text:
        text = fallback
    return text[:limit]


def _normalize_stamp(stamp):
    now = int(time.time())
    try:
        ts = int(stamp or 0)
    except (TypeError, ValueError):
        return now
    if ts < _MIN_VALID_TS or ts > now + 86400 * 2:
        return now
    return ts


class BlobStore(object):
    def __init__(self, root, fallback_roots=None, shared_mode=False):
        self.root = os.path.abspath(root)
        self.shared_mode = bool(shared_mode)
        self.fallback_roots = [
            os.path.abspath(p)
            for p in (fallback_roots or [])
            if p and os.path.realpath(p) != os.path.realpath(self.root)
        ]
        os.makedirs(self.root, exist_ok=True)

    def ensure(self):
        os.makedirs(self.root, exist_ok=True)

    def _safe_under(self, base, relpath):
        if not relpath:
            return None
        candidate = os.path.normpath(os.path.join(base, relpath))
        norm_base = os.path.normpath(base)
        if candidate != norm_base and not candidate.startswith(norm_base + os.sep):
            raise ValueError("非法的邮件存储路径")
        return candidate

    def abspath(self, relpath):
        return self._safe_under(self.root, relpath)

    def resolve_existing(self, relpath):
        primary = self.abspath(relpath)
        if primary and os.path.isfile(primary):
            return primary
        for fb in self.fallback_roots:
            try:
                cand = self._safe_under(fb, relpath)
            except ValueError:
                continue
            if cand and os.path.isfile(cand):
                return cand
        return primary

    def _folder_dir(self, account_id, folder_kind, folder_id, stamp):
        rel = os.path.join(
            "acc-%d" % int(account_id),
            "%s-%d" % (safe_name(folder_kind, "custom", 24), int(folder_id)),
            time.strftime("%Y-%m", time.localtime(stamp)),
        )
        absolute = os.path.join(self.root, rel)
        os.makedirs(absolute, exist_ok=True)
        if not self.shared_mode:
            try:
                os.chmod(absolute, 0o700)
            except OSError:
                pass
        return rel

    def save_eml(self, account_id, folder_kind, folder_id, key, raw, stamp=None, prefix=None):
        stamp = _normalize_stamp(stamp)
        rel_dir = self._folder_dir(account_id, folder_kind, folder_id, stamp)
        seed = key if key else ("%s:%d:%s" % (stamp, len(raw or b""), hashlib.sha1(raw or b"").hexdigest()[:16]))
        digest = hashlib.sha1(str(seed).encode("utf-8", "ignore")).hexdigest()[:12]
        base_stem = "%s-%s-%s" % (time.strftime("%Y%m%d%H%M%S", time.localtime(stamp)), prefix or "m", digest)
        rel = os.path.join(rel_dir, base_stem + ".eml")
        absolute = os.path.join(self.root, rel)

        # 防止同秒哈希碰撞静默覆盖另一封不同内容的邮件
        suffix_idx = 1
        while os.path.isfile(absolute):
            try:
                if os.path.getsize(absolute) == len(raw):
                    with open(absolute, "rb") as existing_fh:
                        if existing_fh.read() == raw:
                            return rel
            except OSError:
                pass
            suffix_idx += 1
            rel = os.path.join(rel_dir, "%s-%d.eml" % (base_stem, suffix_idx))
            absolute = os.path.join(self.root, rel)

        tmp = "%s.%d.%s.part" % (absolute, os.getpid(), secrets.token_hex(4))
        try:
            with open(tmp, "wb") as fh:
                fh.write(raw)
            if not self.shared_mode:
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
            os.replace(tmp, absolute)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        return rel

    def read(self, relpath):
        path = self.resolve_existing(relpath)
        if not path or not os.path.isfile(path):
            return None
        with open(path, "rb") as fh:
            return fh.read()

    def remove(self, relpath):
        removed = False
        for base in [self.root] + self.fallback_roots:
            try:
                path = self._safe_under(base, relpath)
            except ValueError:
                continue
            if path and os.path.isfile(path):
                try:
                    os.remove(path)
                    removed = True
                except OSError:
                    pass
        return removed

    def remove_account(self, account_id):
        rel = "acc-%d" % int(account_id)
        for base in [self.root] + self.fallback_roots:
            try:
                path = self._safe_under(base, rel)
            except ValueError:
                continue
            if not path or not os.path.isdir(path):
                continue
            for current, dirs, files in os.walk(path, topdown=False):
                for name in files:
                    try:
                        os.remove(os.path.join(current, name))
                    except OSError:
                        pass
                for name in dirs:
                    try:
                        os.rmdir(os.path.join(current, name))
                    except OSError:
                        pass
            try:
                os.rmdir(path)
            except OSError:
                pass

    def migrate_from(self, legacy_root):
        """将旧版私有目录中的 .eml 原文平滑迁移至当前归档目录，保持相对路径不变。"""
        if not legacy_root or not os.path.isdir(legacy_root):
            return 0
        if os.path.realpath(legacy_root) == os.path.realpath(self.root):
            return 0
        moved = 0
        for current, dirs, files in os.walk(legacy_root, topdown=False):
            rel_dir = os.path.relpath(current, legacy_root)
            if rel_dir == ".":
                rel_dir = ""
            # 仅迁移 acc-* 邮件归档或顶层 .eml，跳过临时目录
            first_part = rel_dir.split(os.sep)[0] if rel_dir else ""
            if first_part.startswith(".") or first_part in ("attachments", "tmp"):
                continue
            for name in files:
                if name.endswith(".part") or not name.endswith(".eml"):
                    continue
                src = os.path.join(current, name)
                rel_file = os.path.join(rel_dir, name) if rel_dir else name
                dst = self.abspath(rel_file)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if not os.path.exists(dst):
                    shutil.copy2(src, dst)
                    moved += 1
                try:
                    os.remove(src)
                except OSError:
                    pass
            if current != legacy_root:
                try:
                    os.rmdir(current)
                except OSError:
                    pass
        return moved
