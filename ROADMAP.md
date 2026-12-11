# MCP Lab — рабочая дорожная карта

Обновлено: 2026-12-11

## 1. Текущее состояние

- Репозиторий: `Joka-kun/mcp-lab`; основная ветка: `main`.
- Draft PR [#179](https://github.com/Joka-kun/mcp-lab/pull/179), ветка `request/workspace-file-git-access`: автономный Developer Agent и MCP Interface v9. Slит в `main` (`f6fa28dc`); v9 развёрнут на мини-ПК в Compose sidecar-broker топологии (core ready, брокер здоров, все компоненты healthy); живая приёмка v9 (Beads→Worker→review→publication e2e) ещё не выполнена.
- Oчистка после слияния (2026-12-11, `45c0adab`): удалён мёртвый параллельный модуль `src/mcp_lab/mcp_workflow.py` (заменён inline-инструментами v9), три осиротевших CI/benchmark-скрипта, мёртвые env `MCP_LAB_WORKER_IMAGE/CHECK` из теста; обновлены `docs/mcp-workflow.md` и устаревшие комментарии про `compose.override.yaml`.
- Oчистка раунд 2 (2026-12-11, `bc135f1d`): удалён мёртвый константа `openspec._ARTIFACTS`; извлечён общий `broker.advisory_capacity()` вместо дубля в `status.py`/`developer.py` (таймаут брокера 3s→1s); удалён осиротевший `scripts/selfhost/executor.py`; `test_mcp_workflow.py` → `test_dev_workflow.py`; `docs/infrastructure.md` связан из README.
- Sidecar-брокер (Compose, ADR 0028) — ЗАПУЩЕН на мини-ПК (2026-12-11, `7ecb8a95`). Починена подготовка: пакеты `uidmap`/`acl`, `grant-git-publish-acl.sh` устойчив к битым worktree-указателям, разделены host GID (100988) и rootless worker GID (989), исправлен newline в receipt; `staging_gid` ослаблен до диапазона хостовых GID (0..2^31-1, `47e88f4d`); rootless docker запущен, образ `mcp-lab:local` загружен в rootless-демон. Последний блокер — setgid-наследование: `execution_root` (2770) передаёт setgid-бит в новый `broker-home`, тот получал режим 2700 и не проходил проверку owner-only (0700). Фикс: брокер явно выставляет 0700 на только что созданном home (`os.chmod`, сбрасывает setgid); существующие каталоги валидируются, а не чинятся; добавлен регрессионный тест. На хосте `broker-home` приведён к 0700 вручную. Sidecar здоров, mcp стартовал, временный host-broker systemd-сервис остановлен и отключён.
- Последний записанный снимок legacy endpoint: Core 0.1.0, MCP Interface v7, build SHA b92158b0dbcdb8031b9ca4d2ce3002d7d2a79bf6ee35b056e1e097ddaf761a91. Это историческая диагностика, не источник истины и не подтверждение состояния MCP Lab.
- Повторная диагностика подключённого legacy endpoint (2026-12-11, только для выявления rollout gap): Core/state отвечают `ready`, но endpoint всё ещё v7 с build SHA `b92158b0…`; inventory показывает 3/4 компонента как candidate и `integrity_verified=false`, Superpowers agent-side не установлен. `dev_claim(mcplab-accept)` снова завершился общей ошибкой, после чего Beads task остался `open` без run. В каталоге нет v9 `dev_test_profiles`. Host diagnostics описывают только контейнерную namespace: Docker socket отсутствует, default route отсутствует. Это не квалифицирует PR #179 и не даёт безопасного host-side доступа для deployment/Broker E2E.
- Кандидат в PR #179: единый каталог из 53 MCP-инструментов, Beads/OpenSpec/Superpowers/Codebase Memory, профили Worker, изолированное выполнение, ревью и подтверждаемая передача публикации. Кандидат ещё не развёрнут.
- Runtime-квалификация должна опираться только на MCP Lab-owned state после подключения v9; не использовать установленный Home Lab, его реестр, endpoint или connector как источник истины.
- Закреплённые версии компонентов и их checksums находятся в versions/components.lock.json; факт установки/готовности в legacy runtime не считается квалификацией MCP Lab.
- Workspace `MCP_Lab` пока local-only: GitHub repository binding не настроен.

## 2. Главная цель — завершить PR #179

ChatGPT должен самостоятельно вести обычную инженерную задачу:

`Beads → OpenSpec (для значимых изменений) → Superpowers → Codebase Memory → patch → изолированный Worker → независимое ревью → preview → подтверждение пользователя → локальная ветка или Draft PR → receipt → Beads completion`.

Пользователь не должен вручную создавать обычные Beads-задачи, OpenSpec changes или индексы. GitHub — необязательный путь публикации, а не обязательный тип проекта.

### Блокеры приёмки

1. Последний записанный legacy endpoint использует v7; это не MCP Lab v9 и не источник истины. Кандидат v9 из PR #179 ещё не развёрнут/подключён, поэтому hosted acceptance должна выполняться только после подключения canonical MCP Lab-owned endpoint. Повторная попытка из текущей сессии не смогла выполнить `dev_claim`; развернуть или квалифицировать host Broker через контейнерный legacy endpoint нельзя.
2. Не подтверждена конфигурация операторских профилей `MCP_LAB_TEST_PROFILES_JSON` / `MCP_LAB_DEFAULT_TEST_PROFILE` и allowlist образов в Broker.
3. Не настроен и не квалифицирован независимый reviewer через `MCP_LAB_REVIEWER`.
4. Для `MCP_Lab` не создана GitHub project binding; handoff Draft PR и publication receipt не проверены.
5. Полная цепочка Beads → patch → Worker → review → preview → локальная ветка или GitHub Draft PR → receipt → completion ещё не прошла на живом каталоге v9.
6. Строгий Docker-only deployment достигнут для брокера: Core, Worker и Broker контейнеризированы в одном Compose-проекте из одного image digest; Broker — sidecar с unprivileged mapped UID (65532), rootless-сокет только у Broker, metadata-only Git ACL и одинаковыми host/container путями. Временный host systemd-шаблон остановлен и отключён на мини-ПК. Осталось квалифицировать полный worker/publication E2E и живую приёмку v9 на развёрнутом sidecar-стеке.

### Критерии приёмки

- Полный локальный unit suite, compileall, package build и strict OpenSpec validation проходят.
- Нативные smoke-тесты Beads, OpenSpec и Codebase Memory проходят на disposable workspace.
- Superpowers discovery/read подтверждает целостность pinned skills.
- Worker использует только операторский profile ID, фиксированные argv и allowlisted image; кандидат проверяется в disposable checkout.
- Независимое ревью привязано к точному verified tree и текущей попытке.
- Local-only handoff после отдельного подтверждения создаёт attempt-bound Git branch с точным verified tree и не меняет worktree/index; GitHub handoff после отдельного подтверждения создаёт Draft PR с тем же tree SHA. MCP Lab записывает соответствующий publication receipt.
- Beads закрывается только после успешной проверки и одобренного ревью с run ID, base commit и verified tree.

## 3. Идентификаторы начального Beads backlog (live status не проверен)

| ID | Приоритет | Работа |
| --- | ---: | --- |
| `mcplab-accept` | P1 | Квалифицировать repository-to-review workflow |
| `mcplab-recovery` | P2 | Квалифицировать repository-managed backup/restore |
| `mcplab-skills` | P2 | Квалифицировать Superpowers agent profile |
| `mcplab-delivery` | P2 | Проверить GitHub delivery reconciliation |

Эти ID взяты из начального backlog и не подтверждают текущие статусы в native Beads DB. Не создавать дубли; после подключения v9 проверять и обновлять их только штатными Beads MCP-инструментами.

## 4. Следующие этапы

1. **Квалификация PR #179.** Выполнить локальные тесты и package checks; затем нативные Beads/OpenSpec/Codebase smoke, проверку профилей Worker и независимого reviewer. Не считать статус GitHub Actions результатом тестирования кода.
2. **Rollout кандидата.** После прохождения локальных gates развернуть согласованный build на mini-PC, сверить build SHA, обновить ChatGPT tool catalog и проверить v9 через реальный MCP-вызов.
3. **Hosted end-to-end.** Подключить Superpowers, операторские профили, reviewer и GitHub binding; провести полный сценарий от Beads-задачи до publication receipt и завершения задачи.
4. **Local-only publication.** Broker primitive и MCP tool `dev_publish_local` реализованы: отдельная ветка на run/attempt, base-HEAD CAS, exact-tree verification, regular-file allowlist, dirty/untracked/ignored conflict checks, explicit confirmation и отсутствие изменений worktree/index. Повторная публикация с receipt другой попытки отклоняется до вызова Broker; unit test покрывает отсутствие побочных эффектов. Осталось прогнать unit tests и host Broker E2E на disposable registered workspace; не развёртывать до квалификации v9.
5. **Надёжность.** Завершить backup/restore и delivery reconciliation; Superpowers profile должен быть доступен непосредственно агенту.

## 5. Архитектурные инварианты

- MCP Lab — самостоятельный local-first продукт; не зависит от установленного Home Lab, внешнего реестра проектов или его API.
- Core и Worker работают в Docker; текущий Broker systemd template — временный, незакрытый адаптер, не production dependency. Docker-only target — Compose sidecar из того же image digest, с unprivileged mapped UID, rootless socket только у Broker, metadata-only Git ACL и одинаковыми host/container путями. Проектирование зафиксировано в `openspec/changes/harden-execution-boundaries/design.md` и proposed ADR 0028; UID/GID mapping, socket permission lifecycle, ACL и реальный worker/publication E2E ещё не квалифицированы.
- Beads владеет задачами; OpenSpec — требованиями и lifecycle changes; Codebase Memory — производным индексом и receipts; Superpowers — инструкциями; Git — историей исходников; SQLite — только run/attempt/lease/receipt metadata.
- Нет второго task tracker, spec engine, index engine, Git engine, scheduler или snapshot store.
- Workspace выбирается явно. Поддерживаются local-only, local Git, remote Git и hybrid; GitHub не обязателен.
- Worker image и argv задаются оператором. Модель выбирает только profile ID. Broker независимо проверяет image allowlist.
- Не добавлять unrestricted shell, Docker socket, root или host-network в Core.
- Любые изменения выполняются в изолированном checkout; публикация требует отдельного подтверждения. Пользовательские dirty/untracked данные не перезаписываются.
- Предпочитать удаление лишней сложности повторному добавлению абстракций. Не плодить ветки и параллельные реализации.

## 6. Проверенные свидетельства

- Self-hosted isolation run `f3c077fce7e644dab214cbbed08208d6` завершился успешно: network isolated, Docker socket отсутствует, rootfs read-only, non-root, capabilities отсутствуют. Это доказывает изоляцию Worker, но не полный repository-to-review workflow.
- Ранее измеренное ускорение status и benchmark-результаты сохранены в [docs/performance.md](docs/performance.md).
- Процедуры восстановления описаны в [docs/recovery.md](docs/recovery.md).
- Требования и незавершённые пункты реализации PR #179: [OpenSpec tasks](openspec/changes/autonomous-chatgpt-developer-agent/tasks.md).
- Контракт автономного агента: [implementation](docs/implementation/autonomous-chatgpt-developer-agent.md).

Подробная историческая диагностика и устаревшие журналы развёртываний не дублируются в этом файле: история исходного текста остаётся в Git, а проверяемые результаты — в профильных документах и OpenSpec verification. Этот roadmap содержит только текущее состояние, активные блокеры и следующий порядок работ.

## 7. Последняя инженерная проверка — 2026-12-11

- PR #179 остаётся Draft на ветке `request/workspace-file-git-access`; merge и production rollout не выполнялись. HEAD отслеживается метаданными PR, без дублирования изменяемого SHA.
- **Beads first-write race — исправлено в коде:** внешнее хранилище создаётся под owner-only per-workspace `flock`; workspace/store повторно разрешаются после получения блокировки, а общий каталог безопасно переживает одновременное создание для разных workspace. Добавлен multiprocessing test с четырьмя конкурентными первыми записями и проверкой ровно одного вызова инициализации. После инициализации fast path пропускает только эксклюзивный provisioning lock; обычные readers/writers продолжают использовать shared per-workspace flock.
- **Раскрытие Worker profiles — исправлено в коде:** `dev_test_profiles` возвращает только `id` и признак `default`. Worker image и argv остаются внутри `resolve_test_profile`. Unit и MCP regression tests проверяют full, read-only и project-management подключения.
- Оба замечания отражены в OpenSpec: добавлены сценарии безопасного discovery и конкурентной инициализации; соответствующие implementation tasks отмечены выполненными. Review threads оставлены открытыми до выполнения тестов.
- **Верификация ещё не завершена:** тесты добавлены, но в этой сессии не запускались; полный unit suite, package build, strict OpenSpec validation и native Beads/OpenSpec/Codebase smoke не подтверждены. Не закрывать `mcplab-accept`, не сливать PR и не развёртывать кандидата до свежей проверки.
- **Local-only publication — реализовано в PR #179:** Broker создаёт attempt-bound local branch через temporary index и atomic source-HEAD CAS; MCP tool `dev_publish_local` требует подтверждение, current attempt и approved review, сохраняет идемпотентный receipt, а branch/commit попадают в Beads completion. Broker отвергает credential paths, symlinks, gitlinks, dirty/untracked/ignored collisions и внешние Git common dirs. Delivery preview/export/local publication используют bounded `_read_patch`; local receipt проверяет Broker response и отказывает при malformed или чужом attempt receipt. Добавлены broker, developer, MCP и delivery regression tests. Host-side Broker systemd template и Git metadata ACL helper включены в репозиторий, но ещё не установлены на mini-PC; `MCP_LAB_PROJECTS_ROOT` и per-repo ACL не настроены. Тесты и host Broker E2E ещё не запускались.
- **Устаревший тест API — исправлен в коде:** `tests/test_server.py::test_dev_tools_delegate_to_the_developer_services` теперь вызывает `dev_submit_patch` с unified diff content и подменяет `submit_patch` (commit `76a9b8a6`). Сам тест ещё не запускался.
- **Backup coordination — исправлено в коде:** native Beads reads, writers и task completion удерживают shared `maintenance_lock()`; backup/restore — exclusive barrier. Обычные readers/writers берут shared per-workspace flock, инициализация — exclusive. Read-only lookup открывает lock с `create=False`, поэтому ждёт активную инициализацию, но не создаёт workspace lock для пустого store. Owner-only readiness receipt записывается только после успешного `bd init` и проверки store; валидные legacy stores мигрируют без повторного init. Добавлены проверки backup barrier для provisioning, чтения и completion, shared writer locks, marker migration и отсутствия read-only lock state. Тесты добавлены, но ещё не запускались.
- **Очистка:** удалены два устаревших отчёта от 2026-12-08, которые ошибочно объявляли проект production-ready/fully optimized до завершения v9 acceptance. В `docs/performance.md` исторические замеры и self-host proof теперь явно отделены от квалификации PR #179, а прежняя рекомендация по 256 PIDs помечена как устаревшая после перехода на 512. Актуальные измерения и recovery evidence остаются в `docs/performance.md`, `docs/execution-broker.md` и `docs/recovery.md`. Из `docs/architecture.md` убран дублирующий устаревший список v7 MCP tools: единственный источник каталога — `src/mcp_lab/server.py` и контрактные тесты. В Git tree не обнаружены tracked cache/build artifacts (`__pycache__`, `.pyc`, `.venv`, `dist`, `build`). 15 Superpowers skill-файлов нужны pinned manifest. `docs/architecture.md` остаётся действующим архитектурным reference, а короткий superseded redirect-stub `docs/proposals/workspace-file-git-access.md` сохранён для старых ссылок. Рабочий roadmap остаётся компактным.
- **Live acceptance probe — 2026-12-10:** вызов `dev_claim` для `mcplab-accept` через подключённый endpoint завершился общей ошибкой `Error executing tool dev_claim`; повторный `dev_context` подтвердил, что задача осталась `open`, run и ownership не созданы. Live status сообщает MCP interface v7 и build SHA `b92158b0…`, тогда как PR-кандидат реализует v9. Прямой `dev_read_file` подтвердил, что live `broker.py` ещё не содержит `workspace.git.publish`, а live `server.py` — `dev_publish_local`. В действующем Compose override отсутствуют `MCP_LAB_TEST_PROFILES_JSON` и `MCP_LAB_DEFAULT_TEST_PROFILE`; это подтверждает, что live endpoint ещё не обновлён, а не квалифицирует кандидат.
- **Reviewer blocker:** `developer.review_work` требует операторский `MCP_LAB_REVIEWER`. Base Compose передаёт эту переменную, README и implementation contract описывают её; операторский executable всё ещё нужно выбрать и квалифицировать внутри worker image. Не подменять его фиктивным успешным reviewer.
- **Superpowers source integrity:** все 15 vendored `SKILL.md` побайтно сверены с `obra/superpowers` commit `22f0b463e7a5e579904dd6211a520321035526f7`; upstream Git blob SHA каждого файла совпадает с manifest, MIT license идентична. Это source-level verification; discovery через deployed MCP v9 ещё не проверен.
- **Host visibility:** Docker inventory недоступен — SSH Docker context не настроен; host diagnostics показывают container execution scope и отсутствие Docker socket. Состояние хостовых контейнеров не предполагать и не менять из этого подключения.
- **Beads cleanup:** удалена затенённая первая реализация `_write_external_store_ready_marker`; оставлен один writer с проверкой owner-only receipt и восстановлением прерванной записи. Коммит `2bb06f7`; формат marker и блокировки не менялись.
- **Compose portability:** host-specific override moved from auto-loaded root `compose.override.yaml` to opt-in `deploy/compose.minipc.yaml`. The default `docker compose` now uses only portable `compose.yaml`; mini-PC deployment explicitly exports `COMPOSE_FILE=compose.yaml:deploy/compose.minipc.yaml`. Local root overrides are ignored by Git.
- **GitHub Actions:** по указанию пользователя статус Actions не используется как gate качества и не блокирует работу. Приёмка опирается на прямой запуск полного unit suite, package build, strict OpenSpec validation и native smoke; пока эти результаты не подтверждены.
- **Local Git publication boundary:** Broker дополнительно проверяет, что resolved `git-common-dir` находится внутри configured project catalog; linked worktree с внешним Git metadata directory отклоняется до любых записей. Добавлены отрицательный тест (внешний common dir не создаёт ветку) и положительный тест (linked worktree внутри каталога публикуется без изменения его HEAD). Код и тесты добавлены, но ещё не запускались.
- **Следующая оптимизация/qualification:** bounded process-local digest cache для установленных бинарников уже реализован и имеет regression test на same-size mutation с восстановленным mtime; cache key включает device/inode/size/mtime/ctime/mode/owner, а O_NOFOLLOW fd и path identity проверяются до и после чтения. После прохождения correctness gates повторить same-host benchmark полного `component_install_status`, добавить peak RSS/idle CPU и измерить влияние на реальные native Beads операции на mini-PC. Не ослаблять integrity checks, не вводить cross-process cache и не менять scheduler/Broker без профиля.

- **Очистка 2026-12-11:** удалены три неиспользуемых host-specific qualification-скрипта (`scripts/ci/qualification_runner.py`, `scripts/benchmarks/qualification_executor.py`, `scripts/benchmarks/qualification_python_testing.py`): они содержали фиксированные mini-PC пути, socket/DB locations и workspace ID, не использовались CI, тестами или документацией. Универсальные `benchmark_core.py` и `benchmark_worker_scaling.py` сохранены; исторические замеры и OpenSpec archive не затронуты.

- **Упрощение quick start и Broker design review (2026-12-11):** README больше не предлагает повторно устанавливать/активировать Beads поверх `bootstrap` и не дублирует `components list/health`; smoke-step CI переименован с ошибочного «six-tool» на фактический каталог из 53 инструментов. Исправлено неверное утверждение, что контейнерный Broker не может сохранить одинаковые host paths. Добавлены OpenSpec design/tasks/spec и proposed ADR 0028 для Compose sidecar: сначала квалифицировать rootless UID/GID map, persistent socket group/ACL, Git metadata-only writes, worker lifecycle, local publication и daemon restart. Это архитектурное предложение, не готовая реализация; host systemd adapter остаётся временным и не должен устанавливаться.


- **Workspace Git status hot path (2026-12-11):** HEAD и branch name теперь читаются одним Git subprocess вместо двух; post-status HEAD recheck сохранён. В синтетическом Git-репозитории (400 отдельных измерений после 30 прогревов) p50 для этой пары команд снизился с 2.6150 до 1.2921 мс (−50.6%). Это microbenchmark metadata lookup, не end-to-end замер git_status и не результат на mini-PC. Исправлена граница truncation: ровно 500 изменённых файлов больше не помечаются как усечённый список, 501 — помечается. Добавлены regression tests для detached HEAD и границы 500/501; package-level tests ещё не запускались.
- **Broker sidecar prerequisite — implemented, not qualified:** default private staging home moved from process-private `/tmp` to `<execution_root>/broker-home` with owner-only permissions and symlink rejection. Frozen checkout paths are host-visible when the execution root is mounted at the same absolute path. Startup recovery removes stale staged copies. This does not resolve rootless socket identity or metadata-only Git ACL; Compose-only Broker remains blocked pending disposable host E2E.

- **Local publication receipt binding (2026-12-11):** Beads completion now derives the workspace ID from the run, verifies the receipt's workspace, deterministic attempt-bound branch, published status and Broker safety flags, and preserves the workspace ID in the Beads receipt. Added a negative regression case proving that a receipt from another workspace cannot close the task. The tests have not been executed in this environment; full qualification remains pending.

- **Installed binary integrity hot path (2026-12-11):** added bounded process-local LRU digest reuse by file identity; the first check in each process still performs a full SHA-256, and hits revalidate O_NOFOLLOW descriptor/path identity. A 50 MiB synthetic file benchmark (warm page cache; 20 full-hash and 400 cached samples) measured p50 38.4853 ms versus 0.0062 ms (~6,207× for the digest helper). This is not a full component_install_status or mini-PC measurement. ADR 0023 and `docs/architecture.md` now document exact file-identity revalidation and the reduced-assurance summary boundary. A regression test rewrites the binary at the same size and restores mtime; ctime invalidates the cache and the pinned digest mismatch is still rejected. Full suite and native smoke remain pending.
- **Docker-only Broker design (2026-12-11):** добавлены `openspec/changes/harden-execution-boundaries/design.md`, новый requirement в `spec.md`, десять незакрытых acceptance tasks 8.1–8.10 и proposed ADR 0028. Целевой вариант — Compose sidecar из того же image digest, unprivileged rootless-mapped UID, rootless socket только у Broker, metadata-only Git ACL и explicit same-path binds. Это пока design-only: Compose Broker не реализован, UID/GID map и socket permission lifecycle не проверены, тесты/OpenSpec validation не запускались. ADR 0027 теперь явно считает systemd adapter временным; production rollout запрещён до реальной квалификации.

- **Docker-only Broker identity review (2026-12-11):** the proposed sidecar must not inherit the host-Broker rootless Worker override unchanged. Broker now exposes `--rootless-worker-user`; the host adapter retains `0:0`, while a UID-65532 sidecar can select `65532:65532` so Worker and Broker share the same mapped staging identity. Added Broker-to-Worker forwarding and invalid-identity-at-startup regression tests; corrected the stale rootless-detection comment. OpenSpec/ADR require same-mapped-UID/GID staging plus a separate least-privilege check that the Docker daemon can resolve bind sources. Code/tests are present but not executed; no sidecar implementation or target-host qualification is claimed.

- **Regression harness isolation and correctness (2026-12-11):** BeadsAuthoringTests now uses a private state DB per test; publication tests distinguish the secret Beads ownership token from the deterministic run-attempt ID stored in the publication receipt; the Broker test no longer shadows `unittest.mock.patch`; OpenSpec fixture and mock signatures are corrected; MCP SDK Tool assertions use `input_schema`; the FIFO test tracks a regular file before replacing it with a FIFO; Docker qualification classes require the prebuilt `mcp-lab:local` image and skip cleanly when it is absent. These are test-harness corrections, not production behavior changes. Full direct suite and native acceptance remain unverified; the deployed endpoint still reports MCP Interface v7 and Docker inventory has no configured SSH context.
