# 验证记录

## 已完成

- 0.5.4：189 项 Python 后端回归测试（含新增 `tests/test_cloud_providers.py`、`tests/test_pc_download_matching.py`、`tests/test_pc_download_recovery.py`、`tests/test_pc_integration.py`）、29 项前端回归测试（`tests/frontend.test.cjs`）、TypeScript 类型检查、单入口生产构建与公开仓库凭据检查全部通过。Steam Deck OLED（SteamOS / Decky v3.3.1）实机验证：`plugin_loader.service` 重启后 `DeckHarbor`（`PID 14874`）与 `aria2c`（`PID 14905`）正常运行，实测 `res_778`（《过山车之星》）目录 `notes` 密码 `123` 提取与 `7zz t` 校验通过、通用名 `PC.zip` 目录映射为 `Planet Coaster`，并实网验证 `38181`（《异星铁路》）HTTP 400 不重试及 `UserStatusFreezed` XML 原因探测准确；同步合入 `emulator_adapters.py` 的 Lime3DS `guid:0` 与 mGBA `SDLB` 手柄预设。
- 0.5.3：新增 PS3/FC/MD 下载、分卷去重与 LSFG 防双 `%command%` 回归测试（7 项），模拟器库特性回归（27 项实机 Python 3.14）、前端回归（22 项）、TypeScript 类型检查、单入口生产构建与公开仓库凭据检查全部通过。Steam Deck OLED 实机全量目录核验：PS3 194/194、FC 1,475/1,475、MD 191/191 全部命中；真实天翼云 `download_start` 端到端测试 PS3（单包 `PS3CH001` 与 8 分卷 `PS3CH002`）、FC《敲冰块》、MD《悟空外传》全部成功；全部 10 个模拟器与 31 条快捷方式启动体检通过（`issues=0`）。
- 0.5.2：107 项 Python 后端回归、22 项前端回归、TypeScript 类型检查、单入口生产构建与公开仓库凭据检查全部通过。Steam Deck OLED（SteamOS 3.9.5 / Decky v3.3.1）实机验证：全部 16 款已安装游戏同时具备竖版 `{appid}p.*` 与 Steam 首页 1 号位横向宽图 `{appid}.*`（16/16，`failed: 0`），通过 `SetCustomArtworkForApp(appid, ..., 3)` 实时推送 `咩咩启示录` / `极速骑行6` / `仁王3` / `塞尔达传说 智慧的再现` / `GT赛车` 宽图生效；`ActionGrid` 修复库内 `DECKHARBOR` 等 2 列按钮组的 2D 手柄方向键导航。

- 0.5.1：107 项 Python 后端回归（含新增 `tests/test_v051_covers.py` 10 项测试覆盖标题清洗、Steam 多 CDN 镜像切换、Libretro `.webp`→`.png` 高速镜像改写、23,428 款离线 Switch 繁简中文索引匹配、`/proxy/steam_grid/{appid}` 越界与加载校验、失效 URL 按需补图与磁盘缓存、已安装游戏批量补图落盘）、22 项前端回归、TypeScript 类型检查、单入口生产构建与公开仓库凭据检查全部通过。Steam Deck OLED（SteamOS 3.9.5 / Decky v3.3.1）实机验证：全部 26 项已安装游戏与模拟器一键补图 **26/26（100%，0 失败）**（含 `塞尔达传说 智慧的再现` 989 KB、`GT赛车` 412 KB、`仁王3` 10 KB 同步写入 Steam `config/grid/`）；实时跨平台 `/proxy/cover` 抢救测试（Switch `十三机兵防卫圈`、PC `饿狼传说` / `电玩人生`、PS1 `最终幻想战略版`、FC `敲冰块`、GBA 旧链改写、Switch 自制 `fortheusers.org`）全部返回 `HTTP 200` 图片，SSRF 与非法 `Host` 保持 `HTTP 400` 拦截。

- 0.5.0：97 项 Python 后端回归（含新增 `tests/test_v050_toolbox.py` 12 组测试覆盖存储顾问越界/孤立检测、模拟器多源探测与 ROM 扫描、本地存档快照创建/滚动清理/原子恢复与回滚、自更新器来源与重定向白名单/SHA-256 校验/原子交换、本地服务 Host 校验与严格 TLS）、22 项前端回归（含双语国际化、掌机管家辅助逻辑与 Steam 库标签熔断自愈测试）、TypeScript 类型检查、单入口生产构建与公开仓库凭据检查全部通过。Steam Deck OLED（SteamOS 3.9.5 / Decky v3.3.1）实机验证：`aria2c` 空载 CPU `0.0%`、恶意 `Host: evil.com` 拦截（HTTP 400）、SSRF 拦截（HTTP 400）、Libretro 404 HTML 拦截（HTTP 502）、真实 SteamOS 文件系统下 4 个 Toolbox 模块全部正常运行（识别 2TB NVMe 与 `GE-Proton11-17-x86_64`、探测 10 项已配置模拟器、21 项已安装游戏存档路径、正常访问 GitHub Releases API）。

- 0.4.7：85 项 Python 后端回归（含新增 `tests/test_backend_refactor.py` 覆盖封面代理 SSRF/404 拦截、百度 OAuth 持久化、云存档原子恢复与越界防护、限时卸载与 mtime 缓存）、18 项前端回归、TypeScript 类型检查、干净单入口构建与公开仓库凭据检查全部通过。Steam Deck OLED（SteamOS 3.9.5 / Decky v3.3.1）实机验证：`aria2c` 空载 CPU 降至 `0.0%`、`/proxy/cover` 拦截 `127.0.0.1:8080`（HTTP 400）与 Libretro 404 HTML（HTTP 502）、通过系统 CA 正常拉取 Steam302 封面（HTTP 200 `image/jpeg`）、后台 10 秒轮询消除。

- 0.4.6：Steam 原生按钮隔离交互回归全部通过（详见 tools/ui-review/result-0.4.6.json），修复前点击未产生请求、修复后一次点击产生一次请求。使用模拟下载 RPC 和直接调用的手柄确认回调，未验证实体手柄或完整游戏下载。真实账号强制校验和一条游戏分享的文件列表解析成功。

- 0.4.5：13 项前端测试、类型检查、生产构建和构建内单入口检查通过。本机通过 Decky `importPlugin` 重载后，插件版本为 0.4.5，页面组件为 HomePanel，卸载回调存在且只有一个插件实例；设置与游戏库 RPC 均成功（22 条游戏记录）。

- 0.4.4：65 项后端回归、13 项前端测试、类型检查与构建通过。新增默认配置、保存往返、自定义路径保留、旧路径迁移、损坏配置回退和真实 Plugin 游戏库接口测试。
- 0.4.4 本机 Decky 实际 RPC：`get_settings` 返回 success（15 个设置键），`library_dashboard` 返回 success（22 条游戏记录）。没有据此宣称完整页面交互验证。
- 本次受限沙箱内 Python 3.14 异步线程测试会挂起；同一套测试在宿主机离线运行正常通过。

- 0.4.2：59 项 Python 后端回归、13 项前端测试通过，类型检查与生产构建通过。
- 0.4.2：84 项 Steam 原生控件布局检查、3 项合成按键事件检查、15 项来源获取流程检查通过；后端及导航使用隔离模拟数据。
- 0.4.3 更名：13 项前端测试、类型检查、生产构建、插件标识与安装包根目录校验通过。
- 新增公开来源核对日期为 2026-11-17，具体来源与限制见 catalog-sources.md。

## 公开仓库准备验证

61 项 Python 回归（包括缺少可选服务凭据的测试）、13 项前端测试、类型检查、生产构建及已跟踪文件凭据检查通过。Rust 编译任务已加入 CI；本机没有 Rust 工具链，未在本机执行该任务。

## 性能记录

把实际旧目录的 8,565 条原始记录复制到临时目录，并令全部网络调用等待，真实后端首次发现查询约 341 ms、PC 约 39 ms、Switch 约 7 ms；后续 PC 约 13 ms、Switch 约 5 ms。

这些数字是本机隔离条件下的后端响应时间，不是完整页面渲染、封面加载或游戏下载速度，不能当作其他设备的保证。

## 未据此验证的内容

- Steam 游戏模式的全部视觉状态与实体手柄导航。
- 新增游戏的实际安装、启动及 Proton / 模拟器兼容性。
- 原有远端目录与所有历史下载链接的持续可用性。
- 其他 CPU 架构、其他 Linux 发行版或未来 Steam / Decky 版本。

文档截图使用演示数据，包括示例游玩时间和模拟器状态，不是这些功能已经在图中设备上完成真实游戏运行的证据。

## 干净源码检查

从 Git 暂存区导出不含本机二进制的副本，执行 npm ci、类型检查、前端测试、构建和后端测试。原有解压回归曾隐含依赖本机 7zz 文件，现已改为临时占位文件并模拟子进程；测试不再依赖未提交的程序。依赖审计的剩余构建依赖报告见 SECURITY.md。
