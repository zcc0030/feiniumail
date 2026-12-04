#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FeiniuMail 跨平台一键打包脚本（纯 Python 标准库，无需外部 fnpack 二进制）。

用法：
    python3 scripts/build_fpk.py
    python3 scripts/build_fpk.py --output fnmail.fpk --skip-tests
"""
import argparse
import gzip
import hashlib
import io
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tarfile
import time

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PKG_DIR = os.path.join(REPO_ROOT, "fnmail")
DEFAULT_OUTPUT = os.path.join(REPO_ROOT, "fnmail.fpk")

SKIP_DIRS = {"__pycache__", ".git", ".pytest_cache", "node_modules"}
SKIP_SUFFIXES = (".pyc", ".pyo", ".pyd", ".DS_Store")


def parse_manifest_lines(manifest_path):
    entries = []
    with open(manifest_path, "r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                raise ValueError("manifest 格式错误（缺少 '='）：%s" % line)
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip()
            if key == "checksum":
                continue
            entries.append((key, val))
    return entries


def read_server_app_version(main_py_path):
    with open(main_py_path, "r", encoding="utf-8") as fh:
        content = fh.read()
    match = re.search(r'^APP_VERSION\s*=\s*["\']([^"\']+)["\']', content, re.MULTILINE)
    if not match:
        raise RuntimeError("未在 %s 中找到 APP_VERSION 定义" % main_py_path)
    return match.group(1)


def sanitize_ini_value(key, value):
    # fnpack 与部分 INI 解析器会把未加引号的英文分号 ';' 当作行内注释起点，导致 changelog 被截断
    if key == "changelog" and ";" in value:
        value = re.sub(r";\s*(?=\d+\.\d+)", "<br>", value)
        value = value.replace(";", "；")
    return value


def format_fpk_manifest(entries, checksum):
    out_entries = [(k, sanitize_ini_value(k, v)) for k, v in entries]
    out_entries.append(("checksum", checksum))
    width = max(len(k) for k, _ in out_entries)
    lines = ["%s = %s" % (k.ljust(width), v) for k, v in out_entries]
    return ("\n".join(lines) + "\n").encode("utf-8")


def validate_sources():
    # 1. 校验 Python 源码语法
    server_dir = os.path.join(PKG_DIR, "app", "server")
    for fname in sorted(os.listdir(server_dir)):
        if fname.endswith(".py"):
            py_compile.compile(os.path.join(server_dir, fname), doraise=True)

    # 2. 校验 JSON 配置与向导文件
    json_files = [os.path.join(PKG_DIR, "app", "ui", "config")]
    for sub in ("config", "wizard"):
        sub_dir = os.path.join(PKG_DIR, sub)
        for fname in sorted(os.listdir(sub_dir)):
            json_files.append(os.path.join(sub_dir, fname))
    for jpath in json_files:
        with open(jpath, "r", encoding="utf-8") as fh:
            json.load(fh)

    # 3. 校验 Shell 生命周期脚本语法（若环境具备 bash）
    bash_bin = shutil.which("bash")
    cmd_dir = os.path.join(PKG_DIR, "cmd")
    for fname in sorted(os.listdir(cmd_dir)):
        fpath = os.path.join(cmd_dir, fname)
        if not os.path.isfile(fpath):
            continue
        if bash_bin:
            subprocess.check_call([bash_bin, "-n", fpath])

    # 4. 校验前端 JS 语法（若环境具备 node）
    node_bin = shutil.which("node")
    if node_bin:
        for js_name in ("app.js", "preview.js"):
            js_path = os.path.join(PKG_DIR, "app", "www", js_name)
            subprocess.check_call([node_bin, "--check", js_path])


def _make_tarinfo(arcname, mode, mtime, is_dir=False, size=0):
    info = tarfile.TarInfo(name=arcname)
    info.type = tarfile.DIRTYPE if is_dir else tarfile.REGTYPE
    info.mode = mode
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mtime = int(mtime)
    info.size = 0 if is_dir else int(size)
    return info


def build_app_tgz(app_dir, mtime):
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, compresslevel=6, mtime=int(mtime)) as gz:
        with tarfile.open(mode="w", fileobj=gz, format=tarfile.PAX_FORMAT) as tf:
            for current, dirs, files in os.walk(app_dir):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
                rel_dir = os.path.relpath(current, app_dir)
                if rel_dir != ".":
                    arc_dir = rel_dir.replace(os.sep, "/")
                    tf.addfile(_make_tarinfo(arc_dir, 0o755, mtime, is_dir=True))
                for fname in sorted(files):
                    if fname.endswith(SKIP_SUFFIXES):
                        continue
                    fpath = os.path.join(current, fname)
                    arc_file = fname if rel_dir == "." else (rel_dir.replace(os.sep, "/") + "/" + fname)
                    with open(fpath, "rb") as fh:
                        data = fh.read()
                    if fname.endswith(".py") or fname.endswith(".sh"):
                        data = data.replace(b"\r\n", b"\n")
                    info = _make_tarinfo(arc_file, 0o644, os.path.getmtime(fpath), is_dir=False, size=len(data))
                    tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def build_fpk(output_path, run_tests=True):
    manifest_path = os.path.join(PKG_DIR, "manifest")
    main_py_path = os.path.join(PKG_DIR, "app", "server", "main.py")
    entries = parse_manifest_lines(manifest_path)
    manifest_map = dict(entries)
    manifest_ver = manifest_map.get("version", "")
    code_ver = read_server_app_version(main_py_path)
    if manifest_ver != code_ver:
        raise RuntimeError(
            "版本号不一致：fnmail/manifest 为 %r，而 main.py APP_VERSION 为 %r" % (manifest_ver, code_ver)
        )

    print("[1/4] 校验源码、脚本与配置语法...")
    validate_sources()

    if run_tests:
        print("[2/4] 运行自动化单元测试与集成测试...")
        subprocess.check_call([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=REPO_ROOT)
    else:
        print("[2/4] 已按参数跳过测试套件。")

    now = int(time.time())
    print("[3/4] 构建内部应用归档 app.tgz (v%s)..." % manifest_ver)
    app_tgz_bytes = build_app_tgz(os.path.join(PKG_DIR, "app"), now)
    checksum = hashlib.md5(app_tgz_bytes).hexdigest()
    manifest_bytes = format_fpk_manifest(entries, checksum)

    print("[4/4] 封装飞牛安装包 %s (checksum=%s)..." % (os.path.basename(output_path), checksum))
    parent_dir = os.path.dirname(output_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    tmp_out = output_path + ".building"
    try:
        with open(tmp_out, "wb") as raw_fh:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw_fh, compresslevel=6, mtime=now) as gz:
                with tarfile.open(mode="w", fileobj=gz, format=tarfile.PAX_FORMAT) as tf:
                    # 1. app.tgz
                    tf.addfile(_make_tarinfo("app.tgz", 0o644, now, size=len(app_tgz_bytes)), io.BytesIO(app_tgz_bytes))

                    # 2. LICENSE（包目录或仓库根目录）
                    for lic_cand in (os.path.join(PKG_DIR, "LICENSE"), os.path.join(REPO_ROOT, "LICENSE")):
                        if os.path.isfile(lic_cand):
                            with open(lic_cand, "rb") as fh:
                                lic_data = fh.read().replace(b"\r\n", b"\n")
                            tf.addfile(_make_tarinfo("LICENSE", 0o644, now, size=len(lic_data)), io.BytesIO(lic_data))
                            break

                    # 3. cmd/*（强制 0755 可执行权限 + LF 换行符）
                    tf.addfile(_make_tarinfo("cmd", 0o755, now, is_dir=True))
                    cmd_dir = os.path.join(PKG_DIR, "cmd")
                    for fname in sorted(os.listdir(cmd_dir)):
                        fpath = os.path.join(cmd_dir, fname)
                        if not os.path.isfile(fpath):
                            continue
                        with open(fpath, "rb") as fh:
                            data = fh.read().replace(b"\r\n", b"\n")
                        tf.addfile(_make_tarinfo("cmd/" + fname, 0o755, now, size=len(data)), io.BytesIO(data))

                    # 4. config/*
                    tf.addfile(_make_tarinfo("config", 0o755, now, is_dir=True))
                    cfg_dir = os.path.join(PKG_DIR, "config")
                    for fname in sorted(os.listdir(cfg_dir)):
                        fpath = os.path.join(cfg_dir, fname)
                        if not os.path.isfile(fpath):
                            continue
                        with open(fpath, "rb") as fh:
                            data = fh.read().replace(b"\r\n", b"\n")
                        tf.addfile(_make_tarinfo("config/" + fname, 0o644, now, size=len(data)), io.BytesIO(data))

                    # 5. 应用图标
                    for icon_name in ("ICON.PNG", "ICON_256.PNG"):
                        ipath = os.path.join(PKG_DIR, icon_name)
                        with open(ipath, "rb") as fh:
                            idata = fh.read()
                        tf.addfile(_make_tarinfo(icon_name, 0o644, now, size=len(idata)), io.BytesIO(idata))

                    # 6. manifest（带 app.tgz MD5 checksum，且无分号注释截断）
                    tf.addfile(_make_tarinfo("manifest", 0o644, now, size=len(manifest_bytes)), io.BytesIO(manifest_bytes))

                    # 7. wizard/*
                    tf.addfile(_make_tarinfo("wizard", 0o755, now, is_dir=True))
                    wiz_dir = os.path.join(PKG_DIR, "wizard")
                    for fname in sorted(os.listdir(wiz_dir)):
                        fpath = os.path.join(wiz_dir, fname)
                        if not os.path.isfile(fpath):
                            continue
                        with open(fpath, "rb") as fh:
                            data = fh.read().replace(b"\r\n", b"\n")
                        tf.addfile(_make_tarinfo("wizard/" + fname, 0o644, now, size=len(data)), io.BytesIO(data))

        verify_fpk(tmp_out, expected_version=manifest_ver, expected_checksum=checksum)
        os.replace(tmp_out, output_path)
    finally:
        if os.path.exists(tmp_out):
            try:
                os.remove(tmp_out)
            except OSError:
                pass

    size_mb = os.path.getsize(output_path) / (1024.0 * 1024.0)
    print("打包完成：%s (v%s, %.2f MB)" % (output_path, manifest_ver, size_mb))


def verify_fpk(fpk_path, expected_version, expected_checksum):
    with tarfile.open(fpk_path, "r:gz") as tf:
        names = set(tf.getnames())
        required = {
            "app.tgz",
            "manifest",
            "ICON.PNG",
            "ICON_256.PNG",
            "cmd/main",
            "cmd/install_init",
            "cmd/install_callback",
            "cmd/upgrade_init",
            "cmd/upgrade_callback",
            "cmd/uninstall_init",
            "cmd/uninstall_callback",
            "cmd/config_init",
            "cmd/config_callback",
            "config/privilege",
            "config/resource",
            "wizard/install",
            "wizard/upgrade",
            "wizard/uninstall",
            "wizard/config",
        }
        missing = required - names
        if missing:
            raise RuntimeError("安装包缺少必要成员：%s" % sorted(missing))

        for m in tf.getmembers():
            if m.name.startswith("cmd/") and m.isfile():
                if (m.mode & 0o111) == 0:
                    raise RuntimeError("cmd 脚本缺少可执行权限：%s (mode=%o)" % (m.name, m.mode))

        app_bytes = tf.extractfile("app.tgz").read()
        actual_md5 = hashlib.md5(app_bytes).hexdigest()
        if actual_md5 != expected_checksum:
            raise RuntimeError("app.tgz MD5 校验不匹配：%s != %s" % (actual_md5, expected_checksum))

        mf_text = tf.extractfile("manifest").read().decode("utf-8")
        for line in mf_text.splitlines():
            if line.lstrip().startswith(";"):
                raise RuntimeError("manifest 中存在被误解析为分号注释的行：%s" % line[:80])
        if ("version" not in mf_text) or (expected_version not in mf_text) or (expected_checksum not in mf_text):
            raise RuntimeError("manifest 版本或 checksum 写入异常")


def main(argv=None):
    parser = argparse.ArgumentParser(description="构建 FeiniuMail 飞牛 OS 安装包 (.fpk)")
    parser.add_argument("--output", default=DEFAULT_OUTPUT, help="输出 .fpk 文件路径")
    parser.add_argument("--skip-tests", action="store_true", help="跳过单元测试")
    args = parser.parse_args(argv)
    build_fpk(os.path.abspath(args.output), run_tests=not args.skip_tests)
    return 0


if __name__ == "__main__":
    sys.exit(main())
