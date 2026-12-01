# 中科大学术报告选课助手

适用于 macOS、Linux 桌面和 WSL 2（Ubuntu）的命令行脚本。

它通过 Microsoft Edge 查询中科大研究生综合服务平台的学术报告，按**高新**地点、截止时间和余量筛选。选课后按报告编号核对「已选报告」，并可通过 **邮箱** 发送通知。

## 一键启动

进入项目目录后运行：

```bash
./start.sh
```

`start.sh` 自动识别 macOS、Linux 或 WSL。缺少可用的 Python 时，会在用户目录下载项目专用的 Python，并安装 Playwright。缺少 Edge 时，会下载并校验微软的稳定版安装包，系统可能提示输入管理员密码。可以运行 `./start.sh setup` 只准备依赖。

依赖就绪后，脚本会生成配置、启动扫描与本机状态服务，并在专用 Edge 窗口打开选课页和 [运行状态页](http://127.0.0.1:8765/)。再次执行会复用已有依赖和运行中的服务。Linux 需要图形桌面，WSL 需要启用 WSLg。[微软 WSL 图形应用说明](https://learn.microsoft.com/windows/wsl/tutorials/gui-apps)

**一键启动会自动提交符合条件的真实选课。** 在专用 Edge 窗口完成学校登录及验证。若停在门户首页，打开「培养 → 学术报告管理 → 学术报告选课 → 未选报告」。如果打算先看看筛选结果，可以运行 `./start.sh check`，只预览一轮。登录失效或出现未识别的弹窗时，请在专用 Edge 窗口处理。

## 配置文件

首次启动会在项目目录生成 `config.toml`。

```toml
email = ""
smtp_code = ""
scan_interval_seconds = 60
```

`email` 同时是发件邮箱和收件邮箱。填入 QQ 邮箱生成的 SMTP 授权码，脚本会使用预设的 `smtp.qq.com:465`。邮箱留空时关闭通知，扫描照常运行。若已把授权码保存在系统凭据中，`smtp_code` 可以留空。

`scan_interval_seconds` 是每轮扫描结束后等待的秒数，默认 `60`，最小 `10`。旧配置中的 `[scanner].interval_seconds` 仍可使用，同时设置时以 `scan_interval_seconds` 为准。

其他邮箱服务商需要按其文档填写额外的 `smtp_host` 和 `smtp_port`。本脚本使用隐式 TLS，常见端口为 465。要求在 587 上使用 STARTTLS 的服务无法直接套用 QQ 的设置。

已有的 macOS 钥匙串条目 `ustc-academic-reports`、Linux Secret Service 凭据和 WSL DPAPI 凭据仍可读取。升级时也可把旧的全局 `config.toml` 放到项目目录，原来的 `[mail]`、`[scanner]` 和 `[dashboard]` 字段仍可用。若旧数据目录是相对路径，请改为原目录的绝对路径。配置修改后重新启动服务，`config.toml` 由 Git 忽略。

## 查看和停止服务

`test-mail` 在邮件开启时发送一封真实测试邮件，可用来验证 SMTP 投递。

```bash
./start.sh status
./start.sh test-mail
./stop.sh
```

状态页显示登录状态、最近扫描时间和匹配场次。`./stop.sh` 会停止扫描和状态页，并等待两项服务退出。`tail -n 30 -f ~/.local/state/ustc-report-slayer/resident.log` 可查看默认扫描日志。服务运行期间，请保持电脑唤醒、图形会话运行以及专用 Edge 窗口打开。

## 筛选与核对规则

- 每轮结束后默认等待 60 秒，按选课截止时间倒序浏览「未选报告」。倒序正常时，遇到完整一页的截止时间均可解析且均已到达，就结束本轮翻页。
- 地点须符合代码中的高新校区、高新区等前缀，报告须有编号、可用的选课按钮和明确余量。截止时间以北京时间判断。无法解析时沿用其余条件。
- 提交前再次检查报告编号、地点、余量与截止时间。只在「已选报告」中查到同一编号后才发送邮件。程序用 SQLite 跟踪待核对、已确认和已投递记录，发送失败可重试。

## 本机数据

独立 Python 环境默认位于 `~/.local/share/ustc-report-slayer/venv/`，数据位于 `~/.local/state/ustc-report-slayer/`。如设置了 `XDG_DATA_HOME` 或 `XDG_STATE_HOME`，则使用对应目录。升级前如在旧检出目录保留了私有 `config.toml` 或 `state/`，请勿将它们加入 Git。

可用 `./start.sh --help` 查看命令。更改数据目录前，请先停止扫描和状态页。
