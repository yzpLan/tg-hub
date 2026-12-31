# 发布流程

## 私有候选版本

- main 上的预发布版本提交触发 amd64 / arm64 原生构建和隔离回归；两组均成功后，GHCR 合并为版本对应的 -preview 镜像；beta/rc 同步 beta 别名，稳定版仅由显式版本标签发布。
- 新建 GHCR 包默认私有。先核对 Package 的可见性、关联仓库和双架构 manifest。预览镜像在项目公开后可由所有用户试用。
- 私有镜像需要有读取包权限的凭据，使用 Portainer Registry 登录或 docker login ghcr.io；不要把令牌写入 Compose、仓库或聊天。
- 使用 compose.release.yml，设置 TG_HUB_IMAGE 为预览镜像，用全新的 /data、/downloads、/archives 挂载验证第一次部署。私有发布时验收后才考虑公开。

## 正式版本

1. 检查完整 Git 历史是否包含真实凭据、私人 URL、会话文件、数据库、下载和日志；审查第三方依赖及所选开源许可证。
2. 完成 docs/ACCEPTANCE.md 的真实账号功能验证，尤其是账号隔离、下载、转发和定时发送、清理以及备份恢复；确保不向未授权目标发送测试消息。
3. 同步 VERSION、Dockerfile 标签、开发 Compose 和发布 Compose 的版本，更新 CHANGELOG，运行所有自动回归。
4. 由项目所有者确认许可证、源码及镜像的公开范围。源码仓库公开和 GHCR 包公开是独立设置；必须单独核对。AGPL-3.0-only 发行版在登录页、版本链接和关于卡片提供对应源码地址；修改版应设置 TG_HUB_SOURCE_URL 指向其对应源码。
5. 创建 vX.Y.Z[-beta.N] Git 标签触发流程；双架构通过后发布固定版本。预发布更新 beta 标签（alpha 不改别名）；稳定版本才更新 latest。固定版本不可覆盖。
6. 创建对应 GitHub Release，附更新日志、镜像地址和安装模板。用一台未登录 GHCR 的干净环境验证公开镜像能拉取，核对两个架构。
7. 升级通过修改固定版本标签、pull 和 up -d；容器内状态可丢弃，三个挂载目录必须保留。先备份，不要用新数据直接降级到旧数据库结构。

Python 依赖公告检查使用 OSV，仅发送公共包名与版本。所有可修复命中项需升级并完成回归。当前 Pillow 13.0.0 的 GHSA-rr9w-vmjp-9cg9 无修复版本；项目未使用 ImageMath 运算，头像仅接受 PNG/JPEG/WebP 并重新编码，因此对此项记录明确的不适用评估；后续有补丁时应升级。此项不代表整个系统不存在漏洞，操作系统基础镜像也需要持续更新检查。

禁止将生产数据库、配置、Telegram 会话、下载、私人日志或用户截图写入发布镜像。GitHub Actions 使用仓库自身 GITHUB_TOKEN 发布 GHCR，不需要注册 Docker Hub。若候选失败，不改变当前运行容器或稳定标签。
