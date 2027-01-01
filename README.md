# TG Hub · 自托管 Telegram 管理中心

把 Telegram 聊天归档、附件下载、自动转发和定时任务集中到一个本地 Web 管理界面。支持多账号独立工作空间，不需要外部数据库、AI API 或共享 Telegram 会话。

> **1.0.8 正式版**：支持 amd64 和 arm64 架构，镜像及版本以 [GitHub Packages](https://github.com/yzpLan/tg-hub/pkgs/container/tg-hub) 为准。请在可信环境部署并定期备份数据。

## 主要功能

- **多账号**：个人账号二维码登录、两步验证；独立工作空间及 Telegram Bot、状态检测和会话缓存。
- **聊天归档**：实时采集、关键词过滤、按来源自定义保留期限；历史同步独立任务、筛选、分页和导出。
- **下载中心**：Bot 转发附件或提交 Telegram 消息链接、公开 HTTP/HTTPS 文件直链；分类保存、持久队列、进度、暂停/继续、失败重试、去重与清理。
- **自动化**：自动转发规则、包含/排除正则、命令前缀；Cron 定时发送；编辑时可预览确认并真实测试一次。
- **日志与维护**：实时和历史日志、类别与级别筛选、详细异常、重试修复、可配置日志保留、独立最近活动；敏感操作验证管理员密码。
- **管理界面**：深浅主题、桌面和移动布局、统一列表分页与批量管理；隔离配置导出及导入。

默认不开启归档、自动转发或定时任务。TG Hub 不绕过 Telegram 内容保护、不保存自毁消息，不提供 BT/磁力、网页视频解析或登录 Cookie 下载。

## 快速部署

安装要求：Docker Engine、Docker Compose v2；镜像目标架构为 Linux x86-64 (amd64) 和 ARM64。实际发布架构以 GHCR manifest 为准。

下载本仓库的 [compose.release.yml](compose.release.yml) 和 [.env.example](.env.example)，在同一目录执行：

~~~sh
cp .env.example .env
mkdir -p data downloads archives
id -u
id -g
# 修改 .env 中的 PUID/PGID 为当前有权写入三个目录的用户和组。
# 如使用不同用户，提前将三个目录的所有权设置为对应 UID/GID。
docker compose -f compose.release.yml pull
docker compose -f compose.release.yml up -d
~~~

预编译镜像：`ghcr.io/yzplan/tg-hub:latest`（正式更新通道）。锁定版本：`ghcr.io/yzplan/tg-hub:1.0.8`。`:beta` 为独立测试通道，不建议日常使用。

**Portainer / NAS**：新建 Stack，将 release Compose 内容填入；根据本机路径设置环境变量。建议使用绝对宿主机目录路径，确保 PUID/PGID 有写入权限。默认只绑定 `127.0.0.1:8786`，要在可信局域网直接访问，可将 `TG_HUB_BIND` 设为 NAS 私有 IP；不建议直接对公网暴露端口。

首次访问：默认 Web 管理员 `root` / `admin`。强烈建议在首次安装前通过 `TG_HUB_ADMIN_PASSWORD` 设置自己的强密码。此初始设置只作用于空的数据目录；之后在右上角个人信息修改用户名、密码和头像。登录凭据绝不应提交 Git。

若使用 HTTPS 反向代理，优先保留原始 Host（含端口）；代理重写时可将 `TG_HUB_PUBLIC_ORIGINS` 设置为完整外部访问地址。HTTPS 专用部署可设置 `TG_HUB_SECURE_COOKIE=1`。程序校验同源与 CSRF。详细设置见 [.env.example](.env.example)。

### 目录和配置

| 容器目录 | 用途 |
|---|---|
| /data | SQLite、账号会话、各工作空间配置和运行记录 |
| /downloads | 分类下载文件 |
| /archives | 实时聊天及历史同步 TXT 归档 |

以上三个目录应独立挂载。新安装默认使用 /archives，无需额外环境变量；旧版如已有 /data/archives 则保持兼容，可用 TG_HUB_ARCHIVES 明确指定。登录后以 Telegram 用户名或昵称和固定 ID 建立账号目录；未实际产生文件时不提前创建暂存目录。默认仅建立 files、photos、videos、audios 四类下载目录；旧文字下载记录和文件保留，空 texts 自动回收。SQLite 是归档索引，TXT 是本地文件副本。清理操作请优先通过 Web 管理界面进行。

**归档写入策略**：普通实时消息、Telegram 编辑和删除、引用补齐与常规归档信息日志进入有界内存队列，网页记录即时可查；数据库与 TXT 共用消息归档间隔，默认约每 5 分钟同步（可全局调整为 1–60 分钟，队列压力或关键操作可提前保存）。普通消息不再逐条写运行日志，仅在实际归档变更时记录工作空间汇总，异常及关键任务日志照常记录。已有本地父消息（含缓存）可立即显示引用；需另向 Telegram 查询的引用可在入库前异步补齐，受 Telegram 连接与权限限制；采集来源中的「立即归档」只同步本地已收消息，手动操作及历史同步不等待该周期。为了降低磁盘写入，可重放的普通归档事务使用 SQLite WAL NORMAL。**异常退出、突然断电或操作系统崩溃可能丢失近期尚未落盘的普通消息、编辑/删除、引用补齐和信息日志（已持久记录可能保留上一次的内容）；不自动补采**。实时归档仅采集连接就绪期间的新消息，停机、暂停或断线期间的消息不自动补采。若需要旧消息，请手动创建独立历史同步任务；仍遵守 Telegram 权限及内容保护。账号配置、登录凭证、自动化执行、防重记录、下载状态、历史同步、手动删除清理、警告错误日志以及 TXT 安全增量追加或原子重建和文件索引仍保留完整同步。新安装的系统日志及新来源实时归档默认均保留 30 天，旧值及各来源期限保持不变；实时归档过期清理在启动及本地日期跨零点时检查，修改来源期限时立即检查。手动历史独立管理。健康来源例行权限/连接检查约每5分钟一次，异常退避、重连及手动检查保留，消息内容保护规则不变。默认设置即可使用。

TZ 由 Compose 设置，默认 Asia/Shanghai。如采用 Fake-IP 代理，内置安全链接下载器可能通过加密公网 DNS 查询真实公网地址（仅域名，不发送 URL 路径、查询参数或凭据）；可通过 `TG_HUB_PUBLIC_DNS_FALLBACK=0` 关闭。下载器拒绝内网地址、嵌入凭证的 URL 和非标准端口。

## 接入顺序

1. 登录管理界面，修改初始密码。
2. 在账号管理配置自己的 Telegram API ID / Hash（[Telegram API 注册](https://my.telegram.org/apps)）并扫码登录。
3. 添加归档来源，按需启动实时采集或创建独立历史同步任务。
4. 配置自己的 Bot Token、允许使用的用户 ID；先向机器人发送 /start，再转发测试文件。
5. 创建转发及定时规则；先预览，再明确确认单次真实测试，最后按需要启用。
6. 如从其他服务迁移，确保旧服务的同类任务已经关闭，避免重复发送。

## 备份、迁移和升级

普通配置导出不含登录凭证；所有导入的任务默认停用。含登录凭证的配置导出需要管理员密码和风险确认，是明文敏感文件，不包含 Web 管理员密码、聊天归档、下载内容或其他工作空间。凭证导入仅允许空工作空间，不会覆盖已有账号；旧加密备份仍可按原密码导入。

完整备份请先停止服务并备份三个挂载目录。Telegram 持久会话优先使用 SQLite WAL + FULL，认证密钥和 Telegram 状态仍由原库完整提交；运行中不要只复制单个 .session 文件（可能有未检查点的 WAL），应使用应用内配置导出或停机后完整备份。迁移原会话时不要先退出 Telegram，避免会话被撤销。不要分享登录凭据，也不要公开粘贴私人日志。

升级：先备份，修改 release Compose 使用的固定镜像版本，执行 pull 和 up -d（Portainer 中更新 Stack/重新拉取）。不要删除挂载目录，自行选择固定版本或正式更新通道。

## 开发与测试

源码构建使用 `compose.yml`（而 release Compose 只拉镜像）。

~~~sh
docker compose build
docker compose up -d
sh tools/run_smoke_tests.sh tg-hub:1.0.8
sh tools/compose_smoke.sh tg-hub:1.0.8
~~~

- [更新日志](CHANGELOG.md)
- [功能验收清单](docs/ACCEPTANCE.md)
- [发布流程](docs/RELEASE.md)
- [安全说明](SECURITY.md)
- [存储写入优化与对照测试](docs/PERFORMANCE.md)

## 开源与支持

Copyright © 2026 yzpLan。TG Hub 使用 [AGPL-3.0 许可证](LICENSE)，核心功能免费，不设付费功能或强制捐赠。欢迎 Star、反馈问题和贡献代码。修改版本如对外分发或作为网络服务提供，须按许可证向相关用户提供对应源码。自愿打赏入口将在维护者准备好后补充，是否支持完全自愿。

## 免责声明

本项目不是 Telegram 官方产品。请遵守 Telegram API 和服务条款，只处理你有权访问、保存和转发的内容。软件不保证适用于所有环境，请自行备份和评估使用风险。
