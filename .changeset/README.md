# 记录变更

在仓库根目录运行 `pnpm exec changeset`。每项用户可见的变更用单独的 Markdown 文件记录。示例文件名为 `fix-quote-reconnect.md`。

```md
---
"futu-service-mcp": patch
---

修复网络恢复后行情订阅未恢复的问题。
```

修复用 patch，兼容的新功能用 minor，不兼容的接口变化用 major。只更新文档、构建或发布机制时可以不写。版本 PR 自动消耗文件并维护版本、CHANGELOG 和 release.json。
