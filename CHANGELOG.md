# futu-service-mcp

## 1.1.0

### Minor Changes

- 31b2295: 一个进程同时支持富途和 moomoo。MCP、HTTP、SSE 和就绪检查按 provider 选择服务商，分别管理授权、订阅、连接和事件游标。保留旧客户端的默认服务商设置。

## 1.0.0

服务版本基线。支持富途与 moomoo 的只读账户查询、行情订阅和交易事件。此前仅按提交发布镜像。
