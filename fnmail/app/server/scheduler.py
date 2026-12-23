# -*- coding: utf-8 -*-
"""后台收信调度：定时同步账号，并提供手动同步与进度状态查询。"""
import threading
import time

import mailfetch
import repo


class SyncManager(object):
    """按账号串行执行收信任务，避免同一账号并发拉取。

    - 定时轮询：每个账号按 sync_interval 触发；
    - 手动触发：接口调用 trigger()，若该账号正在收取则直接返回 False；
    - 进度状态写入 ctx.sync_state[account_id]，供前端实时展示。
    """

    def __init__(self, ctx, tick=20):
        self.ctx = ctx
        self.tick = max(5, int(tick))
        self._stop = threading.Event()
        self._thread = None
        self._guard = threading.Lock()
        self._busy = set()
        self._cancelled = set()
        self._workers = {}
        self._seq = 0

    # ---------------------------------------------------------------- 生命周期
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="fnmail-sync", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        with self._guard:
            workers = list(self._workers.values())
            self._cancelled.update(self._busy)
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=5)
        for worker in workers:
            if worker.is_alive():
                worker.join(timeout=2)

    def cancel_and_wait(self, account_id, timeout=10):
        """在删除账号前请求中止该账号正在运行的同步任务并等待线程退出。"""
        account_id = int(account_id)
        with self._guard:
            self._cancelled.add(account_id)
            worker = self._workers.get(account_id)
        if worker and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=timeout)
        with self._guard:
            self._cancelled.discard(account_id)

    def is_cancelled(self, account_id):
        if self._stop.is_set():
            return True
        with self._guard:
            return int(account_id) in self._cancelled

    # ---------------------------------------------------------------- 调度
    def _loop(self):
        # 启动稍作等待，避免与服务启动争抢资源
        if self._stop.wait(8):
            return
        last_cleanup = 0
        while not self._stop.wait(self.tick):
            try:
                self.tick_once()
                now = time.time()
                if now - last_cleanup > 3600:
                    last_cleanup = now
                    cleanup_fn = getattr(self.ctx, "cleanup_temp_exports", None)
                    if callable(cleanup_fn):
                        cleanup_fn()
            except Exception as exc:  # 调度线程不允许异常退出
                try:
                    repo.add_log(self.ctx, "error", "scheduler", u"调度异常：%s" % exc)
                except Exception:
                    pass

    def tick_once(self):
        rows = self.ctx.db.query(
            "SELECT id, sync_enabled, sync_interval, last_sync FROM accounts "
            "WHERE sync_enabled = 1 AND protocol <> '' ORDER BY sort ASC, id ASC"
        )
        now = int(time.time())
        for row in rows:
            interval = max(60, int(row.get("sync_interval") or 300))
            if row.get("last_sync") and now - int(row["last_sync"]) < interval:
                continue
            self.trigger(row["id"], manual=False)

    # ---------------------------------------------------------------- 触发
    def trigger(self, account_id, manual=False):
        account_id = int(account_id)
        with self._guard:
            if account_id in self._busy or self._stop.is_set():
                return False
            self._busy.add(account_id)
            self._cancelled.discard(account_id)
            self._seq += 1
            state = {
                "seq": self._seq,
                "running": True,
                "stage": u"准备中",
                "message": u"正在连接邮件服务器…",
                "current": 0,
                "total": 0,
                "started": int(time.time()),
                "finished": 0,
                "result": None,
                "error": "",
                "manual": bool(manual),
            }
            self.ctx.sync_state[account_id] = state
            thread = threading.Thread(
                target=self._run, args=(account_id, manual, state), name="fnmail-sync-%d" % account_id, daemon=True
            )
            self._workers[account_id] = thread
        thread.start()
        return True

    def is_running(self, account_id):
        with self._guard:
            return int(account_id) in self._busy

    def state(self, account_id, account=None):
        account_id = int(account_id)
        state = self.ctx.sync_state.get(account_id)
        if state is None:
            state = {
                "seq": 0,
                "running": False,
                "stage": "",
                "message": "",
                "current": 0,
                "total": 0,
                "started": 0,
                "finished": 0,
                "result": None,
                "error": "",
            }
        data = dict(state)
        data["busy"] = self.is_running(account_id)
        if account is not None:
            data["last_sync"] = account.get("last_sync") or 0
            data["last_sync_status"] = account.get("last_sync_status") or ""
            data["last_sync_message"] = account.get("last_sync_message") or ""
            data["last_error"] = account.get("last_error") or ""
        return data

    # ---------------------------------------------------------------- 执行
    def _run(self, account_id, manual, state=None):
        ctx = self.ctx
        if state is None:
            state = {
                "seq": 0,
                "running": True,
                "stage": u"准备中",
                "message": "",
                "current": 0,
                "total": 0,
                "started": int(time.time()),
                "finished": 0,
                "result": None,
                "error": "",
                "manual": bool(manual),
            }
            ctx.sync_state[account_id] = state

        def progress(stage, message, current, total):
            state["stage"] = stage or ""
            state["message"] = message or ""
            state["current"] = int(current or 0)
            state["total"] = int(total or 0)

        def should_stop():
            return self.is_cancelled(account_id)

        try:
            account = repo.get_account(ctx, account_id)
            if account is None or should_stop():
                raise mailfetch.FetchError(u"账号已被删除或同步已中止")
            repo.set_account_sync_state(ctx, account_id, "running", u"正在收取邮件…")
            if (account.get("protocol") or "pop3").lower() == "imap":
                result = mailfetch.sync_imap(ctx, account_id, progress=progress, should_stop=should_stop)
            else:
                result = mailfetch.sync_pop3(ctx, account_id, progress=progress, should_stop=should_stop)

            if repo.get_account(ctx, account_id) is not None:
                state["result"] = result
                summary = _summary(result)
                repo.set_account_sync_state(ctx, account_id, "ok", summary)
                repo.add_log(ctx, "info", "sync", u"账号 #%d 收取完成：%s" % (account_id, summary))
        except Exception as exc:
            message = mailfetch.friendly_error(exc)
            state["error"] = message
            if repo.get_account(ctx, account_id) is not None:
                repo.set_account_sync_state(ctx, account_id, "error", "", message)
                repo.add_log(ctx, "error", "sync", u"账号 #%d 收取失败：%s" % (account_id, message))
        finally:
            state["running"] = False
            state["stage"] = u"完成" if not state["error"] else u"失败"
            state["finished"] = int(time.time())
            with self._guard:
                self._busy.discard(account_id)
                self._workers.pop(account_id, None)
                self._cancelled.discard(account_id)
            try:
                repo.trim_logs(ctx)
                ctx.db.close()
            except Exception:
                pass


def _summary(result):
    if not result:
        return u"无变化"
    protocol = (result.get("protocol") or "").upper()
    fetched = int(result.get("fetched") or 0)
    failed = int(result.get("failed") or 0)
    parts = [u"新收 %d 封" % fetched]
    if failed:
        parts.append(u"失败 %d 封" % failed)
    if protocol == "IMAP":
        parts.append(u"同步 %d 个文件夹" % int(result.get("folders") or 0))
    elif protocol == "POP3" and result.get("deleted_from_server"):
        parts.append(u"服务器清理 %d 封" % int(result["deleted_from_server"]))
    return u"%s：%s" % (protocol, u"，".join(parts))
