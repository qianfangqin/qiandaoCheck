# 站点定时访问监控 (Site Monitor)

基于 GitHub Actions 的轻量定时站点监控工具：
- 定时访问指定目标地址
- 支持通过机场订阅链接（mihomo）拉取节点并自动轮换访问，规避单节点故障或地域限制
- 默认在首次连通、断线和恢复时各发一封邮件，状态不变时不重复发送

## 项目结构

```text
.
├── .github/workflows/monitor.yml  # 通过 workflow_dispatch 触发的监控任务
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
2. 打开仓库 `Settings -> Secrets and variables -> Actions`，按下表配置。

**从旧版本升级时**，请把原来放在 Variables 中的 `MONITOR_URL`、`EXPECTED_KEYWORD`、`PROXY_NODE_FILTER` 和 `PROXY_NODE_EXCLUDE` 迁到同名 Repository secrets。工作流只从 Secrets 读取这四项，以免步骤环境显示明文。未使用的可选项可留空。

### 必填 Secrets（Repository secrets）

| 名称 | 说明 |
| --- | --- |
| `MONITOR_URL` | 要监控的目标 URL（放在 Secrets 中可避免在公开仓库及日志中泄露） |
| `EMAIL_USER` | 发件邮箱账号（如 `xxx@qq.com`） |
| `EMAIL_PASS` | 邮箱 SMTP 授权码/密码 |
| `EMAIL_TO` | 收件邮箱（多个邮箱用英文逗号分隔） |

### 可选 Secrets（站点、代理与邮箱配置）

| 名称 | 说明 |
| --- | --- |
| `EXPECTED_KEYWORD` | 响应正文必须包含的关键词（用于排除维护页） |
| `PROXY_SUBSCRIPTION_URL` | 节点订阅链接，多条订阅用 `\|` 或换行分隔，不填则直连 |
| `PROXY_NODE_FILTER` | 节点名称筛选正则，留空不限制 |
| `PROXY_NODE_EXCLUDE` | 节点名称排除正则，留空使用内置规则，填 `^$` 关闭排除 |
| `EMAIL_SENDER` | 自定义发件人地址（默认与 `EMAIL_USER` 相同） |
| `CUSTOM_SMTP_SERVER` | 自定义 SMTP 服务器（默认自动推断 `smtp.<邮箱域名>`） |
| `CUSTOM_SMTP_PORT` | SMTP 端口（默认 `465` 走 SSL；设为 `587` 走 STARTTLS） |

### 可选 Variables（Repository variables）

| 名称 | 默认值 | 说明 |
| --- | --- | --- |
| `MONITOR_TIMEOUT_SECONDS` | `15` | 单次请求超时秒数 |
| `EXPECTED_STATUS_CODES` | 留空（`200-399`） | 逗号分隔的合法状态码，如 `200,302` |
| `NOTIFY_MODE` | `on_recover` | `on_recover`（首次连通、断线、恢复各通知一次）/ `once`（仅首次可访问时通知）/ `always`（每次可访问都通知） |
| `PROXY_MAX_ATTEMPTS` | `5` | 每次检测最多依次尝试的节点数量 |

3. 进入 `Actions -> 定时访问监控`，点击 **Run workflow** 即可立即手动触发测试：
   - 勾选 `notify_on_failure` 可在站点不可访问时测试邮件。若本次已触发断线通知，只发一封正式通知。
   - 勾选 `force_notify`：目标站点当前可访问时，忽略防重复状态强制发送一次通知邮件。

## 本地调试

```bash
cp .env.example .env
# 编辑 .env 填入邮箱配置（以及可选的 MONITOR_PROXY_URL）
uv sync
uv run python monitor.py
```

## 注意事项

- 定时检测由外部服务调用 `workflow_dispatch` 触发，检测频率在外部服务中设置。
- 默认模式根据缓存中的上次检测结果判断断线。首次检测就无法访问时不发信。启用节点轮换时，只要本轮有一个节点访问成功，就算连通。若断线邮件发送失败，下次检测仍不可访问时会重试。
- 工作流日志隐藏监控网址、节点名称和原始错误信息。Actions 写入监控状态缓存时只保存节点名称的 SHA-256 摘要，并省略错误原文。通知邮件仍包含网址和节点详情。
- 邮件发送走 SMTP 直连，不经过 mihomo 代理，避免代理节点拦截 465/587 端口。
