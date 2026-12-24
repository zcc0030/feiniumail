<div align="center">
  <img src="fnmail/ICON_256.PNG" alt="FeiniuMail Logo" width="96" height="96" />
  <h1>肥牛邮箱（FeiniuMail）</h1>
  <p><strong>专为飞牛 OS（fnOS）打造的自托管本地邮件归档与多账号收发客户端</strong></p>

  <p>
    <a href="https://github.com/zcc0030/feiniumail/releases/latest"><img src="https://img.shields.io/github/v/release/zcc0030/feiniumail?label=%E6%9C%80%E6%96%B0%E7%89%88%E6%9C%AC&color=2b7de9" alt="Latest Release" /></a>
    <a href="https://github.com/zcc0030/feiniumail/actions/workflows/release.yml"><img src="https://github.com/zcc0030/feiniumail/actions/workflows/release.yml/badge.svg" alt="Build & Release" /></a>
    <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-green.svg" alt="MIT License" /></a>
    <img src="https://img.shields.io/badge/Platform-fnOS%20%E2%89%A5%200.9.27-0ea5e9" alt="fnOS >= 0.9.27" />
    <img src="https://img.shields.io/badge/Backend-Python%203%20Stdlib-3776ab" alt="Python 3 Stdlib" />
  </p>

  <p>
    <a href="#一项目简介">中文文档</a> ·
    <a href="#english-documentation">English</a> ·
    <a href="https://github.com/zcc0030/feiniumail/releases/latest">下载安装包 (.fpk)</a> ·
    <a href="./fnmail/manifest">版本日志</a> ·
    <a href="https://github.com/zcc0030/feiniumail/issues">问题反馈</a>
  </p>
</div>

---

## 一、项目简介

**肥牛邮箱（FeiniuMail）** 是一款运行在飞牛 NAS（fnOS）上的轻量级自托管网页邮件客户端。它同时提供**飞牛桌面原生应用窗口**与**独立浏览器直连（`http://<NAS-IP>:<Port>`）**两种访问方式，支持多邮箱账号集中代收代发、邮件原文永久归档、多格式附件本地在线预览及通讯录管理。

与依赖云端中转的第三方邮件聚合服务不同，肥牛邮箱的所有网络通信仅发生在**您的 NAS 与您所配置的邮件服务商（IMAP / POP3 / SMTP）之间**；全部邮件正文、内嵌资源与附件均以标准 `.eml` 格式直接保存在您的 NAS 本地磁盘中，**零云端中转、零遥测统计、零第三方数据留存**。

> **非官方声明**：本项目为独立的第三方社区开源软件，与飞牛官方（fnOS / Trim）不存在任何隶属、合作、授权或背书关系。

---

## 二、核心功能与特性

### 1. 类浏览器多标签页工作区
- **多任务并行不干扰**：「邮件全局浏览」、「单封邮件阅读」、「写信 / 草稿编辑」、「附件在线预览」、「通讯录」、「账号管理」、「运行日志」与「系统工具」统一采用顶部多标签页架构。
- **保持全局浏览态**：左键点击列表中的邮件默认在新标签页中打开阅读（按住 `Ctrl/Cmd` 或使用鼠标中键可在后台静默打开多封邮件标签），「邮件」主标签页始终保持全宽列表浏览状态与原滚动位置不变；关闭「邮件」标签后，点击侧边栏任意邮箱账号或文件夹即可重新统一打开。
- **多草稿与未保存保护**：支持同时打开多封新邮件或草稿并行撰写，标签标题随主题实时同步，具备未保存修改圆点提醒、原地保存草稿及关闭前「保存草稿并关闭 / 不保存直接关闭 / 继续编辑」防误触确认。

### 2. 多协议收发与 NAS 共享目录永久归档
- **标准协议支持**：收信完整支持 **IMAP**（含 `UIDVALIDITY` 变更检测与远端自定义文件夹映射）与 **POP3**，支持后台按间隔自动同步与手动一键收取；发信支持 **SMTP**（SSL/TLS、STARTTLS），支持 `Reply-To` 优先识别、「回复全部」、抄送（CC）、密送（BCC，发信字节流底层物理剥离 `Bcc` 头）及单封最高 **100 MB** 附件。
- **共享目录 `.eml` 标准落盘**：每封邮件均以独立的 RFC 5322 标准 `.eml` 文件落盘至飞牛应用共享目录（`应用文件 / fnmail / mailbox`，升级时自动平滑迁移旧版私有目录归档），在飞牛「文件管理」、SMB 挂载、RAID 冗余、定时快照与异地备份中直接可见、可独立导出。
- **墓碑机制与防重复拉取**：内置 `synced_uids` 远端 UID 墓碑记录与只增不减的已读同步策略；普通删除先移入本地「已删除」回收站，移动或彻底删除后的邮件不会在后续定时收信中被重复拉回。

### 3. 纯浏览器本地附件在线预览与在线 Office 套件（金山文档 / WPS & Google，可选）
- **全格式本地渲染**：内置按需懒加载的 `Flyfish File Viewer` 渲染引擎（首屏零阻塞），无需在 NAS 上额外部署 Office 或 PDF 服务端套件，即可在浏览器本地直接预览 **PDF、Word（doc/docx）、Excel（xls/xlsx/ods/csv）、PowerPoint（ppt/pptx）、常见图片、音视频及代码/文本文件**。
- **金山在线文档 / WPS 三模式集成**：支持在「系统工具」按需切换——**模式一：个人版官方 Skill（推荐 · 免费免配置）**（基于官方开源 `kdocs-cli` / `kdocs-app/kdocs-skill`，面向普通 WPS 个人账号，无需 AppID / 回调地址 / 公网 IP / 商业高级版许可，支持浏览器一键登录与粘贴 Token）、**模式二：WPS 365 开放平台 OAuth**（对接 `open.wps.cn` v7 接口，需商业高级版租户权限，兼容旧版 v1）与 **模式三：WPS WebOffice 开放平台回调**（`solution.wps.cn`，文件直接存 NAS 本地，内置 `WPS-2` 签名校验、三阶段/单阶段保存、重命名、版本历史与 `fnmailprobe1` 探测文档）。支持 `.doc/.docx/.wps/.wpt/.xls/.xlsx/.et/.ett/.ppt/.pptx/.dps/.dpt/.pdf/.ofd/.csv/.txt/.rtf` 等格式。
- **Google 在线 Office 套件（Docs / Sheets / Slides）**：支持在附件菜单或本地预览页一键上传并转换为 Google 在线文档进行预览与编辑（默认复用云端会话）。
- **统一极简编辑体验与回传闭环**：金山文档与 Google 两个套件入口在附件卡片和预览顶栏并列展示（自动高亮已就绪套件）——**未配置时自动跳转全宽配置教程页，配置完成后默认直接内嵌打开，内嵌打不开时在报错页清晰引导「在独立窗口打开文档」**；编辑完成后均支持**直接下载到本地**、**一键回复 / 回复全部 / 发新邮件（服务端暂存免 Base64 中转）** 或 **直接原子保存到飞牛共享目录（默认 `fnmail/mailbox/编辑保存`）**。
- **流式播放与宿主联动**：服务端支持 Gzip 静态资源缓存与 HTTP `Range`（`206 Partial Content`）分片流式响应；在飞牛桌面环境下，亦支持直接调起飞牛系统默认应用打开或在线编辑附件。

### 4. 纵深安全与隐私防护
- **访问鉴权与防爆破**：首次启动强制初始化访问口令，采用 `scrypt` 算法加盐哈希存储；登录与改密接口内置基于来源 IP 的滑动窗口防暴力破解限流器，状态变更接口强制校验同源 `Origin` 与防伪请求头以防御 CSRF。
- **凭据认证加密**：邮箱密码/授权码采用基于本机独有密钥（权限 `0600`）的 `HMAC-SHA256` 认证加密存储，具备严格的密文完整性校验。
- **沙箱与反追踪隔离**：邮件正文置于受限 `sandbox` iframe 中渲染，正文与附件接口下发严格的动态 `Content-Security-Policy`（CSP）响应头及绑定单封邮件的短效只读媒体票据（`_mt`）；默认拦截外部远程图片与 CSS 外链追踪像素。

### 5. 高效通讯录与全文检索
- 支持联系人的增删改查、分组管理、从历史往来邮件一键自动采集地址、标准模板下载以及 **CSV 批量导入 / 全量导出**（自动识别 UTF-8 与 Excel GBK 编码）。
- 写信时收件人/抄送/密送框支持姓名与邮箱前缀实时联想补全，兼容带逗号双引号显示名及多种分隔符批量粘贴。
- 支持跨发件人、收件人、抄送人、主题、完整正文文本及附件文件名的快速检索。

---

## 三、技术架构与存储目录

### 技术栈概览

| 模块 | 技术方案 | 说明 |
| :--- | :--- | :--- |
| **后端服务** | Python 3 标准库 | `ThreadingHTTPServer` + `sqlite3` + `imaplib` / `poplib` / `smtplib` + `email`，**零第三方 Python 依赖** |
| **前端工作台** | 原生 JavaScript + CSS3 | 无重型前端框架运行时开销，内置多标签页状态隔离引擎 |
| **在线预览引擎** | Flyfish File Viewer 3.3.3 | 基于 Web Component / Shadow DOM 与按需加载 Worker 的纯前端文档渲染 |
| **应用封装** | 飞牛 OS `.fpk` 标准包 | 含安装/升级端口配置向导、生命周期守护脚本与 GitHub Actions 自动构建流水线 |

### NAS 数据存储目录结构

| 路径说明 | 飞牛 OS 环境变量 / 位置 | 存储内容与备份建议 |
| :--- | :--- | :--- |
| **邮件原文归档目录** | `TRIM_DATA_SHARE_PATHS`（即飞牛文件管理中的 `应用文件 / fnmail / mailbox`） | 按账号与日期存放全部标准 `.eml` 邮件原文。**可直接纳入飞牛快照、云同步或异地备份策略**。 |
| **应用私有数据目录** | `TRIM_PKGVAR`（应用内部数据区） | 存放 SQLite 索引库 `fnmail.db`、主密钥 `secret.key`（`0600`）、服务配置 `config.json` 及自动轮转日志 `fnmail.log`。覆盖升级时完整保留。 |

---

## 四、安装与升级指南

### 环境要求
- **操作系统**：飞牛 OS（fnOS）`0.9.27` 及以上版本（全架构通用 `platform=all`，系统内置 Python 3 即可直接运行）。

### 安装步骤
1. 前往本仓库 [**Releases 页面**](https://github.com/zcc0030/feiniumail/releases/latest)，在最新版本底部的 **Assets** 中下载 `fnmail.fpk`。
2. 登录飞牛 OS 桌面，打开 **「应用中心」** → 点击左下角 **「手动安装」** → 上传 `fnmail.fpk`。
3. 按照安装向导确认服务监听端口（默认 `7300`，向导支持端口占用冲突检测）并完成安装。
4. 双击桌面 **「肥牛邮箱」** 图标（或在浏览器访问 `http://<NAS-IP>:7300`），首次进入设置本地访问口令（至少 6 位），随后在「账号管理」中添加邮箱账号即可开始收发。

> **邮箱授权码提示**：接入 QQ 邮箱、163/126 邮箱、Gmail、阿里企业邮箱等主流服务商时，请在对应网页邮箱后台开启 POP3/IMAP/SMTP 服务，并使用生成的**客户端专用密码 / 授权码**填写收发密码，切勿直接填写网页登录密码。

### 覆盖升级说明
下载新版本 `fnmail.fpk` 后直接在「应用中心 → 手动安装」上传覆盖即可：自定义端口设置、已有邮箱账号、通讯录及全部本地 `.eml` 邮件归档均会自动无缝延续。

---

## 五、开发构建与自动化测试

### 仓库目录结构

```text
feiniumail/
├── fnmail/                     # 飞牛 .fpk 应用源码目录
│   ├── app/
│   │   ├── server/             # Python 3 零依赖后端服务（HTTP API、SQLite、收发同步、安全沙箱）
│   │   └── www/                # 前端多标签工作台静态资源与按需加载的附件预览引擎
│   ├── cmd/                    # 飞牛应用生命周期控制脚本（start/stop/status/install/upgrade）
│   ├── config/                 # 飞牛权限声明（privilege）与共享目录资源映射（resource）
│   ├── wizard/                 # 安装与设置端口配置向导表单
│   ├── manifest                # 应用元数据与版本变更记录
│   └── LICENSE                 # 随包分发的 MIT 许可证文本
├── viewer/                     # 附件在线预览引擎打包工程（esbuild）
├── scripts/
│   └── build_fpk.py            # 跨平台自动化校验、测试与 .fpk 封装脚本
├── tests/
│   └── test_feiniumail.py      # 后端核心逻辑、端到端 HTTP 安全与前端多标签回归测试套件
└── .github/workflows/
    └── release.yml             # GitHub Actions 云端测试、编译与 Release Assets 自动发布流水线
```

### 常用开发命令

```bash
# 1. 运行全量单元测试与集成测试（Python unittest + Node VM 前端逻辑校验）
python3 -m unittest discover -s tests -v

# 2. 校验语法、运行测试并构建生成飞牛安装包 fnmail.fpk
python3 scripts/build_fpk.py --output fnmail.fpk
```

仓库已配置 GitHub Actions 工作流（[`.github/workflows/release.yml`](./.github/workflows/release.yml)）：推送 `v*` 版本标签或手动触发 `workflow_dispatch` 时，云端会自动执行全套单元测试、构建 `fnmail.fpk` 并将其上传至对应 GitHub Release 的 **Assets** 中。

---

## 六、开源许可与第三方开源声明

### 1. 项目开源许可证（MIT License）

本项目源代码基于 [**MIT License**](./LICENSE) 开源发布。在保留原始版权声明与许可声明的前提下，您可以自由地使用、复制、修改、合并、发布、分发本软件（包括个人自用、二次开发及重新分发）。完整授权条款请参阅仓库根目录下的 [`LICENSE`](./LICENSE) 文件。

### 2. 第三方开源软件致谢与声明（Third-Party Notices）

本项目在前端附件预览与飞牛宿主交互中集成了以下优秀的开源软件或官方 SDK，其各自的版权与开源许可证归原作者所有：

| 组件名称 | 用途说明 | 开源许可证 | 项目主页 |
| :--- | :--- | :--- | :--- |
| **Flyfish File Viewer** | 多格式文档统一在线预览核心与分格式渲染器 | Apache-2.0 | [flyfish-dev/file-viewer](https://github.com/flyfish-dev/file-viewer) |
| **Mozilla pdf.js** | PDF 文档解析、WASM 解码与 Canvas 渲染 | Apache-2.0 | [mozilla/pdf.js](https://github.com/mozilla/pdf.js) |
| **SheetJS (xlsx)** | Excel / ODS / CSV 电子表格解析与渲染 | Apache-2.0 | [SheetJS](https://git.sheetjs.com/sheetjs/sheetjs) |
| **docx-preview** | Word `.docx` 文档排版渲染 | Apache-2.0 | [VolodymyrBaydalka/docxjs](https://github.com/VolodymyrBaydalka/docxjs) |
| **JSZip** | Office Open XML 压缩包浏览器端解包 | MIT / GPL-3.0 | [Stuk/jszip](https://github.com/Stuk/jszip) |
| **DOMPurify** | 预览组件内部富文本安全净化 | MPL-2.0 / Apache-2.0 | [cure53/DOMPurify](https://github.com/cure53/DOMPurify) |
| **Noto Sans SC** | PDF 预览中文回退字库 | SIL OFL-1.1 | [notofonts](https://github.com/notofonts) |
| **Trim Web App SDK** | 飞牛 OS 桌面窗口宿主能力桥接（打开本地文件等） | 官方公开 SDK | `fnmail/app/www/vendor/trim-web-app.js` |

详细的随包第三方许可证文本清单位于 [`fnmail/app/www/file-viewer/NOTICE.txt`](./fnmail/app/www/file-viewer/NOTICE.txt) 及其同级 `licenses/` 目录下；二次分发本软件时请一并保留上述声明文件。

---

## 七、隐私政策、贡献指南与法律免责声明

### 1. 数据安全与隐私承诺
- **纯本地运行**：本软件不包含任何用户行为统计、崩溃遥测、广告代码或隐蔽外联逻辑。
- **网络边界透明**：除主动连接您本人配置的收发信服务器（IMAP / POP3 / SMTP）、您在阅读某封具体邮件时手动点击「显示远程图片」，或您主动启用并点击「金山在线文档 / Google 在线 Office」打开附件外，本软件不会向任何外部服务器发起请求。
- **公网暴露建议**：若您需要将肥牛邮箱通过反向代理或端口映射暴露至公网访问，**强烈建议配置 HTTPS（TLS）加密传输并启用强访问口令**，同时定期备份您的 NAS 数据。

### 2. 贡献与安全问题反馈
- 欢迎通过 [GitHub Issues](https://github.com/zcc0030/feiniumail/issues) 提交缺陷报告或功能建议，也欢迎提交 Pull Request（提交前请确保 `python3 scripts/build_fpk.py` 测试全部通过）。
- 若发现潜在的安全漏洞，请避免在公开 Issue 中直接披露完整攻击载荷，建议先脱敏描述问题以便及时修复。

### 3. 商标声明
本文中提及的「飞牛」、「飞牛 OS」、「fnOS」及相关系统名称与标识，其商标权与著作权均归属其各自合法权利人所有，此处仅用于指明本软件的兼容运行平台。

### 4. 免责声明（Disclaimer）
1. 本软件按 **「原样」（"AS IS"）** 免费开源提供，不附带任何明示或暗示的担保，包括但不限于对适销性、特定用途适用性、连续可用性及不侵权的担保。
2. 请用户在重要业务或生产场景中审慎评估风险，并务必配合 NAS 快照或异地备份机制做好数据冗余（特别是配置为「POP3 收信后不保留服务器副本」时）。
3. 使用者应严格遵守所在地法律法规及所接入邮件服务商的服务条款，严禁将本软件用于发送垃圾邮件（Spam）、网络钓鱼或任何非法用途。
4. 在任何情况下，本项目作者与贡献者均不对因使用或无法使用本软件（包括但不限于程序缺陷、误操作、硬件损坏、网络中断、第三方服务变更或未授权访问）所引发的任何数据丢失、邮件损毁、信息泄露或任何直接、间接、附带、特殊及衍生损害承担法律责任。使用本软件即视为您已充分阅读、理解并同意上述全部条款。

---

<div id="english-documentation"></div>

## English Documentation

**FeiniuMail** is a self-hosted, privacy-first web email client and local `.eml` archiver built specifically for **Feiniu OS (fnOS)** NAS devices. It works seamlessly inside the native fnOS desktop window or via direct browser access (`http://<NAS-IP>:<Port>`), keeping 100% of your email bodies, inline assets, and attachments stored locally on your own NAS without any third-party cloud relays.

> **Non-Affiliation Notice**: FeiniuMail is an independent community open-source project and is not affiliated with, endorsed by, or sponsored by the official Feiniu / fnOS team.

### Highlights
- **Browser-Style Multi-Tab Workspace**: Browse your global message list while opening individual emails, multiple compose drafts, attachment previews, contacts, and account settings side by side in independent tabs without blocking or losing state.
- **Standard `.eml` Shared-Folder Archiving**: Supports **IMAP** (with `UIDVALIDITY` tracking & folder mapping), **POP3**, and **SMTP** (`Reply-To` aware, Reply-All, dynamic signatures, `Bcc` header stripping, up to 100 MB attachments). Every message is saved as a standard `.eml` file under the fnOS shared folder (`fnmail/mailbox`) for effortless snapshot & backup integration, backed by `synced_uids` tombstones to prevent re-downloading deleted mail.
- **100% Client-Side Attachment Preview & Optional Online Editing**: On-demand lazy-loaded `Flyfish File Viewer` renders PDF, Word, Excel, PowerPoint, images, audio/video (with HTTP `Range` streaming), and source code/text directly in the browser without uploading files anywhere. Optionally edit and round-trip attachments via **Kingsoft Docs / WPS** (Personal Skill `kdocs-cli`, WPS 365 OAuth, or WebOffice local NAS callback) or **Google Docs / Sheets / Slides**, with direct download, reply/compose staging, and atomic save to NAS.
- **Defense-in-Depth Security**: Pure Python 3 standard-library backend (zero third-party Python dependencies), `scrypt` passcode authentication with brute-force rate limiting, CSRF protection, `HMAC-SHA256` authenticated credential encryption (`0600`), short-lived per-message media tickets (`_mt`), and strict dynamic `Content-Security-Policy` sandboxing.

### Installation & Build
1. Download the latest `fnmail.fpk` from [**GitHub Releases**](https://github.com/zcc0030/feiniumail/releases/latest) and upload it via **fnOS App Center → Manual Install**.
2. To run tests and build from source:
   ```bash
   python3 -m unittest discover -s tests -v
   python3 scripts/build_fpk.py --output fnmail.fpk
   ```

### License & Disclaimer
- **License**: Released under the [**MIT License**](./LICENSE). Third-party open-source attributions (`Flyfish File Viewer`, `pdf.js`, `SheetJS`, `docx-preview`, `JSZip`, `DOMPurify`, `Noto Sans SC`) are documented in [`fnmail/app/www/file-viewer/NOTICE.txt`](./fnmail/app/www/file-viewer/NOTICE.txt).
- **Disclaimer**: Provided **"AS IS"** without warranty of any kind. Always maintain regular NAS backups and comply with applicable laws and email provider terms of service. The authors and contributors assume no liability for any data loss or damages arising from the use of this software.
