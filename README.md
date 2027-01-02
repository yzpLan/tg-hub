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
    <a href="https://t.me/yzplan_tghub"><img src="https://img.shields.io/badge/Telegram-交流群-26A5E4?logo=telegram&logoColor=white" alt="Telegram 交流群"></a>
  </p>
  <p><a href="#快速部署">快速部署</a> · <a href="#核心功能">核心功能</a> · <a href="#界面预览">界面预览</a> · <a href="docs/AI.md">AI 助手</a> · <a href="docs/MCP.md">MCP 接入</a> · <a href="CHANGELOG.md">更新日志</a> · <a href="https://github.com/yzpLan/tg-hub/issues">问题反馈</a> · <a href="https://t.me/yzplan_tghub">Telegram 交流群</a></p>
</div>

---

TG Hub 面向 NAS、家庭服务器和个人 Telegram 用户。它把聊天归档、附件下载、自动转发、定时任务与可选的 AI 助手放在一个 Web 管理界面里，让你用自己的账号、在自己的设备上管理自己的数据。

- **一个容器**：无需额外数据库或模型容器，支持 amd64 / arm64。
- **多账号独立空间**：账号、聊天记录、下载和任务隔离管理。
- **AI 与 MCP 按需开启**：不用 AI 也能使用基本功能；模型与权限由你配置。
- **开源、自托管**：本地持久保存数据，支持备份迁移，不强制付费或捐赠。

## 核心功能

- 💬 **聊天归档**：实时采集群组、频道及有权限的会话，支持过滤、历史补采和导出。
- 📥 **下载中心**：转发附件或提交文件链接，自动分类保存，支持下载队列。
- ⏱️ **自动化**：规则转发、Cron 定时发送、关键词过滤和单次测试。
- 🤖 **AI 助手**：网页和 Telegram Bot 问答、查询任务、分析群聊，支持多模型切换。
- 🔌 **MCP 接入**：支持外部 AI 客户端按权限查询数据、管理任务和发送消息。
- 🖥️ **管理工作台**：多账号、实时状态、分类日志、深浅主题和手机适配。

### 从自然语言开始

启用 AI 后，不必记全部菜单路径，直接问：

- “最近三天，各个归档群里有哪些值得关注的新工具和软件更新？”
- “帮我查一下今天的定时任务，还有机器人的实际回复。”
- “我下载过的某个文件保存在什么位置？”
- “这个工作空间有多少个归档来源？哪些采集异常？”

大范围消息可以先在本地筛选、去重，再由模型分析候选；如需完整回顾，也可明确要求逐条总结。AI 会提供实际扫描和分析范围，重点速览可能遗漏。支持网页快捷命令和 Bot 的 `/ai`、`/model` 入口。

AI 与 MCP 默认关闭，分别按当前工作空间授权。AI 需要用户自己的兼容 API，问题及本轮查询结果会发送给所选模型服务商。消息发送档需明确授予，建议从只读开始。详见 [AI 配置与数据说明](docs/AI.md) 和 [MCP 接入与权限说明](docs/MCP.md)。

## 界面预览

以下是 TG Hub 1.1.9 的实际界面截图，使用虚构演示数据；AI 回答为功能展示，并非在线查询结果。

### 仪表盘

![TG Hub 仪表盘：归档、下载、自动化及存储概况](docs/screenshots/dashboard.png)

### 聊天归档

![TG Hub 聊天归档：筛选、检索、消息引用与导出](docs/screenshots/chat-archive.png)

### AI 助手

![TG Hub AI 助手：自然语言重点速览及多模型切换](docs/screenshots/ai-assistant.png)

## 快速部署

支持 Linux amd64 / arm64，只需 Docker 即可运行。

以下两种部署方式任选其一。先将示例中的两个宿主机目录替换为实际路径，提前创建目录并允许容器用户（UID 1000、GID 1001）写入。

### 方式一：Docker Compose（推荐）

~~~yaml
services:
  tg-hub:
    image: ghcr.io/yzplan/tg-hub:latest
    container_name: tg-hub
    restart: always
    ports:
      - "8786:8786"
    volumes:
      - /path/to/tg-hub/data:/data
      - /path/to/tg-hub/downloads:/downloads
    environment:
      - TZ=Asia/Shanghai
~~~

- **图形界面**：在 Portainer、飞牛等支持 Compose 的容器管理器中创建项目或 Stack，粘贴配置并部署。
- **命令行**：将配置保存为 `compose.yaml`，在该文件所在目录执行：

~~~bash
docker compose up -d
~~~

### 方式二：Docker Run

无需 Compose，在服务器终端直接执行：

~~~bash
docker run -d \
  --name tg-hub \
  --restart always \
  -p 8786:8786 \
  -v /path/to/tg-hub/data:/data \
  -v /path/to/tg-hub/downloads:/downloads \
  -e TZ=Asia/Shanghai \
  ghcr.io/yzplan/tg-hub:latest
~~~

### 首次登录

部署成功后访问 `http://服务器IP:8786`，默认用户名为 `root`。首次登录密码二选一：

- **自己设置**：Compose 的 environment 中添加 `TG_HUB_ADMIN_PASSWORD=你自己的密码`；Docker Run 则在镜像名称之前追加 `-e 'TG_HUB_ADMIN_PASSWORD=你自己的密码'`。首次安装直接使用指定密码，不生成文件。
- **不设置**：系统自动生成随机密码，在宿主机 data 目录打开 `initial-admin-password.txt`；也可用命令 `docker exec tg-hub cat /data/initial-admin-password.txt` 查看（Portainer 用户可在容器 Console 执行 `cat /data/initial-admin-password.txt`）。密码不会显示在日志里，第一次修改密码后文件自动删除。

> 仅在可信局域网使用，不要直接向公网开放端口。自设密码不要求最少长度或字符组合，但不能使用旧固定默认密码 `admin`，建议选用强密码。升级保留原有非默认密码；仍使用旧固定默认密码的实例会自动安全轮换。

更多参数、权限和 HTTPS 配置请见 [完整 Compose](compose.release.yml) 和 [环境变量示例](.env.example)。

当前正式版：**1.1.9** · [镜像及架构](https://github.com/yzpLan/tg-hub/pkgs/container/tg-hub) · [更新日志](CHANGELOG.md)

## 首次使用

1. 登录 Web 管理界面。
2. 从 [Telegram 开发者页面](https://my.telegram.org/apps) 获取自己的 API ID 和 API Hash，在账号管理扫码登录（支持两步验证）。
3. 添加需要采集的会话，新来源默认开启之后的实时归档；旧消息需要手动新建历史同步任务。
4. 按需配置自己的 Bot Token 和授权用户 ID，先私聊机器人 `/start`，再转发文件进行测试。
5. 按需设置转发、定时规则；先预览和单次确认测试，再启用。若从其他工具迁移，先停用相同的旧任务，避免重复发送。
6. 可选开启 AI 或 MCP，先授予最少权限，再根据需要调整。

## 数据、更新与备份

- `/data`：数据库、会话、配置、归档及任务记录。
- `/downloads`：按账号分类保存文件、图片、视频和音频。

### 更新

先停止服务并备份上述两个持久挂载。Portainer 等图形界面可更新原项目、重新拉取镜像；Docker Compose 命令行在原目录执行：

~~~bash
docker compose pull
docker compose up -d
~~~

使用 Docker Run 部署时，先执行 `docker pull ghcr.io/yzplan/tg-hub:latest`，停止并移除原容器（不要删除挂载数据），再用原来的 `docker run` 命令重新创建容器。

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

- 建议使用可信局域网或经过正确配置的 HTTPS 反向代理。完整 Compose 默认绑定本机地址；HTTPS 代理应保留原始 Host（含端口），如有重写，可配置 `TG_HUB_PUBLIC_ORIGINS` 为完整外部访问地址，并在 HTTPS 专用部署使用 `TG_HUB_SECURE_COOKIE=1`。完整环境变量见 [.env.example](.env.example)。
- 不要分享数据库、Telegram 会话、API Hash、Bot Token、AI 密钥、明文凭证备份或含私人内容的日志。模型 API 的密钥不回显，MCP 访问密钥由工作空间独立管理。
- AI 和 MCP 默认关闭；只授予必要权限。最高权限可执行发送操作，请明确收件人、内容和操作目标，并核对实际执行结果。请认真对待最高权限及第三方模型数据处理政策。公开实时联网仅适用于当前已适配的官方 DeepSeek 服务。
- 链接下载器拒绝内网地址、嵌入凭证的 URL 和非标准端口；如启用 Fake-IP 代理，可能通过加密公网 DNS 获取真实公网地址，仅发送域名，不发送 URL 路径、查询或凭证。需要关闭时在容器环境变量中设置 `TG_HUB_PUBLIC_DNS_FALLBACK=0`。
- 不绕过 Telegram 内容保护、不保存自毁消息；不支持 BT/磁力、网页视频解析或登录 Cookie 下载。请遵守 Telegram 服务条款，仅处理你有权访问、保存和转发的内容。

详见 [SECURITY.md](SECURITY.md)，发现漏洞优先通过 GitHub 私密报告入口（如已启用），不要公开发送可利用细节或凭据。TG Hub 是独立开源项目，并非 Telegram 官方产品；请自行评估风险并备份重要数据。

## 项目文档

- [AI 助手](docs/AI.md)：模型配置、Web / Bot、多模型切换、权限、数据与调用预算
- [MCP 接入](docs/MCP.md)：客户端对接、三档权限、工具及发送防重
- [存储性能](docs/PERFORMANCE.md)：持久化机制及优化对照
- [功能验收](docs/ACCEPTANCE.md)：功能回归与验收
- [更新日志](CHANGELOG.md)：版本功能、升级兼容
- [发布流程](docs/RELEASE.md)：镜像、正式/测试通道与 CI

<details>
<summary>源码构建与开发测试</summary>

源码构建使用仓库的 `compose.yml`，用户部署推荐只拉镜像的 `compose.release.yml`。正式发布由 CI 校验版本、双架构构建及回归测试，通过 stable 分支或版本一致的标签发布固定镜像与 latest。

~~~sh
docker compose build
docker compose up -d
python3 tools/check_release.py 1.1.9
sh tools/run_smoke_tests.sh tg-hub:1.1.9
sh tools/compose_smoke.sh tg-hub:1.1.9
~~~

独立 `-dev.N` 开发版本可使用 `sh tools/build_local_dev.sh` 离线迭代，需脚本指定的已有基础镜像且依赖完全相同，不覆盖正式标签、不启动生产工作空间。正式版使用完整构建及 CI。

</details>

## 开源与支持

TG Hub 使用 [AGPL-3.0 许可证](LICENSE)，现有功能不设付费门槛。修改版本如对外分发或作为网络服务提供，应根据许可证向相关用户提供对应源码。第三方模型服务的费用由所选服务商决定。

### 用户交流

欢迎加入 [TG Hub 交流群](https://t.me/yzplan_tghub)，交流使用经验、安装问题、功能建议及版本更新。可复现的 Bug 建议同时提交 [GitHub Issues](https://github.com/yzpLan/tg-hub/issues)，便于跟踪处理。请勿公开分享账号凭证、密钥或私人聊天内容。

### 支持项目

如果 TG Hub 对你有帮助，欢迎 ⭐ **Star**、分享、[反馈问题](https://github.com/yzpLan/tg-hub/issues) 或提交代码，一起让项目变得更好。

如果愿意，也可以扫码请作者喝杯咖啡 ☕。打赏完全自愿，不影响任何项目功能或更新。

<div align="center">
  <img src="docs/images/donate.jpg" width="480" alt="TG Hub 项目自愿支持收款码">
</div>

Copyright © 2026 yzpLan.
