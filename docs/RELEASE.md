# 发布流程

## 开发与测试通道

- main 是持续开发分支。main 上的 alpha/beta/rc 版本提交触发 amd64 / arm64 原生构建、隔离回归和依赖检查，两组均通过后合并为版本对应的 -preview 镜像；beta/rc 更新 beta 别名。
- main 上的正式版本提交仅运行验证，不发布正式镜像。验收后将对应提交推进 stable 分支。
- 私有 GHCR 包需授权拉取；公开镜像可直接使用 compose.release.yml。测试时设置 TG_HUB_IMAGE=ghcr.io/yzplan/tg-hub:beta 或固定预览标签。

## 正式版本

1. 检查完整 Git 历史、源码、配置与镜像上下文，禁止带入真实凭据、私人日志、下载、会话和数据库。
2. 完成 docs/ACCEPTANCE.md 的真实账号验证，确保自动化测试不向未授权目标发送消息。
3. 同步 VERSION、Dockerfile、开发 Compose、发布 Compose；更新 CHANGELOG，运行所有自动回归。
4. 将通过验收的正式提交推进 stable 分支（禁止预发布版本进入 stable）。也支持手动创建与 VERSION 一致的版本 Tag。
5. 双架构测试及依赖审查通过后，发布固定版本镜像并更新 latest；在 GitHub 创建与确切提交对应的 vX.Y.Z Tag 和 Release，附通用 Compose、环境模板和本版日志。固定版本永不覆盖。若已存在同版本，必须提升版本后重发，不可强制覆盖。
6. 源码仓库与 GHCR 包分别确认公开可见性。AGPL-3.0-only 发行版在登录页、版本链接和关于卡片提供对应源码地址；修改版应设置 TG_HUB_SOURCE_URL 指向其对应源码。
7. 使用未登录 GHCR 的干净环境验证公开拉取并核对架构。升级只需修改或重新拉取镜像并重建容器，不删除 /data 与 /downloads 挂载目录。先备份，不要将升级后的数据直接交给旧版。

Python 依赖公告检查使用 OSV，仅发送公开包名和版本。可修复命中项先升级并完成回归。Pillow 13.0.0 的 GHSA-rr9w-vmjp-9cg9 无修复版本，项目未使用 ImageMath 运算，头像仅接受 PNG/JPEG/WebP 并重新编码，因此记录不适用评估；补丁可用时升级。基础镜像也应持续更新审查。

GitHub Actions 使用仓库自身 GITHUB_TOKEN 发布 GHCR 和正式 Release，不需要 Docker Hub 账号。任何测试失败都不得改变 latest 镜像。
