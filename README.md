# 此项目为100%纯AI生成，无人类代码污染。

# 肥牛邮箱（FeiniuMail）

> 运行在 NAS 上的网页版邮件客户端 —— 让每一封邮件都安全留存在你自己的设备里。

肥牛邮箱是一款**专为飞牛 OS（fnOS）打造**的网页版邮件客户端。它提供「飞牛桌面窗口」与「独立 IP:端口」双入口，只需浏览器即可轻松收发邮件、管理多账号与通讯录。**所有邮件正文与附件均强制保存在 NAS 本地**，绝不经过任何第三方服务器中转。本应用为第三方开源项目，非飞牛官方出品。

---

## 一、主要功能

### 1. 收信与本地永久归档
- 完整支持 **POP3** 与 **IMAP** 协议（自动跟踪 `UIDVALIDITY` 与远端自定义文件夹映射），提供定时自动后台收取与手动一键同步。
- 每一封收到的邮件都会连同附件一起，以独立的 **`.eml` 标准原文格式**落盘至飞牛共享目录（`应用文件 / fnmail / mailbox`，支持旧版数据平滑自动迁移），在文件管理、SMB、快照与云同步中直接可见可用。
- 采用「只增不减」的已读同步与远端 UID 墓碑机制：已读状态只升级不回退；普通删除先移入本地「已删除」回收站，删除或移动后的邮件不会在下一次收信时被重复拉回。

### 2. 类浏览器多标签工作区、发信与在线附件预览
- **类浏览器多标签页交互**：写信、附件在线预览、单封邮件独立阅读（支持「新标签打开」与 `Ctrl`/中键点击）、通讯录、账号管理与系统工具均采用多标签页并行架构，可同时打开多封草稿、多个附件预览与多封邮件对照查阅，互不遮挡干扰。
- 基于 **SMTP** 协议发信，完整支持「回复 / 回复全部」（优先识别 `Reply-To`）、抄送（CC）、密送（BCC）、多账号动态签名切换与超大附件（单封最高合计 100 MB）。
- 内置纯浏览器本地渲染的**附件在线预览**（按需懒加载 `Flyfish File Viewer`，支持 PDF、Word、Excel、PPT、图片、音视频及常见代码/文本），同时支持在飞牛桌面下直接调起 NAS 默认应用打开附件。
- 发出的所有邮件均在本地生成「已发送」副本（支持全文、抄送与附件文件名检索），发送字节流从源头剥离 `Bcc` 头信息，杜绝密送名单泄露。

### 3. 高效通讯录
- 内置轻量化通讯录，支持下载标准模板并通过 **CSV 批量导入 / 全量导出**（自动按邮箱去重，单次支持 5000 条）。
- 智能联想输入：在收件人/抄送区键入姓名或邮箱片段，实时弹出候选列表，支持键鼠快捷选中。
- 兼容双引号显示名与多种分隔符（逗号、分号、换行），轻松应对从外部 Excel 或文本中直接粘贴群发名单的场景。

### 4. 访问与底层安全
- 首次部署需初始化访问口令（`scrypt` 哈希存储 + 登录防暴力破解限流），写操作具备同源与防伪请求头 CSRF 校验。
- 邮箱密码及敏感配置采用 `HMAC-SHA256` 认证加密存储（权限 `600`），邮件正文与附件读取采用绑定单封邮件的短效只读票据与严格动态 `Content-Security-Policy` 沙箱隔离。
- 默认隔离邮件正文中的远程图片与 CSS 外链追踪资源，有效防御钓鱼邮件、存储型 XSS 与隐私嗅探。

### 5. 极简部署与开发维护
- 后端基于纯 Python 3 标准库开发，**零第三方 Python 库依赖**，无需折腾复杂的运行环境。
- 提供独立安装/升级配置向导，自动进行**端口占用检测**并保留自定义服务端口。
- 仓库内置自动化测试与跨平台一键打包脚本：
  - 运行测试套件：`python3 -m unittest discover -s tests -v`
  - 构建 `.fpk` 安装包：`python3 scripts/build_fpk.py`

---

## 二、核心优势

### 1. 告别「换机丢邮件」，数据永不离线
传统客户端（如 Foxmail、Outlook）将数据与单台电脑深度绑定，一旦面临重装系统、硬盘损坏或更换设备，数据迁移极易发生残缺。
肥牛邮箱是**纯 NAS 端应用**，邮件资产统一托管在 NAS 端。无论你换电脑、换系统还是重装浏览器，只要打开网页，历史邮件和通讯录就在那里。无需任何导入导出，无需漫长重步。

### 2. 依托 NAS 级高可靠性，逐封永久留存
每封邮件均以标准 `.eml` 原文落盘至飞牛应用共享目录（`fnmail/mailbox`），这使得你的邮件目录能直接享受 NAS 系统自带的数据保护红利 —— RAID 阵列冗余、定时快照、异地备份、云盘同步策略均可无缝覆盖。你的邮件资产将享有与珍贵照片、重要文档同等级的最高安全保障。

### 3. 拒绝第三方中转，真正的数据主权
整条链路仅在你的终端、NAS 与邮件服务商之间闭环运作。没有中间商的二次缓存，也没有第三方云端的数据分析。数据主权 100% 归属你自己，高度契合注重隐私与合规要求的用户。

### 4. 无惧服务商容量限制与清理策略
邮件一旦安全着陆于 NAS，便彻底摆脱了原邮箱的容量紧箍咒和自动清理规则。哪怕原邮箱网盘告急，哪怕服务商定期清空旧数据，你的本地归档依然毫发无损。

### 5. 覆盖安装，无痛升级
安装包极致轻量，维护成本极低。后续版本升级完美支持**覆盖安装**：内部数据目录与账号配置原地保留，升级后所有邮件、账号、通讯录无缝延续，不折腾。

---

## 三、安装指南

肥牛邮箱专为飞牛 OS 设计，安装过程极其简便，仅需两步：

1. **获取安装包**：在项目发布页下载最新版本的 `.fpk` 格式应用包。
2. **手动安装**：
   - 登录您的飞牛 OS 桌面，打开「**应用中心**」。
   - 点击左下角的「**手动安装**」按钮。
   - 选择并上传刚刚下载的 `.fpk` 文件。
   - 跟随向导简单配置服务端口，点击完成即可一键部署。

---

## 四、适用场景

> **核心前提**：本应用为飞牛 OS（fnOS）专属的 `.fpk` 应用，**必须在飞牛 OS 环境下运行**。暂不支持其他操作系统或其它品牌的 NAS 系统。

在满足上述前提下，肥牛邮箱完美契合以下人群与场景：

- **数字资产囤积者**：希望将散落在多台电脑、多个客户端上的工作/个人历史邮件，集中沉淀到 NAS 进行长久且统一管理的用户。
- **「空间焦虑」患者**：原有邮箱服务商（如免费版企业邮箱）容量告急，需要一个无限容量的本地归档中心来释放云端空间的用户。
- **隐私与数据主权至上者**：处理敏感商业机密的小型团队或个人，绝不接受邮件被第三方邮件客户端云服务抓取、缓存或分析。
- **旧邮箱数据迁移备份**：准备离职或停用某个旧邮箱账号前，希望将所有历史往来邮件完整打包并安全留存在本地的用户。
- **多终端/多账号切换频繁者**：拥有多台设备（手机、平板、办公本），或者需要同时管理多个邮箱账号，希望在一个网页内就能跨设备获得完全一致的收发体验的用户。

---

## 五、免责声明

本项目仅为个人业余兴趣与娱乐性质的开源探索项目。**请勿将本软件应用于任何商业用途、企业办公或核心生产环境。**

本软件按“原样”提供，不带有任何明示或暗示的担保（包括但不限于对适销性、特定用途的适用性及非侵权性的担保）。在使用本软件的过程中，因不可抗力、软件缺陷、错误操作、网络故障或其他原因导致的数据丢失、邮件损坏、隐私泄露或任何直接、间接、偶然、特殊的损害，作者及贡献者概不承担任何法律责任。用户须自行评估风险，并承担因使用本软件所产生的一切后果。

---
---

# This project is 100% AI-generated, free from human code pollution.

# FeiniuMail

> A web-based email client designed for your NAS — keeping every message safely stored on your own device.

FeiniuMail is a dedicated email client built **exclusively for Feiniu OS (fnOS)**, delivered as a seamless web application. It provides both a native Feiniu desktop-window entry and direct `IP:port` access, allowing you to manage emails, multi-accounts, and contacts directly from your browser. **All email bodies and attachments are strictly saved locally on your NAS**, bypassing any third-party relay servers. Please note: This is a third-party open-source application and is not an official Feiniu product.

---

## 1. Key Features

### 1.1 Seamless Receiving & Permanent Archiving
- Fully supports **POP3** and **IMAP** protocols (with `UIDVALIDITY` tracking and custom folder mapping), featuring both scheduled background sync and one-click manual fetch.
- Every incoming message is independently archived as a standard **`.eml`** file inside the fnOS shared folder (`fnmail/mailbox`, with automatic migration from legacy private directories), making it directly accessible to fnOS File Manager, snapshots, and backup tasks.
- Adopts an "upgrade-only" read-state logic and remote UID tombstones: scheduled syncs never revert read status, and locally deleted (moved to Trash) or relocated messages are never re-downloaded on subsequent syncs.

### 1.2 Secure Sending, Drafts & Built-in Attachment Preview
- Dispatches emails via **SMTP**, supporting Reply / Reply-All (`Reply-To` aware), CC, BCC, per-account dynamic signatures, and large attachments (up to 100 MB per message).
- Built-in client-side **attachment preview** (on-demand lazy-loaded `Flyfish File Viewer` for PDF, Word, Excel, PowerPoint, images, audio/video, and code/text), plus native fnOS default-app opening.
- Outgoing emails are archived in a local "Sent" folder (searchable across full body text, CC, and attachment filenames), while `Bcc` headers are omitted from wire bytes at construction time.

### 1.3 Efficient Address Book
- Lightweight built-in contact manager supporting **bulk CSV import & full export** (up to 5,000 rows per batch, deduplicated by email address) with a downloadable template.
- Smart autocomplete suggestions in To/CC/BCC fields, supporting quoted display names alongside comma, semicolon, and newline delimiters.

### 1.4 Hardened Access & Security
- Mandatory `scrypt`-hashed access passcode on first launch with brute-force login rate limiting and CSRF validation on state-changing endpoints.
- Mailbox credentials are encrypted at rest with authenticated `HMAC-SHA256` (`0600` key file); message bodies and attachments use short-lived, single-message read-only media tickets and strict `Content-Security-Policy` sandboxing.
- Remote images and CSS tracking URLs in email bodies are blocked by default.

### 1.5 Painless Deployment & Packaging
- Pure Python 3 standard-library backend with **zero third-party Python dependencies**.
- Built-in setup wizard checks port availability during install/config and preserves custom ports across upgrades.
- Automated tests & cross-platform `.fpk` builder included: `python3 -m unittest discover -s tests -v` and `python3 scripts/build_fpk.py`.

---

## 2. Core Advantages

### 2.1 Say Goodbye to Data Loss When Switching Devices
Traditional clients (like Outlook or Thunderbird) bind your data to a single machine. If your hard drive crashes or you reinstall your OS, migrating that data is often a nightmare. 
FeiniuMail is a **pure NAS-native application**. Your email assets are hosted centrally on your NAS. Switch computers, change operating systems, or reinstall browsers — simply open the web UI, and your historical emails and contacts are exactly where you left them. No export, no import, no endless syncing.

### 2.2 Enterprise-Grade Reliability for Every Message
Because each email is saved as a standard `.eml` file, your mail directory inherits all the built-in data protection benefits of your NAS. RAID redundancy, scheduled snapshots, off-site backups, and cloud sync policies natively cover your inbox. Your emails enjoy the exact same top-tier security as your irreplaceable photos and crucial documents.

### 2.3 True Data Sovereignty, No Intermediaries
The entire communication loop is strictly between your device, your NAS, and your email provider. There are no third-party cloud caches and no external data analysis. Your data sovereignty is 100% yours, making it the perfect solution for privacy-conscious users and compliance-heavy workflows.

### 2.4 Unbound by Provider Storage Limits & Purge Policies
Once your email safely lands on your NAS, it breaks free from the storage quotas and auto-cleanup rules of your email provider. Even if your cloud inbox fills up or the provider routinely deletes old emails, your local archive remains completely intact and infinite.

### 2.5 Hassle-Free Upgrades
The application package is incredibly lightweight. Future updates support **seamless in-place over-installs**: your internal data directories and account settings remain untouched. Upgrading carries over all your emails, accounts, and contacts without any friction.

---

## 3. Installation Guide

FeiniuMail is specifically tailored for Feiniu OS, making installation a breeze:

1. **Download the Package:** Grab the latest FeiniuMail `.fpk` application file from the project's release page.
2. **Manual Installation:**
   - Log into your Feiniu OS desktop and open the "**App Center**" (应用中心).
   - Click the "**Manual Install**" (手动安装) button located in the bottom-left corner.
   - Select and upload the downloaded `.fpk` file.
   - Follow the simple wizard to configure your service port, click complete, and your deployment is ready to go.

---

## 4. Who is it for?

> **Prerequisite:** FeiniuMail is a dedicated `.fpk` package and **requires Feiniu OS (fnOS) to run**. Other operating systems and NAS brands are currently not supported.

Provided you meet the prerequisite, FeiniuMail is perfect for:

- **Digital Hoarders / Archivists:** Individuals looking to consolidate years of scattered emails from multiple PCs into a single, permanent NAS repository.
- **Users Hitting Storage Quotas:** People running out of space on free-tier or enterprise email providers, needing an unlimited local archive to free up cloud storage.
- **Privacy Advocates & Small Teams:** Professionals dealing with sensitive commercial data who refuse to let third-party cloud mail clients crawl, cache, or analyze their communications.
- **Migration & Backup Seekers:** Users planning to shut down, leave, or migrate away from an old email account, who need to securely download and indefinitely preserve all historical correspondence beforehand.
- **Multi-Device Power Users:** People juggling multiple devices (phones, tablets, work laptops) or managing multiple email accounts, seeking a universally consistent web-based inbox experience without installing clients everywhere.

---

## 5. Disclaimer

This project is an amateur, entertainment-oriented open-source endeavor created primarily for personal exploration. **Do not use this software in any commercial environments, corporate settings, or mission-critical production environments.**

This software is provided "as is", without warranty of any kind, express or implied, including but not limited to the warranties of merchantability, fitness for a particular purpose, and non-infringement. In no event shall the authors or contributors be liable for any claim, damages, or other liabilities arising from data loss, email corruption, privacy breaches, or any direct, indirect, incidental, or special damages caused by force majeure, software defects, user error, or network failure. Users assume full responsibility for assessing all risks and bear all consequences resulting from the use of this software.
