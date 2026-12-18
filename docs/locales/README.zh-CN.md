# MCP Lab

[English](../../README.md) · [Русский](README.ru.md) · [Español](README.es.md) · **简体中文**

MCP Lab 是独立的自托管 AI 开发与基础设施平台。它通过统一的 MCP 工具目录连接任务、
需求、代码导航和隔离验证。

## 快速开始

在 Linux 上安装 Git、Docker Engine 和 Compose v2。将可信仓库地址赋给 `MCP_LAB_REPOSITORY_URL`。

```bash
git clone "$MCP_LAB_REPOSITORY_URL" mcp-lab
cd mcp-lab
./mcp-lab install
docker compose ps
docker compose exec -T mcp mcp-lab server run --live-read-only
```

安装程序会创建空的 SQLite 注册表并启动 Core、Broker 和集成服务。应用使用 Rust，共享 CI 检查无需 Python。
只读模式支持 `lab_status`、`workspace_list`、`project_list`、`infrastructure_targets` 和 `dev_test_profiles`。后者仅返回操作员批准的配置标识符和默认配置；缺失或无效配置会被拒绝。
`infrastructure_targets` 返回注册表中的类型化授权，默认排除已禁用的目标，不返回凭据引用。
[`--live-workspace-read-only`](../../INSTALL.md#workspace-observer) 还可检查 Beads 和 OpenSpec 元数据、迁移记录及注销工作区前的依赖关系。
集成服务每 30 秒检查一次，将同一项目的 2 至 8 个已批准结果合并为一个补丁。合并后仍需单独测试和审查。
[通用 AGENTS.md 模板](../templates/AGENTS.md)。

## 计划功能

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
