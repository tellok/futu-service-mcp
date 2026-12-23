# futu-service-mcp

提供富途和 moomoo 的只读账户查询、行情订阅和交易事件通道。策略、盈亏计算、提醒、归档、业务去重和断线对账由消费者负责。没有下单、改单、撤单、任意 URL 代理或交易解锁入口。

## 选择服务商

通过 `FUTU_PROVIDER` 选择上游，未设置时默认富途。服务启动和 `admin.py login` 必须使用同一个值。进程启动时读取一次，切换时重建实例。其他值会使启动失败。所有 MCP 工具名称、参数和返回格式保持一致。

| 值 | OAuth 配置 | 订阅清单 |
| --- | --- | --- |
| `futu` | `/config/oauth.json` | `/data/subscriptions.json` |
| `moomoo` | `/config/oauth.moomoo.json` | `/data/subscriptions.moomoo.json` |

初次切换需要为对应服务商单独授权。旧版没有 provider 标记的富途配置仍然可用，无需迁移。配置与服务商不匹配时拒绝使用，不回退到另一套凭据。OAuth、REST 和两条 WebSocket 均使用所选服务商的固定域名，不跟随重定向。网关访问密钥只用于本服务，不传给任一上游。

## 镜像与运行接口

GitHub Actions 在 main 分支上运行测试，发布 `ghcr.io/tellok/futu-service-mcp:<commit>` 和附带 SHA256SUMS、image-id 的 linux/arm64 镜像压缩包。可通过镜像标签 `org.opencontainers.image.revision` 核对源码版本。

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
- GET /events/quote 和 /events/trade 为独立 SSE，使用相同 Bearer。Last-Event-ID 为前次批次游标，每批 data 是 JSON，空批次保活。MCP 客户端可用 futu_events 长轮询。TRADE_STREAM=true 开启交易事件，默认关闭。
- 订阅意图原子保存到 data/subscriptions.json。每组全量替换，所有组最多 400 项。缓冲按通道独立，默认 2000 条，可通过 BUFFER_EVENTS 调整，每通道约 4 MB JSON。单帧超过 150000 字节将发缺口标记。重启、溢出、断线后检查 gap。上游拒绝部分订阅时通道进入 rejected，修正订阅后重试。
- 共享同一实例的客户端能读到所有授权账户及事件，也能修改订阅组。不同权限域请分实例部署。/live 检查进程，/ready 检查密钥、令牌刷新、存储和已启用通道。未授权时 /ready 返回 503，网关仍可发现工具。
## 测试

安装 `requirements.txt` 中的依赖后执行以下命令。集成测试使用临时目录、随机回环端口及临时凭据，不需要富途账户。

```sh
python -m unittest -v test_service test_provider
python smoke.py
FUTU_PROVIDER=moomoo python -m unittest -v test_service test_provider
FUTU_PROVIDER=moomoo python smoke.py
```

[moomoo OAuth](https://open.moomoo.com/api/overview/getting-started) · [富途 OAuth](https://open.futunn.com/zh-cn/api/overview/getting-started) · [行情](https://open.futunn.com/zh-cn/api/quote/push/overview) · [交易](https://open.futunn.com/zh-cn/api/trading/trade_event_push/overview)
