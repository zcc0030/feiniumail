# -*- coding: utf-8 -*-
"""口令哈希、凭据加解密与会话令牌。

设计说明：
- 登录口令使用 scrypt 派生后加盐存储，不可逆。
- 邮箱密码等敏感字段使用「HMAC-SHA256 计数器模式密钥流 + Encrypt-then-MAC」加密，
  主密钥随机生成并保存在应用私有数据库中（文件权限 600）。
- 会话令牌为 HMAC 签名的自包含令牌，服务重启后仍然有效，
  修改口令会递增 pv（口令版本）从而让所有旧令牌立即失效。
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time

SCRYPT_N = 1 << 14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SESSION_TTL = 7 * 24 * 3600


def b64e(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64d(text):
    text = text.strip()
    text += "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text.encode("ascii"))


def hash_password(password):
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_DKLEN
    )
    return "scrypt$%d$%s$%s" % (SCRYPT_N, b64e(salt), b64e(dk))


def verify_password(password, encoded):
    if not encoded:
        return False
    try:
        algo, n, salt, dk = encoded.split("$")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(
            password.encode("utf-8"),
            salt=b64d(salt),
            n=int(n),
            r=SCRYPT_R,
            p=SCRYPT_P,
            dklen=SCRYPT_DKLEN,
        )
        return hmac.compare_digest(calc, b64d(dk))
    except Exception:
        return False


def new_secret():
    return secrets.token_bytes(32)


def _keystream(key, nonce, length):
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(out[:length])


def encrypt_str(key, plaintext):
    if not plaintext:
        return ""
    data = plaintext.encode("utf-8")
    nonce = secrets.token_bytes(16)
    stream = _keystream(key, nonce, len(data))
    cipher = bytes(a ^ b for a, b in zip(data, stream))
    tag = hmac.new(key, b"fnmail-tag" + nonce + cipher, hashlib.sha256).digest()[:16]
    return "v1$" + b64e(nonce + cipher + tag)


def decrypt_str(key, blob):
    if not blob:
        return ""
    if not blob.startswith("v1$"):
        raise ValueError("凭据解密失败：未知的密文格式，请重新填写邮箱密码。")
    try:
        raw = b64d(blob[3:])
    except Exception:
        raise ValueError("凭据解密失败：密文编码已损坏，请重新填写邮箱密码。")
    if len(raw) < 32:
        raise ValueError("凭据解密失败：密文已截断，请重新填写邮箱密码。")
    nonce, rest = raw[:16], raw[16:]
    cipher, tag = rest[:-16], rest[-16:]
    expect = hmac.new(key, b"fnmail-tag" + nonce + cipher, hashlib.sha256).digest()[:16]
    if not hmac.compare_digest(tag, expect):
        raise ValueError("凭据解密失败：数据损坏或主密钥已变更，请重新填写邮箱密码。")
    stream = _keystream(key, nonce, len(cipher))
    return bytes(a ^ b for a, b in zip(cipher, stream)).decode("utf-8")


def issue_session(key, password_version, ttl=SESSION_TTL, now=None):
    now = int(now if now is not None else time.time())
    payload = {"pv": int(password_version), "iat": now, "exp": now + int(ttl), "n": secrets.token_hex(8)}
    body = b64e(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(key, b"fnmail-session:" + body.encode("ascii"), hashlib.sha256).digest()
    return body + "." + b64e(sig)


def verify_session(key, token, password_version, now=None):
    if not token or "." not in token:
        return None
    body, _, sig = token.partition(".")
    expect = hmac.new(key, b"fnmail-session:" + body.encode("ascii"), hashlib.sha256).digest()
    try:
        if not hmac.compare_digest(b64d(sig), expect):
            return None
        payload = json.loads(b64d(body).decode("utf-8"))
    except Exception:
        return None
    now = int(now if now is not None else time.time())
    if int(payload.get("exp", 0)) < now:
        return None
    if int(payload.get("pv", -1)) != int(password_version):
        return None
    return payload


MEDIA_TICKET_TTL = 4 * 3600


def issue_media_ticket(key, password_version, message_id, ttl=MEDIA_TICKET_TTL, now=None):
    """签发仅限单封邮件只读资源（正文、内嵌图、附件、原文）使用的短效签名票据。"""
    now = int(now if now is not None else time.time())
    payload = {
        "pv": int(password_version),
        "mid": int(message_id),
        "exp": now + int(ttl),
        "s": "media",
    }
    body = b64e(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(key, b"fnmail-media:" + body.encode("ascii"), hashlib.sha256).digest()[:16]
    return body + "." + b64e(sig)


def verify_media_ticket(key, ticket, password_version, message_id, now=None):
    if not ticket or "." not in ticket:
        return None
    body, _, sig = ticket.partition(".")
    expect = hmac.new(key, b"fnmail-media:" + body.encode("ascii"), hashlib.sha256).digest()[:16]
    try:
        if not hmac.compare_digest(b64d(sig), expect):
            return None
        payload = json.loads(b64d(body).decode("utf-8"))
    except Exception:
        return None
    now = int(now if now is not None else time.time())
    if payload.get("s") != "media":
        return None
    if int(payload.get("exp", 0)) < now:
        return None
    if int(payload.get("pv", -1)) != int(password_version):
        return None
    if int(payload.get("mid", -1)) != int(message_id):
        return None
    return payload


ACTION_TICKET_TTL = 3600


def issue_action_ticket(key, password_version, purpose, target="", ttl=ACTION_TICKET_TTL, now=None):
    """签发带用途与目标绑定的短效签名票据（如 OAuth state 或原生文件下载链接鉴权）。"""
    now = int(now if now is not None else time.time())
    payload = {
        "pv": int(password_version),
        "s": str(purpose),
        "t": str(target),
        "exp": now + int(ttl),
        "n": secrets.token_hex(6),
    }
    body = b64e(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(key, b"fnmail-action:" + body.encode("ascii"), hashlib.sha256).digest()[:16]
    return body + "." + b64e(sig)


def verify_action_ticket(key, ticket, password_version, purpose, target=None, now=None):
    if not ticket or "." not in ticket:
        return None
    body, _, sig = ticket.partition(".")
    expect = hmac.new(key, b"fnmail-action:" + body.encode("ascii"), hashlib.sha256).digest()[:16]
    try:
        if not hmac.compare_digest(b64d(sig), expect):
            return None
        payload = json.loads(b64d(body).decode("utf-8"))
    except Exception:
        return None
    now = int(now if now is not None else time.time())
    if payload.get("s") != str(purpose):
        return None
    if int(payload.get("exp", 0)) < now:
        return None
    if int(payload.get("pv", -1)) != int(password_version):
        return None
    if target is not None and str(payload.get("t", "")) != str(target):
        return None
    return payload


class LoginRateLimiter(object):
    """滑动窗口防暴力破解限流器：按客户端 IP 统计口令验证失败次数。"""

    def __init__(self, max_failures=8, window_sec=300, lockout_sec=300):
        import threading

        self.max_failures = int(max_failures)
        self.window_sec = int(window_sec)
        self.lockout_sec = int(lockout_sec)
        self._lock = threading.Lock()
        self._records = {}

    def check(self, key, now=None):
        """返回剩余锁定秒数；0 表示允许尝试。"""
        now = float(now if now is not None else time.time())
        key = str(key or "unknown")
        with self._lock:
            entry = self._records.get(key)
            if not entry:
                return 0
            locked_until = entry.get("locked_until", 0.0)
            if locked_until > now:
                return max(1, int(round(locked_until - now)))
            if locked_until and locked_until <= now:
                self._records.pop(key, None)
            return 0

    def record_failure(self, key, now=None):
        now = float(now if now is not None else time.time())
        key = str(key or "unknown")
        with self._lock:
            if len(self._records) > 2048:
                cutoff = now - max(self.window_sec, self.lockout_sec)
                stale = [k for k, v in self._records.items() if v.get("last", 0) < cutoff]
                for k in stale:
                    self._records.pop(k, None)
            entry = self._records.get(key)
            if not entry:
                entry = {"fails": [], "locked_until": 0.0, "last": now}
                self._records[key] = entry
            cutoff = now - self.window_sec
            entry["fails"] = [t for t in entry["fails"] if t >= cutoff]
            entry["fails"].append(now)
            entry["last"] = now
            if len(entry["fails"]) >= self.max_failures:
                entry["locked_until"] = now + self.lockout_sec
                entry["fails"] = []
                return self.lockout_sec
            return 0

    def reset(self, key):
        key = str(key or "unknown")
        with self._lock:
            self._records.pop(key, None)


def secure_write(path, data, mode=0o600):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(data)
    try:
        os.chmod(tmp, mode)
    except OSError:
        pass
    os.replace(tmp, path)
