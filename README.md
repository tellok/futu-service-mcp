# futu-service-mcp

提供富途和 moomoo 的只读账户查询、行情订阅和交易事件通道。策略、盈亏计算、提醒、归档、业务去重和断线对账由消费者负责。没有下单、改单、撤单、任意 URL 代理或交易解锁入口。

## 选择服务商

一个容器、一个进程和一个 MCP 入口同时服务富途与 moomoo。全部 12 个 MCP 工具及对应 HTTP JSON 请求均接受 `provider`。例如先用 `futu_accounts({"provider":"moomoo"})` 获取账户，再用 `futu_positions({"provider":"moomoo","account":"123"})` 查询该账户。省略时默认富途，可用 `FUTU_PROVIDER` 设置旧客户端的默认值。非法值直接拒绝。返回值顶层标明服务商。

| 值 | OAuth 配置 | 订阅清单 |
| --- | --- | --- |
| `futu` | `/config/oauth.json` | `/data/subscriptions.json` |
| `moomoo` | `/config/oauth.moomoo.json` | `/data/subscriptions.moomoo.json` |

使用同一个配置目录，分别执行 `admin.py login --provider futu` 和 `admin.py login --provider moomoo`。客户端、令牌刷新、WebSocket、订阅组和缓冲独立，某家未授权时仍能使用另一家。一把网关密钥可以访问两家的数据，只应授予同时有权访问两家的客户端。旧版没有 provider 标记的富途配置仍然可用，无需迁移。配置与服务商不匹配时拒绝使用，不回退到另一套凭据。OAuth、REST 和两条 WebSocket 均使用所选服务商的固定域名，不跟随重定向。网关访问密钥只用于本服务，不传给任一上游。

## 镜像与运行接口

公开镜像为 `ghcr.io/tellok/futu-service-mcp`，平台为 `linux/arm64`。正式发布提供 `X.Y.Z`、完整提交 SHA 和 `latest` 标签。固定部署建议使用 [GitHub Release](https://github.com/tellok/futu-service-mcp/releases) 中的镜像摘要。镜像的 OCI 标签 `org.opencontainers.image.revision` 和 `org.opencontainers.image.version` 分别记录源码提交和版本。

镜像以 UID/GID 65532 运行，容器内监听 TCP 8000。每个实例需要两个独立的挂载目录。

| 路径 | 服务权限 | 用途 |
| --- | --- | --- |
| `/config` | 只读 | OAuth 凭据与服务访问密钥 |
| `/data` | 读写 | 持久化订阅清单 |

由部署方提供镜像引用、卷、网络和访问策略。管理命令单独挂载可写的 `/config`。首次使用时执行 `admin.py init` 创建服务密钥，再执行 `admin.py login` 完成所选服务商的授权。

login 使用 OAuth 公共客户端和 PKCE。只选 quote:read、trade:read 及需要的账户，在可信浏览器中完成授权，确保 localhost:60355 未被其他应用占用。将完整回调 URL 粘贴至交互终端，不要发送到聊天或日志。新的 OAuth 配置保存 provider、client_id 和 refresh_token。访问令牌自动刷新，刷新令牌到期需再次登录。更换账户时使用独立数据目录并重建实例。/config/gateway.env 为网关单独的 Bearer 密钥，admin.py rotate 可轮换，同步更新网关。禁止把任一 OAuth 文件挂载给网关。

## Gateway 与推送

[Docker MCP Gateway 目录示例](examples/catalog.yaml) 使用 Streamable HTTP。将示例 URL 换为网关可访问的 HTTPS 地址，在 `ALLOWED_HOSTS` 中列出服务接受的主机名，以逗号分隔。通过网关的密钥配置提供 `futu-service.token`，使用 `/config/gateway.env` 中的值。

- /mcp 提供 12 个工具和说明资源，使用方式见 [SKILL.md](SKILL.md)。每个工具也可用 POST /api/tools/工具名，文档在 /docs。
- GET /events/quote 和 /events/trade 为独立 SSE，使用查询参数选择服务商，例如 `/events/quote?provider=moomoo`，使用相同 Bearer。Last-Event-ID 为前次批次游标，每批 data 是 JSON，空批次保活。MCP 客户端可用 futu_events 长轮询。TRADE_STREAM=true 开启交易事件，默认关闭。用 `TRADE_STREAM_FUTU`、`TRADE_STREAM_MOOMOO` 单独覆盖。
- 订阅意图按上表分别原子保存。每组全量替换，每个服务商的所有组最多 400 项。缓冲按通道独立，默认 2000 条，可通过 BUFFER_EVENTS 调整，每通道约 4 MB JSON。单帧超过 150000 字节将发缺口标记。重启、溢出、断线后检查 gap。上游拒绝部分订阅时通道进入 rejected，修正订阅后重试。
- 共享同一实例的客户端能读到所有授权账户及事件，也能修改订阅组。不同权限域请分实例部署。/live 检查进程，`/ready?provider=futu` 和 `/ready?provider=moomoo` 分别检查密钥、令牌刷新、存储和已启用通道。未授权时 /ready 返回 503，网关仍可发现工具。
## 版本与发布

MCP 握手和 HTTP API 共用根目录 `package.json` 的版本号。该清单仅用于版本管理，服务运行时无需 Node.js，也不会发布到 npm。

1. 开发时使用 Node.js 24 和 pnpm 12.23.0，执行 `pnpm install --frozen-lockfile --ignore-scripts`。用户可见的改动通过 `pnpm exec changeset` 添加[变更说明](.changeset/README.md)，按修复、兼容新增、不兼容变化分别选择 patch、minor、major。随代码一起提交，保留版本号和日志供自动化更新。
2. 普通 PR 检查服务、版本规则和 ARM64 镜像。合入 main 后，有待发布变更时，Version PR 工作流维护一张来自 `release/version-update` 的 PR，合并同批变更并采用最高升级级别。版本 PR 检查会从基线重新生成版本号、[更新日志](CHANGELOG.md)和发布记录，核对完整文件树。
3. 版本 PR 合并后，Release ARM64 image 工作流核实 PR 和合并提交，运行两套服务商测试，构建并验证镜像，推送 GHCR，再创建 `vX.Y.Z` Git 标签和同版本 Release，附镜像压缩包和 SHA256SUMS。普通提交不会发布。
4. 恢复中断的发布时，在 main 手动运行 Release ARM64 image，填写原版本 PR 编号和完整合并 SHA。已有版本及提交标签必须匹配同一镜像，旧版本重跑不会提升为 latest。

维护者需一次性配置 Actions Secret `VERSION_PR_TOKEN`，使用仅授权本仓库的细粒度令牌，授予 Contents 和 Pull requests 读写权限。缺少令牌时，有待发布变更的工作流会明确失败。配置后可在 main 手动重跑 Version PR。正式发布使用工作流自带的 GitHub 令牌。2026-12-24 核对的发布工具为 Changesets CLI 3.2.0 和 GitHub Actions，发布组件固定到 [tellok/actions 的指定提交](https://github.com/tellok/actions/commit/9df224593aad286a012adc6760fa7de7cb175e22)。

## 测试

安装上述版本工具后，运行 `python3 scripts/test_release.py` 可在临时 Git 仓库验证版本生成和发布条件。

安装 `requirements.txt` 中的依赖后执行以下命令。集成测试使用临时目录、随机回环端口及临时凭据，不需要富途账户。

```sh
python -m unittest -v test_service test_provider
python smoke.py
FUTU_PROVIDER=moomoo python -m unittest -v test_service test_provider
FUTU_PROVIDER=moomoo python smoke.py
```

[moomoo OAuth](https://open.moomoo.com/api/overview/getting-started) · [富途 OAuth](https://open.futunn.com/zh-cn/api/overview/getting-started) · [行情](https://open.futunn.com/zh-cn/api/quote/push/overview) · [交易](https://open.futunn.com/zh-cn/api/trading/trade_event_push/overview)
