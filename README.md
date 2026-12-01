# 中科大学术报告选课助手

适用于 macOS、Linux 桌面和 Windows WSL 2（Ubuntu）的命令行脚本。它通过 Microsoft Edge 查询中科大研究生综合服务平台的学术报告，按高新地点、截止时间和余量筛选。选课后按报告编号核对「已选报告」，并可通过 QQ 邮箱发送通知。

## 运行环境

- macOS 图形会话、Linux 图形桌面或启用 WSLg 的 WSL 2 Ubuntu。[微软 WSL 图形应用说明](https://learn.microsoft.com/windows/wsl/tutorials/gui-apps)
- Microsoft Edge 稳定版。macOS 安装到「应用程序」，Linux 和 WSL 安装 Linux 版，在 Ubuntu 可用 `microsoft-edge-stable --version` 检查。[Microsoft Edge 下载页](https://www.microsoft.com/edge/download)
- Python 3.12 或更新版本、Git 和 `venv`。Ubuntu 可通过 `sudo apt install git python3 python3-venv` 安装相应工具。macOS 可安装适合本机的 Python 3。[Python macOS 下载页](https://www.python.org/downloads/macos/)

## 一键启动

安装好上面的系统依赖后，在 macOS、Linux 或 WSL 的终端运行以下命令。

```bash
git clone https://github.com/XirroZheng/USTC-ReportSlayer.git ustc-academic-reports
cd ustc-academic-reports
./start.sh
```

`./start.sh` 首次运行会创建独立 Python 环境、安装 Playwright 和生成配置文件。它启动背景扫描与本机状态页，并在专用 Edge 窗口打开选课页和 [运行状态页](http://127.0.0.1:8765/)。再次执行时会复用环境和已运行的服务。Playwright 使用已安装的 Edge 稳定版通道。[Playwright 浏览器通道说明](https://playwright.dev/python/docs/browsers#google-chrome--microsoft-edge)

**一键启动会自动提交符合条件的真实选课。** 在专用 Edge 窗口完成学校登录及验证。若停在门户首页，打开「培养 → 学术报告管理 → 学术报告选课 → 未选报告」。如果打算先看看筛选结果，可以运行 `./start.sh check`，只预览一轮。登录失效或出现未识别的弹窗时，请在专用 Edge 窗口处理。

## 配置文件

编辑首次启动生成的 `~/.config/ustc-report-slayer/config.toml`。设置了 `XDG_CONFIG_HOME` 时，会使用对应目录。相对路径以配置文件所在目录为基准。修改设置后重启相应服务。

| 配置项 | 默认值 | 用途 |
| --- | --- | --- |
| `scanner.interval_seconds` | `30` | 每轮结束后的等待秒数，至少 10 |
| `scanner.state_dir` | `~/.local/state/ustc-report-slayer/` | 专用浏览器配置、日志和 SQLite 数据目录 |
| `dashboard.port` | `8765` | 本机状态页端口 |
| `mail.sender`、`mail.recipient` | 空 | 发件和收件邮箱，任意一项为空即关闭邮件 |
| `mail.smtp_host`、`mail.smtp_port` | `smtp.qq.com`、`465` | 使用隐式 TLS 的 SMTP 服务器 |
| `mail.authorization_code` | 空 | SMTP 授权码。使用 QQ SMTP 时留空可读取平台保存的授权码 |

邮箱和 SMTP 凭据齐备时，启动命令会提示「服务已启动，已配置邮箱和 SMTP」。邮箱留空或 SMTP 配置不完整时，扫描照常启动，终端会提示配置文件的位置。用 QQ 邮箱时，请开启 SMTP 服务并生成授权码，可直接填写在本机的配置文件中。也可以将授权码留空，使用下列凭据方式。

- **macOS**在「钥匙串访问」的登录钥匙串中新建密码项目。名称填 `ustc-academic-reports`，账户填发件邮箱，密码填 SMTP 授权码。首次运行时按系统提示允许访问此项目。[Apple 钥匙串访问使用手册](https://support.apple.com/guide/keychain-access/add-a-password-to-a-keychain-kyca1120/mac)
- **Linux**可读取旧版保存到 Secret Service 的授权码。需安装 `secret-tool`（Debian 或 Ubuntu 的 `libsecret-tools`），并在同一桌面会话解锁钥匙串。[secret-tool 使用说明](https://manpages.debian.org/unstable/libsecret-tools/secret-tool.1.en.html)
- **WSL**可通过当前 Windows 用户的 DPAPI 读取旧版保存的授权码。Linux 和 WSL 从旧版升级时，会识别现有 `state/` 和脚本旁的旧配置。有旧版 `state/mail.json` 时，首次生成配置会沿用其中的邮箱地址。需要关闭通知时，可在当前配置文件中留空任意一项邮箱地址。

## 查看和停止服务

`test-mail` 在邮件开启时发送一封真实测试邮件，可用来验证 SMTP 投递。

```bash
./start.sh status
./start.sh test-mail
./start.sh stop
./start.sh dashboard-stop
```

状态页显示登录状态、最近扫描时间和匹配场次。`stop` 和 `dashboard-stop` 分别停止扫描和状态页。`tail -n 30 -f ~/.local/state/ustc-report-slayer/resident.log` 可查看默认扫描日志。服务运行期间，请保持电脑唤醒、图形会话运行以及专用 Edge 窗口打开。

## 筛选与核对规则

- 每轮结束后默认等待 30 秒，按选课截止时间倒序浏览「未选报告」。倒序正常时，遇到完整一页的截止时间均可解析且均已到达，就结束本轮翻页。
- 地点须符合代码中的高新校区、高新区等前缀，报告须有编号、可用的选课按钮和明确余量。截止时间以北京时间判断。无法解析时沿用其余条件。
- 提交前再次检查报告编号、地点、余量与截止时间。只在「已选报告」中查到同一编号后才发送邮件。程序用 SQLite 跟踪待核对、已确认和已投递记录，发送失败可重试。

## 本机数据

仓库只包含 README、Python 应用和 `start.sh`。默认的独立 Python 环境位于 `~/.local/share/ustc-report-slayer/venv/`，数据位于 `~/.local/state/ustc-report-slayer/`。如设置了 `XDG_DATA_HOME` 或 `XDG_STATE_HOME`，则使用对应目录。升级前如在旧检出目录保留了私有 `config.toml` 或 `state/`，请勿将它们加入 Git。

可用 `./start.sh --help` 查看命令。更改数据目录前，请先停止扫描和状态页。
