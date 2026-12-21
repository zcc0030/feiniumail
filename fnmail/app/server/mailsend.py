# -*- coding: utf-8 -*-
"""邮件发送：SMTP 发信、保存已发送副本、草稿保存。

发信成功后始终把完整原文归档到本地「已发送」文件夹（.eml），
若账号使用 IMAP 且开启了「同步已发送到服务器」，再通过 IMAP APPEND 追加一份。
"""
import base64
import smtplib
import time
from email import encoders, policy
from email.header import Header
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid

import google_office
import mailfetch
import mailparser
import repo

SOCKET_TIMEOUT = 45
# 附件总大小上限（按解码后的真实字节数计算）。
# 修改此处时需同步调整 main.py 的 MAX_BODY：请求体是 base64 编码，约为 4/3 倍。
MAX_TOTAL_ATTACHMENT = 100 * 1024 * 1024
SMTP_COMPAT_POLICY = policy.compat32.clone(linesep="\r\n")


class SendError(Exception):
    pass


# --------------------------------------------------------------------------- 工具


def _is_ascii(text):
    try:
        (text or "").encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def _clean_hdr(value):
    return (value or "").replace("\r", " ").replace("\n", " ").strip()


def _header(value):
    value = _clean_hdr(value)
    return value if _is_ascii(value) else Header(value, "utf-8")


def _addr_list(value):
    """把前端传来的收件人整理成 [(显示名, 地址)]。"""
    items = value if isinstance(value, (list, tuple)) else ([value] if value else [])
    pairs = []
    for item in items:
        if isinstance(item, dict):
            name = _clean_hdr(item.get("name") or "")
            addr = _clean_hdr(item.get("addr") or item.get("email") or "")
            if name or addr:
                pairs.append((name, addr))
            continue
        text = str(item or "").strip()
        if not text:
            continue
        for parsed in mailparser.parse_addresses(text):
            pairs.append((_clean_hdr(parsed.get("name") or ""), _clean_hdr(parsed.get("addr") or "")))

    result = []
    seen = set()
    for name, addr in pairs:
        if not addr and "<" in name and ">" in name:
            for parsed in mailparser.parse_addresses(name):
                name, addr = _clean_hdr(parsed.get("name") or ""), _clean_hdr(parsed.get("addr") or "")
                break
        addr = (addr or "").strip()
        if not addr and not name:
            continue
        key = addr.lower()
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        result.append((name, addr))
    return result


def _collect_attachments(ctx, payload):
    result = []
    total = 0
    ref_raw_cache = {}
    for item in payload.get("attachments") or []:
        if not isinstance(item, dict):
            continue
        name = _clean_hdr(item.get("filename") or item.get("name") or "") or "attachment"
        ctype = _clean_hdr(item.get("content_type") or "application/octet-stream") or "application/octet-stream"
        raw = None

        # 转发或继续编辑草稿时允许直接按本地归档引用读取，避免浏览器下载再上传 100MB 附件
        ref_mid = item.get("ref_message_id")
        ref_idx = item.get("part_index")
        if ref_mid is not None and ref_idx is not None and item.get("data") is None and item.get("content") is None:
            if ctx is None:
                raise SendError(u"无法读取引用的原邮件附件")
            ref_mid_int = int(ref_mid)
            if ref_mid_int not in ref_raw_cache:
                ref_row = repo.get_message(ctx, ref_mid_int)
                if ref_row is None:
                    raise SendError(u"引用的原邮件已被删除，无法读取附件「%s」" % name)
                ref_raw_cache[ref_mid_int] = ctx.blobs.read(ref_row.get("eml_path"))
            eml_bytes = ref_raw_cache[ref_mid_int]
            if not eml_bytes:
                raise SendError(u"引用的原邮件原文缺失，无法读取附件「%s」" % name)
            part = mailparser.part_payload_safe(eml_bytes, int(ref_idx))
            if part is None:
                raise SendError(u"未找到原邮件中的附件部件「%s」" % name)
            raw = part["data"] or b""
            if not item.get("filename") and part.get("filename"):
                name = _clean_hdr(part["filename"]) or name
            if not item.get("content_type") and part.get("content_type"):
                ctype = _clean_hdr(part["content_type"]) or ctype
        elif item.get("staged_id") and item.get("data") is None and item.get("content") is None:
            if ctx is None:
                raise SendError(u"无法读取暂存的编辑附件")
            try:
                raw, staged_meta = google_office.resolve_staged_attachment(ctx, item.get("staged_id"))
            except google_office.GoogleOfficeError as exc:
                raise SendError(exc.message)
            if not item.get("filename") and staged_meta.get("filename"):
                name = _clean_hdr(staged_meta["filename"]) or name
            if not item.get("content_type") and staged_meta.get("content_type"):
                ctype = _clean_hdr(staged_meta["content_type"]) or ctype
        else:
            data = item.get("data")
            if data is None:
                data = item.get("content") or ""
            if isinstance(data, str):
                text = data.strip()
                if text.startswith("data:") and "," in text:
                    text = text.split(",", 1)[1]
                try:
                    raw = base64.b64decode(text)
                except Exception:
                    raw = text.encode("utf-8", "replace")
            elif isinstance(data, (bytes, bytearray)):
                raw = bytes(data)
            else:
                raw = b""

        total += len(raw)
        if total > MAX_TOTAL_ATTACHMENT:
            raise SendError(u"附件总大小超过 %d MB，请改用其他方式传输大文件。" % (MAX_TOTAL_ATTACHMENT // 1024 // 1024))
        result.append({"filename": name, "content_type": ctype, "data": raw})
    return result


# --------------------------------------------------------------------------- 组装


def build_mime_message(account, payload, attachments=None, allow_empty_rcpt=False, include_bcc_header=False, ctx=None):
    """组装完整的 RFC822 邮件字节流。"""
    to_list = _addr_list(payload.get("to"))
    cc_list = _addr_list(payload.get("cc"))
    bcc_list = _addr_list(payload.get("bcc"))
    if not allow_empty_rcpt and not (to_list or cc_list or bcc_list):
        raise SendError(u"请至少填写一个收件人（或抄送 / 密送）")

    from_addr = _clean_hdr(payload.get("from_addr") or account.get("email") or account.get("out_user") or "")
    if not from_addr or "@" not in from_addr:
        raise SendError(u"发件人地址无效，请在账号设置中填写正确的邮箱地址")
    from_name = _clean_hdr(payload.get("from_name") or account.get("display_name") or account.get("name") or "")

    subject = _clean_hdr(payload.get("subject") or "")
    text = payload.get("text") or ""
    html = payload.get("html") or ""
    attachments = attachments if attachments is not None else _collect_attachments(ctx, payload)

    body_parts = []
    if text:
        body_parts.append(MIMEText(text, "plain", "utf-8"))
    if html:
        body_parts.append(MIMEText(html, "html", "utf-8"))
    if not body_parts:
        body_parts.append(MIMEText("", "plain", "utf-8"))

    if attachments:
        root = MIMEMultipart("mixed")
        if len(body_parts) == 1:
            root.attach(body_parts[0])
        else:
            alternative = MIMEMultipart("alternative")
            for part in body_parts:
                alternative.attach(part)
            root.attach(alternative)
        for item in attachments:
            ctype = item["content_type"] or "application/octet-stream"
            maintype, _, subtype = ctype.partition("/")
            part = MIMEBase(maintype or "application", subtype or "octet-stream")
            part.set_payload(item["data"])
            encoders.encode_base64(part)
            filename = item["filename"]
            if _is_ascii(filename):
                part.add_header("Content-Disposition", "attachment", filename=filename)
            else:
                part.add_header(
                    "Content-Disposition", "attachment", filename=("utf-8", "", filename)
                )
            root.attach(part)
    elif len(body_parts) == 1:
        root = body_parts[0]
    else:
        root = MIMEMultipart("alternative")
        for part in body_parts:
            root.attach(part)

    root["From"] = formataddr((from_name, from_addr)) if from_name else from_addr
    if to_list:
        root["To"] = ", ".join(formataddr(pair) for pair in to_list)
    if cc_list:
        root["Cc"] = ", ".join(formataddr(pair) for pair in cc_list)
    if include_bcc_header and bcc_list:
        root["Bcc"] = ", ".join(formataddr(pair) for pair in bcc_list)
    root["Subject"] = _header(subject)
    root["Date"] = formatdate(localtime=True)
    domain = from_addr.rsplit("@", 1)[-1] if "@" in from_addr else None
    root["Message-ID"] = make_msgid(domain=domain)
    in_reply_to = _clean_hdr(payload.get("in_reply_to") or "")
    if in_reply_to:
        root["In-Reply-To"] = in_reply_to
    references = _clean_hdr(payload.get("references") or "")
    if references:
        root["References"] = references
    root["X-Mailer"] = "FeiniuMail"

    raw = root.as_bytes(policy=SMTP_COMPAT_POLICY)
    return raw, {
        "from": from_addr,
        "from_name": from_name,
        "to": to_list,
        "cc": cc_list,
        "bcc": bcc_list,
    }


# --------------------------------------------------------------------------- 连接


def _resolve_test_creds(ctx, form_payload):
    """解析测试发信时的凭据：表单中显式填写的为明文；未填时按账号 ID 从数据库严格解密回退。"""
    user = (form_payload.get("out_user") or form_payload.get("in_user") or form_payload.get("email") or "").strip()
    password = form_payload.get("out_password") or ""
    in_password = form_payload.get("in_password") or ""
    if form_payload.get("id"):
        stored = repo.get_account(ctx, form_payload.get("id"))
        if stored:
            try:
                stored_creds = repo.account_credentials(ctx, stored)
            except ValueError as exc:
                raise SendError(str(exc))
            if not user:
                user = stored_creds["out_user"] or stored_creds["user"]
            if not password:
                password = repo.decrypt_secret(ctx, stored.get("out_password"), strict=True)
            if not in_password:
                in_password = stored_creds["password"]
    use_in_auth = form_payload.get("out_use_in_auth")
    if use_in_auth is None or use_in_auth:
        if not password:
            password = in_password
    return {"user": user, "password": password}


def _resolve_stored_creds(ctx, account):
    """解析已保存账号的发信凭据（严格验证密文完整性，绝不将损坏密文当作明文发出）。"""
    try:
        stored = repo.account_credentials(ctx, account)
    except ValueError as exc:
        raise SendError(str(exc))
    return {"user": stored["out_user"] or stored["user"], "password": stored["out_password"]}


def _smtp_connect(row, creds):
    host = (row.get("out_host") or "").strip()
    port = int(row.get("out_port") or 465)
    security = (row.get("out_security") or "ssl").lower()
    if not host:
        raise SendError(u"未填写 SMTP 服务器地址")
    if not creds.get("user"):
        raise SendError(u"未填写发件账号")

    context = mailfetch._ssl_context(row.get("in_allow_insecure"))
    try:
        if security == "ssl":
            conn = smtplib.SMTP_SSL(host, port, timeout=SOCKET_TIMEOUT, context=context)
        else:
            conn = smtplib.SMTP(host, port, timeout=SOCKET_TIMEOUT)
            conn.ehlo()
            if security == "starttls":
                try:
                    conn.starttls(context=context)
                except smtplib.SMTPException as exc:
                    raise SendError(u"服务器不支持 STARTTLS，请改用 SSL 端口 465。（%s）" % exc)
                conn.ehlo()
    except SendError:
        raise
    except Exception as exc:
        raise SendError(mailfetch.friendly_error(exc))

    try:
        if creds.get("password"):
            conn.login(creds["user"], creds["password"])
        else:
            raise SendError(u"未填写发件密码 / 授权码")
    except SendError:
        try:
            conn.quit()
        except Exception:
            pass
        raise
    except smtplib.SMTPException as exc:
        try:
            conn.quit()
        except Exception:
            pass
        raise SendError(mailfetch.friendly_error(exc))
    return conn


def test_smtp(ctx, payload):
    row = dict(payload)
    creds = _resolve_test_creds(ctx, row)
    conn = _smtp_connect(row, creds)
    try:
        conn.noop()
        return u"连接成功：SMTP 服务器 %s:%s 登录正常" % (row.get("out_host"), row.get("out_port") or 465)
    except smtplib.SMTPException as exc:
        raise SendError(mailfetch.friendly_error(exc))
    finally:
        try:
            conn.quit()
        except Exception:
            pass


# --------------------------------------------------------------------------- 归档


def _folder_for(ctx, account_id, kind):
    folder = repo.find_folder(ctx, account_id, kind=kind)
    if folder is None:
        folder = repo.find_folder(ctx, account_id, name=u"收件箱")
    if folder is None:
        raise SendError(u"账号缺少 %s 文件夹，请重新保存账号配置" % kind)
    return folder


def _store_copy(ctx, account, raw, kind, is_read=1, is_draft=0, prefix="s", uid="", blob_key=None, stamp=None, bcc_override=None):
    folder = _folder_for(ctx, account["id"], kind)
    parsed = mailparser.parse_message(raw)
    message_id, _created = repo.store_message(
        ctx,
        account["id"],
        folder["id"],
        folder["kind"],
        uid,
        parsed,
        raw,
        is_read=is_read,
        is_draft=is_draft,
        blob_key=blob_key or ("%s:%s" % (kind, parsed.get("message_id") or time.time())),
        prefix=prefix,
        stamp=stamp,
        bcc_override=bcc_override,
    )
    return message_id, parsed


def _append_remote_sent(ctx, account, in_creds, raw):
    """把已发送副本通过 IMAP APPEND 追加到服务器（仅 IMAP 账号可用）。"""
    if (account.get("protocol") or "").lower() != "imap":
        return False, u"当前账号使用 POP3 收信，无法把已发送同步到服务器"
    folder = repo.find_folder(ctx, account["id"], kind="sent")
    remote = (folder or {}).get("remote_name") or ""
    if not remote:
        return False, u"未找到服务器上的「已发送」文件夹"
    conn = mailfetch._imap_connect(
        account, {"user": in_creds.get("user") or "", "password": in_creds.get("password") or ""}
    )
    try:
        typ, data = conn.append(mailfetch._mailbox_arg(remote), "(\\Seen)", None, raw)
        if typ != "OK":
            return False, u"服务器拒绝保存已发送副本：%s" % (data,)
        return True, u"已同步到服务器「已发送」"
    except Exception as exc:
        return False, mailfetch.friendly_error(exc)
    finally:
        try:
            conn.logout()
        except Exception:
            pass


# --------------------------------------------------------------------------- 对外接口


def send_mail(ctx, account_id, payload):
    account = repo.get_account(ctx, account_id)
    if account is None:
        raise SendError(u"发件账号不存在")

    attachments = _collect_attachments(ctx, payload)
    # 网络发送流从源头不写入 Bcc 头，彻底杜绝密送名单泄露，也无需再对整封字节流按行切分
    wire_raw, envelope = build_mime_message(
        account, payload, attachments, allow_empty_rcpt=False, include_bcc_header=False, ctx=ctx
    )
    try:
        full_creds = repo.account_credentials(ctx, account)
    except ValueError as exc:
        raise SendError(str(exc))
    smtp_creds = {"user": full_creds["out_user"] or full_creds["user"], "password": full_creds["out_password"]}

    recipients = [addr for _name, addr in (envelope["to"] + envelope["cc"] + envelope["bcc"]) if addr]
    if not recipients:
        raise SendError(u"收件人地址为空，请检查邮箱地址格式是否正确")

    conn = _smtp_connect(account, smtp_creds)
    try:
        raw_refused = conn.sendmail(envelope["from"], recipients, wire_raw) or {}
    except smtplib.SMTPException as exc:
        raise SendError(mailfetch.friendly_error(exc))
    finally:
        try:
            conn.quit()
        except Exception:
            pass

    refused = {}
    for rcpt, info in raw_refused.items():
        if isinstance(info, tuple) and len(info) >= 2:
            code, msg = info[0], info[1]
            msg_text = msg.decode("utf-8", "replace") if isinstance(msg, bytes) else str(msg)
            refused[rcpt] = "%s %s" % (code, msg_text)
        else:
            refused[rcpt] = str(info)

    bcc_meta = [{"name": n, "addr": a} for n, a in envelope["bcc"]] if envelope["bcc"] else []
    message_id, parsed = _store_copy(
        ctx, account, wire_raw, "sent", is_read=1, prefix="s", bcc_override=bcc_meta
    )

    server_synced = False
    server_message = ""
    if account.get("save_sent_to_server"):
        try:
            server_synced, server_message = _append_remote_sent(ctx, account, full_creds, wire_raw)
        except Exception as exc:
            server_message = mailfetch.friendly_error(exc)
        repo.add_log(
            ctx,
            "info" if server_synced else "warn",
            "smtp",
            u"已发送同步到服务器：%s" % (server_message or "未执行"),
        )

    repo.add_log(
        ctx,
        "warn" if refused else "info",
        "smtp",
        u"已发送邮件「%s」-> %s%s"
        % (
            parsed.get("subject") or u"(无主题)",
            ", ".join(recipients),
            (u"（部分拒收：%s）" % ", ".join(refused.keys())) if refused else "",
        ),
    )
    return {
        "ok": True,
        "message_id": message_id,
        "recipients": recipients,
        "refused": refused,
        "server_synced": server_synced,
        "server_message": server_message,
        "subject": parsed.get("subject") or payload.get("subject") or "",
    }


def save_draft(ctx, account_id, payload, draft_id=None):
    account = repo.get_account(ctx, account_id)
    if account is None:
        raise SendError(u"账号不存在")

    # 先从旧草稿提取任何按引用保留的附件，构建好新草稿原文后再物理清理旧草稿
    attachments = _collect_attachments(ctx, payload)
    raw, _envelope = build_mime_message(
        account, payload, attachments, allow_empty_rcpt=True, include_bcc_header=True, ctx=ctx
    )

    if draft_id:
        existing = repo.get_message(ctx, draft_id)
        if existing is not None and existing.get("is_draft"):
            repo.delete_message(ctx, existing["id"], purge=True)

    message_id, parsed = _store_copy(
        ctx, account, raw, "drafts", is_read=1, is_draft=1, prefix="d", blob_key="draft:%s" % time.time()
    )
    return {"ok": True, "message_id": message_id, "subject": parsed.get("subject") or ""}


def draft_to_payload(ctx, message_id):
    """把已保存的草稿还原成写信界面需要的结构（附件以本地引用形式返回）。"""
    row = repo.get_message(ctx, message_id)
    if row is None:
        raise SendError(u"草稿不存在")
    raw = ctx.blobs.read(row.get("eml_path"))
    parsed = mailparser.parse_message(raw or b"")
    return {
        "id": row["id"],
        "account_id": row["account_id"],
        "to": parsed.get("to_list") or [],
        "cc": parsed.get("cc_list") or [],
        "bcc": parsed.get("bcc_list") or [],
        "subject": parsed.get("subject") or "",
        "text": parsed.get("text") or "",
        "html": parsed.get("html") or "",
        "attachments": [
            {
                "ref_message_id": row["id"],
                "part_index": item.get("part_index"),
                "filename": item.get("filename"),
                "content_type": item.get("content_type"),
                "size": item.get("size"),
            }
            for item in (parsed.get("attachments") or [])
        ],
    }
