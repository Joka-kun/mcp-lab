# MCP Lab

[English](../../README.md) · [Русский](README.ru.md) · [Español](README.es.md) · **简体中文**

MCP Lab 是独立的自托管 AI 开发与基础设施平台。它通过统一的 MCP 工具目录连接任务、
需求、代码导航和隔离验证。

## 快速开始

需要安装带 Compose 的 Docker Engine 和项目固定版本的 `uv`。将可信仓库或分支的地址
设置为 `MCP_LAB_REPOSITORY_URL`。

```bash
git clone "$MCP_LAB_REPOSITORY_URL" mcp-lab
cd mcp-lab
./mcp-lab install
./mcp-lab status
```

安装程序会准备状态目录、验证组件校验和并启动 Core 和 Broker。可信 MCP 客户端可通过
stdio 使用 `docker compose exec -T mcp mcp-lab server run` 连接。

## 功能

- 工作区上下文、任务依赖和经过验证的代码搜索。
- 检查点及跨对话恢复。
- Beads、OpenSpec、Superpowers 和 Codebase Memory。
- 隔离测试、独立审查和已验证 Git 树的发布。
- 诊断、备份及由所有者确认的更新。

## 使用指南

- [安装](../../INSTALL.md)和[快速开始](../../QUICKSTART.md)
- [配置](../../CONFIGURATION.md)和[升级](../../UPGRADE.md)
- [备份与恢复](../../BACKUP_RESTORE.md)和[故障排除](../../TROUBLESHOOTING.md)
- [架构](../architecture.md)、[代理导航](../agent-navigation.md)和[工作流程](../mcp-workflow.md)
- [私有连接更新](../self-update.md)
- [更新日志](../../CHANGELOG.md)和[路线图](../../ROADMAP.md)

详细技术参考使用英语。贡献代码前请阅读[贡献指南](../../CONTRIBUTING.md)和
[安全说明](../../SECURITY.md)。合并和生产更新由维护者控制。
