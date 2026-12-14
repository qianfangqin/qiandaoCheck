# 站点定时访问监控 (Site Monitor)

基于 GitHub Actions 的轻量定时站点监控工具：
- 定时访问指定目标地址
- 支持通过机场订阅链接（mihomo）拉取节点并自动轮换访问，规避单节点故障或地域限制
- 检测到可访问后通过 SMTP 发送邮件通知，并持久化状态避免重复轰炸

## 项目结构

```text
.
├── .github/workflows/monitor.yml  # GitHub Actions 定时任务（默认每 5 分钟）
├── scripts/
│   ├── setup_mihomo_proxy.sh      # 拉取订阅并启动 mihomo 代理与控制 API
│   └── stop_mihomo_proxy.sh       # 任务结束停止 mihomo
├── utils/
│   ├── mihomo.py                  # mihomo 控制 API 封装与节点筛选排序
│   ├── mailer.py                  # SMTP 邮件发送（支持 465 SSL / 587 STARTTLS）
│   └── state.py                   # 监控状态持久化与防重复策略
├── monitor.py                     # 监控主程序
├── pyproject.toml                 # 项目依赖
└── .env.example                   # 本地调试配置模板
```

## GitHub Actions 部署与配置

1. 将本项目推送到你的 GitHub 仓库（建议私有仓库）。
2. 打开仓库 `Settings -> Secrets and variables -> Actions`：

### 必填 Secrets（Repository secrets）

| 名称 | 说明 |
| --- | --- |
| `MONITOR_URL` | 要监控的目标 URL（放在 Secrets 中可避免在公开仓库及日志中泄露） |
| `EMAIL_USER` | 发件邮箱账号（如 `xxx@qq.com`） |
| `EMAIL_PASS` | 邮箱 SMTP 授权码/密码 |
| `EMAIL_TO` | 收件邮箱（多个邮箱用英文逗号分隔） |

### 可选 Secrets（代理与高级邮箱配置）

| 名称 | 说明 |
| --- | --- |
| `PROXY_SUBSCRIPTION_URL` | 节点订阅链接（配置后自动走订阅节点访问；多条订阅用 `\|` 或换行分隔；不填则直连） |
| `EMAIL_SENDER` | 自定义发件人地址（默认与 `EMAIL_USER` 相同） |
| `CUSTOM_SMTP_SERVER` | 自定义 SMTP 服务器（默认自动推断 `smtp.<邮箱域名>`） |
| `CUSTOM_SMTP_PORT` | SMTP 端口（默认 `465` 走 SSL；设为 `587` 走 STARTTLS） |

### 可选 Variables（Repository variables）

| 名称 | 默认值 | 说明 |
| --- | --- | --- |
| `MONITOR_TIMEOUT_SECONDS` | `15` | 单次请求超时秒数 |
| `EXPECTED_STATUS_CODES` | 留空（`200-399`） | 逗号分隔的合法状态码，如 `200,302` |
| `EXPECTED_KEYWORD` | 留空 | 响应正文必须包含的关键词（用于排除维护页） |
| `NOTIFY_MODE` | `on_recover` | `on_recover`（恢复时通知一次）/ `once`（仅通知一次）/ `always`（每次可访问都通知） |
| `PROXY_NODE_FILTER` | 留空 | 节点名称筛选正则，如 `香港\|日本\|新加坡\|HK\|JP\|SG` |
| `PROXY_NODE_EXCLUDE` | 内置流量/到期排除规则 | 节点名称排除正则，想关闭排除可填 `^$` |
| `PROXY_MAX_ATTEMPTS` | `5` | 每次检测最多依次尝试的节点数量 |

3. 进入 `Actions -> 定时访问监控`，点击 **Run workflow** 即可立即手动触发测试：
   - 勾选 `notify_on_failure`：即使目标站点当前无法访问，也会发送一封测试邮件，方便验证邮箱配置是否生效。
   - 勾选 `force_notify`：目标站点当前可访问时，忽略防重复状态强制发送一次通知邮件。

## 本地调试

```bash
cp .env.example .env
# 编辑 .env 填入邮箱配置（以及可选的 MONITOR_PROXY_URL）
uv sync
uv run python monitor.py
```

## 注意事项

- GitHub Actions 定时任务 `cron` 最小间隔为 5 分钟，高峰期可能存在几分钟延迟。如需修改频率，编辑 `.github/workflows/monitor.yml` 中的 `cron` 表达式即可。
- 邮件发送走 SMTP 直连，不经过 mihomo 代理，避免代理节点拦截 465/587 端口。
