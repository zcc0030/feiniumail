# -*- coding: utf-8 -*-
"""FeiniuMail 核心模块与 HTTP API 端到端自动化测试套件（零第三方依赖，基于标准库 unittest）。"""
import base64
import gzip
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from email.mime.application import MIMEApplication
from email.mime.image import MIMEImage
from email.mime.message import MIMEMessage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SERVER_DIR = os.path.join(REPO_ROOT, "fnmail", "app", "server")
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import blobstore  # noqa: E402
import htmlsanitize  # noqa: E402
import mailparser  # noqa: E402
import mailsend  # noqa: E402
import main as server_main  # noqa: E402
import repo  # noqa: E402
import security  # noqa: E402


def make_test_context(base_dir, mailbox_dir=""):
    data_dir = os.path.join(base_dir, "data")
    etc_dir = os.path.join(base_dir, "etc")
    app_dir = os.path.join(REPO_ROOT, "fnmail", "app")
    log_file = os.path.join(base_dir, "fnmail.log")
    os.makedirs(data_dir, exist_ok=True)
    os.makedirs(etc_dir, exist_ok=True)
    argv = [
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--data-dir",
        data_dir,
        "--etc-dir",
        etc_dir,
        "--app-dir",
        app_dir,
        "--log-file",
        log_file,
    ]
    if mailbox_dir:
        argv.extend(["--mailbox-dir", mailbox_dir])
    args = server_main.parse_args(argv)
    return server_main.AppContext(args)


class TestSecurity(unittest.TestCase):
    def test_password_hash_and_verify(self):
        encoded = security.hash_password("CorrectHorse#2026")
        self.assertTrue(encoded.startswith("scrypt$"))
        self.assertTrue(security.verify_password("CorrectHorse#2026", encoded))
        self.assertFalse(security.verify_password("WrongPassword", encoded))
        self.assertFalse(security.verify_password("CorrectHorse#2026", ""))

    def test_encrypt_decrypt_strict_integrity(self):
        key = security.new_secret()
        cipher = security.encrypt_str(key, "授权码-Abc123!@#")
        self.assertTrue(cipher.startswith("v1$"))
        self.assertEqual(security.decrypt_str(key, cipher), "授权码-Abc123!@#")

        # 篡改密文尾部鉴权标签时必须抛出异常，绝不能静默返回损坏数据或原密文
        tampered = cipher[:-2] + ("A" if cipher[-2] != "A" else "B") + cipher[-1]
        with self.assertRaises(ValueError):
            security.decrypt_str(key, tampered)

    def test_session_and_scoped_media_ticket(self):
        key = security.new_secret()
        tok = security.issue_session(key, password_version=2, ttl=3600, now=1000)
        self.assertIsNotNone(security.verify_session(key, tok, password_version=2, now=1500))
        self.assertIsNone(security.verify_session(key, tok, password_version=3, now=1500))
        self.assertIsNone(security.verify_session(key, tok, password_version=2, now=5000))

        mt = security.issue_media_ticket(key, password_version=2, message_id=42, ttl=600, now=1000)
        self.assertIsNotNone(security.verify_media_ticket(key, mt, password_version=2, message_id=42, now=1200))
        # 跨邮件访问、改密后或过期后均须拒绝
        self.assertIsNone(security.verify_media_ticket(key, mt, password_version=2, message_id=43, now=1200))
        self.assertIsNone(security.verify_media_ticket(key, mt, password_version=3, message_id=42, now=1200))
        self.assertIsNone(security.verify_media_ticket(key, mt, password_version=2, message_id=42, now=2000))
        # 媒体票据绝不能通过常规会话校验
        self.assertIsNone(security.verify_session(key, mt, password_version=2, now=1200))

    def test_login_rate_limiter(self):
        limiter = security.LoginRateLimiter(max_failures=3, window_sec=60, lockout_sec=120)
        self.assertEqual(limiter.check("10.0.0.8", now=100), 0)
        self.assertEqual(limiter.record_failure("10.0.0.8", now=101), 0)
        self.assertEqual(limiter.record_failure("10.0.0.8", now=102), 0)
        self.assertEqual(limiter.check("10.0.0.8", now=103), 0)
        wait_sec = limiter.record_failure("10.0.0.8", now=104)
        self.assertEqual(wait_sec, 120)
        self.assertGreater(limiter.check("10.0.0.8", now=150), 0)
        self.assertEqual(limiter.check("10.0.0.9", now=150), 0)
        self.assertEqual(limiter.check("10.0.0.8", now=230), 0)
        limiter.record_failure("10.0.0.8", now=231)
        limiter.reset("10.0.0.8")
        self.assertEqual(limiter.check("10.0.0.8", now=232), 0)


class TestMailParserAndSanitizer(unittest.TestCase):
    def test_nested_rfc822_preserved_as_eml_attachment(self):
        inner = MIMEMultipart("mixed")
        inner["From"] = "inner@example.com"
        inner["To"] = "dest@example.com"
        inner["Subject"] = "内部原始邮件主题"
        inner.attach(MIMEText("这是嵌套邮件内部的正文，不应混入外层正文", "plain", "utf-8"))
        inner_att = MIMEApplication(b"PDF-DATA", _subtype="pdf")
        inner_att.add_header("Content-Disposition", "attachment", filename="inner.pdf")
        inner.attach(inner_att)

        outer = MIMEMultipart("mixed")
        outer["From"] = "outer@example.com"
        outer["To"] = "me@example.com"
        outer["Subject"] = "转发：请查收原邮件"
        outer["Date"] = "Thu, 01 Jan 2026 00:00:00 -0000"
        outer.attach(MIMEText("外层正文说明", "plain", "utf-8"))
        outer.attach(MIMEMessage(inner))
        raw = outer.as_bytes()

        parsed = mailparser.parse_message(raw)
        # -0000 必须按 UTC 解析为 2026-01-01T00:00:00Z = 1767225600
        self.assertEqual(parsed["date_ts"], 1767225600)
        self.assertEqual(parsed["text"], "外层正文说明")
        self.assertNotIn("内部的正文", parsed["text"])
        self.assertEqual(len(parsed["attachments"]), 1)
        att = parsed["attachments"][0]
        self.assertEqual(att["content_type"], "message/rfc822")
        self.assertTrue(att["filename"].endswith(".eml"))

        extracted = mailparser.part_payload_safe(raw, att["part_index"])
        self.assertIsNotNone(extracted)
        self.assertIn(b"inner@example.com", extracted["data"])
        inner_parsed = mailparser.parse_message(extracted["data"])
        self.assertEqual(inner_parsed["subject"], "内部原始邮件主题")

    def test_sanitizer_blocks_xss_and_css_escaped_tracking(self):
        dirty = (
            '<style>body { background: \\75\\72\\6c("https://track.example/bg.png"); }</style>'
            '<div onclick="alert(1)" style="position:fixed;top:0;background-image:u\\0072l(https://track.example/div.gif)">'
            '<script>window.pwn=1</script>'
            '<a href="javascript:alert(2)">bad</a>'
            '<a href="https://safe.example">good</a>'
            '<img src="https://track.example/pixel.png">'
            "</div>"
        )
        frag, remote = htmlsanitize.sanitize_mail_html(dirty, allow_images=False)
        self.assertNotIn("<script", frag.lower())
        self.assertNotIn("onclick", frag.lower())
        self.assertNotIn("javascript:", frag.lower())
        self.assertNotIn("track.example/bg.png", frag.lower())
        self.assertNotIn("track.example/div.gif", frag.lower())
        self.assertNotIn('src="https://track.example/pixel.png"', frag.lower())
        self.assertIn('data-fnmail-remote="https://track.example/pixel.png"', frag)
        self.assertEqual(len(remote), 1)

        quote_frag, _ = htmlsanitize.sanitize_mail_html(dirty, allow_images=False, for_quote=True)
        self.assertNotIn("<style", quote_frag.lower())
        self.assertNotIn("position:fixed", quote_frag.replace(" ", "").lower())
        self.assertIn("good", quote_frag)


class TestBlobStoreAndRepo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fnmail_test_")
        self.shared_box = os.path.join(self.tmp, "shared_mailbox")
        os.makedirs(self.shared_box, exist_ok=True)
        self.ctx = make_test_context(self.tmp, mailbox_dir=self.shared_box)

    def tearDown(self):
        try:
            self.ctx.db.close()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_blobstore_date_dir_collision_and_legacy_migration(self):
        # 2025-05-15 12:00:00 UTC -> 1747310400
        ts = 1747310400
        rel1 = self.ctx.blobs.save_eml(1, "inbox", 10, "same-uid-key", b"First Raw Email", stamp=ts, prefix="m")
        rel2 = self.ctx.blobs.save_eml(1, "inbox", 10, "same-uid-key", b"Second Distinct Email", stamp=ts, prefix="m")
        rel1_dup = self.ctx.blobs.save_eml(1, "inbox", 10, "same-uid-key", b"First Raw Email", stamp=ts, prefix="m")

        self.assertIn("/2025-05/", rel1.replace("\\", "/"))
        self.assertEqual(rel1, rel1_dup)
        self.assertNotEqual(rel1, rel2)
        self.assertEqual(self.ctx.blobs.read(rel1), b"First Raw Email")
        self.assertEqual(self.ctx.blobs.read(rel2), b"Second Distinct Email")

        # 模拟旧版 $PKGVAR/mailbox 迁移到共享归档目录
        legacy_dir = os.path.join(self.ctx.data_dir, "mailbox")
        legacy_store = blobstore.BlobStore(legacy_dir)
        legacy_rel = legacy_store.save_eml(2, "inbox", 20, "legacy-1", b"Legacy Mail Content", stamp=ts)
        moved = self.ctx.blobs.migrate_from(legacy_dir)
        self.assertEqual(moved, 1)
        self.assertTrue(os.path.isfile(os.path.join(self.shared_box, legacy_rel)))
        self.assertEqual(self.ctx.blobs.read(legacy_rel), b"Legacy Mail Content")

    def test_transactions_tombstones_trash_uidvalidity_and_search(self):
        acc_id = repo.create_account(
            self.ctx,
            {
                "name": "测试邮箱",
                "email": "user@example.com",
                "protocol": "imap",
                "in_host": "imap.example.com",
                "in_port": 993,
                "in_password": "secret-password",
                "out_host": "smtp.example.com",
                "out_port": 465,
            },
        )

        # 验证事务回滚
        with self.assertRaises(RuntimeError):
            with self.ctx.db.transaction():
                repo.create_contact(self.ctx, {"name": "回滚联系人", "email": "rollback@example.com"})
                raise RuntimeError("boom")
        self.assertEqual(len(repo.list_contacts(self.ctx, query="rollback@example.com")), 0)

        # 验证损坏密文严格报错而非回退成 v1$ 明文
        self.ctx.db.execute("UPDATE accounts SET out_password = ? WHERE id = ?", ("v1$corrupted_tag_data_here_1234567890", acc_id))
        corrupted_acc = repo.get_account(self.ctx, acc_id)
        with self.assertRaises(ValueError):
            repo.decrypt_secret(self.ctx, corrupted_acc["out_password"], strict=True)
        repo.update_account(self.ctx, acc_id, {"out_password": "valid-smtp-password"})

        # 验证远端同名自定义文件夹与系统收件箱不冲突
        inbox = repo.find_folder(self.ctx, acc_id, kind="inbox")
        custom_dup = repo.ensure_remote_custom_folder(self.ctx, acc_id, "收件箱", "Custom/收件箱")
        self.assertNotEqual(inbox["id"], custom_dup["id"])
        self.assertEqual(repo.find_folder_by_remote(self.ctx, acc_id, "Custom/收件箱")["id"], custom_dup["id"])

        # 存入一封带长正文、抄送人和附件的邮件，验证全文/抄送/附件名检索
        long_body = ("普通前缀内容 " * 60) + "深层关键字_OMEGA_9921"
        msg = MIMEMultipart("mixed")
        msg["From"] = "Alice <alice@example.com>"
        msg["To"] = "user@example.com"
        msg["Cc"] = "Carol <carol_cc@example.org>"
        msg["Subject"] = "项目周报"
        msg["Message-ID"] = "<msg-100@example.com>"
        msg.attach(MIMEText(long_body, "plain", "utf-8"))
        att = MIMEApplication(b"XLSX-BYTES", _subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        att.add_header("Content-Disposition", "attachment", filename=("utf-8", "", "2026年度预算表.xlsx"))
        msg.attach(att)
        raw = msg.as_bytes()
        parsed = mailparser.parse_message(raw)

        fkey = repo.remote_folder_key("imap", inbox)
        repo.update_folder_uid_validity(self.ctx, acc_id, inbox["id"], fkey, "6001")
        mid, created = repo.store_message(
            self.ctx, acc_id, inbox["id"], "inbox", "100", parsed, raw, is_read=0
        )
        self.assertTrue(created)
        repo.record_synced_uid(self.ctx, acc_id, fkey, "100", "6001")

        self.assertEqual(repo.list_messages(self.ctx, account_id=acc_id, query="OMEGA_9921")["total"], 1)
        self.assertEqual(repo.list_messages(self.ctx, account_id=acc_id, query="carol_cc@example.org")["total"], 1)
        self.assertEqual(repo.list_messages(self.ctx, account_id=acc_id, query="2026年度预算表")["total"], 1)

        # 普通删除 -> 移入「已删除」回收站，原文件夹墓碑仍保留（防止同步重收）
        repo.delete_message(self.ctx, mid, purge=False)
        moved_row = repo.get_message(self.ctx, mid)
        trash = repo.find_folder(self.ctx, acc_id, kind="trash")
        self.assertEqual(moved_row["folder_id"], trash["id"])
        self.assertEqual(moved_row["uid"], "")
        self.assertIn("100", repo.message_uid_index(self.ctx, acc_id, inbox["id"], folder_key=fkey))

        # 在回收站彻底删除 -> 物理移除，但远端墓碑依然保留
        eml_path = moved_row["eml_path"]
        repo.delete_message(self.ctx, mid, purge=True)
        self.assertIsNone(repo.get_message(self.ctx, mid))
        self.assertIsNone(self.ctx.blobs.read(eml_path))
        self.assertIn("100", repo.message_uid_index(self.ctx, acc_id, inbox["id"], folder_key=fkey))

        # 当 IMAP UIDVALIDITY 改变时，旧 UID 墓碑必须自动清空以允许重新同步新序列
        changed = repo.update_folder_uid_validity(self.ctx, acc_id, inbox["id"], fkey, "6002")
        self.assertTrue(changed)
        self.assertEqual(len(repo.message_uid_index(self.ctx, acc_id, inbox["id"], folder_key=fkey)), 0)

        # 验证通讯录分组返回真实非 0 ID，支持重命名与删除
        gid = repo.create_group(self.ctx, "核心客户")
        repo.create_contact(self.ctx, {"name": "王经理", "email": "wang@client.com", "groups": ["核心客户"]})
        groups = repo.list_groups(self.ctx)
        target_grp = [g for g in groups if g["name"] == "核心客户"][0]
        self.assertEqual(target_grp["id"], gid)
        self.assertGreater(target_grp["id"], 0)
        self.assertTrue(repo.rename_group(self.ctx, target_grp["id"], "战略客户"))
        self.assertIn("战略客户", repo.list_contacts(self.ctx, query="wang@client.com")[0]["groups"])


class TestMailSendAndDrafts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fnmail_send_")
        self.ctx = make_test_context(self.tmp)
        self.acc_id = repo.create_account(
            self.ctx,
            {
                "name": "发信测试",
                "email": "sender@example.com",
                "display_name": "测试发件人",
                "protocol": "imap",
                "in_host": "imap.example.com",
                "in_port": 993,
                "in_password": "pw123",
                "out_host": "smtp.example.com",
                "out_port": 465,
                "out_use_in_auth": True,
            },
        )

    def tearDown(self):
        try:
            self.ctx.db.close()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_empty_recipient_draft_and_ref_attachment_roundtrip(self):
        saved = mailsend.save_draft(
            self.ctx,
            self.acc_id,
            {
                "to": [],
                "cc": [],
                "bcc": ["secret@example.org"],
                "subject": "未填收件人的草稿",
                "html": "<p>草稿正文</p>",
                "attachments": [
                    {
                        "filename": "说明文档.txt",
                        "content_type": "text/plain",
                        "data": base64.b64encode("附件内容123".encode("utf-8")).decode("ascii"),
                    }
                ],
            },
        )
        detail = server_main.message_detail(self.ctx, saved["message_id"])
        # 空收件人草稿不能错误填入发件人自己的邮箱
        self.assertEqual(detail["to"], [])
        self.assertEqual(len(detail["draft"]["attachments"]), 1)

        # 使用本地引用继续保存草稿，验证附件不丢失
        resaved = mailsend.save_draft(
            self.ctx,
            self.acc_id,
            {
                "to": ['"Doe, Jane" <jane@example.com>'],
                "cc": [],
                "bcc": ["secret@example.org"],
                "subject": "继续编辑后的草稿",
                "html": "<p>更新后的草稿</p>",
                "attachments": detail["draft"]["attachments"],
            },
            draft_id=saved["message_id"],
        )
        self.assertIsNone(repo.get_message(self.ctx, saved["message_id"]))
        detail2 = server_main.message_detail(self.ctx, resaved["message_id"])
        self.assertEqual(detail2["to"][0]["addr"], "jane@example.com")
        self.assertEqual(detail2["to"][0]["name"], "Doe, Jane")
        self.assertEqual(len(detail2["attachments"]), 1)

        # 模拟 SMTP 发送：验证网络字节流不含 Bcc 头、正文中的 Bcc: 字样不被误删、且本地已发送保留 Bcc 记录
        captured = {}

        class FakeSMTP(object):
            def sendmail(self, from_addr, rcpts, msg_bytes):
                captured["from"] = from_addr
                captured["rcpts"] = rcpts
                captured["raw"] = msg_bytes
                return {}

            def quit(self):
                pass

        body_with_bcc_line = "第一行正文\r\nBcc: 这是一行正文里的说明文字，绝不能被当成邮件头删掉\r\n最后一行"
        with mock.patch.object(mailsend, "_smtp_connect", return_value=FakeSMTP()):
            send_res = mailsend.send_mail(
                self.ctx,
                self.acc_id,
                {
                    "to": ['"Doe, Jane" <jane@example.com>'],
                    "cc": ["cc@example.com"],
                    "bcc": ["hidden_bcc@example.com"],
                    "subject": "正式发送中文主题",
                    "text": body_with_bcc_line,
                    "attachments": detail2["draft"]["attachments"],
                },
            )

        self.assertIn("hidden_bcc@example.com", captured["rcpts"])
        header_blob = captured["raw"].split(b"\r\n\r\n", 1)[0]
        self.assertNotIn(b"hidden_bcc@example.com", header_blob)
        self.assertNotIn(b"\nBcc:", b"\n" + header_blob)

        wire_parsed = mailparser.parse_message(captured["raw"])
        self.assertIn("Bcc: 这是一行正文里的说明文字", wire_parsed["text"])
        self.assertEqual(len(wire_parsed["attachments"]), 1)
        att_payload = mailparser.part_payload_safe(captured["raw"], wire_parsed["attachments"][0]["part_index"])
        self.assertEqual(att_payload["data"].decode("utf-8"), "附件内容123")

        sent_detail = server_main.message_detail(self.ctx, send_res["message_id"])
        self.assertEqual(sent_detail["bcc"][0]["addr"], "hidden_bcc@example.com")


class TestHttpApiEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fnmail_http_")
        self.ctx = make_test_context(self.tmp)

        class BoundHandler(server_main.Handler):
            pass

        BoundHandler.ctx = self.ctx
        self.server = server_main.Server(("127.0.0.1", 0), BoundHandler, self.ctx)
        self.port = self.server.server_address[1]
        self.ctx.port = self.port
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass
        try:
            self.ctx.db.close()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _req(self, method, path, body=None, headers=None, raw_resp=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        payload = body
        if isinstance(body, dict):
            payload = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        status = resp.status
        conn.close()
        if raw_resp:
            return status, resp_headers, data
        return status, resp_headers, (json.loads(data.decode("utf-8")) if data else {})

    def test_end_to_end_security_csp_draft_preservation_and_http_perf(self):
        # 1. 未鉴权时 /api/port-check 必须拒绝访问
        st, _, _ = self._req("GET", "/api/port-check?port=7300")
        self.assertEqual(st, 428)

        # 2. 跨站表单 CSRF 防护：无 JSON Content-Type / 防伪头或跨域 Origin 均拒绝
        st, _, _ = self._req(
            "POST",
            "/api/session/setup",
            body=b"password=123456",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st, 403)

        st, _, _ = self._req(
            "POST",
            "/api/session/setup",
            body={"password": "AdminPass!234"},
            headers={"Origin": "http://evil.attacker.com", "Host": "127.0.0.1:%d" % self.port},
        )
        self.assertEqual(st, 403)

        # 3. 正常初始化口令 + 验证登录防暴力破解限流
        st, _, setup_data = self._req("POST", "/api/session/setup", body={"password": "AdminPass!234"})
        self.assertEqual(st, 200)
        token = setup_data["token"]
        auth_headers = {"Authorization": "Bearer " + token}

        for _ in range(7):
            st_fail, _, _ = self._req("POST", "/api/session/login", body={"password": "wrong"})
            self.assertEqual(st_fail, 401)
        st_8th, _, _ = self._req("POST", "/api/session/login", body={"password": "wrong"})
        self.assertEqual(st_8th, 429)
        st_locked, _, _ = self._req("POST", "/api/session/login", body={"password": "AdminPass!234"})
        self.assertEqual(st_locked, 429)
        self.ctx.login_limiter.reset("127.0.0.1")

        # 4. 创建账号，验证发信失败时原草稿不会被提前删除
        st, _, acc_res = self._req(
            "POST",
            "/api/accounts",
            body={
                "name": "主邮箱",
                "email": "me@example.com",
                "protocol": "imap",
                "in_host": "imap.example.com",
                "out_host": "smtp.example.com",
                "in_password": "secret",
                "sync_enabled": False,
            },
            headers=auth_headers,
        )
        self.assertEqual(st, 200)
        acc_id = acc_res["id"]

        st, _, draft_res = self._req(
            "POST",
            "/api/drafts",
            body={
                "account_id": acc_id,
                "to": ["friend@example.com"],
                "subject": "重要草稿不可丢失",
                "html": "<p>草稿内容</p>",
                "attachments": [
                    {
                        "filename": "keep.txt",
                        "content_type": "text/plain",
                        "data": base64.b64encode(b"IMPORTANT_DRAFT_ATTACHMENT").decode("ascii"),
                    }
                ],
            },
            headers=auth_headers,
        )
        self.assertEqual(st, 200)
        draft_id = draft_res["message_id"]

        with mock.patch.object(mailsend, "send_mail", side_effect=mailsend.SendError("模拟 SMTP 连接超时")):
            st_send, _, _ = self._req(
                "POST",
                "/api/messages/send",
                body={
                    "account_id": acc_id,
                    "draft_id": draft_id,
                    "to": ["friend@example.com"],
                    "subject": "重要草稿不可丢失",
                    "html": "<p>草稿内容</p>",
                },
                headers=auth_headers,
            )
        self.assertEqual(st_send, 400)
        # 草稿与原附件必须完好无损
        st_get_draft, _, draft_check = self._req("GET", "/api/messages/%d" % draft_id, headers=auth_headers)
        self.assertEqual(st_get_draft, 200)
        self.assertEqual(len(draft_check["message"]["attachments"]), 1)

        # 5. 验证 HTML 正文 CSP、短效单邮件媒体票据隔离、恶意 HTML 附件防 XSS 以及音视频 Range 分片
        inbox = repo.find_folder(self.ctx, acc_id, kind="inbox")
        rich = MIMEMultipart("mixed")
        rich["From"] = "sender@example.org"
        rich["To"] = "me@example.com"
        rich["Subject"] = "安全与流媒体测试"
        html_part = MIMEText(
            '<div>安全正文<script>evil()</script><img src="cid:img001"><img src="https://remote.example/t.png"></div>',
            "html",
            "utf-8",
        )
        rich.attach(html_part)
        inline_img = MIMEImage(b"\x89PNG\r\n\x1a\nINLINE_IMG", _subtype="png")
        inline_img.add_header("Content-ID", "<img001>")
        rich.attach(inline_img)
        xss_att = MIMEText("<script>alert(document.cookie)</script>", "html", "utf-8")
        xss_att.add_header("Content-Disposition", "attachment", filename="trap.html")
        rich.attach(xss_att)
        video_bytes = b"0123456789ABCDEFGHIJ"
        video_att = MIMEApplication(video_bytes, _subtype="mp4")
        video_att.set_type("video/mp4")
        video_att.add_header("Content-Disposition", "attachment", filename="clip.mp4")
        rich.attach(video_att)

        raw_rich = rich.as_bytes()
        parsed_rich = mailparser.parse_message(raw_rich)
        msg_id, _ = repo.store_message(self.ctx, acc_id, inbox["id"], "inbox", "u-rich", parsed_rich, raw_rich)

        st, _, detail_res = self._req("GET", "/api/messages/%d" % msg_id, headers=auth_headers)
        self.assertEqual(st, 200)
        mt = detail_res["message"]["media_token"]
        self.assertNotEqual(mt, token)

        # 仅凭 _mt 票据即可读取本邮件正文，且带严格 CSP、不含全局 _t=
        st_body, body_hdrs, body_bytes = self._req(
            "GET", "/api/messages/%d/body?_mt=%s" % (msg_id, mt), raw_resp=True
        )
        self.assertEqual(st_body, 200)
        self.assertIn("default-src 'none'", body_hdrs.get("content-security-policy", ""))
        body_html = body_bytes.decode("utf-8")
        self.assertNotIn("<script", body_html.lower())
        self.assertIn("_mt=", body_html)
        self.assertNotIn("_t=", body_html)

        # 同一张 _mt 票据绝不能访问其他邮件（如草稿 draft_id）或普通管理接口
        st_cross, _, _ = self._req("GET", "/api/messages/%d/body?_mt=%s" % (draft_id, mt), raw_resp=True)
        self.assertEqual(st_cross, 401)
        st_api, _, _ = self._req("GET", "/api/accounts?_mt=%s" % mt)
        self.assertEqual(st_api, 401)

        # 恶意 HTML 附件即使请求 ?inline=1 也必须强制 attachment + application/octet-stream + sandbox CSP
        atts_by_name = {a["filename"]: a for a in detail_res["message"]["attachments"]}
        trap_idx = atts_by_name["trap.html"]["part_index"]
        st_trap, trap_hdrs, _ = self._req(
            "GET", "/api/messages/%d/parts/%d?inline=1&_mt=%s" % (msg_id, trap_idx, mt), raw_resp=True
        )
        self.assertEqual(st_trap, 200)
        self.assertTrue(trap_hdrs.get("content-disposition", "").startswith("attachment;"))
        self.assertEqual(trap_hdrs.get("content-type"), "application/octet-stream")
        self.assertIn("sandbox", trap_hdrs.get("content-security-policy", ""))

        # 视频附件支持 inline 预览及 HTTP Range 206 分片响应与 416 越界保护
        vid_idx = atts_by_name["clip.mp4"]["part_index"]
        st_range, range_hdrs, range_data = self._req(
            "GET",
            "/api/messages/%d/parts/%d?inline=1&_mt=%s" % (msg_id, vid_idx, mt),
            headers={"Range": "bytes=4-9"},
            raw_resp=True,
        )
        self.assertEqual(st_range, 206)
        self.assertEqual(range_data, b"456789")
        self.assertEqual(range_hdrs.get("content-range"), "bytes 4-9/%d" % len(video_bytes))

        st_416, _, _ = self._req(
            "GET",
            "/api/messages/%d/parts/%d?inline=1&_mt=%s" % (msg_id, vid_idx, mt),
            headers={"Range": "bytes=9999-"},
            raw_resp=True,
        )
        self.assertEqual(st_416, 416)

        # 6. 首屏无阻塞脚本、多标签工作区骨架、静态资源 Gzip 压缩与零拷贝 HEAD
        st_idx, _, idx_bytes = self._req("GET", "/", raw_resp=True)
        self.assertEqual(st_idx, 200)
        idx_html = idx_bytes.decode("utf-8")
        self.assertNotIn('<script src="/file-viewer/flyfish-viewer.iife.js', idx_html)
        self.assertIn('id="tabBar"', idx_html)
        self.assertIn('id="tabPanels"', idx_html)
        self.assertIn('id="emptyWorkspace"', idx_html)
        self.assertNotIn('id="readPane"', idx_html)

        st_js, js_hdrs, js_gz = self._req(
            "GET", "/app.js", headers={"Accept-Encoding": "gzip, deflate"}, raw_resp=True
        )
        self.assertEqual(st_js, 200)
        self.assertEqual(js_hdrs.get("content-encoding"), "gzip")
        self.assertTrue(js_hdrs.get("content-type", "").startswith("text/javascript"))
        raw_js = gzip.decompress(js_gz)
        self.assertGreater(len(raw_js), len(js_gz))

        st_head, head_hdrs, head_body = self._req("HEAD", "/preview.js", raw_resp=True)
        self.assertEqual(st_head, 200)
        self.assertEqual(head_body, b"")
        self.assertGreater(int(head_hdrs.get("content-length", "0")), 1000)


class TestPop3SyncAndFrontendJs(unittest.TestCase):
    def test_pop3_sync_does_not_redownload_deleted_messages(self):
        import mailfetch

        tmp = tempfile.mkdtemp(prefix="fnmail_pop3_")
        ctx = make_test_context(tmp)
        try:
            acc_id = repo.create_account(
                ctx,
                {
                    "name": "POP3测试",
                    "email": "pop@example.com",
                    "protocol": "pop3",
                    "in_host": "pop.example.com",
                    "in_port": 995,
                    "in_password": "secret",
                    "pop3_keep_server": True,
                },
            )
            server_mails = [
                ("uid-a", b"From: a@example.com\r\nTo: pop@example.com\r\nSubject: Mail A\r\nMessage-ID: <a@ex>\r\n\r\nBody A"),
                ("uid-b", b"From: b@example.com\r\nTo: pop@example.com\r\nSubject: Mail B\r\nMessage-ID: <b@ex>\r\n\r\nBody B"),
            ]

            class FakePOP3(object):
                def stat(self):
                    return len(server_mails), sum(len(m[1]) for m in server_mails)

                def uidl(self):
                    listing = [("%d %s" % (i + 1, uid)).encode("ascii") for i, (uid, _) in enumerate(server_mails)]
                    return b"+OK", listing, 0

                def retr(self, num):
                    raw = server_mails[num - 1][1]
                    return b"+OK", raw.split(b"\r\n"), len(raw)

                def quit(self):
                    pass

            with mock.patch.object(mailfetch, "_pop3_connect", side_effect=lambda *a, **kw: FakePOP3()):
                res1 = mailfetch.sync_pop3(ctx, acc_id)
                self.assertEqual(res1["fetched"], 2)

                # 用户将 Mail A 移入回收站并彻底删除
                items = repo.list_messages(ctx, account_id=acc_id, kind="inbox")["items"]
                mail_a = [m for m in items if m["subject"] == "Mail A"][0]
                repo.delete_message(ctx, mail_a["id"], purge=False)
                repo.delete_message(ctx, mail_a["id"], purge=True)

                # 再次同步（服务器保留副本）：绝不能把已删的 Mail A 重新收回来
                res2 = mailfetch.sync_pop3(ctx, acc_id)
                self.assertEqual(res2["fetched"], 0)
                self.assertEqual(repo.list_messages(ctx, account_id=acc_id, kind="inbox")["total"], 1)

                # 服务器新到 Mail C：仅增量拉取 Mail C
                server_mails.append(
                    ("uid-c", b"From: c@example.com\r\nTo: pop@example.com\r\nSubject: Mail C\r\nMessage-ID: <c@ex>\r\n\r\nBody C")
                )
                res3 = mailfetch.sync_pop3(ctx, acc_id)
                self.assertEqual(res3["fetched"], 1)
                self.assertEqual(repo.list_messages(ctx, account_id=acc_id, kind="inbox")["total"], 2)
        finally:
            ctx.db.close()
            shutil.rmtree(tmp, ignore_errors=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js 未安装，跳过前端脚本逻辑校验")
    def test_frontend_address_parser_and_reply_all_via_node(self):
        import subprocess

        app_js = os.path.join(REPO_ROOT, "fnmail", "app", "www", "app.js")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(%s, 'utf8');
const ctx = {
  localStorage: { getItem: () => '', setItem: () => {}, removeItem: () => {} },
  document: { addEventListener: () => {}, querySelector: () => null, querySelectorAll: () => [] },
  window: { self: 1, top: 1, isSecureContext: true },
  location: { origin: 'http://127.0.0.1:7300' },
  URL: URL
};
vm.createContext(ctx);
vm.runInContext(code, ctx);
const parsed = ctx.parseAddressInput('"Doe, Jane" <jane@example.com>, bob@example.com; "王, 五" <wang@example.cn>');
if (parsed.length !== 3 || parsed[0] !== '"Doe, Jane" <jane@example.com>') {
  throw new Error('parseAddressInput failed: ' + JSON.stringify(parsed));
}
const replyAll = ctx.buildReplyAllTargets({
  account_id: 1,
  account_email: 'me@example.com',
  from: { name: 'Sender', addr: 'sender@example.com' },
  reply_to: 'reply-list@example.com',
  to: [{ name: 'Me', addr: 'ME@example.com' }, { name: 'Colleague, A', addr: 'a@example.com' }],
  cc: [{ name: 'Dup A', addr: 'A@example.com' }, { name: 'Boss', addr: 'boss@example.com' }]
});
if (replyAll.to !== 'reply-list@example.com') {
  throw new Error('Reply-To not preferred: ' + JSON.stringify(replyAll));
}
if (replyAll.cc !== '"Colleague, A" <a@example.com>, Boss <boss@example.com>') {
  throw new Error('Reply-All CC dedup/self-filter failed: ' + JSON.stringify(replyAll));
}
console.log('OK');
""" % json.dumps(app_js)
        out = subprocess.check_output(["node", "-e", script], text=True).strip()
        self.assertEqual(out, "OK")

    @unittest.skipUnless(shutil.which("node"), "Node.js 未安装，跳过多标签工作区逻辑校验")
    def test_frontend_multitab_workspace_isolation_via_node(self):
        import subprocess

        preview_js = os.path.join(REPO_ROOT, "fnmail", "app", "www", "preview.js")
        app_js = os.path.join(REPO_ROOT, "fnmail", "app", "www", "app.js")
        script = r"""
const fs = require('fs');
const vm = require('vm');

function makeClassList(el) {
  return {
    _set: new Set((el.className || '').split(/\s+/).filter(Boolean)),
    _sync() { el.className = Array.from(this._set).join(' '); },
    add(c) { this._set.add(c); this._sync(); },
    remove(c) { this._set.delete(c); this._sync(); },
    toggle(c, force) {
      const on = force !== undefined ? !!force : !this._set.has(c);
      if (on) this._set.add(c); else this._set.delete(c);
      this._sync();
      return on;
    },
    contains(c) { return this._set.has(c); }
  };
}

function makeEl(tag, id) {
  let _html = '';
  const el = {
    tagName: String(tag || 'div').toUpperCase(),
    id: id || '',
    className: '',
    dataset: {},
    attrs: {},
    style: {},
    children: [],
    parentNode: null,
    textContent: '',
    value: '',
    checked: false,
    scrollHeight: 24,
    _qsCache: {},
    _listeners: {},
    get innerHTML() { return _html; },
    set innerHTML(v) { _html = String(v == null ? '' : v); this.children = []; this._qsCache = {}; },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] || null; },
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      child.parentNode = null;
    },
    remove() { if (this.parentNode) this.parentNode.removeChild(this); },
    addEventListener(type, fn) {
      if (!this._listeners[type]) this._listeners[type] = [];
      this._listeners[type].push(fn);
    },
    dispatchEvent(typeOrEv) {
      const type = typeof typeOrEv === 'string' ? typeOrEv : (typeOrEv && typeOrEv.type);
      const list = this._listeners[type] || [];
      for (const fn of list) fn(typeof typeOrEv === 'string' ? { type } : typeOrEv);
    },
    querySelector(sel) {
      if (sel === '#listPane') return byId.listPane;
      if (sel === '.preview-stage' || sel === '.read-body' || sel === '.reader-tab-head' ||
          sel === '.editor-toolbar' || sel === '.google-stage' || sel === '.google-bar' ||
          sel.startsWith('[data-cmp-el=') || sel.startsWith('[data-tbl-el=') ||
          sel.startsWith('[data-wo-el=') || sel.startsWith('[data-go-el=') ||
          sel.startsWith('[data-gset=') || sel.startsWith('[data-wset=')) {
        if (!this._qsCache[sel]) {
          const node = makeEl('div');
          node.parentNode = this;
          this._qsCache[sel] = node;
        }
        return this._qsCache[sel];
      }
      return null;
    },
    querySelectorAll() { return []; },
    cloneNode() { return makeEl(this.tagName); }
  };
  el.classList = makeClassList(el);
  return el;
}

const byId = {
  tabBar: makeEl('div', 'tabBar'),
  tabPanels: makeEl('div', 'tabPanels'),
  emptyWorkspace: makeEl('div', 'emptyWorkspace'),
  listPane: makeEl('section', 'listPane'),
  sidebar: makeEl('aside', 'sidebar')
};
byId.tabPanels.appendChild(byId.emptyWorkspace);

let destroyedCount = 0;
let mockGoogleReady = true;
let mockWpsReady = true;
const win = {
  self: 1,
  top: 1,
  isSecureContext: true,
  __FNMAIL_VERSION__: '1.1.2',
  getComputedStyle: () => ({ lineHeight: '20px', paddingTop: '4px', paddingBottom: '4px', borderTopWidth: '1px', borderBottomWidth: '1px' }),
  getSelection: () => null,
  FnmailFileViewer: {
    assetOptions: {},
    mountViewer: () => ({ destroy() { destroyedCount++; } })
  }
};

const doc = {
  title: '',
  head: makeEl('head'),
  body: makeEl('body'),
  addEventListener() {},
  createElement: (tag) => makeEl(tag),
  querySelector: (sel) => (sel.startsWith('#') ? (byId[sel.slice(1)] || null) : null),
  querySelectorAll: () => []
};

const fetchMock = (url) => {
  const u = String(url);
  let payload = { items: [], total: 0, page: 1, size: 50 };
  if (u.includes('/api/google/status')) {
    payload = { google: { configured: mockGoogleReady, authorized: mockGoogleReady, user_email: mockGoogleReady ? 'u@g.com' : '' } };
  } else if (u.includes('/api/wps/status')) {
    payload = { wps: { mode: mockWpsReady ? 'kdocs' : 'personal', configured: mockWpsReady, ready: mockWpsReady, authorized: mockWpsReady, user_name: mockWpsReady ? 'WPS用户' : '' } };
  } else if (u.includes('/wps-open')) {
    payload = {
      reused: false,
      mode: 'kdocs',
      session: {
        id: 9,
        mode: 'kdocs',
        orig_filename: '预算.xlsx',
        cur_filename: '预算.xlsx',
        edit_url: 'https://www.kdocs.cn/l/abc',
        preview_url: 'https://www.kdocs.cn/l/abc',
        wps_kind: 's',
        wps_kind_label: '金山表格 (Spreadsheet)',
        wps_icon: '📗',
        version: 1
      },
      export_formats: [{ ext: 'xlsx', label: 'Excel 表格 (.xlsx)' }],
      default_export_ext: 'xlsx',
      default_export_filename: '预算.xlsx',
      download_ticket: 'wt1'
    };
  } else if (u.includes('/google-open')) {
    payload = {
      reused: false,
      session: {
        id: 7,
        orig_filename: '预算.xlsx',
        edit_url: 'https://docs.google.com/spreadsheets/d/1/edit',
        preview_url: 'https://docs.google.com/spreadsheets/d/1/preview',
        google_kind_label: 'Google 表格'
      },
      export_formats: [{ ext: 'xlsx', label: 'Excel (.xlsx)' }],
      default_export_ext: 'xlsx',
      default_export_filename: '预算.xlsx',
      download_ticket: 'gt1'
    };
  } else if (u.includes('/api/messages/101')) {
    payload = { message: { id: 101, folder_id: 3, is_read: 1, subject: '测试信件101', from: { name: 'A', addr: 'a@ex.com' }, to: [], cc: [], bcc: [], attachments: [], media_token: 'mt101' } };
  }
  return Promise.resolve({
    ok: true,
    status: 200,
    text: () => Promise.resolve(JSON.stringify(payload))
  });
};

const ctx = {
  localStorage: { getItem: () => '', setItem: () => {}, removeItem: () => {} },
  document: doc,
  window: win,
  location: { origin: 'http://127.0.0.1:7300' },
  fetch: fetchMock,
  URL: URL,
  Promise: Promise,
  JSON: JSON,
  setTimeout: setTimeout,
  clearTimeout: clearTimeout
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(%s, 'utf8'), ctx);
vm.runInContext(fs.readFileSync(%s, 'utf8'), ctx);

(async () => {
  ctx.state.boot = {
    accounts: [{ id: 1, name: '主账号', email: 'me@ex.com', protocol: 'imap' }],
    folders: [{ id: 3, account_id: 1, name: '收件箱', kind: 'inbox', unread: 2, total: 5 }],
    unread: { total: 2, per_account: { 1: 2 } }
  };
  ctx.state.target = { accountId: 1, folderId: null, kind: 'inbox' };

  // 1. 打开统一「邮件」标签页，验证标签栏无多余「＋ 写信」按钮，且「邮件」标签带关闭按钮
  ctx.openMailTab();
  if (ctx.workTabs.length !== 1 || ctx.workTabs[0].id !== 'mail') {
    throw new Error('Expected unified mail tab');
  }
  if (byId.tabBar.innerHTML.includes('new-compose')) {
    throw new Error('Redundant +compose button must not exist in tabBar');
  }
  if (!byId.tabBar.innerHTML.includes('data-tab-close="mail"')) {
    throw new Error('Mail tab must have a close button');
  }

  // 2. 「邮件」标签页可正常关闭，全部关闭后显示 emptyWorkspace 占位；点击侧栏账号/目录可重新统一打开
  win.FnmailTabs.close('mail');
  if (ctx.workTabs.length !== 0 || byId.emptyWorkspace.classList.contains('hidden') || !byId.tabBar.classList.contains('hidden')) {
    throw new Error('Closing last mail tab should show emptyWorkspace and hide tabBar');
  }
  ctx.switchToMailFolder();
  if (ctx.workTabs.length !== 1 || ctx.workTabs[0].id !== 'mail' || !byId.emptyWorkspace.classList.contains('hidden')) {
    throw new Error('Sidebar switchToMailFolder should re-open unified mail tab');
  }

  // 3. 点击邮件默认在新标签页打开，同时邮件全局浏览标签页保持存在与原状态
  ctx.openMessageInTab(101, '测试信件101');
  if (ctx.workTabs.length !== 2 || ctx.activeTabId === 'mail') {
    throw new Error('Clicking message should open and activate standalone reader tab while keeping mail tab');
  }
  if (!ctx.workTabs.some((t) => t.id === 'mail')) {
    throw new Error('Mail global browsing tab must remain open');
  }
  // 后台打开（Ctrl/中键）不切换当前激活标签
  ctx.activateWorkTab('mail');
  ctx.openMessageInTab(102, '后台信件102', { background: true });
  if (ctx.activeTabId !== 'mail' || ctx.workTabs.length !== 3) {
    throw new Error('Background open should keep mail tab active');
  }

  // 4. 多封写信与草稿去重 + 附件在线预览标签页销毁清理
  const t1 = win.FnmailTabs.open({ icon: '✏️', title: '写信：项目A', cls: 'compose-tab', html: '<div>A</div>' });
  const d1 = win.FnmailTabs.open({ key: 'compose-draft:88', icon: '✏️', title: '编辑草稿', html: '<div>D</div>' });
  const d2 = win.FnmailTabs.open({ key: 'compose-draft:88', icon: '✏️', title: '编辑草稿', html: '<div>D</div>' });
  if (!d2.reused || d1.id !== d2.id) {
    throw new Error('Draft tab deduplication failed');
  }

  win.FnmailPreview.open({ name: 'report.pdf', url: '/api/messages/9/parts/1?inline=1&_mt=t', downloadUrl: '/dl' });
  win.FnmailPreview.open({ name: 'report.pdf', url: '/api/messages/9/parts/1?inline=1&_mt=t', downloadUrl: '/dl' });
  await new Promise((r) => setTimeout(r, 15));
  const previewTab = win.FnmailTabs.findByKey('preview:/api/messages/9/parts/1?inline=1&_mt=t');
  if (!previewTab || !previewTab.panel.classList.contains('is-active') || t1.panel.classList.contains('is-active')) {
    throw new Error('Preview tab isolation failed');
  }
  win.FnmailTabs.close(previewTab.id);
  if (destroyedCount !== 1) {
    throw new Error('Expected viewer.destroy() once on tab close, got ' + destroyedCount);
  }
  if (!win.FnmailPreview.canGoogleOffice('季度报表.xlsx') ||
      !win.FnmailPreview.canGoogleOffice('合同.pdf') ||
      win.FnmailPreview.canGoogleOffice('photo.png')) {
    throw new Error('canGoogleOffice extension detection failed');
  }
  if (typeof win.FnmailGoogleOffice !== 'object' || typeof win.FnmailGoogleOffice.open !== 'function') {
    throw new Error('FnmailGoogleOffice API missing');
  }

  // 5. 网易邮箱风格增强校验：首页总结标签页、自适应全宽侧栏隐藏、文件角标与精简预览头
  ctx.activateWorkTab('mail');
  if (doc.body.classList.contains('full-workspace')) {
    throw new Error('Sidebar must remain visible on mail list tab');
  }
  ctx.openMessageInTab(101, '测试信件101');
  if (doc.body.classList.contains('full-workspace')) {
    throw new Error('Sidebar must remain visible on mail reader tab');
  }
  ctx.openHomeTab({ background: true });
  const homeTab = win.FnmailTabs.findByKey('view:home');
  if (!homeTab || homeTab.title !== '首页') {
    throw new Error('Expected home summary tab');
  }
  ctx.activateWorkTab(homeTab.id);
  if (!doc.body.classList.contains('full-workspace')) {
    throw new Error('Sidebar must auto-hide on home summary tab');
  }
  const badge = win.FnmailPreview.badgeForName('报表.xlsx');
  if (!badge || badge.text !== 'X' || badge.cls !== 'is-sheet') {
    throw new Error('Unexpected badge for xlsx: ' + JSON.stringify(badge));
  }
  win.FnmailPreview.open({ name: '报表.xlsx', url: '/api/messages/9/parts/2?inline=1&_mt=t', downloadUrl: '/dl2' });
  const xlsxTab = win.FnmailTabs.findByKey('preview:/api/messages/9/parts/2?inline=1&_mt=t');
  if (!xlsxTab || !doc.body.classList.contains('full-workspace')) {
    throw new Error('Sidebar must auto-hide on file preview tab');
  }
  if (!xlsxTab.panel.innerHTML.includes('preview-head') || xlsxTab.panel.innerHTML.includes('data-tab-close-self')) {
    throw new Error('Preview tab must use slim preview-head without redundant inner close button');
  }
  win.FnmailTabs.close(xlsxTab.id);
  const cmpTab = win.FnmailTabs.open({ icon: '✏️', title: '写邮件', cls: 'compose-tab', html: '<div>C</div>' });
  if (!doc.body.classList.contains('full-workspace')) {
    throw new Error('Sidebar must auto-hide on compose tab');
  }
  win.FnmailTabs.close(cmpTab.id);

  // 6. 回归校验：云端编辑 -> 切回原邮件 -> 带附件回复，任意时刻仅允许一个面板可见（绝不各占一半），且各行为标签标题与图标独立清晰
  const cssText = fs.readFileSync(%s, 'utf8');
  if (!cssText.includes('.tab-panel:not(.is-active)') || !cssText.includes('display: none !important')) {
    throw new Error('style.css must lock inactive .tab-panel with display: none !important');
  }
  const googleCssMatch = cssText.match(/\.google-office-tab\s*\{([^}]*)\}/);
  if (googleCssMatch && /display\s*:\s*flex/i.test(googleCssMatch[1])) {
    throw new Error('.google-office-tab must not declare display: flex (causes 50/50 split screen)');
  }
  const readerTab = win.FnmailTabs.findByKey('mail-read:101');
  ctx.activateWorkTab(readerTab.id);
  win.FnmailGoogleOffice.open({ messageId: 101, partIndex: 1, accountId: 1, name: '预算.xlsx' });
  await new Promise((r) => setTimeout(r, 15));
  const goTab = win.FnmailTabs.findByKey('google-office:101:1');
  if (!goTab || goTab.title !== '云端编辑：预算.xlsx' || !goTab.panel.classList.contains('is-active')) {
    throw new Error('Google Office tab should keep distinct title after renderWorkspace and become active');
  }
  if (readerTab.panel.style.display !== 'none' || !readerTab.panel.hidden) {
    throw new Error('Reader tab panel must be strictly hidden when Google Office tab is active');
  }
  ctx.activateWorkTab(readerTab.id);
  if (goTab.panel.style.display !== 'none' || !goTab.panel.hidden || !readerTab.panel.classList.contains('is-active')) {
    throw new Error('Google Office tab panel must be strictly hidden when switching back to reader tab');
  }
  const replyOpened = ctx.openCompose({ mode: 'reply', accountId: 1, to: 'a@ex.com', subject: 'Re: 测试信件101' });
  const replyTab = ctx.getWorkTab(replyOpened.id);
  if (!replyTab || replyTab.title !== '回复：测试信件101' || replyTab.icon !== '↩️') {
    throw new Error('Reply tab should have distinct title and icon: ' + JSON.stringify(replyTab && { title: replyTab.title, icon: replyTab.icon }));
  }
  if (readerTab.panel.style.display !== 'none' || goTab.panel.style.display !== 'none') {
    throw new Error('Both reader and Google Office panels must be hidden when reply tab is active');
  }
  if (!ctx.workTabs.some((t) => t.id === readerTab.id) || !ctx.workTabs.some((t) => t.id === goTab.id)) {
    throw new Error('Reader and Google Office tabs must remain open in parallel');
  }
  if (!win.FnmailPreview.canWpsOffice('季度方案.wps') ||
      !win.FnmailPreview.canWpsOffice('明细.et') ||
      !win.FnmailPreview.canWpsOffice('预算.xlsx') ||
      !win.FnmailPreview.canWpsOffice('板式.ofd') ||
      win.FnmailPreview.canWpsOffice('photo.png')) {
    throw new Error('canWpsOffice extension detection failed');
  }
  const wpsBadge = win.FnmailPreview.badgeForName('季度方案.wps');
  const ofdBadge = win.FnmailPreview.badgeForName('板式.ofd');
  if (!wpsBadge || wpsBadge.text !== 'W' || !ofdBadge || ofdBadge.text !== 'OFD') {
    throw new Error('Unexpected WPS badges: ' + JSON.stringify({ wpsBadge, ofdBadge }));
  }
  const wpsCssMatch = cssText.match(/\.wps-office-tab\s*\{([^}]*)\}/);
  if (wpsCssMatch && /display\s*:\s*flex/i.test(wpsCssMatch[1])) {
    throw new Error('.wps-office-tab must not declare display: flex (causes 50/50 split screen)');
  }
  const setupCssMatch = cssText.match(/\.setup-guide-tab\s*\{([^}]*)\}/);
  if (setupCssMatch && /display\s*:\s*flex/i.test(setupCssMatch[1])) {
    throw new Error('.setup-guide-tab must not declare display: flex (causes 50/50 split screen)');
  }
  if (goTab.panel.innerHTML.includes('google-view-switch') || goTab.panel.innerHTML.includes('google-launch-card')) {
    throw new Error('Google Office tab must not render legacy view switcher or launch card');
  }
  const goStage = goTab.panel.querySelector('.google-stage');
  if (!goStage.classList.contains('is-frame')) {
    throw new Error('Google Office tab must default to embedded iframe mode (.is-frame)');
  }
  const goIframe = goStage.children.find((c) => c.tagName === 'IFRAME');
  if (!goIframe || goIframe.className !== 'google-office-frame') {
    throw new Error('Google Office tab must mount iframe.google-office-frame by default');
  }
  goIframe.dispatchEvent('error');
  if (!goStage.innerHTML.includes('office-error-page') ||
      !goStage.innerHTML.includes('在独立窗口打开文档') ||
      !goStage.innerHTML.includes('https://docs.google.com/spreadsheets/d/1/edit')) {
    throw new Error('Google iframe error must show office-error-page with standalone open link');
  }
  if (typeof win.FnmailWpsOffice !== 'object' || typeof win.FnmailWpsOffice.open !== 'function') {
    throw new Error('FnmailWpsOffice API missing');
  }
  win.FnmailTabs.close(replyTab.id);
  win.FnmailWpsOffice.open({ messageId: 101, partIndex: 1, accountId: 1, name: '预算.xlsx' });
  await new Promise((r) => setTimeout(r, 15));
  const wpsTab = win.FnmailTabs.findByKey('wps-office:101:1');
  if (!wpsTab || wpsTab.title !== '金山文档：预算.xlsx' || !wpsTab.panel.classList.contains('is-active')) {
    throw new Error('WPS Office tab should have title 金山文档：预算.xlsx and become active: ' + JSON.stringify(wpsTab && wpsTab.title));
  }
  if (wpsTab.panel.innerHTML.includes('google-view-switch') || wpsTab.panel.innerHTML.includes('google-launch-card')) {
    throw new Error('WPS Office tab must not render legacy view switcher or launch card');
  }
  const wpsStage = wpsTab.panel.querySelector('.google-stage');
  if (!wpsStage.classList.contains('is-frame')) {
    throw new Error('WPS Office tab must default to embedded iframe mode (.is-frame)');
  }
  const wpsIframe = wpsStage.children.find((c) => c.tagName === 'IFRAME');
  if (!wpsIframe || wpsIframe.className !== 'google-office-frame') {
    throw new Error('WPS Office tab must mount iframe.google-office-frame by default');
  }
  wpsIframe.dispatchEvent('error');
  if (!wpsStage.innerHTML.includes('office-error-page') ||
      !wpsStage.innerHTML.includes('在独立窗口打开文档') ||
      !wpsStage.innerHTML.includes('https://www.kdocs.cn/l/abc')) {
    throw new Error('WPS iframe error must show office-error-page with standalone open link');
  }
  if (readerTab.panel.style.display !== 'none' || !readerTab.panel.hidden ||
      goTab.panel.style.display !== 'none' || !goTab.panel.hidden) {
    throw new Error('Reader and Google Office panels must stay hidden when WPS Office tab is active');
  }
  win.FnmailTabs.close(wpsTab.id);
  win.FnmailTabs.close(goTab.id);

  // 7. 未配置时自动跳转配置教程全屏标签页（并携带待打开文件名提示）
  mockWpsReady = false;
  ctx.state.boot.wps = { ready: false, configured: false, mode: 'personal' };
  win.FnmailWpsOffice.open({ messageId: 101, partIndex: 2, accountId: 1, name: '待配文档.docx' });
  if (win.FnmailTabs.findByKey('wps-office:101:2')) {
    throw new Error('Unconfigured WPS open must not create office tab');
  }
  const wpsSetupTab = win.FnmailTabs.findByKey('view:wps-setup');
  if (!wpsSetupTab || !wpsSetupTab.panel.classList.contains('is-active') ||
      wpsSetupTab.title !== '金山文档配置教程' ||
      !wpsSetupTab.panel.innerHTML.includes('待配文档.docx')) {
    throw new Error('Unconfigured WPS open must redirect to 金山文档配置教程 tab with pending filename');
  }

  mockGoogleReady = false;
  ctx.state.boot.google = { authorized: false, configured: false };
  win.FnmailGoogleOffice.open({ messageId: 101, partIndex: 2, accountId: 1, name: '待配表格.xlsx' });
  if (win.FnmailTabs.findByKey('google-office:101:2')) {
    throw new Error('Unconfigured Google open must not create office tab');
  }
  const goSetupTab = win.FnmailTabs.findByKey('view:google-setup');
  if (!goSetupTab || !goSetupTab.panel.classList.contains('is-active') ||
      goSetupTab.title !== 'Google 文档配置教程' ||
      !goSetupTab.panel.innerHTML.includes('待配表格.xlsx')) {
    throw new Error('Unconfigured Google open must redirect to Google 文档配置教程 tab with pending filename');
  }
  await new Promise((r) => setTimeout(r, 15));
  win.FnmailTabs.close(wpsSetupTab.id);
  win.FnmailTabs.close(goSetupTab.id);
  console.log('MULTITAB_OK');
})().catch((e) => { console.error(e); process.exit(1); });
""" % (json.dumps(preview_js), json.dumps(app_js), json.dumps(os.path.join(REPO_ROOT, "fnmail", "app", "www", "style.css")))
        out = subprocess.check_output(["node", "-e", script], text=True).strip()
        self.assertEqual(out, "MULTITAB_OK")

    def test_sync_manager_trigger_sets_running_state_synchronously(self):
        import mailfetch
        import scheduler

        tmp = tempfile.mkdtemp(prefix="fnmail_syncmgr_")
        ctx = make_test_context(tmp)
        try:
            acc_id = repo.create_account(
                ctx,
                {
                    "name": "IMAP同步测试",
                    "email": "imap@example.com",
                    "protocol": "imap",
                    "in_host": "imap.example.com",
                    "in_port": 993,
                    "in_password": "secret",
                },
            )
            gate = threading.Event()
            entered = threading.Event()

            def fake_sync(c, aid, progress=None, should_stop=None):
                entered.set()
                gate.wait(timeout=5)
                if progress:
                    progress("完成", "同步完成", 1, 1)
                return {"protocol": "imap", "fetched": 1, "failed": 0, "folders": 1}

            mgr = scheduler.SyncManager(ctx)
            with mock.patch.object(mailfetch, "sync_imap", side_effect=fake_sync):
                self.assertTrue(mgr.trigger(acc_id, manual=True))
                st = mgr.state(acc_id)
                self.assertTrue(st["running"])
                self.assertTrue(st["busy"])
                self.assertEqual(st["seq"], 1)
                self.assertFalse(mgr.trigger(acc_id, manual=True))
                self.assertTrue(entered.wait(timeout=2))
                gate.set()
                deadline = time.time() + 3
                while mgr.is_running(acc_id) and time.time() < deadline:
                    time.sleep(0.02)
                st_done = mgr.state(acc_id)
                self.assertFalse(st_done["running"])
                self.assertFalse(st_done["busy"])
                self.assertEqual(st_done["seq"], 1)
                self.assertEqual(st_done["result"]["fetched"], 1)

                # 第二次触发必须同步覆写为新的 running=True 且 seq 递增，绝不返回上一轮完成态
                gate.clear()
                entered.clear()
                self.assertTrue(mgr.trigger(acc_id, manual=True))
                st2 = mgr.state(acc_id)
                self.assertTrue(st2["running"])
                self.assertTrue(st2["busy"])
                self.assertEqual(st2["seq"], 2)
                self.assertIsNone(st2["result"])
                gate.set()
                mgr.stop()
        finally:
            ctx.db.close()
            shutil.rmtree(tmp, ignore_errors=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js 未安装，跳过收信自动刷新逻辑校验")
    def test_frontend_sync_triggers_poll_and_refreshes_inbox_via_node(self):
        import subprocess

        app_js = os.path.join(REPO_ROOT, "fnmail", "app", "www", "app.js")
        script = r"""
const fs = require('fs');
const vm = require('vm');

function makeClassList(el) {
  return {
    _set: new Set((el.className || '').split(/\s+/).filter(Boolean)),
    _sync() { el.className = Array.from(this._set).join(' '); },
    add(c) { this._set.add(c); this._sync(); },
    remove(c) { this._set.delete(c); this._sync(); },
    toggle(c, force) {
      const on = force !== undefined ? !!force : !this._set.has(c);
      if (on) this._set.add(c); else this._set.delete(c);
      this._sync();
      return on;
    },
    contains(c) { return this._set.has(c); }
  };
}

function makeEl(tag, id) {
  const el = {
    tagName: String(tag || 'div').toUpperCase(),
    id: id || '',
    className: '',
    dataset: {},
    attrs: {},
    style: {},
    children: [],
    parentNode: null,
    innerHTML: '',
    textContent: '',
    value: '',
    checked: false,
    scrollTop: 0,
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] || null; },
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      child.parentNode = null;
    },
    remove() { if (this.parentNode) this.parentNode.removeChild(this); },
    addEventListener() {},
    querySelector(sel) {
      if (sel === '#listPane') return byId.listPane;
      return null;
    },
    querySelectorAll() { return []; }
  };
  el.classList = makeClassList(el);
  return el;
}

const byId = {
  tabBar: makeEl('div', 'tabBar'),
  tabPanels: makeEl('div', 'tabPanels'),
  emptyWorkspace: makeEl('div', 'emptyWorkspace'),
  listPane: makeEl('section', 'listPane'),
  listBody: makeEl('div', 'listBody'),
  mailSubbar: makeEl('div', 'mailSubbar'),
  sidebar: makeEl('aside', 'sidebar'),
  toastRoot: makeEl('div', 'toastRoot')
};
const heroBtn = makeEl('button', '');
const tbBtn = makeEl('button', '');
const toasts = [];
byId.toastRoot.appendChild = function (child) {
  toasts.push(child.textContent || '');
  return child;
};

let syncPhase = 'running';
let latestMailVersion = 1;

function bootData() {
  const total = latestMailVersion === 1 ? 1 : (latestMailVersion === 2 ? 3 : 4);
  const latestId = latestMailVersion === 1 ? 201 : (latestMailVersion === 2 ? 202 : 203);
  return {
    accounts: [{ id: 1, name: '主账号', email: 'me@ex.com', protocol: 'imap', last_sync: 100 }],
    folders: [{ id: 3, account_id: 1, name: '收件箱', kind: 'inbox', unread: total, total: total, starred: 0 }],
    unread: { total: total, latest_id: latestId, per_account: { 1: total } },
    sync: {
      '1': syncPhase === 'running'
        ? { seq: 1, running: true, busy: true, stage: '同步中', current: 0, total: 2 }
        : { seq: 1, running: false, busy: false, stage: '完成', current: 2, total: 2, result: { fetched: 2 } }
    }
  };
}

function messagesData() {
  const items = [
    { id: 201, account_id: 1, folder_id: 3, subject: '旧邮件', sender: 'a@ex.com', date_ts: 100, is_read: 0, is_starred: 0, has_attachments: 0 }
  ];
  if (latestMailVersion >= 2) {
    items.unshift({ id: 202, account_id: 1, folder_id: 3, subject: '刚收到的新邮件', sender: 'b@ex.com', date_ts: 200, is_read: 0, is_starred: 0, has_attachments: 0 });
  }
  if (latestMailVersion >= 3) {
    items.unshift({ id: 203, account_id: 1, folder_id: 3, subject: '第三封新邮件', sender: 'c@ex.com', date_ts: 300, is_read: 0, is_starred: 0, has_attachments: 0 });
  }
  return { items: items, total: items.length, page: 1, size: 50 };
}

const doc = {
  title: '肥牛邮箱',
  body: makeEl('body'),
  getElementById: (id) => byId[id] || null,
  querySelector: (sel) => {
    if (sel.startsWith('#')) return byId[sel.slice(1)] || null;
    if (sel === '[data-act="hero-sync"]') return heroBtn;
    if (sel === '[data-sync-btn="toolbar"]') return tbBtn;
    return null;
  },
  querySelectorAll: () => [],
  createElement: (tag) => makeEl(tag),
  addEventListener: () => {}
};

const win = {
  self: 1,
  top: 1,
  __FNMAIL_VERSION__: '1.3.2',
  addEventListener: () => {},
  matchMedia: () => ({ matches: false })
};

const ctx = {
  window: win,
  document: doc,
  localStorage: { getItem: () => 'tok-test', setItem: () => {}, removeItem: () => {} },
  sessionStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  location: { pathname: '/', search: '', hash: '', origin: 'http://localhost', href: 'http://localhost/' },
  history: { replaceState: () => {} },
  navigator: {},
  URL: URL,
  URLSearchParams: URLSearchParams,
  fetch: async (url, opts) => {
    const method = (opts && opts.method) || 'GET';
    const path = new URL(String(url), 'http://localhost').pathname;
    let payload = {};
    if (path === '/api/accounts/1/sync' && method === 'POST') {
      payload = { ok: true, started: true, state: { seq: 1, running: true, busy: true, stage: '准备中', current: 0, total: 0 } };
    } else if (path === '/api/accounts/1/sync' && method === 'GET') {
      payload = {
        state: syncPhase === 'running'
          ? { seq: 1, running: true, busy: true, stage: '同步中', current: 1, total: 2 }
          : { seq: 1, running: false, busy: false, stage: '完成', current: 2, total: 2, result: { fetched: 2 } }
      };
    } else if (path === '/api/bootstrap') {
      payload = bootData();
    } else if (path === '/api/messages') {
      payload = messagesData();
    }
    return { ok: true, status: 200, text: async () => JSON.stringify(payload) };
  },
  console: console,
  Promise: Promise,
  Object: Object,
  Array: Array,
  Number: Number,
  String: String,
  Boolean: Boolean,
  Date: Date,
  Math: Math,
  JSON: JSON,
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
  setInterval: () => 1,
  clearInterval: () => {}
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(%s, 'utf8'), ctx);

(async () => {
  ctx.state.token = 'tok-test';
  ctx.applyBoot(bootData());
  ctx.state.target = { accountId: 1, folderId: null, kind: 'inbox' };
  await ctx.loadMessages();
  if (!byId.listBody.innerHTML.includes('旧邮件')) {
    throw new Error('Initial list should show 旧邮件');
  }

  // 1. 触发收信后立即记录 running 状态与 UI 指示，绝不丢弃返回状态
  await ctx.triggerMailSync([1]);
  if (!ctx.state.boot.sync['1'] || !ctx.state.boot.sync['1'].running) {
    throw new Error('triggerMailSync must persist running state immediately');
  }
  if (!ctx.state.lastBusy || !tbBtn.textContent.includes('收信中')) {
    throw new Error('Toolbar button should show 收信中 during sync');
  }
  if (!byId.mailSubbar.innerHTML.includes('sync-live-pill')) {
    throw new Error('mailSubbar should show live sync pill during sync');
  }

  // 2. 模拟后端收信完成并新增邮件，pollSync 必须自动刷新收件箱并弹出完成提示
  syncPhase = 'done';
  latestMailVersion = 2;
  await ctx.pollSync();
  await new Promise((r) => setTimeout(r, 20));
  if (!byId.listBody.innerHTML.includes('刚收到的新邮件')) {
    throw new Error('pollSync must auto-refresh #listBody with newly fetched mail');
  }
  if (tbBtn.textContent !== '📥 收信') {
    throw new Error('Toolbar button should reset after sync completion, got: ' + tbBtn.textContent);
  }
  if (!toasts.some((t) => t.includes('新收到 2 封邮件'))) {
    throw new Error('Completion toast missing, got: ' + JSON.stringify(toasts));
  }

  // 3. 模拟新邮件到达后调用 reload()，必须同步刷新 #listBody（绝不污染 mailSig）
  latestMailVersion = 3;
  await ctx.reload();
  await new Promise((r) => setTimeout(r, 20));
  if (!byId.listBody.innerHTML.includes('第三封新邮件')) {
    throw new Error('reload() must refresh #listBody when mailboxSignature/latest_id changes');
  }
  ctx.stopTimers();
  console.log('SYNC_REFRESH_OK');
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
""" % json.dumps(app_js)
        out = subprocess.check_output(["node", "-e", script], text=True).strip()
        self.assertEqual(out, "SYNC_REFRESH_OK")


class TestGoogleOfficeIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fnmail_google_")
        self.ctx = make_test_context(self.tmp)
        self.ctx.set_password("testpass123")
        self.ctx.sync_manager = mock.Mock()
        self.ctx.sync_manager.state.return_value = {}

        class BoundHandler(server_main.Handler):
            pass

        BoundHandler.ctx = self.ctx
        self.server = server_main.ThreadingHTTPServer(("127.0.0.1", 0), BoundHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.token = self.ctx.issue_token()

        # 构造带 .docx 与 .xlsx 附件的测试邮件
        self.acc_id = repo.create_account(
            self.ctx,
            {
                "name": "测试账号",
                "email": "me@example.com",
                "protocol": "imap",
                "in_host": "imap.example.com",
                "out_host": "smtp.example.com",
                "in_password": "pw",
            },
        )
        from email.mime.base import MIMEBase
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
        from email import encoders

        msg = MIMEMultipart("mixed")
        msg["From"] = "Alice <alice@example.com>"
        msg["To"] = "me@example.com"
        msg["Subject"] = "季度报告附件"
        msg["Message-ID"] = "<google-test-1@example.com>"
        msg.attach(MIMEText("请查收附件并修订。", "plain", "utf-8"))

        doc_part = MIMEBase("application", "vnd.openxmlformats-officedocument.wordprocessingml.document")
        doc_part.set_payload(b"ORIG_DOCX_BYTES")
        encoders.encode_base64(doc_part)
        doc_part.add_header("Content-Disposition", "attachment", filename="report.docx")
        msg.attach(doc_part)

        xls_part = MIMEBase("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        xls_part.set_payload(b"ORIG_XLSX_BYTES")
        encoders.encode_base64(xls_part)
        xls_part.add_header("Content-Disposition", "attachment", filename="budget.xlsx")
        msg.attach(xls_part)

        inbox = repo.find_folder(self.ctx, self.acc_id, kind="inbox")
        raw_msg = msg.as_bytes()
        parsed_msg = mailparser.parse_message(raw_msg)
        self.msg_id, _ = repo.store_message(self.ctx, self.acc_id, inbox["id"], "inbox", "g1", parsed_msg, raw_msg)
        detail = server_main.message_detail(self.ctx, self.msg_id)
        by_name = {a["filename"]: a["part_index"] for a in detail["attachments"]}
        self.docx_idx = by_name["report.docx"]
        self.xlsx_idx = by_name["budget.xlsx"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.ctx.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _req(self, method, path, body=None, auth=True, headers=None, raw_resp=False):
        import urllib.error
        import urllib.request

        req_headers = {"X-Requested-With": "FeiniuMail"}
        if auth:
            req_headers["Authorization"] = "Bearer " + self.token
        data = None
        if body is not None:
            req_headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path), data=data, headers=req_headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read()
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                if raw_resp:
                    return resp.status, hdrs, raw
                return resp.status, hdrs, json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            hdrs = {k.lower(): v for k, v in exc.headers.items()}
            if raw_resp:
                return exc.code, hdrs, raw
            return exc.code, hdrs, json.loads(raw.decode("utf-8")) if raw else {}

    def test_config_encryption_and_dual_oauth_flows_and_refresh(self):
        import google_office

        # 1. 通过 client_json 保存配置，确认密文落库且不回传明文
        client_json = json.dumps({
            "installed": {
                "client_id": "12345.apps.googleusercontent.com",
                "client_secret": "TOP_SECRET_VALUE",
            }
        })
        st, _, data = self._req(
            "POST",
            "/api/google/config",
            body={"client_json": client_json, "proxy_url": "http://192.168.1.9:7890"},
        )
        self.assertEqual(st, 200)
        self.assertTrue(data["google"]["configured"])
        self.assertTrue(data["google"]["has_client_secret"])
        self.assertNotIn("TOP_SECRET_VALUE", json.dumps(data))

        raw_meta = self.ctx.db.meta_get(google_office.CONFIG_META_KEY)
        self.assertNotIn("TOP_SECRET_VALUE", raw_meta)
        self.assertIn("v1$", raw_meta)

        st_boot, _, boot = self._req("GET", "/api/bootstrap")
        self.assertEqual(st_boot, 200)
        self.assertIn("google", boot)
        self.assertNotIn("TOP_SECRET_VALUE", json.dumps(boot))

        # 非法代理协议被拒
        st_bad_proxy, _, _ = self._req("POST", "/api/google/config", body={"proxy_url": "ftp://bad:21"})
        self.assertEqual(st_bad_proxy, 400)

        # 2. Device Flow: pending -> authorized
        poll_calls = {"n": 0}

        def fake_http(ctx, method, url, headers=None, data=None, timeout=45):
            if url == google_office.OAUTH_DEVICE_CODE_URL:
                return 200, {}, json.dumps({
                    "device_code": "dev-code-1",
                    "user_code": "ABCD-EFGH",
                    "verification_url": "https://www.google.com/device",
                    "interval": 5,
                    "expires_in": 1800,
                }).encode("utf-8")
            if url == google_office.OAUTH_TOKEN_URL:
                body_str = (data or b"").decode("utf-8")
                if "code=no-drive-code" in body_str:
                    return 200, {}, json.dumps({
                        "access_token": "no-drive",
                        "scope": "openid email",
                        "expires_in": 3600,
                    }).encode("utf-8")
                if "device_code" in body_str:
                    poll_calls["n"] += 1
                    if poll_calls["n"] == 1:
                        return 400, {}, json.dumps({"error": "authorization_pending"}).encode("utf-8")
                    return 200, {}, json.dumps({
                        "access_token": "acc-device-1",
                        "refresh_token": "ref-device-1",
                        "scope": google_office.GOOGLE_SCOPES,
                        "expires_in": 3600,
                    }).encode("utf-8")
                if "grant_type=authorization_code" in body_str:
                    return 200, {}, json.dumps({
                        "access_token": "acc-web-1",
                        "refresh_token": "ref-web-1",
                        "scope": google_office.GOOGLE_SCOPES,
                        "expires_in": 3600,
                    }).encode("utf-8")
                if "grant_type=refresh_token" in body_str:
                    self.assertIn("refresh_token=ref-web-1", body_str)
                    return 200, {}, json.dumps({
                        "access_token": "acc-refreshed-2",
                        "scope": google_office.GOOGLE_SCOPES,
                        "expires_in": 3600,
                    }).encode("utf-8")
            if url == google_office.DRIVE_ABOUT_URL:
                return 200, {}, json.dumps({"user": {"emailAddress": "user@gmail.com"}}).encode("utf-8")
            if url == google_office.OAUTH_USERINFO_URL:
                return 200, {}, json.dumps({"email": "user@gmail.com"}).encode("utf-8")
            raise AssertionError("Unexpected mock URL: %s %s" % (method, url))

        with mock.patch.object(google_office, "_http_request", side_effect=fake_http):
            self.assertEqual(google_office.GOOGLE_SCOPES, "https://www.googleapis.com/auth/drive.file")
            st_d, _, d_info = self._req("POST", "/api/google/oauth/device/start", body={})
            self.assertEqual(st_d, 200)
            self.assertEqual(d_info["user_code"], "ABCD-EFGH")

            st_p1, _, p1 = self._req("POST", "/api/google/oauth/device/poll", body={"device_code": "dev-code-1"})
            self.assertEqual(st_p1, 200)
            self.assertEqual(p1["status"], "pending")

            st_p2, _, p2 = self._req("POST", "/api/google/oauth/device/poll", body={"device_code": "dev-code-1"})
            self.assertEqual(st_p2, 200)
            self.assertEqual(p2["status"], "authorized")
            self.assertEqual(p2["google"]["user_email"], "user@gmail.com")

            # 3. Web / Loopback Auth Code Flow + state CSRF 校验 + 自动回调 HTML
            st_w, _, w_info = self._req(
                "POST", "/api/google/oauth/web/start", body={"redirect_uri": "http://127.0.0.1"}
            )
            self.assertEqual(st_w, 200)
            state_val = w_info["state"]

            # 伪造 state 必须被拒绝
            st_bad_state, _, _ = self._req(
                "POST",
                "/api/google/oauth/web/exchange",
                body={"code_or_url": "http://127.0.0.1/?state=bad.sig&code=abc", "verify_state": True},
            )
            self.assertEqual(st_bad_state, 400)

            # 缺失 drive.file 权限的令牌必须被拒绝并给出勾选提醒
            pasted_no_drive = "http://127.0.0.1/?state=%s&code=no-drive-code" % urllib.parse.quote(state_val, safe="")
            st_nd, _, nd_res = self._req(
                "POST",
                "/api/google/oauth/web/exchange",
                body={"code_or_url": pasted_no_drive, "verify_state": True},
            )
            self.assertEqual(st_nd, 400)
            self.assertIn("drive.file", nd_res.get("error", ""))

            # 粘贴完整回调 URL 兑换成功
            pasted = "http://127.0.0.1/?state=%s&code=good-auth-code" % urllib.parse.quote(state_val, safe="")
            st_ex, _, ex_res = self._req(
                "POST",
                "/api/google/oauth/web/exchange",
                body={"code_or_url": pasted, "verify_state": True},
            )
            self.assertEqual(st_ex, 200)
            self.assertTrue(ex_res["google"]["authorized"])

            # /api/google/oauth/callback 返回含 postMessage 的 HTML
            cb_uri = "http://127.0.0.1:%d/api/google/oauth/callback" % self.port
            _, _, w_cb = self._req("POST", "/api/google/oauth/web/start", body={"redirect_uri": cb_uri})
            st_cb, cb_hdrs, cb_body = self._req(
                "GET",
                "/api/google/oauth/callback?state=%s&code=cb-code" % urllib.parse.quote(w_cb["state"], safe=""),
                auth=False,
                raw_resp=True,
            )
            self.assertEqual(st_cb, 200)
            self.assertIn("text/html", cb_hdrs.get("content-type", ""))
            self.assertIn("fnmail-google-auth", cb_body.decode("utf-8"))

            # 4. Access Token 过期自动通过 refresh_token 续期
            tok_meta = json.loads(self.ctx.db.meta_get(google_office.TOKEN_META_KEY))
            tok_meta["expires_at"] = int(time.time()) - 10
            self.ctx.db.meta_set(google_office.TOKEN_META_KEY, json.dumps(tok_meta))
            new_tok = google_office.get_valid_access_token(self.ctx)
            self.assertEqual(new_tok, "acc-refreshed-2")

    def test_upload_reuse_export_fallback_stage_mail_save_nas_and_delete(self):
        import google_office
        import mailsend

        google_office.save_config(self.ctx, {"client_id": "cid-1", "client_secret": "csec-1"})
        google_office._save_token_record(
            self.ctx,
            access_token="valid-access-tok",
            refresh_token="valid-refresh-tok",
            expires_at=int(time.time()) + 3600,
            user_email="owner@gmail.com",
        )

        uploads = []
        deleted_ids = []
        export_mode = {"large": False, "content": b"EDITED_DOCX_V2"}
        remote_files = {}

        def fake_drive(ctx, method, url, headers=None, data=None, timeout=45):
            if method == "GET" and url.startswith(google_office.DRIVE_FILES_URL + "?"):
                return 200, {}, json.dumps({"files": [{"id": "folder-1", "name": "FeiniuMail 在线编辑"}]}).encode("utf-8")
            if method == "POST" and url.startswith(google_office.DRIVE_UPLOAD_URL):
                fid = "gfile-%d" % (len(uploads) + 1)
                uploads.append({"url": url, "headers": headers or {}, "data": data or b"", "fid": fid})
                remote_files[fid] = {
                    "id": fid,
                    "name": "report",
                    "mimeType": "application/vnd.google-apps.document",
                    "trashed": False,
                    "modifiedTime": "2026-12-21T15:00:00Z",
                }
                return 200, {}, json.dumps(remote_files[fid]).encode("utf-8")
            if method == "GET" and "/export?" in url:
                if export_mode["large"]:
                    return 403, {}, json.dumps({
                        "error": {
                            "message": "This file is too large to be exported.",
                            "errors": [{"reason": "exportSizeLimitExceeded"}],
                        }
                    }).encode("utf-8")
                return 200, {}, export_mode["content"]
            if method == "GET" and "fields=exportLinks" in url:
                docx_mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                return 200, {}, json.dumps({
                    "exportLinks": {docx_mime: "https://docs.google.com/export-large-direct/gfile-1"}
                }).encode("utf-8")
            if method == "GET" and url.startswith("https://docs.google.com/export-large-direct/"):
                self.assertEqual((headers or {}).get("Authorization"), "Bearer valid-access-tok")
                return 200, {}, b"LARGE_EXPORT_STREAM_BYTES"
            if method == "GET" and url.startswith(google_office.DRIVE_FILES_URL + "/"):
                fid = url.split(google_office.DRIVE_FILES_URL + "/", 1)[1].split("?", 1)[0]
                if fid == "folder-1":
                    return 200, {}, json.dumps({"id": "folder-1", "trashed": False}).encode("utf-8")
                if fid in remote_files:
                    return 200, {}, json.dumps(remote_files[fid]).encode("utf-8")
                return 404, {}, b"{}"
            if method == "DELETE" and url.startswith(google_office.DRIVE_FILES_URL + "/"):
                fid = url.split(google_office.DRIVE_FILES_URL + "/", 1)[1].split("?", 1)[0]
                deleted_ids.append(fid)
                remote_files.pop(fid, None)
                return 204, {}, b""
            raise AssertionError("Unexpected Drive URL: %s %s" % (method, url))

        with mock.patch.object(google_office, "_http_request", side_effect=fake_drive):
            # 1. 首次上传并转换 .docx -> Google Docs
            st1, _, s1 = self._req("POST", "/api/messages/%d/parts/%d/google-open" % (self.msg_id, self.docx_idx), body={})
            self.assertEqual(st1, 200)
            self.assertFalse(s1["reused"])
            self.assertEqual(s1["session"]["google_kind"], "doc")
            self.assertEqual(s1["session"]["google_file_id"], "gfile-1")
            self.assertIn(b"application/vnd.google-apps.document", uploads[0]["data"])
            self.assertIn(b"ORIG_DOCX_BYTES", uploads[0]["data"])
            session_id = s1["session"]["id"]
            dl_ticket = s1["download_ticket"]

            # 2. 再次打开自动复用同一云端文件
            st2, _, s2 = self._req("POST", "/api/messages/%d/parts/%d/google-open" % (self.msg_id, self.docx_idx), body={})
            self.assertEqual(st2, 200)
            self.assertTrue(s2["reused"])
            self.assertEqual(len(uploads), 1)

            # 3. force_new=True 重新上传创建新副本
            st3, _, s3 = self._req(
                "POST", "/api/messages/%d/parts/%d/google-open" % (self.msg_id, self.docx_idx), body={"force_new": True}
            )
            self.assertEqual(st3, 200)
            self.assertFalse(s3["reused"])
            self.assertEqual(len(uploads), 2)

            # 4. 原生无 Bearer/Cookie 下载依赖 _gt 签名票据
            st_no_auth, _, _ = self._req("GET", "/api/google/sessions/%d/download?format=docx" % session_id, auth=False)
            self.assertEqual(st_no_auth, 401)
            st_dl, dl_hdrs, dl_bytes = self._req(
                "GET",
                "/api/google/sessions/%d/download?format=docx&filename=revised.docx&_gt=%s"
                % (session_id, urllib.parse.quote(dl_ticket, safe="")),
                auth=False,
                raw_resp=True,
            )
            self.assertEqual(st_dl, 200)
            self.assertEqual(dl_bytes, b"EDITED_DOCX_V2")
            self.assertIn("revised.docx", dl_hdrs.get("content-disposition", ""))

            # 5. 大于 10MB exportSizeLimitExceeded 自动回退到 exportLinks
            export_mode["large"] = True
            st_lg, _, lg_bytes = self._req(
                "GET",
                "/api/google/sessions/%d/download?format=docx&_gt=%s"
                % (session_id, urllib.parse.quote(dl_ticket, safe="")),
                auth=False,
                raw_resp=True,
            )
            self.assertEqual(st_lg, 200)
            self.assertEqual(lg_bytes, b"LARGE_EXPORT_STREAM_BYTES")
            export_mode["large"] = False

            # 6. stage-mail -> mailsend.build_mime_message & save_draft（零 Base64 回传）
            st_stg, _, staged = self._req(
                "POST",
                "/api/google/sessions/%d/stage-mail" % session_id,
                body={"format": "docx", "filename": "最终版报告.docx"},
            )
            self.assertEqual(st_stg, 200)
            self.assertRegex(staged["staged_id"], r"^[0-9a-f]{32}$")
            self.assertEqual(staged["size"], len(b"EDITED_DOCX_V2"))

            # 非法 staged_id 严禁路径穿越
            with self.assertRaises(mailsend.SendError):
                mailsend._collect_attachments(self.ctx, {"attachments": [{"staged_id": "../../etc/passwd"}]})

            draft_res = mailsend.save_draft(
                self.ctx,
                self.acc_id,
                {
                    "to": ["alice@example.com"],
                    "subject": "Re: 季度报告附件",
                    "text": "已修改完毕，请查收附件。",
                    "attachments": [staged],
                },
            )
            draft_row = repo.get_message(self.ctx, draft_res["message_id"])
            draft_eml = self.ctx.blobs.read(draft_row["eml_path"])
            parsed_draft = mailparser.parse_message(draft_eml)
            self.assertEqual(len(parsed_draft["attachments"]), 1)
            part_payload = mailparser.part_payload_safe(draft_eml, parsed_draft["attachments"][0]["part_index"])
            self.assertEqual(part_payload["data"], b"EDITED_DOCX_V2")

            # 7. save-nas：默认保存、自动编号、覆盖写入、以及路径穿越/保留目录拦截
            st_nas1, _, n1 = self._req(
                "POST",
                "/api/google/sessions/%d/save-nas" % session_id,
                body={"format": "docx", "filename": "report.docx"},
            )
            self.assertEqual(st_nas1, 200)
            self.assertEqual(n1["rel_path"], "编辑保存/report.docx")
            with open(n1["path"], "rb") as fh:
                self.assertEqual(fh.read(), b"EDITED_DOCX_V2")

            export_mode["content"] = b"EDITED_DOCX_V3"
            st_nas2, _, n2 = self._req(
                "POST",
                "/api/google/sessions/%d/save-nas" % session_id,
                body={"format": "docx", "filename": "report.docx", "overwrite": False},
            )
            self.assertEqual(st_nas2, 200)
            self.assertEqual(n2["rel_path"], "编辑保存/report (1).docx")

            st_nas3, _, n3 = self._req(
                "POST",
                "/api/google/sessions/%d/save-nas" % session_id,
                body={"format": "docx", "filename": "report.docx", "overwrite": True},
            )
            self.assertEqual(st_nas3, 200)
            self.assertEqual(n3["rel_path"], "编辑保存/report.docx")
            with open(n3["path"], "rb") as fh:
                self.assertEqual(fh.read(), b"EDITED_DOCX_V3")

            for bad_sub in ("../outside", "/etc", ".open_cache", "1/2026"):
                st_bad, _, _ = self._req(
                    "POST",
                    "/api/google/sessions/%d/save-nas" % session_id,
                    body={"format": "docx", "subfolder": bad_sub},
                )
                self.assertEqual(st_bad, 400, "Expected 400 for subfolder %r" % bad_sub)

            # 8. 删除云端副本
            st_del, _, _ = self._req("DELETE", "/api/google/sessions/%d" % session_id)
            self.assertEqual(st_del, 200)
            self.assertIn("gfile-1", deleted_ids)
            st_after, _, _ = self._req("GET", "/api/google/sessions/%d" % session_id)
            self.assertEqual(st_after, 404)


class TestWpsOfficeIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fnmail_wps_")
        self.ctx = make_test_context(self.tmp)
        self.ctx.set_password("testpass123")
        self.ctx.sync_manager = mock.Mock()
        self.ctx.sync_manager.state.return_value = {}

        class BoundHandler(server_main.Handler):
            pass

        BoundHandler.ctx = self.ctx
        self.server = server_main.ThreadingHTTPServer(("127.0.0.1", 0), BoundHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.token = self.ctx.issue_token()

        self.acc_id = repo.create_account(
            self.ctx,
            {
                "name": "测试账号",
                "email": "me@example.com",
                "protocol": "imap",
                "in_host": "imap.example.com",
                "out_host": "smtp.example.com",
                "in_password": "pw",
            },
        )
        from email.mime.base import MIMEBase
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
        from email import encoders

        msg = MIMEMultipart("mixed")
        msg["From"] = "Alice <alice@example.com>"
        msg["To"] = "me@example.com"
        msg["Subject"] = "金山文档测试邮件"
        msg["Message-ID"] = "<wps-test-1@example.com>"
        msg.attach(MIMEText("请查收并修订附件。", "plain", "utf-8"))

        doc_part = MIMEBase("application", "vnd.openxmlformats-officedocument.wordprocessingml.document")
        doc_part.set_payload(b"ORIG_DOCX_BYTES")
        encoders.encode_base64(doc_part)
        doc_part.add_header("Content-Disposition", "attachment", filename="report.docx")
        msg.attach(doc_part)

        xls_part = MIMEBase("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        xls_part.set_payload(b"ORIG_XLSX_BYTES")
        encoders.encode_base64(xls_part)
        xls_part.add_header("Content-Disposition", "attachment", filename="budget.xlsx")
        msg.attach(xls_part)

        inbox = repo.find_folder(self.ctx, self.acc_id, kind="inbox")
        raw_msg = msg.as_bytes()
        parsed_msg = mailparser.parse_message(raw_msg)
        self.msg_id, _ = repo.store_message(self.ctx, self.acc_id, inbox["id"], "inbox", "w1", parsed_msg, raw_msg)
        detail = server_main.message_detail(self.ctx, self.msg_id)
        by_name = {a["filename"]: a["part_index"] for a in detail["attachments"]}
        self.docx_idx = by_name["report.docx"]
        self.xlsx_idx = by_name["budget.xlsx"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.ctx.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _req(self, method, path, body=None, auth=True, headers=None, raw_resp=False):
        import urllib.error
        import urllib.request

        req_headers = {"X-Requested-With": "FeiniuMail"}
        if auth:
            req_headers["Authorization"] = "Bearer " + self.token
        data = None
        if body is not None:
            req_headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path), data=data, headers=req_headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read()
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                if raw_resp:
                    return resp.status, hdrs, raw
                return resp.status, hdrs, json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            hdrs = {k.lower(): v for k, v in exc.headers.items()}
            if raw_resp:
                return exc.code, hdrs, raw
            return exc.code, hdrs, json.loads(raw.decode("utf-8")) if raw else {}

    def _raw_url_get(self, full_url):
        import urllib.error
        import urllib.request

        req = urllib.request.Request(full_url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def _wps_cb_req(
        self,
        method,
        path,
        body_bytes=b"",
        content_type="",
        app_id="wo-app-1",
        app_secret="WO_TOP_SECRET",
        bad_sig=False,
    ):
        import email.utils
        import hashlib
        import urllib.error
        import urllib.request

        date_hdr = email.utils.formatdate(usegmt=True)
        if body_bytes:
            md5_hdr = hashlib.md5(body_bytes).hexdigest().lower()
        else:
            md5_hdr = hashlib.md5(path.encode("utf-8")).hexdigest().lower()
        sig_ctype = content_type if method.upper() != "GET" else ""
        sig = hashlib.sha1((app_secret + md5_hdr + sig_ctype + date_hdr).encode("utf-8")).hexdigest().lower()
        if bad_sig:
            sig = "0" * 40

        headers = {
            "Date": date_hdr,
            "Content-Md5": md5_hdr,
            "Authorization": "WPS-2:%s:%s" % (app_id, sig),
        }
        if content_type:
            headers["Content-Type"] = content_type

        data = body_bytes if body_bytes else None
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path),
            data=data,
            headers=headers,
            method=method.upper(),
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read()
                return resp.status, json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            return exc.code, json.loads(raw.decode("utf-8")) if raw else {}

    def test_wps365_v7_oauth_refresh_kso1_open_export_stage_save_nas_and_delete(self):
        import hashlib
        import hmac
        import mailsend
        import wps_office

        # 1. 保存默认 v7 配置，验证旧版 1.4.0 scopes 自动迁移且不包含 kso.user_base.read，AppKey 加密存储
        st_cfg, _, cfg_res = self._req(
            "POST",
            "/api/wps/config",
            body={
                "mode": "kdocs",
                "kdocs_app_id": "AK2026TEST",
                "kdocs_app_key": "WPS365_SECRET",
                "kdocs_scopes": wps_office.LEGACY_KDOCS_SCOPES,
                "kdocs_redirect_uri": "http://192.168.50.177:7300/api/wps/oauth/callback",
            },
        )
        self.assertEqual(st_cfg, 200)
        self.assertEqual(cfg_res["wps"]["kdocs_api_version"], "v7")
        self.assertEqual(cfg_res["wps"]["kdocs_scopes"], "kso.drive.readwrite,kso.file.readwrite")
        self.assertNotIn("kso.user_base.read", cfg_res["wps"]["kdocs_scopes"])
        self.assertEqual(cfg_res["wps"]["kdocs_redirect_uri"], "http://192.168.50.177:7300/api/wps/oauth/callback")
        self.assertTrue(cfg_res["wps"]["configured"])
        self.assertTrue(cfg_res["wps"]["has_kdocs_app_key"])
        self.assertNotIn("WPS365_SECRET", json.dumps(cfg_res))

        raw_meta = self.ctx.db.meta_get(wps_office.CONFIG_META_KEY)
        self.assertNotIn("WPS365_SECRET", raw_meta)
        self.assertIn("v1$", raw_meta)

        st_boot, _, boot = self._req("GET", "/api/bootstrap")
        self.assertEqual(st_boot, 200)
        self.assertIn("wps", boot)
        self.assertNotIn("WPS365_SECRET", json.dumps(boot))

        # 验证已存放在数据库中的旧 1.4.0 config 读取时也会自动迁移 scopes
        legacy_raw = json.loads(raw_meta)
        legacy_raw.pop("kdocs_api_version", None)
        legacy_raw["kdocs_scopes"] = wps_office.LEGACY_KDOCS_SCOPES
        self.ctx.db.meta_set(wps_office.CONFIG_META_KEY, json.dumps(legacy_raw))
        self.assertEqual(wps_office.get_config(self.ctx)["kdocs_api_version"], "v7")
        self.assertEqual(wps_office.get_config(self.ctx)["kdocs_scopes"], "kso.drive.readwrite,kso.file.readwrite")

        uploaded_blobs = []
        deleted_refs = []
        token_requests = []
        kso_state = {"require_sign": True, "signed_ok": 0}
        meta_calls = {"n": 0}

        def fake_http(ctx, method, url, headers=None, data=None, timeout=45):
            hdrs = {k.lower(): v for k, v in (headers or {}).items()}
            if url == wps_office.WPS365_TOKEN_URL and method == "POST":
                self.assertEqual(hdrs.get("content-type"), "application/x-www-form-urlencoded")
                form = urllib.parse.parse_qs((data or b"").decode("utf-8"))
                token_requests.append(form)
                gt = (form.get("grant_type") or [""])[0]
                if gt == "authorization_code":
                    self.assertEqual((form.get("client_id") or [""])[0], "AK2026TEST")
                    self.assertEqual((form.get("client_secret") or [""])[0], "WPS365_SECRET")
                    self.assertTrue((form.get("redirect_uri") or [""])[0])
                    return 200, {}, json.dumps({
                        "access_token": "v7-acc-1",
                        "refresh_token": "v7-ref-1",
                        "expires_in": 7200,
                        "token_type": "bearer",
                    }).encode("utf-8")
                if gt == "refresh_token":
                    self.assertEqual((form.get("refresh_token") or [""])[0], "v7-ref-1")
                    return 200, {}, json.dumps({
                        "access_token": "v7-acc-refreshed",
                        "refresh_token": "v7-ref-2",
                        "expires_in": 7200,
                        "token_type": "bearer",
                    }).encode("utf-8")
                raise AssertionError("Unexpected grant_type: %s" % gt)

            if url.startswith(wps_office.WPS365_API_BASE + "/"):
                if kso_state["require_sign"] and "x-kso-authorization" not in hdrs:
                    return 401, {}, json.dumps({"code": 401000001, "msg": "missing KSO-1 signature"}).encode("utf-8")
                if "x-kso-authorization" in hdrs:
                    parsed = urllib.parse.urlparse(url)
                    uri = parsed.path + (("?" + parsed.query) if parsed.query else "")
                    kso_date = hdrs["x-kso-date"]
                    ctype = hdrs.get("content-type", "")
                    body_sha = hashlib.sha256(data).hexdigest().lower() if data else ""
                    sign_raw = "KSO-1" + method.upper() + uri + ctype + kso_date + body_sha
                    expected = hmac.new(b"WPS365_SECRET", sign_raw.encode("utf-8"), hashlib.sha256).hexdigest().lower()
                    self.assertEqual(hdrs["x-kso-authorization"], "KSO-1 AK2026TEST:" + expected)
                    kso_state["signed_ok"] += 1

                if method == "GET" and "/v7/drives?allotee_type=user" in url:
                    return 200, {}, json.dumps({
                        "code": 0,
                        "data": {
                            "items": [
                                {
                                    "id": "drv-101",
                                    "name": "我的云文档",
                                    "allotee_type": "user",
                                    "allotee_id": "uid-888",
                                    "created_by": {"id": "uid-888", "name": "肥牛测试用户"},
                                }
                            ]
                        },
                    }).encode("utf-8")
                if method == "POST" and url.endswith("/v7/drives/drv-101/files/0/request_upload"):
                    req_obj = json.loads((data or b"{}").decode("utf-8"))
                    self.assertEqual(req_obj["name"], "report.docx")
                    self.assertEqual(req_obj["hashes"][0]["type"], "sha256")
                    self.assertEqual(req_obj["parent_path"], [u"FeiniuMail 在线编辑"])
                    return 200, {}, json.dumps({
                        "code": 0,
                        "data": {
                            "upload_id": "up-123",
                            "store_request": {
                                "method": "PUT",
                                "url": "https://obs.kdocs.cn/upload/up-123",
                                "headers": [{"name": "X-Store-Token", "value": "tok-abc"}],
                            },
                        },
                    }).encode("utf-8")
                if method == "POST" and url.endswith("/v7/drives/drv-101/files/0/commit_upload"):
                    c_obj = json.loads((data or b"{}").decode("utf-8"))
                    self.assertEqual(c_obj["upload_id"], "up-123")
                    return 200, {}, json.dumps({
                        "code": 0,
                        "data": {
                            "id": "fid-900",
                            "drive_id": "drv-101",
                            "link_id": "lnk900",
                            "link_url": "https://www.kdocs.cn/l/lnk900",
                        },
                    }).encode("utf-8")
                if method == "GET" and "/v7/drives/drv-101/files/fid-900/meta" in url:
                    meta_calls["n"] += 1
                    return 200, {}, json.dumps({
                        "code": 0,
                        "data": {
                            "id": "fid-900",
                            "drive_id": "drv-101",
                            "link_id": "lnk900",
                            "link_url": "https://www.kdocs.cn/l/lnk900",
                        },
                    }).encode("utf-8")
                if method == "GET" and url.endswith("/v7/drives/drv-101/files/fid-900/download"):
                    return 200, {}, json.dumps({
                        "code": 0,
                        "data": {"url": "https://storage.kdocs.cn/v7/edited.docx"},
                    }).encode("utf-8")
                if method == "POST" and url.endswith("/v7/drives/drv-101/files/fid-900/delete"):
                    deleted_refs.append("drv-101:fid-900")
                    return 200, {}, json.dumps({"code": 0}).encode("utf-8")

            if method == "PUT" and url == "https://obs.kdocs.cn/upload/up-123":
                self.assertEqual(hdrs.get("x-store-token"), "tok-abc")
                uploaded_blobs.append(data or b"")
                return 200, {}, b""
            if method == "GET" and url == "https://storage.kdocs.cn/v7/edited.docx":
                return 200, {}, b"WPS365_EDITED_DOCX"
            raise AssertionError("Unexpected WPS v7 mock URL: %s %s" % (method, url))

        with mock.patch.object(wps_office, "_http_request", side_effect=fake_http):
            # 2. OAuth2 start -> openapi.wps.cn/oauth2/auth
            st_start, _, s_info = self._req(
                "POST", "/api/wps/oauth/web/start", body={"redirect_uri": "http://127.0.0.1"}
            )
            self.assertEqual(st_start, 200)
            self.assertIn("https://openapi.wps.cn/oauth2/auth?", s_info["auth_url"])
            parsed_auth = urllib.parse.parse_qs(urllib.parse.urlparse(s_info["auth_url"]).query)
            self.assertEqual(parsed_auth["response_type"], ["code"])
            self.assertEqual(parsed_auth["client_id"], ["AK2026TEST"])
            self.assertEqual(parsed_auth["scope"], ["kso.drive.readwrite,kso.file.readwrite"])
            self.assertEqual(parsed_auth["redirect_uri"], ["http://127.0.0.1"])

            # 伪造 state 必须被拒绝
            st_bad, _, _ = self._req(
                "POST",
                "/api/wps/oauth/web/exchange",
                body={
                    "code_or_url": "http://127.0.0.1/?state=forged.sig&code=abc",
                    "redirect_uri": "http://127.0.0.1",
                    "verify_state": True,
                },
            )
            self.assertEqual(st_bad, 400)

            # 手动粘贴回调 URL 兑换成功（并触发 KSO-1 自动重试发现 drive_id 与用户名）
            pasted = "http://127.0.0.1/?state=%s&code=good-v7-code" % urllib.parse.quote(s_info["state"], safe="")
            st_ex, _, ex_res = self._req(
                "POST",
                "/api/wps/oauth/web/exchange",
                body={"code_or_url": pasted, "redirect_uri": "http://127.0.0.1", "verify_state": True},
            )
            self.assertEqual(st_ex, 200)
            self.assertTrue(ex_res["wps"]["ready"])
            self.assertTrue(ex_res["wps"]["authorized"])
            self.assertEqual(ex_res["wps"]["user_name"], "肥牛测试用户")
            self.assertEqual(ex_res["wps"]["user_id"], "uid-888")
            self.assertGreaterEqual(kso_state["signed_ok"], 1)
            self.assertEqual(token_requests[0]["redirect_uri"], ["http://127.0.0.1"])

            # /api/wps/oauth/callback 自动回调：即使来自不同 Host/origin 也按 ticket 内的 redirect_uri 兑换，并含 BroadcastChannel
            cb_uri = "http://192.168.50.177:7300/api/wps/oauth/callback"
            _, _, cb_start = self._req("POST", "/api/wps/oauth/web/start", body={"redirect_uri": cb_uri})
            st_cb, cb_hdrs, cb_body = self._req(
                "GET",
                "/api/wps/oauth/callback?state=%s&code=cb-v7-code" % urllib.parse.quote(cb_start["state"], safe=""),
                auth=False,
                raw_resp=True,
            )
            self.assertEqual(st_cb, 200)
            self.assertIn("text/html", cb_hdrs.get("content-type", ""))
            cb_html = cb_body.decode("utf-8")
            self.assertIn("fnmail-wps-auth", cb_html)
            self.assertIn("BroadcastChannel", cb_html)
            self.assertEqual(token_requests[1]["redirect_uri"], [cb_uri])

            # 3. 令牌过期自动刷新并保存轮换后的 refresh_token
            tok_meta = json.loads(self.ctx.db.meta_get(wps_office.TOKEN_META_KEY))
            tok_meta["expires_at"] = int(time.time()) - 30
            self.ctx.db.meta_set(wps_office.TOKEN_META_KEY, json.dumps(tok_meta))
            self.assertEqual(wps_office.get_valid_kdocs_token(self.ctx), "v7-acc-refreshed")
            tok_after = wps_office._get_token_record(self.ctx)
            self.assertEqual(tok_after["refresh_token"], "v7-ref-2")
            self.assertEqual(tok_after["drive_id"], "drv-101")

            # 4. 三步上传打开附件并验证会话复用（复用走 /meta）
            st_open1, _, o1 = self._req(
                "POST", "/api/messages/%d/parts/%d/wps-open" % (self.msg_id, self.docx_idx), body={}
            )
            self.assertEqual(st_open1, 200)
            self.assertFalse(o1["reused"])
            self.assertEqual(o1["mode"], "kdocs")
            self.assertEqual(o1["session"]["wps_file_id"], "drv-101:fid-900")
            self.assertEqual(o1["session"]["edit_url"], "https://www.kdocs.cn/l/lnk900")
            self.assertEqual(uploaded_blobs, [b"ORIG_DOCX_BYTES"])
            session_id = o1["session"]["id"]
            dl_ticket = o1["download_ticket"]

            st_open2, _, o2 = self._req(
                "POST", "/api/messages/%d/parts/%d/wps-open" % (self.msg_id, self.docx_idx), body={}
            )
            self.assertEqual(st_open2, 200)
            self.assertTrue(o2["reused"])
            self.assertEqual(o2["session"]["id"], session_id)
            self.assertEqual(len(uploaded_blobs), 1)
            self.assertEqual(meta_calls["n"], 1)

            # 5. 免登录短票据下载（无票据必须 401）
            st_no_tk, _, _ = self._req("GET", "/api/wps/sessions/%d/download" % session_id, auth=False)
            self.assertEqual(st_no_tk, 401)
            st_dl, dl_hdrs, dl_bytes = self._req(
                "GET",
                "/api/wps/sessions/%d/download?_wt=%s" % (session_id, urllib.parse.quote(dl_ticket, safe="")),
                auth=False,
                raw_resp=True,
            )
            self.assertEqual(st_dl, 200)
            self.assertEqual(dl_bytes, b"WPS365_EDITED_DOCX")
            self.assertIn("report.docx", dl_hdrs.get("content-disposition", ""))

            # 6. stage-mail -> mailsend._collect_attachments 正确读取
            st_stg, _, staged = self._req(
                "POST", "/api/wps/sessions/%d/stage-mail" % session_id, body={"format": "docx"}
            )
            self.assertEqual(st_stg, 200)
            self.assertRegex(staged["staged_id"], r"^[0-9a-f]{32}$")
            collected = mailsend._collect_attachments(self.ctx, {"attachments": [staged]})
            self.assertEqual(len(collected), 1)
            self.assertEqual(collected[0]["data"], b"WPS365_EDITED_DOCX")

            # 7. save-nas 默认、自动编号、覆盖及路径穿越拦截
            st_n1, _, n1 = self._req(
                "POST", "/api/wps/sessions/%d/save-nas" % session_id, body={"format": "docx", "filename": "report.docx"}
            )
            self.assertEqual(st_n1, 200)
            self.assertEqual(n1["rel_path"], "编辑保存/report.docx")
            with open(n1["path"], "rb") as fh:
                self.assertEqual(fh.read(), b"WPS365_EDITED_DOCX")

            st_n2, _, n2 = self._req(
                "POST",
                "/api/wps/sessions/%d/save-nas" % session_id,
                body={"format": "docx", "filename": "report.docx", "overwrite": False},
            )
            self.assertEqual(st_n2, 200)
            self.assertEqual(n2["rel_path"], "编辑保存/report (1).docx")

            st_n3, _, n3 = self._req(
                "POST",
                "/api/wps/sessions/%d/save-nas" % session_id,
                body={"format": "docx", "filename": "report.docx", "overwrite": True},
            )
            self.assertEqual(st_n3, 200)
            self.assertEqual(n3["rel_path"], "编辑保存/report.docx")

            for bad_sub in ("../outside", ".open_cache"):
                st_bad_sub, _, _ = self._req(
                    "POST", "/api/wps/sessions/%d/save-nas" % session_id, body={"subfolder": bad_sub}
                )
                self.assertEqual(st_bad_sub, 400)

            # 8. 删除云端副本走 POST /v7/drives/{drive_id}/files/{file_id}/delete
            st_del, _, _ = self._req("DELETE", "/api/wps/sessions/%d" % session_id)
            self.assertEqual(st_del, 200)
            self.assertIn("drv-101:fid-900", deleted_refs)
            st_after, _, _ = self._req("GET", "/api/wps/sessions/%d" % session_id)
            self.assertEqual(st_after, 404)

    def test_legacy_kdocs_v1_compatibility(self):
        import wps_office

        st_cfg, _, cfg_res = self._req(
            "POST",
            "/api/wps/config",
            body={
                "mode": "kdocs",
                "kdocs_api_version": "v1",
                "kdocs_app_id": "kd-app-1",
                "kdocs_app_key": "KD_SECRET_KEY",
            },
        )
        self.assertEqual(st_cfg, 200)
        self.assertEqual(cfg_res["wps"]["kdocs_api_version"], "v1")
        self.assertEqual(cfg_res["wps"]["kdocs_scopes"], wps_office.LEGACY_KDOCS_SCOPES)

        deleted_tokens = []

        def fake_v1_http(ctx, method, url, headers=None, data=None, timeout=45):
            if url.startswith(wps_office.KDOCS_TOKEN_URL):
                return 200, {}, json.dumps({
                    "code": 0,
                    "data": {"access_token": "kd-acc-1", "refresh_token": "kd-ref-1", "expires_in": 3600},
                }).encode("utf-8")
            if url.startswith(wps_office.KDOCS_REFRESH_URL):
                return 200, {}, json.dumps({
                    "code": 0,
                    "data": {"access_token": "kd-acc-refreshed", "refresh_token": "kd-ref-2", "expires_in": 7200},
                }).encode("utf-8")
            if "/user/basic?" in url:
                return 200, {}, json.dumps({
                    "code": 0,
                    "data": {"id": {"open_id": "kd-u1"}, "nickname": "旧版金山用户"},
                }).encode("utf-8")
            if method == "POST" and "/personal/files/upload?" in url:
                return 200, {}, json.dumps({"code": 0, "data": {"id": {"open_id": "kd-file-1"}}}).encode("utf-8")
            if method == "GET" and "/url/with_edit_token?" in url:
                return 200, {}, json.dumps({
                    "code": 0,
                    "data": {"url": "https://www.kdocs.cn/l/kd-file-1?edit=1", "token": {"token": "edit-tok-1"}},
                }).encode("utf-8")
            if method == "GET" and "/download?" in url:
                return 200, {}, json.dumps({
                    "code": 0,
                    "data": {"url": "https://storage.kdocs.cn/files/edited.docx"},
                }).encode("utf-8")
            if method == "GET" and url == "https://storage.kdocs.cn/files/edited.docx":
                return 200, {}, b"KDOCS_V1_EDITED"
            if method == "DELETE" and "/personal/files/kd-file-1?" in url:
                deleted_tokens.append("kd-file-1")
                return 200, {}, json.dumps({"code": 0}).encode("utf-8")
            raise AssertionError("Unexpected legacy v1 mock URL: %s %s" % (method, url))

        with mock.patch.object(wps_office, "_http_request", side_effect=fake_v1_http):
            st_start, _, s_info = self._req(
                "POST", "/api/wps/oauth/web/start", body={"redirect_uri": "http://127.0.0.1"}
            )
            self.assertEqual(st_start, 200)
            self.assertIn("developer.kdocs.cn/h5/auth", s_info["auth_url"])
            pasted = "http://127.0.0.1/?state=%s&code=good-v1-code" % urllib.parse.quote(s_info["state"], safe="")
            st_ex, _, ex_res = self._req(
                "POST",
                "/api/wps/oauth/web/exchange",
                body={"code_or_url": pasted, "redirect_uri": "http://127.0.0.1", "verify_state": True},
            )
            self.assertEqual(st_ex, 200)
            self.assertEqual(ex_res["wps"]["user_name"], "旧版金山用户")

            st_open, _, o1 = self._req(
                "POST", "/api/messages/%d/parts/%d/wps-open" % (self.msg_id, self.docx_idx), body={}
            )
            self.assertEqual(st_open, 200)
            sid = o1["session"]["id"]
            st_dl, _, dl_bytes = self._req("GET", "/api/wps/sessions/%d/download" % sid, raw_resp=True)
            self.assertEqual(st_dl, 200)
            self.assertEqual(dl_bytes, b"KDOCS_V1_EDITED")

            st_del, _, _ = self._req("DELETE", "/api/wps/sessions/%d" % sid)
            self.assertEqual(st_del, 200)
            self.assertIn("kd-file-1", deleted_tokens)

    def test_weboffice_mode_probe_signature_callbacks_and_edited_roundtrip(self):
        import mailsend
        import wps_office

        # 1. 保存 WebOffice 模式配置，验证 AppSecret 加密且不泄露
        st_cfg, _, cfg_res = self._req(
            "POST",
            "/api/wps/config",
            body={
                "mode": "weboffice",
                "weboffice_app_id": "wo-app-1",
                "weboffice_app_secret": "WO_TOP_SECRET",
                "weboffice_callback_base": "",
            },
        )
        self.assertEqual(st_cfg, 200)
        self.assertTrue(cfg_res["wps"]["ready"])
        self.assertTrue(cfg_res["wps"]["weboffice_configured"])
        self.assertEqual(cfg_res["wps"]["probe_file_id"], "fnmailprobe1")
        self.assertNotIn("WO_TOP_SECRET", json.dumps(cfg_res))

        raw_meta = self.ctx.db.meta_get(wps_office.CONFIG_META_KEY)
        self.assertNotIn("WO_TOP_SECRET", raw_meta)
        self.assertIn("v1$", raw_meta)

        # 2. 非法签名返回 403 / code=40003
        st_bad_sig, bad_sig_res = self._wps_cb_req(
            "GET", "/api/wps/weboffice/v3/3rd/files/fnmailprobe1", bad_sig=True
        )
        self.assertEqual(st_bad_sig, 403)
        self.assertEqual(bad_sig_res.get("code"), 40003)

        # 3. 控制台探针 fnmailprobe1 可读取并下载有效 .docx ZIP 包
        st_probe, probe_res = self._wps_cb_req("GET", "/api/wps/weboffice/v3/3rd/files/fnmailprobe1")
        self.assertEqual(st_probe, 200)
        self.assertEqual(probe_res["code"], 0)
        self.assertEqual(probe_res["data"]["id"], "fnmailprobe1")

        st_probe_dl, probe_dl_res = self._wps_cb_req("GET", "/api/wps/weboffice/v3/3rd/files/fnmailprobe1/download")
        self.assertEqual(st_probe_dl, 200)
        raw_st, raw_probe = self._raw_url_get(probe_dl_res["data"]["url"])
        self.assertEqual(raw_st, 200)
        self.assertTrue(raw_probe.startswith(b"PK\x03\x04"))

        # 4. 打开真实附件创建 WebOffice 本地会话
        st_open, _, opened = self._req(
            "POST", "/api/messages/%d/parts/%d/wps-open" % (self.msg_id, self.docx_idx), body={}
        )
        self.assertEqual(st_open, 200)
        self.assertEqual(opened["mode"], "weboffice")
        sid = opened["session"]["id"]
        fid = opened["session"]["wps_file_id"]

        # 5. 元信息 / 下载 / 权限 / 用户列表（全部不带 X-Requested-With）
        st_info, info_res = self._wps_cb_req("GET", "/api/wps/weboffice/v3/3rd/files/%s" % fid)
        self.assertEqual(st_info, 200)
        self.assertEqual(info_res["data"]["version"], 1)
        self.assertEqual(info_res["data"]["size"], len(b"ORIG_DOCX_BYTES"))

        st_dl_info, dl_info_res = self._wps_cb_req("GET", "/api/wps/weboffice/v3/3rd/files/%s/download" % fid)
        self.assertEqual(st_dl_info, 200)
        st_raw_ok, raw_orig = self._raw_url_get(dl_info_res["data"]["url"])
        self.assertEqual(st_raw_ok, 200)
        self.assertEqual(raw_orig, b"ORIG_DOCX_BYTES")
        st_raw_bad, _ = self._raw_url_get(
            "http://127.0.0.1:%d/api/wps/weboffice/raw/%s?_wt=invalid" % (self.port, fid)
        )
        self.assertEqual(st_raw_bad, 403)

        st_perm, perm_res = self._wps_cb_req("GET", "/api/wps/weboffice/v3/3rd/files/%s/permission" % fid)
        self.assertEqual(st_perm, 200)
        self.assertEqual(perm_res["data"]["update"], 1)
        self.assertEqual(perm_res["data"]["rename"], 1)

        st_users, users_res = self._wps_cb_req("GET", "/api/wps/weboffice/v3/3rd/users?user_ids=u1&user_ids=u2")
        self.assertEqual(st_users, 200)
        self.assertEqual(len(users_res["data"]), 2)

        # 6. 三阶段回写保存（version=2）
        st_prep, prep_res = self._wps_cb_req("GET", "/api/wps/weboffice/v3/3rd/files/%s/upload/prepare" % fid)
        self.assertEqual(st_prep, 200)
        self.assertIn("sha1", prep_res["data"]["digest_types"])

        addr_body = json.dumps({"name": "report.docx", "size": len(b"WEBOFFICE_EDITED_V2")}).encode("utf-8")
        st_addr, addr_res = self._wps_cb_req(
            "POST",
            "/api/wps/weboffice/v3/3rd/files/%s/upload/address" % fid,
            body_bytes=addr_body,
            content_type="application/json",
        )
        self.assertEqual(st_addr, 200)
        import urllib.request

        put_req = urllib.request.Request(addr_res["data"]["url"], data=b"WEBOFFICE_EDITED_V2", method="PUT")
        with urllib.request.urlopen(put_req, timeout=10) as put_resp:
            self.assertEqual(put_resp.status, 200)

        comp_body = json.dumps({
            "request": {"name": "report.docx"},
            "send_back_params": addr_res["data"]["send_back_params"],
        }).encode("utf-8")
        st_comp, comp_res = self._wps_cb_req(
            "POST",
            "/api/wps/weboffice/v3/3rd/files/%s/upload/complete" % fid,
            body_bytes=comp_body,
            content_type="application/json",
        )
        self.assertEqual(st_comp, 200)
        self.assertEqual(comp_res["data"]["version"], 2)

        # 7. 单阶段 multipart 回写保存（version=3）
        boundary = "----fnmail_test_boundary"
        mp_body = (
            "--%s\r\n"
            'Content-Disposition: form-data; name="file"; filename="report.docx"\r\n'
            "Content-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document\r\n\r\n"
            % boundary
        ).encode("utf-8") + b"WEBOFFICE_EDITED_V3" + ("\r\n--%s--\r\n" % boundary).encode("utf-8")
        st_sp, sp_res = self._wps_cb_req(
            "POST",
            "/api/wps/weboffice/v3/3rd/files/%s/upload" % fid,
            body_bytes=mp_body,
            content_type="multipart/form-data; boundary=%s" % boundary,
        )
        self.assertEqual(st_sp, 200)
        self.assertEqual(sp_res["data"]["version"], 3)

        # 8. 重命名、版本历史与通知
        rename_body = json.dumps({"name": u"季度报告_终稿.docx"}, ensure_ascii=False).encode("utf-8")
        st_ren, ren_res = self._wps_cb_req(
            "PUT",
            "/api/wps/weboffice/v3/3rd/files/%s/name" % fid,
            body_bytes=rename_body,
            content_type="application/json",
        )
        self.assertEqual(st_ren, 200)
        self.assertEqual(ren_res["code"], 0)

        st_vers, vers_res = self._wps_cb_req("GET", "/api/wps/weboffice/v3/3rd/files/%s/versions" % fid)
        self.assertEqual(st_vers, 200)
        self.assertEqual(len(vers_res["data"]["histories"]), 3)

        st_v1, v1_res = self._wps_cb_req("GET", "/api/wps/weboffice/v3/3rd/files/%s/versions/1" % fid)
        self.assertEqual(st_v1, 200)
        self.assertEqual(v1_res["data"]["version"], 1)

        st_v1_dl, v1_dl_res = self._wps_cb_req("GET", "/api/wps/weboffice/v3/3rd/files/%s/versions/1/download" % fid)
        self.assertEqual(st_v1_dl, 200)
        st_v1_raw, v1_bytes = self._raw_url_get(v1_dl_res["data"]["url"])
        self.assertEqual(st_v1_raw, 200)
        self.assertEqual(v1_bytes, b"ORIG_DOCX_BYTES")

        notify_body = json.dumps({"cmd": "file_save", "body": {"file_id": fid}}).encode("utf-8")
        st_nf, nf_res = self._wps_cb_req(
            "POST",
            "/api/wps/weboffice/v3/3rd/notify",
            body_bytes=notify_body,
            content_type="application/json",
        )
        self.assertEqual(st_nf, 200)
        self.assertEqual(nf_res["code"], 0)

        # 9. 从肥牛邮箱接口下载 / 暂存发信 / 存到 NAS，验证读到的是编辑后的 v3 内容与重命名后的文件名
        st_sess, _, sess_res = self._req("GET", "/api/wps/sessions/%d" % sid)
        self.assertEqual(st_sess, 200)
        self.assertEqual(sess_res["session"]["cur_filename"], u"季度报告_终稿.docx")

        st_dl, _, dl_bytes = self._req("GET", "/api/wps/sessions/%d/download" % sid, raw_resp=True)
        self.assertEqual(st_dl, 200)
        self.assertEqual(dl_bytes, b"WEBOFFICE_EDITED_V3")

        st_stg, _, staged = self._req("POST", "/api/wps/sessions/%d/stage-mail" % sid, body={})
        self.assertEqual(st_stg, 200)
        self.assertEqual(staged["filename"], u"季度报告_终稿.docx")
        collected = mailsend._collect_attachments(self.ctx, {"attachments": [staged]})
        self.assertEqual(collected[0]["data"], b"WEBOFFICE_EDITED_V3")

        st_nas, _, nas_res = self._req("POST", "/api/wps/sessions/%d/save-nas" % sid, body={})
        self.assertEqual(st_nas, 200)
        self.assertEqual(nas_res["rel_path"], u"编辑保存/季度报告_终稿.docx")
        with open(nas_res["path"], "rb") as fh:
            self.assertEqual(fh.read(), b"WEBOFFICE_EDITED_V3")

    def test_personal_skill_mode_cli_install_sha256_login_token_upload_export_and_nas_roundtrip(self):
        import hashlib
        import io
        import tarfile
        import mailsend
        import wps_office

        # 1. 验证 open.wps.cn 返回 403000001 ErrPrivileges: interface_company_doc 提示切换模式一
        err_raw = json.dumps({
            "code": 403000001,
            "msg": "kso: PermissionDenied err: ErrPrivileges: interface_company_doc",
        }).encode("utf-8")
        with self.assertRaises(wps_office.WpsOfficeError) as ctx_err:
            wps_office._raise_wps365_error(403, err_raw, u"获取 WPS 个人云盘信息失败")
        self.assertEqual(ctx_err.exception.status, 403)
        self.assertIn(u"商业高级版", ctx_err.exception.message)
        self.assertIn(u"模式一：金山文档个人版", ctx_err.exception.message)

        # 2. 构造 mock kdocs-cli Python 脚本并打包为 tar.gz（刻意去掉可执行位，验证自动 chmod 0o755）
        mock_cli_script = """#!/usr/bin/env python3
import json, os, sys, time

log_path = os.path.join(os.environ.get("HOME", "/tmp"), "cli_calls.jsonl")
args = sys.argv[1:]
token_env = os.environ.get("KINGSOFT_DOCS_TOKEN", "")
sid_env = os.environ.get("WPS_SID", "")
payload = {}
if "--file" in args:
    idx = args.index("--file")
    with open(args[idx + 1], "r", encoding="utf-8") as fh:
        payload = json.load(fh)
stdin_data = ""
if args[:3] == ["auth", "set-token", "-"]:
    stdin_data = sys.stdin.read().strip()

with open(log_path, "a", encoding="utf-8") as lf:
    lf.write(json.dumps({"args": args, "has_token_env": bool(token_env), "has_sid_env": bool(sid_env), "payload_keys": sorted(payload.keys()), "stdin_len": len(stdin_data)}) + "\\n")

if any(a == "--token" for a in args):
    sys.stderr.write("FORBIDDEN_ARGV_TOKEN\\n")
    sys.exit(9)

if args[:2] == ["auth", "login"]:
    print("请在浏览器打开: https://mcp-center.wps.cn/kdocs-auth/auth-guide?auth_code=test-uuid-1", flush=True)
    flag = os.path.join(os.environ.get("HOME", "/tmp"), "login_done")
    for _ in range(50):
        if os.path.exists(flag):
            kr = os.path.join(os.environ.get("HOME", "/tmp"), ".kdocs-cli")
            os.makedirs(kr, exist_ok=True)
            sys.exit(0)
        time.sleep(0.05)
    sys.exit(1)

if args[:3] == ["auth", "set-token", "-"]:
    if len(stdin_data) < 20:
        print(json.dumps({"code": 400006, "msg": "invalid token"}))
        sys.exit(1)
    print("Token saved")
    sys.exit(0)

if args[:2] == ["drive", "list-my-files"]:
    print(json.dumps({"code": 0, "data": {"drive_id": "pdrv-1", "items": [{"drive_id": "pdrv-1", "created_by": {"id": "puid-9", "name": "个人WPS用户"}}]}}))
    sys.exit(0)

if args[:2] == ["drive", "upload-new-file"]:
    name = payload.get("name", "doc.docx")
    fid = "pfid-xlsx-1" if name.endswith(".xlsx") else "pfid-docx-1"
    print(json.dumps({"code": 0, "data": {"id": fid, "name": name, "link_url": "https://www.kdocs.cn/l/" + fid, "size": len(payload.get("content_base64", ""))}}))
    sys.exit(0)

if args[:2] == ["drive", "get-file-info"]:
    fid = payload.get("file_id", "")
    print(json.dumps({"code": 0, "data": {"id": fid, "link_url": "https://www.kdocs.cn/l/" + fid}}))
    sys.exit(0)

if args[:2] == ["wps", "export"]:
    print(json.dumps({"status": "running", "task_id": "exp-task-1", "task_type": "normal_export"}))
    sys.exit(0)

if args[:2] == ["wps", "query-export"]:
    if payload.get("format") != "pdf":
        sys.stderr.write("query-export requires format=pdf\\n")
        sys.exit(2)
    print(json.dumps({"status": "finished", "data": {"result": "ok", "url": "https://export.kdocs.cn/signed/report.docx"}}))
    sys.exit(0)

if args[:2] == ["drive", "download-file"]:
    fid = payload.get("file_id", "")
    print(json.dumps({"code": 0, "data": {"url": "https://365.kdocs.cn/dl/" + fid}}))
    sys.exit(0)

sys.stderr.write("UNEXPECTED:" + " ".join(args) + "\\n")
sys.exit(3)
""".encode("utf-8")

        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
            info = tarfile.TarInfo(name="kdocs-cli")
            info.size = len(mock_cli_script)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(mock_cli_script))
        good_tar = tar_buf.getvalue()
        good_sha = hashlib.sha256(good_tar).hexdigest().lower()

        plat = wps_office._detect_kdocs_cli_platform()
        expected_url = "%skdocs-cli-%s-%s.tar.gz" % (
            wps_office.KDOCS_CLI_CDN_BASE, wps_office.KDOCS_CLI_VERSION, plat
        )

        # 3. SHA256 不匹配必须返回 502 并中止安装
        def fake_bad_cdn(ctx, method, url, headers=None, data=None, timeout=45):
            self.assertEqual(url, expected_url)
            return 200, {}, b"corrupted-tarball"

        with mock.patch.object(wps_office, "_http_request", side_effect=fake_bad_cdn):
            st_bad, _, bad_res = self._req("POST", "/api/wps/personal/cli/install", body={"force": True})
            self.assertEqual(st_bad, 502)
            self.assertIn("SHA256", bad_res.get("error", ""))

        # 4. 校验通过后正常安装并赋予执行权限
        def fake_good_cdn(ctx, method, url, headers=None, data=None, timeout=45):
            if url == expected_url:
                return 200, {}, good_tar
            if url == "https://export.kdocs.cn/signed/report.docx":
                return 200, {"Content-Type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}, b"PERSONAL_EXPORTED_DOCX"
            if url == "https://365.kdocs.cn/dl/pfid-xlsx-1":
                cookie = (headers or {}).get("Cookie", "")
                if "wps_sid=MY_SECRET_SID_999" in cookie:
                    return 200, {"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}, b"PERSONAL_SID_XLSX"
                return 200, {"Content-Type": "text/html; charset=utf-8"}, b"<!doctype html><html>login</html>"
            raise AssertionError("Unexpected URL: %s %s" % (method, url))

        with mock.patch.dict(wps_office.KDOCS_CLI_SHA256, {plat: good_sha}):
            with mock.patch.object(wps_office, "_http_request", side_effect=fake_good_cdn):
                st_ins, _, ins_res = self._req("POST", "/api/wps/personal/cli/install", body={"force": True})
                self.assertEqual(st_ins, 200)
                self.assertTrue(ins_res["wps"]["personal_cli_installed"])
                self.assertEqual(ins_res["wps"]["mode"], "personal")

                # 5. 浏览器一键登录：start -> pending (含 auth_url) -> 完成标记 -> authorized
                st_ls, _, ls_res = self._req("POST", "/api/wps/personal/login/start", body={})
                self.assertEqual(st_ls, 200)
                self.assertEqual(ls_res["status"], "pending")
                self.assertIn("mcp-center.wps.cn/kdocs-auth/auth-guide?auth_code=test-uuid-1", ls_res["auth_url"])

                st_lp1, _, lp1 = self._req("POST", "/api/wps/personal/login/poll", body={})
                self.assertEqual(st_lp1, 200)
                self.assertEqual(lp1["status"], "pending")

                flag_file = os.path.join(wps_office.kdocs_cli_home(self.ctx), "login_done")
                with open(flag_file, "w", encoding="utf-8") as fh:
                    fh.write("ok")
                lp2 = {}
                for _ in range(20):
                    _, _, lp2 = self._req("POST", "/api/wps/personal/login/poll", body={})
                    if lp2.get("status") != "pending":
                        break
                    time.sleep(0.1)
                self.assertEqual(lp2.get("status"), "authorized")
                self.assertTrue(lp2["wps"]["ready"])
                self.assertEqual(lp2["wps"]["personal_user_name"], u"个人WPS用户")

                # 6. 手动粘贴 Skill Token + wps_sid：加密落库且绝不泄露
                secret_tok = "PERSONAL_SKILL_TOKEN_" + ("x" * 100)
                secret_sid = "MY_SECRET_SID_999"
                st_tk, _, tk_res = self._req(
                    "POST",
                    "/api/wps/personal/token",
                    body={"token": secret_tok, "wps_sid": secret_sid},
                )
                self.assertEqual(st_tk, 200)
                self.assertTrue(tk_res["wps"]["personal_authorized"])
                self.assertTrue(tk_res["wps"]["personal_has_sid"])
                self.assertNotIn(secret_tok, json.dumps(tk_res))
                self.assertNotIn(secret_sid, json.dumps(tk_res))

                raw_ptok = self.ctx.db.meta_get(wps_office.PERSONAL_TOKEN_META_KEY)
                self.assertNotIn(secret_tok, raw_ptok)
                self.assertNotIn(secret_sid, raw_ptok)
                self.assertIn("v1$", raw_ptok)

                _, _, boot = self._req("GET", "/api/bootstrap")
                self.assertNotIn(secret_tok, json.dumps(boot))
                self.assertNotIn(secret_sid, json.dumps(boot))

                # 7. 上传 .docx -> 复用 -> 异步导出(query-export format=pdf) -> stage-mail -> save-nas -> DELETE(remote_kept)
                st_o1, _, o1 = self._req(
                    "POST", "/api/messages/%d/parts/%d/wps-open" % (self.msg_id, self.docx_idx), body={}
                )
                self.assertEqual(st_o1, 200)
                self.assertEqual(o1["mode"], "personal")
                self.assertFalse(o1["reused"])
                self.assertEqual(o1["session"]["wps_file_id"], "pfid-docx-1")
                self.assertIn("pdf", [f["ext"] for f in o1["export_formats"]])
                docx_sid = o1["session"]["id"]

                st_o2, _, o2 = self._req(
                    "POST", "/api/messages/%d/parts/%d/wps-open" % (self.msg_id, self.docx_idx), body={}
                )
                self.assertEqual(st_o2, 200)
                self.assertTrue(o2["reused"])
                self.assertEqual(o2["session"]["id"], docx_sid)

                with mock.patch.object(time, "sleep"):
                    st_dl, _, dl_bytes = self._req("GET", "/api/wps/sessions/%d/download?format=docx" % docx_sid, raw_resp=True)
                    self.assertEqual(st_dl, 200)
                    self.assertEqual(dl_bytes, b"PERSONAL_EXPORTED_DOCX")

                    st_stg, _, staged = self._req("POST", "/api/wps/sessions/%d/stage-mail" % docx_sid, body={"format": "docx"})
                    self.assertEqual(st_stg, 200)
                    collected = mailsend._collect_attachments(self.ctx, {"attachments": [staged]})
                    self.assertEqual(collected[0]["data"], b"PERSONAL_EXPORTED_DOCX")

                    st_nas, _, nas_res = self._req("POST", "/api/wps/sessions/%d/save-nas" % docx_sid, body={"format": "docx"})
                    self.assertEqual(st_nas, 200)
                    self.assertEqual(nas_res["rel_path"], u"编辑保存/report.docx")
                    with open(nas_res["path"], "rb") as fh:
                        self.assertEqual(fh.read(), b"PERSONAL_EXPORTED_DOCX")

                # 8. 上传 .xlsx -> 校验带 wps_sid cookie 绕过 HTML 登录页成功下载
                st_ox, _, ox = self._req(
                    "POST", "/api/messages/%d/parts/%d/wps-open" % (self.msg_id, self.xlsx_idx), body={}
                )
                self.assertEqual(st_ox, 200)
                xlsx_sid = ox["session"]["id"]
                st_xdl, _, xbytes = self._req("GET", "/api/wps/sessions/%d/download" % xlsx_sid, raw_resp=True)
                self.assertEqual(st_xdl, 200)
                self.assertEqual(xbytes, b"PERSONAL_SID_XLSX")

                # 9. 删除个人版会话仅删本地记录，返回 remote_kept=True
                st_del, _, del_res = self._req("DELETE", "/api/wps/sessions/%d" % docx_sid)
                self.assertEqual(st_del, 200)
                self.assertTrue(del_res.get("remote_kept"))
                self.assertIn(u"不提供远程删除", del_res.get("message", ""))

                # 10. 确认调用记录均走 KINGSOFT_DOCS_TOKEN 环境变量且上传使用 --file（从未出现在 argv）
                log_path = os.path.join(wps_office.kdocs_cli_home(self.ctx), "cli_calls.jsonl")
                with open(log_path, "r", encoding="utf-8") as lf:
                    entries = [json.loads(line) for line in lf if line.strip()]
                upload_entries = [e for e in entries if e["args"][:2] == ["drive", "upload-new-file"]]
                self.assertTrue(upload_entries)
                for ue in upload_entries:
                    self.assertTrue(ue["has_token_env"])
                    self.assertTrue(ue["has_sid_env"])
                    self.assertIn("--file", ue["args"])
                    self.assertIn("content_base64", ue["payload_keys"])


if __name__ == "__main__":
    unittest.main()

