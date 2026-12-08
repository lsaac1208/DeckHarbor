# DeckHarbor 0.5.3 变更记录

## 模拟器游戏下载全平台修复（PS3 / FC / MD）
- **PS3 天翼云目录分享解析**：修复 `py_modules/cloud/tianyi/resolver.py` 仅读取 `fileList` 而忽略 `folderList` 导致 PS3（194 款目录型游戏）全部报 `resolve_share returned no files` 的问题；新增 `list_share_files` 按需展开单个目标游戏目录（超过 10 个子目录不再全量递归，避免限流），并修复 `main.py` 调用 `classify_game` 漏传平台参数导致 PS3 分支失效的问题。
- **FC / MD 大小写与多版本分组修复**：修复 `download_start` 未检查 `multi_disc` 标志导致 FC（1,475 款）/ MD（191 款）多汉化版本分组误入多光盘下载路径，并把多盘与单文件匹配均改为兼容 `MB`/`Mb` 大小写差异（实机全目录校验：PS3 194/194、FC 1,475/1,475、MD 191/191 全部命中）。
- **PS3 分卷解压、`EBOOT.BIN` 自动导入与防双 `%command%`**：修复 `_auto_extract` 对 `.part1.rar`～`.partN.rar` 重复触发 `7zz` 的问题；`_auto_import` 补充识别解包后的 `PS3_GAME/USRDIR/EBOOT.BIN`；修复 LSFG 前缀注入 `env XDG_CONFIG_HOME=... %command%` 时出现双 `%command%` 的问题。
- **GBK 压缩包中文文件名落盘修复**：`_fix_fs_path` 还原 `7zz` 解压 GBK 压缩包产生的 surrogate 路径时同步在磁盘上重命名为 UTF-8，避免 GBA/FC/MD 中文 ROM 启动报文件不存在。

## 全模拟器 Steam Deck 手柄适配重构
- **统一按 Steam Deck 实机 SDL 键值修正适配器**：修正 `py_modules/emulator_adapters.py` 中旧版将 SDL_GameController 枚举误作原始 Joystick 键码的问题（LB=`b4`、RB=`b5`、View=`b6`、Menu=`b7`、Guide=`b8`、L3=`b9`、R3=`b10`、十字键=`hat0`、LT=`axis2`、RT=`axis5`、右摇杆=`axis3/4`）。
- **补全 4 大模拟器预设手柄配置**：
  - **3DS (Lime3DS)**：改为写入真实 `profiles\1\*` 键名与 `\default=false`，完整绑定滑垫、C 摇杆、十字键与 ZL/ZR。
  - **NDS (melonDS)**：支持为 `melonDS.toml` 未映射的 `[Instance0.Joystick]` 补齐十字键+左摇杆复合位掩码及 LT 切屏 / RT 快进热键。
  - **PS3 (RPCS3)**：自动写入 `config/rpcs3/input_configs/global/Default.yml`（`Evdev` / `Microsoft X-Box 360 pad 0`）。
  - **FC (Nestopia UE)**：自动写入 `config/nestopia/input.conf`（修正 View=`j0b6`、Menu=`j0b7`、A/B/连发与十字键）。
