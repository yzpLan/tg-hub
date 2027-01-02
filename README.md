<div align="center">
  <img src="static/favicon.svg" alt="TG Hub" width="84" height="84">
  <h1>TG Hub</h1>
  <p><strong>自托管 Telegram 管理中心</strong></p>
  <p>让消息、文件、任务和 AI 在一个工作台里协同工作。</p>
  <p>
    <a href="https://github.com/yzpLan/tg-hub/releases"><img src="https://img.shields.io/github/v/release/yzpLan/tg-hub?label=release" alt="最新版本"></a>
    <a href="https://github.com/yzpLan/tg-hub/actions/workflows/images.yml"><img src="https://github.com/yzpLan/tg-hub/actions/workflows/images.yml/badge.svg?branch=stable" alt="构建与测试"></a>
    <a href="https://github.com/yzpLan/tg-hub/pkgs/container/tg-hub"><img src="https://img.shields.io/badge/Platform-amd64%20%7C%20arm64-7c3aed" alt="amd64 与 arm64"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL--3.0-blue" alt="AGPL-3.0"></a>
  </p>
  <p><a href="#快速部署">快速部署</a> · <a href="#核心功能">核心功能</a> · <a href="docs/AI.md">AI 助手</a> · <a href="docs/MCP.md">MCP 接入</a> · <a href="CHANGELOG.md">更新日志</a> · <a href="https://github.com/yzpLan/tg-hub/issues">问题反馈</a></p>
</div>

---

TG Hub 面向 NAS、家庭服务器和个人 Telegram 用户。它把聊天归档、附件下载、自动转发、定时任务与可选的 AI 助手放在一个 Web 管理界面里，让你用自己的账号、在自己的设备上管理自己的数据。

- **一个容器**：无需额外数据库或模型容器，支持 amd64 / arm64。
- **多账号独立空间**：账号、聊天记录、下载和任务隔离管理。
- **AI 与 MCP 按需开启**：不用 AI 也能使用基本功能；模型与权限由你配置。
- **开源、自托管**：本地持久保存数据，支持备份迁移，不强制付费或捐赠。

## 核心功能

| 功能 | 能做什么 |
| --- | --- |
| 💬 聊天归档 | 实时采集群组、频道及有权限的会话；关键词过滤、保留期限、历史补采、筛选和导出。 |
| 📥 下载中心 | 转发附件给机器人，或提交 Telegram 消息链接、公开 HTTP/HTTPS 文件直链；分类保存、进度与队列管理。 |
| ⏱️ 自动化 | 按规则转发消息，Cron 定时发送，支持关键词、正则表达式、命令前缀和单次测试。 |
| 🤖 AI 助手 | 网页与 Telegram Bot 均可问答、查任务、找消息、分析群聊；可保存和切换多个兼容模型。 |
| 🔌 MCP 接入 | 将已授权的查询、任务管理及消息发送工具提供给支持 Streamable HTTP + Bearer 的 AI 客户端。 |
| 🖥️ 工作台 | 多账号切换、实时状态、分类日志、桌面/手机布局、深浅主题及数据维护。 |

### 从自然语言开始

启用 AI 后，不必记全部菜单路径，直接问：

- “最近三天，各个归档群里有哪些值得关注的新工具和软件更新？”
- “帮我查一下今天的定时任务，还有机器人的实际回复。”
- “我下载过的某个文件保存在什么位置？”
- “这个工作空间有多少个归档来源？哪些采集异常？”

大范围消息可以先在本地筛选、去重，再由模型分析候选；如需完整回顾，也可明确要求逐条总结。AI 会提供实际扫描和分析范围，重点速览可能遗漏。支持网页快捷命令和 Bot 的 `/ai`、`/model` 入口。

AI 与 MCP 默认关闭，分别按当前工作空间授权。AI 需要用户自己的兼容 API，问题及本轮查询结果会发送给所选模型服务商。消息发送档需明确授予，建议从只读开始。详见 [AI 配置与数据说明](docs/AI.md) 和 [MCP 接入与权限说明](docs/MCP.md)。

## 快速部署

**安装要求：** Docker Engine + Docker Compose；支持 Linux amd64 和 arm64。已有 Portainer、群晖、飞牛或其他 NAS 的 Docker 环境即可尝试，不需要安装 Python。

### 方式一：Portainer / Docker Compose（推荐）

在 Portainer 中新增 Stack，粘贴下面的 Compose。在 Stack 环境变量中设置 `TG_HUB_ADMIN_PASSWORD` 为自己的强密码，再部署。数据和下载先使用 Docker 持久卷，无须提前创建宿主机目录。

~~~yaml
services:
  tg-hub:
    image: ghcr.io/yzplan/tg-hub:latest
    restart: unless-stopped
    ports:
      - "${TG_HUB_BIND:-127.0.0.1}:8786:8786"
    environment:
      TZ: Asia/Shanghai
      TG_HUB_ADMIN_PASSWORD: "${TG_HUB_ADMIN_PASSWORD:?Set a strong password first}"
      TG_HUB_DATA: /data
      TG_HUB_DOWNLOADS: /downloads
    volumes:
      - tg_hub_data:/data
      - tg_hub_downloads:/downloads
    security_opt:
      - no-new-privileges:true
    cap_drop:
      - ALL

volumes:
  tg_hub_data:
  tg_hub_downloads:
~~~

- **本机访问：** 打开 `http://127.0.0.1:8786`，管理员用户名为 `root`，密码为上面设置的密码。
- **可信局域网访问：** 将 `TG_HUB_BIND` 设为 NAS 的实际私有 IP，再通过 `http://NAS的IP:8786` 访问；不要直接向公网开放 8786。
- **固定保存位置：** 如果希望将下载直接放到 NAS 指定目录，推荐使用仓库提供的 [完整 Compose](compose.release.yml) 与 [环境变量示例](.env.example)，将环境变量中的两个挂载目录设置为宿主机绝对路径，并设置具有写入权限的 PUID / PGID。

### 方式二：命令行

将上面的内容保存为 `compose.yaml`，在同目录创建 `.env`，填写 `TG_HUB_ADMIN_PASSWORD=你的强密码`，需要局域网访问时再填写 NAS 的真实私有 IP 作为 `TG_HUB_BIND`。保护 .env，不将密码提交到 Git。

~~~bash
docker compose pull
docker compose up -d
~~~

当前正式版：**1.1.7**。默认使用 `ghcr.io/yzplan/tg-hub:latest` 正式通道；如需锁定版本，改用 `ghcr.io/yzplan/tg-hub:1.1.7`。预发布 `:beta` 不建议日常使用。镜像实际架构及版本见 [GHCR](https://github.com/yzpLan/tg-hub/pkgs/container/tg-hub)。

> 完整 Compose 默认保留空数据目录时的初始账号 `root` / `admin`。本页快速部署要求显式设置强密码；无论哪种安装方式，使用非回环地址前都必须更换默认密码。初始环境变量仅首次初始化生效，之后在 Web 个人信息中管理账户。

## 首次使用

1. 登录 Web 管理界面。
2. 从 [Telegram 开发者页面](https://my.telegram.org/apps) 获取自己的 API ID 和 API Hash，在账号管理扫码登录（支持两步验证）。
3. 添加需要采集的会话，新来源默认开启之后的实时归档；旧消息需要手动新建历史同步任务。
4. 按需配置自己的 Bot Token 和授权用户 ID，先私聊机器人 `/start`，再转发文件进行测试。
5. 按需设置转发、定时规则；先预览和单次确认测试，再启用。若从其他工具迁移，先停用相同的旧任务，避免重复发送。
6. 可选开启 AI 或 MCP，先授予最少权限，再根据需要调整。

## 数据、更新与备份

| 容器目录 | 保存内容 |
| --- | --- |
| `/data` | SQLite 数据库、会话、配置、聊天归档及任务运行记录 |
| `/downloads` | 文件、图片、视频、音频，按 Telegram 账号分类保存 |

### 更新

先停止服务并备份上述两个持久挂载。Portainer 更新原 Stack、重新拉取镜像即可；命令行在原目录执行：

~~~bash
docker compose pull
docker compose up -d
~~~

使用完整 release Compose 时，命令加上 `-f compose.release.yml`。不要更换或删除旧挂载、随意更改 Stack 名称或执行会删除数据卷的命令；固定版本用户应先修改镜像版本。不要同时运行两个会执行同一 Telegram 自动化的实例。

### 归档与备份策略

普通消息默认每 5 分钟批量写入 SQLite，网页实时可查。支持 1–60 分钟自定义间隔和「立即归档」，不重复生成 TXT 文件，可按需导出 TXT、JSON 或 HTML。

**突然断电或异常退出可能丢失尚未落盘的普通消息。** 停机、暂停、断线期间默认不自动补采；旧消息需手动同步。普通归档可调保留期限（新来源默认 30 天），系统日志仅手动清理。关键配置、凭证、任务、防重记录及手动历史保留完整同步。

<details>
<summary>更多备份与存储细节</summary>

- 普通实时消息、编辑、删除、引用补齐和常规信息日志采用有界内存队列及 SQLite WAL NORMAL；压力或关键操作可提前保存，普通消息不逐条写运行日志。工作空间变更汇总、异常和关键任务日志仍保留。
- 正常退出与「立即归档」提交当前工作空间本地已收消息，手动历史独立保存。数据库过期归档在启动、本地跨零点及修改期限时检查；健康来源例行检查约每 5 分钟一次。
- 普通配置导出不含登录凭证，导入任务默认停用；包含登录凭证的导出需管理员密码和风险确认，是明文敏感文件，不含 Web 管理员密码、归档及下载内容或其他工作空间。仅允许导入到空工作空间，不覆盖已有账号；旧版加密备份仍可按原密码导入。
- Telegram 登录会话使用 SQLite WAL，关键会话写入 FULL，已识别普通缓存可用 NORMAL；断电可能回滚部分缓存。迁移前不要先退出 Telegram 使会话撤销，也不要在运行中仅复制单个 .session 文件，应该停机备份完整挂载或使用应用内备份。
- 旧下载记录与文件保留。下载账号目录使用 Telegram 用户名或昵称和固定 ID，仅建立 files、photos、videos、audios 分类。

更多技术说明见 [存储写入优化与对照测试](docs/PERFORMANCE.md)。

</details>

## 安全与使用边界

- 建议使用可信局域网或经过正确配置的 HTTPS 反向代理。默认绑定本机地址；HTTPS 代理应保留原始 Host（含端口），如有重写，可配置 `TG_HUB_PUBLIC_ORIGINS` 为完整外部访问地址，并在 HTTPS 专用部署使用 `TG_HUB_SECURE_COOKIE=1`。完整环境变量见 [.env.example](.env.example)。
- 不要分享数据库、Telegram 会话、API Hash、Bot Token、AI 密钥、明文凭证备份或含私人内容的日志。模型 API 的密钥不回显，MCP 访问密钥由工作空间独立管理。
- AI 和 MCP 默认关闭；只授予必要权限。最高权限可执行发送操作，请明确收件人、内容和操作目标，并核对实际执行结果。请认真对待最高权限及第三方模型数据处理政策。公开实时联网仅适用于当前已适配的官方 DeepSeek 服务。
- 链接下载器拒绝内网地址、嵌入凭证的 URL 和非标准端口；如启用 Fake-IP 代理，可能通过加密公网 DNS 获取真实公网地址，仅发送域名，不发送 URL 路径、查询或凭证。需要关闭时在容器环境变量中设置 `TG_HUB_PUBLIC_DNS_FALLBACK=0`。
- 不绕过 Telegram 内容保护、不保存自毁消息；不支持 BT/磁力、网页视频解析或登录 Cookie 下载。请遵守 Telegram 服务条款，仅处理你有权访问、保存和转发的内容。

详见 [SECURITY.md](SECURITY.md)，发现漏洞优先通过 GitHub 私密报告入口（如已启用），不要公开发送可利用细节或凭据。TG Hub 是独立开源项目，并非 Telegram 官方产品；请自行评估风险并备份重要数据。

## 项目文档

| 文档 | 内容 |
| --- | --- |
| [AI 助手](docs/AI.md) | 模型配置、Web / Bot、多模型切换、权限、数据与调用预算 |
| [MCP 接入](docs/MCP.md) | 客户端对接、三档权限、工具及发送防重 |
| [存储性能](docs/PERFORMANCE.md) | 持久化机制及优化对照 |
| [功能验收](docs/ACCEPTANCE.md) | 功能回归与验收 |
| [更新日志](CHANGELOG.md) | 版本功能、升级兼容 |
| [发布流程](docs/RELEASE.md) | 镜像、正式/测试通道与 CI |

<details>
<summary>源码构建与开发测试</summary>

源码构建使用仓库的 `compose.yml`，用户部署推荐只拉镜像的 `compose.release.yml`。正式发布由 CI 校验版本、双架构构建及回归测试，通过 stable 分支或版本一致的标签发布固定镜像与 latest。

~~~sh
docker compose build
docker compose up -d
python3 tools/check_release.py 1.1.7
sh tools/run_smoke_tests.sh tg-hub:1.1.7
sh tools/compose_smoke.sh tg-hub:1.1.7
~~~

独立 `-dev.N` 开发版本可使用 `sh tools/build_local_dev.sh` 离线迭代，需脚本指定的已有基础镜像且依赖完全相同，不覆盖正式标签、不启动生产工作空间。正式版使用完整构建及 CI。

</details>

## 开源与支持

TG Hub 使用 [AGPL-3.0 许可证](LICENSE)，现有功能不设付费门槛。修改版本如对外分发或作为网络服务提供，应根据许可证向相关用户提供对应源码。第三方模型服务的费用由所选服务商决定。

### 支持项目

如果 TG Hub 对你有帮助，欢迎 ⭐ **Star**、分享、[反馈问题](https://github.com/yzpLan/tg-hub/issues) 或提交代码，一起让项目变得更好。

Copyright © 2026 yzpLan.
