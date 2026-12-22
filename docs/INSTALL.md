# 安装、升级与回退

## 环境与安装包

需要 Steam Deck / x86_64 SteamOS、Steam 和 Decky Loader。建议先在桌面模式或通过 Decky ZIP 机制安装，再在游戏模式核对运行状态。

### 安装已发布版本

从 [GitHub Releases](https://github.com/lsaac1208/DeckHarbor/releases/latest) 下载发布资产中的 `DeckHarbor.v.*.zip` 以及同名的 `.sha256` 文件。在下载目录用 `sha256sum -c DeckHarbor.v.1.0.4.zip.sha256` 校验，版本号按下载的文件名替换。校验通过后，在 Decky 开发者选项里选择「从 ZIP 安装」。请保留压缩包原样。

### 从源码构建 1.0.4

使用 [v1.0.4 标签](https://github.com/lsaac1208/DeckHarbor/tree/v1.0.4) 对应的源码。请按[构建指南](DEVELOPMENT.md)准备运行依赖并生成 `DeckHarbor.v.1.0.4.zip`，随后按上面的步骤安装。插件 ZIP 的根目录应为 `DeckHarbor/`，包含 `plugin.json`、`main.py`、`dist/`、`py_modules/`、`defaults/`（含 Linux 版 `aria2c` 和 `7zz`）与 `build_manifest.json`。GitHub 自动打包的源码 ZIP 无法直接安装。

安装完成后，打开设置核对版本为 `1.0.4`，并检查是否出现混装提示。以下迁移和构建检查说明适用于 1.0.4。

## 从 0.5.4+ / 0.9.0 或 NewFreedeck 升级

1. **等待并备份**：等待进行中的下载/解压或云存档同步结束，退出运行中的模拟器或游戏；升级前备份 `~/.local/share/NewFreedeck`（包含设置、游戏库、任务队列、云存档索引与本地快照；其中可能含登录凭据，切勿上传到 Issues）。
2. **安装新版 ZIP**：
   - 使用「掌机管家 -> 版本更新」会核验 `.sha256` 并在原子目录交换前把旧版插件保留在 `~/homebrew/plugins/.DeckHarbor-backup-*`，同时把核心状态备份到独立快照目录。
   - 若通过 Decky 从 `DeckHarbor.v.1.0.4.zip` 覆盖升级或先卸载旧版再装新版，请勿删除游戏与 `~/.local/share/NewFreedeck` 数据目录。两个插件名（旧 `NewFreedeck` 与 `DeckHarbor`）同时启用会冲突，只保留 `DeckHarbor`。
3. **自动数据迁移（幂等）**：
   - `download_tasks.json` 从 schema v1 升级到 v2 时自动保留原始快照 `download_tasks.backup-pre-v2.json`。
   - `settings.json` 与 `installed_games.json` 保留已有下载/安装路径（含带空格路径）与用户自定义扩展字段。
4. **混装检测自检**：
   - 升级或手动同步文件后，若设置页提示 `mixed_build`（前后端或 `build_manifest.json` 哈希不一致），高风险清理/还原操作会被安全拦截。此时请重新安装完整 Release ZIP 或在完整构建后重新生成 `defaults/build_manifest.json` 并重载插件。

## 数据位置

| 内容 | 默认位置 |
| --- | --- |
| 插件本体 | `~/homebrew/plugins/DeckHarbor` |
| 设置、缓存、游戏库与本地快照 | `~/.local/share/NewFreedeck` |
| 游戏与模拟器默认目录 | `~/FreedeckGames`（可在设置修改） |
| 升级保留的旧插件回退目录 | `~/homebrew/plugins/.DeckHarbor-backup-*` |
| 插件运行日志 | `~/homebrew/logs/DeckHarbor/` 或 `~/.local/share/NewFreedeck/plugin.log` |

云存档仍沿用既有兼容目录结构。

## 非破坏回退（保留游戏与存档）

若升级至 `1.0.4` 后需回退到上一版本，**切勿删除 `~/.local/share/NewFreedeck`、`~/FreedeckGames` 或外置存储卡游戏目录**：

1. **通过插件保留备份回退**：停止进行中的下载与游戏，在桌面模式查看 `~/homebrew/plugins/.DeckHarbor-backup-*`（或在 Decky 卸载当前版本后重新安装旧版 Release ZIP）。回退后可在 Decky 或「设置 -> 关于与构建」核对 `version` 与 `mixed_build: false`。
2. **保留用户存档与快照**：所有已安装游戏文件、Steam 非 Steam 快捷方式、`~/.local/share/NewFreedeck/installed_games.json`、`cloud_save_index.json` 与 `save_snapshots/` 均独立于插件目录之外；若曾迁移过队列格式且需回退到极早期版本，可从 `download_tasks.backup-pre-v2.json` 恢复。
3. **验证回归状态**：回到游戏模式，先在「我的游戏」和「模拟器中心」确认既有条目正常显示，再启动一次常用游戏检查存档与游玩记录。

本项目不会替你安装 Decky、修改 SteamOS 系统分区或自动下载 BIOS / 商业 ROM。
