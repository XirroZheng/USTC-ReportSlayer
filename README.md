# 中科大学术报告选课助手

适用于 macOS、Linux 桌面和 Windows WSL 2（Ubuntu）的命令行脚本。它通过 Microsoft Edge 查询中科大研究生综合服务平台的学术报告，按高新地点、截止时间和余量筛选。选课后按报告编号核对「已选报告」，并可通过 QQ 邮箱发送通知。

## 运行环境

- macOS 图形会话、Linux 图形桌面或启用 WSLg 的 WSL 2 Ubuntu。[微软 WSL 图形应用说明](https://learn.microsoft.com/windows/wsl/tutorials/gui-apps)
- Microsoft Edge 稳定版。macOS 安装到「应用程序」，Linux 和 WSL 安装 Linux 版，在 Ubuntu 可用 `microsoft-edge-stable --version` 检查。[Microsoft Edge 下载页](https://www.microsoft.com/edge/download)
- Python 3.12 或更新版本、Git 和 `venv`。Ubuntu 可通过 `sudo apt install git python3 python3-venv` 安装相应工具。macOS 可安装适合本机的 Python 3。[Python macOS 下载页](https://www.python.org/downloads/macos/)

## 安装与只读预览

在 macOS、Linux 或 WSL 的终端执行下列命令。Playwright 使用已安装的 Edge 稳定版通道。[Playwright 浏览器通道说明](https://playwright.dev/python/docs/browsers#google-chrome--microsoft-edge)

```bash
git clone https://github.com/XirroZheng/USTC-ReportSlayer.git ustc-academic-reports
cd ustc-academic-reports
python3 -m venv .venv
source .venv/bin/activate
python -m pip install 'playwright==1.65.2'
cp -n config.example.toml config.toml
chmod 600 config.toml
python ustc-academic-report-edge.py check
```

在打开的专用 Edge 窗口中完成学校统一身份认证和验证。若停在门户首页，打开「培养 → 学术报告管理 → 学术报告选课 → 未选报告」。`check` 只查询一轮，输出符合条件的报告，不提交选课，也无需配置邮箱。

## 配置文件

编辑脚本旁的 `config.toml`。相对路径以配置文件所在目录为基准。修改配置后重启扫描或状态页以加载新值。

| 配置项 | 默认值 | 用途 |
| --- | --- | --- |
| `scanner.interval_seconds` | `30` | 每轮结束后的等待秒数，至少 10 |
| `scanner.state_dir` | `"state"` | 专用浏览器配置、日志和 SQLite 数据目录 |
| `dashboard.port` | `8765` | 本机状态页端口 |
| `mail.sender`、`mail.recipient` | 空 | 发件和收件邮箱，任意一项为空即关闭邮件 |
| `mail.authorization_code` | 空 | QQ SMTP 授权码。留空则尝试读取平台保存的授权码 |

启用邮件时，在 QQ 邮箱开启 SMTP 服务并生成授权码，可直接填写在本机的 `config.toml`。该文件已加入 Git 忽略规则，请保持文件仅对当前用户可读。也可以将授权码留空，使用下列凭据方式。

- **macOS**在「钥匙串访问」的登录钥匙串中新建密码项目。名称填 `ustc-academic-reports`，账户填发件邮箱，密码填 SMTP 授权码。首次运行时按系统提示允许访问此项目。[Apple 钥匙串访问使用手册](https://support.apple.com/guide/keychain-access/add-a-password-to-a-keychain-kyca1120/mac)
- **Linux**可读取旧版保存到 Secret Service 的授权码。需安装 `secret-tool`（Debian 或 Ubuntu 的 `libsecret-tools`），并在同一桌面会话解锁钥匙串。[secret-tool 使用说明](https://manpages.debian.org/unstable/libsecret-tools/secret-tool.1.en.html)
- **WSL**可通过当前 Windows 用户的 DPAPI 读取同一数据目录内旧版保存的授权码。升级后，如果还没有 `config.toml`，Linux 和 WSL 会沿用已有的邮件配置。要关闭邮件，可创建 `config.toml`，并将邮箱留空。

## 测试邮件与正式运行

`test-mail` 在邮件开启时发送一封真实测试邮件。邮箱留空时，选课、核对和状态页照常运行。

```bash
python ustc-academic-report-edge.py test-mail
```

**`start` 会自动提交符合条件的真实选课。** 启动前请先用 `check` 查看筛选结果。启动后保持电脑唤醒、图形会话运行以及专用 Edge 窗口打开。登录失效或出现未识别的弹窗时，在专用 Edge 窗口处理，脚本随后继续扫描。

```bash
python ustc-academic-report-edge.py dashboard-start
python ustc-academic-report-edge.py start
python ustc-academic-report-edge.py status
```

在本机打开 [默认运行状态页](http://127.0.0.1:8765/)，可查看登录状态、最近扫描时间和匹配场次。`tail -n 30 -f state/resident.log` 可查看默认数据目录的扫描日志。`stop` 和 `dashboard-stop` 分别停止扫描和状态页。

```bash
python ustc-academic-report-edge.py stop
python ustc-academic-report-edge.py dashboard-stop
```

## 筛选与核对规则

- 每轮结束后默认等待 30 秒，按选课截止时间倒序浏览「未选报告」。倒序正常时，遇到完整一页的截止时间均可解析且均已到达，就结束本轮翻页。
- 地点须符合代码中的高新校区、高新区等前缀，报告须有编号、可用的选课按钮和明确余量。截止时间以北京时间判断。无法解析时沿用其余条件。
- 提交前再次检查报告编号、地点、余量与截止时间。只在「已选报告」中查到同一编号后才发送邮件。程序用 SQLite 跟踪待核对、已确认和已投递记录，发送失败可重试。

## 本机数据

默认数据目录为脚本旁的 `state/`，保存专用 Edge 配置、SQLite 确认记录和日志。旧版 WSL 的加密邮箱设置也在该目录。换电脑或换用户时，请重新完成学校登录和邮箱配置。更换数据目录前应先停止现有扫描和状态页。发布代码时请保留本机的 `config.toml` 与数据目录。

可用 `python ustc-academic-report-edge.py --help` 查看全部命令与选项。
