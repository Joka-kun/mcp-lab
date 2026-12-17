# MCP Lab roadmap

Updated 2026-12-16 · [Changelog](CHANGELOG.md) · [Architecture](docs/architecture.md)

## Оптимизация горячих путей (текущая сессия)

Добавлены три безопасных оптимизации без изменения семантики: (1) миграция схемы до v10 — частичный индекс `workflow_runs_workspace` по `json_extract(payload,'$.workspace_id')` и индекс `workflow_events_run(run_id, sequence)`, превращающие полные сканы `dev_queue` и unregister-preview в seek-и (создание индексов защищено проверкой существования таблиц для частичных БД); (2) мемоизация `_load_test_profiles` в `developer.py` по ключу `(raw JSON, default profile env)` — уранённый разбор и валидация профилей на каждый dev-вызов; (3) мемоизация бюджетов на цикл диспетчеризации в `orchestrator.py` — отложенные раны больше не перечитываются из SQLite каждый цикл. Тесты миграции схемы обновлены с `user_version==9` на `10`. Полный набор: 1160 тестов, 9 предсуществующих ошибок импорта окружения, моих регрессий нет.

## Current milestone · 0.3.0

- [x] Agent workspace context, task dependencies and bounded code navigation.
- [x] Durable checkpoints, leases and recovery across chats.
- [x] Independent review and exact-tree integration for compatible runs.
- [x] Stable workspace identity and private Beads/OpenSpec store migration.
- [x] Owner-controlled update previews, durable outcomes and rollback.
- [x] Opt-in Node, Rust and mixed-language verification profiles.
- [x] Multilingual onboarding and public metadata checks.

The [release changelog](CHANGELOG.md) lists the shipped interfaces. Release and
production qualification are tracked separately from implementation. The
private operator journal holds deployment receipts and rollback details.

## Unreleased

- [ ] Qualify opt-in GitHub branch deletion through the full-access MCP tools
  on a deployment with a repository-scoped token.

- [x] Order `workflow list` and `dev_queue` receipts by last activity, counting
  each run once even after repeated updates.
- [x] Read Core and Broker status from a single Compose snapshot while keeping
  the live Core probe separate.
- [x] Look up project bindings by workspace in `dev_workspace_context` and
  new `dev_claim` requests without sorting the registry.

## Next qualification

- Exercise real cross-chat interruptions and recovery over a shared transport.
- Qualify mixed-language workloads and resource limits on additional hosts.
- Rehearse a full backup restore on a separate machine.
- Qualify additional operating systems before claiming platform support.
- Keep owner-only update permissions and recovery checks covered in deployment
  rehearsals.
- Qualify the single Compose snapshot used by host `status` and `doctor`
  on a live stack and with an unavailable daemon.

## Architecture commitments

Git owns source history. Beads owns engineering tasks and dependencies. OpenSpec
owns requirements. Codebase Memory provides revision-bound navigation.
MCP Lab owns the control plane, access policy, execution receipts and recovery.
Production updates require a separate owner confirmation.

See [agent navigation](docs/agent-navigation.md), [delivery](docs/mcp-workflow.md)
and [operator updates](docs/self-update.md).

## Архитектурная чистка и перф (сессия 2026-12-17)

Удалён мёртвый `deploy.container_health`; дубли `_utc_stamp`/`_remove` в `backup` и `store_migration` сведены в общий `mcp_lab._private`; `_workspace_profile_default` мемоизирован по `(raw, workspace_id, default_id)`, парсинг `MCP_LAB_DELIVERY_DESTINATIONS` в `dev_claim` мемоизирован по сырому значению. Полный набор: 11 предсуществующих ошибок окружения + 1 флаки (`test_qualification_coordinator`), регрессий по изменённым модулям нет.
