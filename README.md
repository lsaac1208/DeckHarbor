# DeckHarbor · 掌机港

在 Steam Deck 游戏模式里管理 PC 游戏、模拟器和存档。用手柄查看安装进度、修复 Steam 入口，或在切换存档前先留一份本地快照。

[![构建与测试](https://github.com/lsaac1208/DeckHarbor/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lsaac1208/DeckHarbor/actions/workflows/ci.yml)
**[下载 v1.0.4 安装包](https://github.com/lsaac1208/DeckHarbor/releases/download/v1.0.4/DeckHarbor.v.1.0.4.zip)** · [版本说明](https://github.com/lsaac1208/DeckHarbor/releases/tag/v1.0.4) · [安装与升级](docs/INSTALL.md) · [使用指南](docs/USAGE.md) · [反馈问题](https://github.com/lsaac1208/DeckHarbor/issues/new/choose)

> **Steam Deck 安装**　下载 `DeckHarbor.v.1.0.4.zip`，在 Decky 开发者设置中选择从 ZIP 安装。[SHA-256 校验文件](https://github.com/lsaac1208/DeckHarbor/releases/download/v1.0.4/DeckHarbor.v.1.0.4.zip.sha256) 与安装包放在同一目录即可按[说明](docs/INSTALL.md)校验。GitHub 自动生成的 `Source code (zip)` 缺少运行文件，无法直接安装。

![在 DeckHarbor 发现页按平台浏览游戏](docs/screenshots/discover.png)

*页面预览来自 v0.5.0 的实际组件和演示数据。新版界面细节有所调整。[查看全部 14 张预览及截图说明](docs/screenshots/README.md)*

## 1.0.4 有哪些变化

| 遇到的情况 | 现在可以怎么做 |
| --- | --- |
| 下载完成，但解压失败 | 先校验安装包，再选择要重下的压缩包或分卷。其他正常分卷会保留。归档内的文件名和外层包名分开显示。 |
| 安装时切换了 Steam 账号 | 切回原账号继续。插件会核对快捷方式、启动路径和必要的兼容层配置，核验未通过时保留安装包。 |
| 两款模拟器游戏的名字相近 | 恢复时按完整 ROM 名匹配。共用存档目录且无法按游戏区分时，先预览受影响的游戏和文件，再确认整个平台的恢复。 |
| 云端和本地都有进度 | 启动前比较两份进度，选择保留本地或先备份再恢复云端。重新安装后，待处理冲突仍会保留。 |
| 磁盘空间不足 | 在掌机管家按磁盘查看占用，先预览清理范围。同盘隔离的文件仍占用空间，界面单独显示隔离量和释放量。 |

[阅读 1.0.4 变更记录](CHANGELOG-1.0.4.md) · [查看 104 项问题跟踪表](docs/VALIDATION-104.md)

## 第一次使用

1. 在 x86_64 SteamOS 上安装 [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader)，通过上方链接下载插件 ZIP。
2. 在 Decky 的开发者设置中选择从 ZIP 安装，选中下载的文件。安装完成后打开快捷访问菜单中的 **DeckHarbor**。
3. 已有游戏可以从 **我的游戏** 开始。要整理 ROM，先在 **模拟器中心** 关联本机模拟器，再选择自己的 ROM 目录。本地管理无需登录云盘。

**在线升级**　已使用 DeckHarbor 的玩家也可以在「掌机管家 → 版本更新」中检查更新。[查看历次变更](CHANGELOG.md)

**从旧版升级前**，请先结束游戏、下载、解压和同步，备份 `~/.local/share/NewFreedeck` 及重要存档。该目录可能含登录凭据，请勿上传。旧版 NewFreedeck 与 DeckHarbor 只启用一个。详见[升级和回退步骤](docs/INSTALL.md)。

## 在掌机上能做什么

| 我的游戏 | 模拟器中心 |
| --- | --- |
| ![按平台筛选已安装的游戏](docs/screenshots/library.png) | ![检查模拟器程序、关联状态和配置](docs/screenshots/emulators.png) |
| 搜索、收藏、启动游戏，查看最近游玩和 Steam 详情。移除库记录和卸载游戏文件是两个操作。 | 探测本机模拟器，检查路径与配置，批量导入 ROM。 |

| 存储管理 | 本地存档时光机 |
| --- | --- |
| ![查看存储空间与兼容层占用](docs/screenshots/toolbox-storage.png) | ![查看和恢复本地存档快照](docs/screenshots/toolbox-saves.png) |
| 检查缓存和兼容层占用，预览可清理项目。 | 创建本地快照，恢复前核对目标游戏和存档位置。 |

**发现游戏** 支持按平台和来源浏览，也可以把条目加入“稍后再玩”。Steam、Flathub 和 4TU 条目会打开上游获取页面。旧目录依赖第三方服务，刷新超时时仍可浏览已有缓存，下载链接可能失效。[了解游戏来源](docs/catalog-sources.md)

## 验证范围

1.0.4 候选版在 Steam Deck OLED 上完成了隔离补包、解压和启动文件识别。另用临时 Steam 快捷方式验证了添加、改名、回读和移除。测试包使用合成文件，具体游戏的 Proton 兼容性、启动和读档仍需逐款验证。

| 检查 | 结果 |
| --- | --- |
| 后端回归 | 本机和 Steam Deck 各通过 259 项 |
| 前端回归 | 40 项通过，类型检查和生产构建通过 |
| Steam 界面 | 208 次布局测量，10 项交互和 18 项安装及启动前弹窗断言通过 |

界面检查使用 Steam 原生控件、演示数据与合成输入。LCD、实体手柄和纯触屏全流程、双机云同步、实体存储卡热插拔及长时使用仍待验证。[验证记录](docs/VALIDATION.md) · [界面测试结果](tools/ui-review/result-1.0.4.json) · [常见问题](docs/FAQ.md)

## 开发与贡献

前端使用 Node.js 22+ 和 TypeScript，后端使用 Python 3.11+。下载与解压依赖适用于 SteamOS 的 aria2c 和 7zz。原生核心、云存档清单和可选服务凭据的准备方式见[构建与架构](docs/DEVELOPMENT.md)。

[贡献指南](CONTRIBUTING.md) · [安全问题与隐私](SECURITY.md) · [来源与许可状态](LICENSE.md) · [第三方说明](THIRD_PARTY_NOTICES.md)

DeckHarbor 基于 NewFreedeck v0.3 独立开发，与 Valve、Decky 及原项目无官方隶属关系。项目不提供商业 ROM、BIOS 或固件。继承代码的整体授权范围仍待核实，第三方组件保留各自的许可与署名。
