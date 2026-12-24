---
name: futu-service
description: 通过富途和 moomoo 只读通道查询账户和订单，维护行情订阅，读取行情与交易事件。
---
每次工具调用传 provider（futu 或 moomoo）。省略时使用实例默认服务商。账户、订阅组和事件游标必须按 provider 分开保存。
先调用 futu_accounts，使用 account_id_str 作为 account。用 futu_positions、futu_funds 查持仓和资金。用 futu_orders、futu_order_history、futu_order_detail、futu_fills、futu_fill_history 分别查近期订单、历史订单、详情、当日和历史成交。翻页时保持原条件，传回 page_flag，completed 为真即停止。
调用 futu_subscribe 时为每个业务选独立 group，传完整 symbols、types。清空 symbols 可撤销本组。futu_status 的 quote.state 为 connected 才表示已确认。每个组的条目依次为类型、代码、周期、复权。
用 futu_events 分别读取 quote、trade。每个消费者自行保存各通道 cursor。事件在同一授权域共享，分组不隔离数据。若 gap 为真或任一事件含 gap，重新查询账户与订单状态。不要把无事件解释为无成交。交易事件使用 event_id 去重。
只提供数据传输。禁止把登录回调、凭据或完整账户数据写入日志。
