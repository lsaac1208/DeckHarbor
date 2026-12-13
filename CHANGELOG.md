# 变更记录

- [0.5.4 · 多网盘与直链下载扩展、滚动队列恢复与 PC 解压重试](CHANGELOG-0.5.4.md)

- [0.5.3 · PS3/FC/MD 模拟器下载全修复、分卷解压与 Steam Deck 全模拟器手柄适配](CHANGELOG-0.5.3.md)

- [0.5.2 · 2D 手柄网格导航修复与 Steam 首页横向宽图封面补全](CHANGELOG-0.5.2.md)

- [0.5.1 · 全平台免 Key 智能封面补全引擎与已安装游戏一键补图](CHANGELOG-0.5.1.md)

- [0.5.0 · 掌机管家（Toolbox）、双语国际化与 Steam Deck OLED 旗舰升级](CHANGELOG-0.5.0.md)

- [0.4.7 · 性能、安全与稳定性系统重构](CHANGELOG-0.4.7.md)

- [0.4.6 · 安装按钮点击修复](CHANGELOG-0.4.6.md)

- [0.4.5 · 前端加载与构建修复](CHANGELOG-0.4.5.md)

- [0.4.4 · 设置与我的游戏后端修复](CHANGELOG-0.4.4.md)

- [0.4.3 · DeckHarbor 更名与来源说明](CHANGELOG-0.4.3.md)
- [0.4.2 · 目录提速、Switch 别名与公开游戏来源](CHANGELOG-0.4.2.md)
- [0.4.1 · Decky 原生布局](CHANGELOG-0.4.1.md)
- [0.4.0 · 游戏库与模拟器管理](CHANGELOG-0.4.0.md)
- [0.3.1 · 基础修复](CHANGELOG-0.3.1.md)

## 公开仓库准备

补齐安装、使用、开发、来源与许可文档、演示截图、CI 和贡献模板。移除源码中的硬编码 SteamGridDB Key 和内置百度 App Key，改为用户环境配置；未配置时对应可选服务不可用。预编译文件、运行缓存与个人数据不纳入仓库。

仓库源码与此前本地生成的 0.4.3 ZIP 在上述发布清理方面有区别；本次不把旧 ZIP 作为 GitHub Release 附件上传。

首次 GitHub CI 检查发现旧 Rust 归档列表解析会跳过分隔线而覆盖前一条记录；现已将分隔线作为条目边界，并增加混合分隔符、CRLF 和末尾无换行的回归测试。
