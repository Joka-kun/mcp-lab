# RFC: рабочий доступ ChatGPT к проектам через существующий Developer workflow

**Статус:** архитектурное предложение; реализация не начата.  
**Связанный PR:** [#179](https://github.com/Joka-kun/mcp-lab/pull/179).  
**Первый целевой workspace:** `Hermes_Assist_Studio` — использовать актуальный ID только из реестра.  
**Цель:** дать внешнему MCP-клиенту полный практический цикл чтения проекта → изменения файлов → изолированной проверки → ревью → draft PR, не предоставляя Core произвольный доступ к хосту.

## 1. Вывод аудита: не нужен новый файловый или Git-движок

В репозитории уже есть необходимые внутренние механизмы:

- `mcp_lab.state.resolve_workspace` — каноническая проверка зарегистрированного workspace;
- `mcp_lab.projects` — проверка Git root и привязка Local/GitHub/Hybrid;
- `mcp_lab.git.run_git` — фиксированный argv, bounded process runner, отключённые hooks и fsmonitor;
- `mcp_lab.orchestrator` — фиксация base commit, изолированный shallow checkout, `git apply --index`, запуск проверки, точный `verified_tree`, восстановление прерванных попыток;
- `mcp_lab.broker` — проверка происхождения checkout, per-attempt tree binding, приватная копия исходников, изолированный Docker Worker;
- `mcp_lab.orchestrator.review_run` — независимое ревью точного проверенного дерева;
- `mcp_lab.delivery.publish_run` — создание commit, push отдельной ветки и draft PR с проверкой base/head SHA;
- `mcp_lab.developer` — Beads ownership, attempt fencing, lease, submit и completion.

Это соответствует ADR 0025 и ADR 0027: Git — единственный механизм версионирования; Broker/Worker — единственный механизм исполнения. Второй filesystem snapshot engine, второй Git provider, отдельный daemon, БД или MCP registry не нужны.

**Исправление предыдущей версии RFC:** grants `linux.filesystem.*` и `linux.git.*` на target `Olympus kernel` не являются правильной точкой расширения для работы с исходниками проекта. Не добавлять эти grants и не открывать Core host filesystem. Доступ к коду должен идти через зарегистрированный `workspace_id` и существующий Developer workflow.

## 2. Реальная недостающая часть — MCP-контракт

Аудит текущего подключённого ChatGPT tool catalog (MCP interface v7) и реальных вызовов показывает, что часть первоначально предполагаемого API уже работает:

- `dev_tasks`, `dev_claim`, `dev_heartbeat`, `dev_resume`, `dev_complete`;
- `dev_context`, `dev_results`, `dev_queue`;
- `dev_read_file` — уже читает committed UTF-8 файлы выбранного workspace;
- `dev_submit_patch` — уже принимает UTF-8 diff напрямую, до 2 MiB;
- `dev_review` — уже опубликован;
- `dev_publish_preview` — уже опубликован;
- `codebase_search` и `codebase_trace` — опубликованы как read-only Scout.

В текущей сессии ChatGPT успешно вызвал `dev_tasks` для `MCP_Lab` и получил четыре ready tasks; `dev_context` вернул карточку `mcplab-accept`; `dev_read_file` прочитал `README.md` и `AGENTS.md` из workspace `MCP_Lab`. Следовательно, нельзя повторно проектировать эти уже работающие операции как новые инструменты.

Оставшиеся разрывы:

1. `dev_read_file` по текущему контракту читает committed-файлы. Нужен безопасный способ читать modified/staged/untracked файлы без открытия произвольного host filesystem.
2. В текущем каталоге нет отдельного `dev_git_status` с tracked/staged/unstaged/untracked статусом.
3. `dev_submit_patch` уже принимает content patch; требуется проверить его поведение при конкурентном изменении base, stale attempt token, add/modify/delete и сохранить исходный worktree без изменений. Новый аналогичный submit tool не нужен.
4. `dev_review` и `dev_publish_preview` уже существуют; отсутствует финальный `dev_publish`, который после явного подтверждения создаёт draft PR через существующий delivery service.
5. В live `dev_claim` контракте используются утверждённые оператором worker/test profiles. Сохранить этот контракт и квалифицировать профили; не возвращать клиентские произвольные `worker_image`/`check`.
6. OpenSpec native CLI adapter уже реализован, но отдельные bounded OpenSpec операции пока не видны в ChatGPT tool catalog.
7. `codebase_search` виден в каталоге, но вызов для MCP_Lab завершился ошибкой; текущая roadmap фиксирует отсутствие свежего index receipt для этого workspace. Не выдавать наличие инструмента за готовность индекса.

**Source alignment blocker:** опубликованный GitHub `main` `src/mcp_lab/server.py`, проверенный в этом аудите, не содержит всех операций из live v7 tool catalog. Перед следующим rollout нужно сопоставить deployed build/source с Git history и синхронизировать код, тесты и schema. Не собирать новый image из устаревшего `main` только на основании документационного PR.

Задача — не строить API заново, а закрыть именно эти оставшиеся разрывы и проверить текущие операции контрактными и hosted acceptance тестами.

## 2.1. Обязательное сохранение Developer Ecosystem и автономность ChatGPT

**Целевой пользовательский контракт: ChatGPT — самостоятельный инженерный агент, MCP Lab — его рабочая среда.** Пользователь формулирует задачу обычным языком. ChatGPT сам читает проект, создаёт и обновляет инженерные записи, выбирает методологию, готовит изменения, проверяет их и ведёт документацию. Пользователь не должен вручную заводить Beads issue, OpenSpec change или запускать индексацию для обычной работы.

MCP Lab не заменяет upstream-инструменты и не становится вторым оркестратором. Он предоставляет ChatGPT безопасные, workspace-scoped операции к их нативным интерфейсам.

| Компонент | Единственная ответственность | Что ChatGPT должен уметь делать сам | Что запрещено |
|---|---|---|---|
| **Beads 1.3.4** | Инженерные задачи, зависимости, приоритеты, владелец, claim/lease и завершение | Найти подходящую существующую задачу; создать новую, декомпозировать, связать dependencies, обновлять status/notes и закрывать с run receipt | Второй task registry, перенос task state в SQLite или собственный claim-механизм |
| **OpenSpec 2.3.0** | Требования, proposals, design, change lifecycle и строгая проверка спецификаций | Самостоятельно создать change для существенной работы, заполнить proposal/design/tasks, обновлять specs, валидировать и завершать lifecycle | Второй DSL/спецификационный движок, ручное дублирование требований в Beads |
| **Codebase Memory 0.12.1** | Производный индекс кода и навигация | Искать symbols/relationships; проверять freshness; при безопасной возможности обновить индекс точной чистой ревизии; иначе читать исходники напрямую | Источник истины вместо Git, ответы по устаревшему индексу, индексирование грязного checkout |
| **Superpowers 7.0.2** | Инженерные skills и методология агента | ChatGPT загружает закреплённые upstream skills по запросу и применяет их к brainstorming, TDD, debugging, review и verification | Утверждать, что skill применён, если ChatGPT не получил его содержимое; запускать отдельный daemon или второй orchestrator |
| **MCP Lab Core + Broker/Worker** | Workspace routing, политика, попытки, изоляция, аудит и доставка | Даёт ChatGPT типизированные операции к компонентам, source read/patch, тестам, review и delivery | Прямой shell/root/Docker socket или изменение исходного worktree |
| **Git** | История и состояние исходников | Base SHA, patch, verified tree, commit/branch/PR | Параллельное файловое versioning-хранилище |
| **SQLite** | Состояние исполнения | Run, attempt, lease metadata, receipts и технический аудит | Дублирование задач, зависимостей и task ownership Beads |

### Правило автономной работы

1. ChatGPT начинает с выбранного workspace и его `AGENTS.md`, Git state и текущих Beads задач.
2. Если существует подходящая незавершённая задача — продолжает её. Если нет — **сам создаёт Beads task**. Не создаёт дубликаты и не спрашивает пользователя о ручном создании задачи.
3. Для существенного изменения/архитектурной работы ChatGPT **сам создаёт OpenSpec change** и поддерживает proposal/design/tasks по мере реализации. Для мелкой локальной правки не создаёт формальную спецификацию без необходимости.
4. ChatGPT загружает соответствующий pinned Superpowers skill и следует ему. Если skill tool/resource недоступен, честно применяет инженерную практику напрямую, не заявляя, что upstream skill был вызван.
5. ChatGPT использует Codebase Memory, только если receipt подтверждает точный Git revision и нужные coverage paths. Если индекс stale/missing или checkout dirty, не делает graph-based выводов; читает исходники напрямую. Безопасное обновление индекса выполняется отдельной ограниченной операцией, а не произвольной shell-командой.
6. ChatGPT создаёт patch, отправляет его в Broker/Worker, получает результаты тестов и независимого review.
7. ChatGPT обновляет Beads и OpenSpec проверяемыми ссылками на run, base и verified tree. Beads закрывается только после успешной проверки и approved review.
8. ChatGPT показывает пользователю итог и preview. Создание внешнего Draft PR выполняется после предусмотренного явного подтверждения.

### Важные различия по фактической готовности

- **Beads:** нативная интеграция, ownership primitives, CAS completion и backup/restore уже квалифицированы на amd64. Архивная проверка от 2026-12-10 подтверждает узкий UID-mapped Dolt доступ; в текущей сессии ChatGPT live `dev_tasks` вернул четыре ready tasks и `dev_context` прочитал task. Но текущий ChatGPT tool catalog пока не предоставляет создание/редактирование задач. Следовательно, ChatGPT сейчас умеет читать/claim/complete существующую задачу, но ещё не может самостоятельно завести новую через MCP. Полная компонентная квалификация остаётся partial из-за ARM64 artifact gate, а inventory сообщает `integrity_verified=false`.
- **OpenSpec:** ограниченный native adapter `mcp_lab.openspec` и CLI lifecycle уже существуют. Но OpenSpec пока не зарегистрирован как MCP tool family; ChatGPT ещё не может сам создавать и обновлять changes через текущий hosted catalog. Полный proposal/update/archive lifecycle в disposable copy и ARM64 native qualification остаются отдельными проверками.
- **Codebase Memory:** ограниченный Scout, MCP search/trace и freshness/coverage guards уже реализованы. Для каждого workspace индекс привязан к точному Git revision и receipt; без свежего receipt graph answers должны fail closed. Реальный `codebase_search` вызов для MCP_Lab в текущей сессии завершился ошибкой; roadmap фиксирует `missing/no_index_receipt`. ChatGPT пока не имеет безопасного MCP способа самостоятельно проверить/обновить индекс.
- **Superpowers:** pinned skills обнаружены и реально применены в Codex 0.158.0. Это agent-side интеграция, не серверный компонент. Hosted ChatGPT не получает эти skills автоматически через MCP. Для целевой автономности нужно предоставить pinned skill content через поддерживаемый ChatGPT MCP resource/tool surface и проверять, что ChatGPT действительно загрузил его перед заявлением об использовании.

## 3. Минимальный MCP API: только оставшиеся пробелы

Не создавать повторные инструменты, уже опубликованные в live v7. Сначала сохранить и квалифицировать существующие контракты.

### 3.1 `dev_git_status(workspace_id)` — новый read-only инструмент

Возвращает ограниченный структурированный статус:

- HEAD SHA и текущую ветку;
- staged и unstaged изменения tracked-файлов;
- список untracked-файлов (только относительные пути и метаданные);
- ограниченную статистику diff и digest состояния workspace.

Не возвращает содержимое секретов, ignored-файлов или служебных каталогов. Не запускает пользовательские hooks, fsmonitor или произвольные Git-команды. Сверяет workspace identity до и после чтения.

### 3.2 Расширить существующий `dev_read_file`, не создавать второй read API

Текущий live tool уже читает committed UTF-8 файлы и принимает `workspace_id`, `path`, optional `run_id`. Вызов `dev_read_file(MCP_Lab, README.md)` в этой сессии ChatGPT успешно вернул содержимое и revision.

Добавить явный режим чтения `head` (текущий default и backward compatibility) и `worktree` для modified/staged/untracked файлов. В ответе указывать источник, base commit, file hash, размер и статус файла, чтобы агент мог подготовить patch относительно правильной базы.

Ограничения:

- только зарегистрированный workspace ID и относительные пути;
- канонический root и его identity проверяются при каждом вызове;
- path traversal, symlink/hardlink escape, специальные файлы и чтение за пределами workspace запрещены;
- `.git`, `.beads`, внутренний `.state`, credentials, приватные ключи и секретные файлы закрыты;
- лимиты размера и вывода; бинарные файлы не читаются этим инструментом;
- не вводить широкие исключения по именам обычных исходных директорий вроде `cache` или `build`: denylist должен быть точным и тестируемым.

### 3.3 Сохранить существующий `dev_submit_patch`; закрыть тестовые пробелы

Текущий live tool уже принимает UTF-8 diff до 2 MiB непосредственно из MCP-вызова. Не создавать второй submit API.

Квалифицировать и при необходимости усилить существующий путь:

- текущий attempt token обязателен и проверяется под тем же lock, что и изменение run;
- run фиксирует workspace и base commit; candidate применяется только к этому base в disposable checkout;
- для patch, построенного из изменяемой рабочей копии, передавать ожидаемый workspace digest; изменение после чтения даёт typed conflict;
- атомарно сохранять patch в приватной директории run;
- поддерживать add/modify/delete tracked-файлов через Git patch;
- применять patch только через существующий `git apply --index`;
- исходный пользовательский checkout и уже существующие untracked-файлы не меняются.

Нужно добавить regression tests для add/modify/delete, неверного/stale attempt token, повторного submit, base drift, patch checksum и конфликтующего workspace digest.

### 3.4 Сохранить существующий `dev_review`

Текущий live tool уже вызывает operator-owned in-image reviewer для exact verified tree и принимает `run_id` + `attempt_id`. Не добавлять произвольный reviewer executable от клиента.

Проверить контракт на том же verified tree, сохранение patch checksum, повторный вызов и отказ после публикации. Reviewer profile должен быть закреплён и квалифицирован на стороне оператора.

### 3.5 Сохранить `dev_publish_preview`; добавить только подтверждаемую публикацию

Текущий live `dev_publish_preview(run_id)` уже показывает reviewed tree и candidate diff для решения оператора.

Добавить один финальный `dev_publish(run_id, confirmed)`, который использует существующий `publish_run` и project binding, без generic Git mutation API:

- только verified run с approved review;
- повторно проверяется точный reviewed tree;
- destination repository/base берутся из проверенной project binding либо из явно previewed target;
- создаётся отдельная детерминированная ветка и draft PR;
- base/head SHA проверяются до и после push;
- повторный вызов идемпотентен;
- публикация возможна только после отдельного явного подтверждения пользователя.

### 3.6 Сохранить серверные test/reviewer profiles

Live `dev_claim` уже принимает только `task_id` и `workspace_id`, а описание tool указывает на operator-approved worker/test profile. Сохранить этот контракт. Не возвращать клиентские произвольные `worker_image`/`check` и не вводить второй profile registry.

Профиль разрешается в закреплённые image + argv + resource budget. Непрошедший qualification или отсутствующий integrity evidence означает fail closed. Наличие установленного бинарника само по себе не доказывает готовность профиля.

### 3.7 Опубликовать bounded OpenSpec операции поверх существующего adapter

`mcp_lab.openspec` и CLI уже реализуют workspace-scoped native list/show/strict-validate/confirmed-archive через pinned OpenSpec 2.3.0 и общий bounded process runner. Для ChatGPT добавить тонкие MCP wrappers к этим функциям:

- `openspec_list(workspace_id, item_type)`;
- `openspec_show(workspace_id, item_name, item_type)`;
- `openspec_validate(workspace_id, item_name)`;
- `openspec_archive(workspace_id, item_name, confirmed)`.

Не добавлять общий `openspec_exec(command)`, shell или произвольные пути. Archive остаётся destructive action с обязательным подтверждением. Не выполнять `openspec init/update` автоматически.

### 3.9 Beads: добавить автономное управление задачами

Текущий live catalog позволяет ChatGPT читать ready tasks, claim/heartbeat/reclaim и завершать owned task, но не создавать и не редактировать задачу. Это критичный разрыв пользовательской идеи.

Добавить узкие операции поверх native Beads 1.3.4, используя тот же registered workspace и shared bounded runner:

- `dev_task_create(workspace_id, title, description, priority, issue_type)`;
- `dev_task_update(workspace_id, task_id, expected_status, status, priority, assignee, notes)`;
- `dev_task_dependency(workspace_id, task_id, depends_on, operation)`, где operation ограничена add/remove;
- при необходимости — `dev_task_comment(workspace_id, task_id, text)`, только если native Beads имеет отдельную нативную семантику комментариев.

Не предоставлять `bd_exec`, произвольный argv или shell. Каждый mutation вызывает native Beads и затем перечитывает точную задачу для подтверждения. Update должен быть conditional/CAS: если статус/владелец изменились конкурентно, вернуть conflict. Create должен возвращать нативный ID; повторный запрос с тем же idempotency key не должен создавать дубликат. SQLite хранит только run receipts, не копию issue.

ChatGPT использует эти операции самостоятельно: сначала ищет совпадающие открытые задачи, затем продолжает существующую или создаёт новую; декомпозирует многошаговую работу и записывает зависимости. Не спрашивает пользователя, нужно ли вручную создать задачу.

### 3.10 OpenSpec: опубликовать authoring lifecycle

Добавить workspace-scoped типизированные MCP операции поверх существующего `mcp_lab.openspec` adapter и pinned OpenSpec 2.3.0:

- `openspec_change_create(workspace_id, change_name, summary)`;
- `openspec_change_write(workspace_id, change_name, artifact, content)`, где artifact allowlisted: proposal/design/tasks/spec delta;
- `openspec_change_validate(workspace_id, change_name)`;
- `openspec_change_archive(workspace_id, change_name, confirmed)`.

Это content-based authoring в зарегистрированном workspace, а не общий filesystem writer. Защита от path traversal/symlink, bounded file sizes, atomic writes, workspace identity/digest и Git diff preview обязательны. Никакого произвольного `openspec_exec`. Archive остаётся отдельной подтверждаемой операцией после успешной реализации и validation.

ChatGPT сам решает, нужен ли OpenSpec change: для архитектуры, новых capabilities, нескольких модулей или значимых контрактов — создаёт; для тривиальной правки — не плодит документацию.

### 3.11 Superpowers: дать ChatGPT реальные pinned skills

Superpowers не превращается в daemon. Зафиксировать upstream revision в manifest и добавить read-only MCP skill discovery/retrieval, например `developer_skills_list()` и `developer_skill_read(skill_id)`, с ограниченным allowlist файлов из pinned package. Возвращать точный skill content, version/revision и digest; не выполнять код из skill content.

ChatGPT должен загрузить подходящий skill перед соответствующим этапом и следовать его процессу. Если hosted ChatGPT не поддерживает нужный MCP resource primitive, использовать обычный read-only tool response. Не заявлять, что Codex plugin был запущен внутри ChatGPT: это отдельные harness, а здесь ChatGPT читает те же upstream skill instructions через MCP.

### 3.8 Codebase Memory: сохранить Scout, добавить понятную диагностику

`codebase_search` и `codebase_trace` уже опубликованы как read-only Scout. В этой сессии вызов поиска по MCP_Lab завершился ошибкой; roadmap указывает на отсутствующий свежий index receipt этого workspace.

Добавить только read-only `codebase_status(workspace_id, coverage_paths)`, использующий существующий `index_status` и возвращающий структурированные причины stale/missing receipt. Не открывать `index_repository`, delete или maintenance tools в агентском каталоге. Индексация остаётся явной операторской операцией через существующий CLI; после успешной индексации search разрешён только для точного Git revision и verified coverage. При отсутствии receipt агент читает файлы напрямую через `dev_read_file`, не делает выводов из stale graph.

## 4. Границы изменений и удаления

Нужно различать два результата:

1. **Изменение проекта / PR:** tracked modifications, tracked deletions и новые файлы создаются в candidate checkout через patch. Это основной путь.
2. **Очистка существующего untracked-файла в исходном workspace:** это локальное destructive-действие, не Git commit. Не выполнять его через `git clean`, не удалять автоматически и не смешивать с PR.

Если такая очистка потребуется, добавить отдельную узкую операцию только после security review: точные относительные пути, текущие SHA-256, preview, подтверждение, backup/rollback и workspace lock. Не включать массовую очистку ignored-файлов в первый сквозной сценарий. Существующие dirty и untracked файлы пользователя сохранять.

## 5. Beads — отдельный блокер, не причина открывать filesystem grants

Текущий статус уточнён реальной проверкой из ChatGPT:

- `dev_tasks(workspace_id=MCP_Lab)` успешно вернул четыре ready tasks;
- `dev_context(mcplab-accept)` успешно вернул task context;
- архивная verification подтверждает узкий ID-mapped доступ к embedded Dolt и успешное чтение четырёх ready IDs через authenticated MCP connection;
- hosted ChatGPT Beads acceptance ранее оставалась pending; текущий успешный вызов закрывает этот read-path check для текущего подключённого каталога, но не отменяет остальные qualification gates.

Сохранять Beads 1.3.4 единственным task/ownership authority. Не менять ownership/ACL наугад, не монтировать весь project writable и не ослаблять native Beads ownership. Claim/heartbeat/reclaim/complete продолжают использовать native Beads primitives и attempt fencing. Полная компонентная квалификация остаётся partial из-за ARM64 artifact gate; live inventory также сообщает `integrity_verified=false`, поэтому нужен отдельный полный health/integrity check.

## 6. AGENTS.md целевого проекта

Для выбранного целевого проекта после проверки его workspace:

1. Прочитать фактический `AGENTS.md`, `README.md`, Git status и важные инструкции через текущий read tool.
2. Переписать `AGENTS.md` кратко: роли Beads/OpenSpec/Codebase Memory/Superpowers, актуальные tool names, approved test profile, patch/review/publish workflow и ограничения.
3. Удалить устаревшие команды и обещания прямого shell/filesystem доступа.
4. Сохранить пользовательские изменения и untracked-файлы; перед записью сверить base/digest.
5. Проверить документ через тот же hosted ChatGPT MCP catalog. Текущий `MCP_Lab/AGENTS.md` уже прочитан; это не означает, что инструкция другого проекта автоматически обновлена.

## 7. Что не добавлять

- никакого unrestricted shell, root или Docker socket в Core;
- никаких `linux.filesystem.*` / `linux.git.*` grants для доступа к исходникам;
- никакого второго Git engine, snapshot/versioning engine, scheduler, task registry или database;
- никаких автоматических `git clean`, `reset --hard`, массовых удалений и force-push;
- никакой записи в исходный checkout в обычном Developer workflow;
- никаких произвольных test/reviewer команд от MCP клиента.

## 8. Порядок реализации

1. **Source alignment:** сопоставить live interface v7/build SHA с Git history; не собирать deployment из устаревшего публичного `main`.
2. **Read path:** добавить `dev_git_status` и безопасный worktree mode в существующий `dev_read_file`.
3. **Patch qualification:** сохранить `dev_submit_patch`; добавить base/worktree digest, conflict и add/modify/delete regression tests.
4. **Approval path:** квалифицировать существующие `dev_review`/`dev_publish_preview`; добавить только финальный подтверждаемый `dev_publish`.
5. **Ecosystem MCP:** опубликовать bounded OpenSpec wrappers и read-only `codebase_status`; не раскрывать maintenance tools.
6. **Hosted qualification:** ChatGPT → Beads task → OpenSpec context → fresh Scout or direct source read → patch → isolated approved test → exact-tree review → preview → confirmed draft PR → Beads completion.
7. **Instructions:** обновить AGENTS.md выбранного целевого проекта и проверить через тот же hosted catalog.

## 9. Критерии приёмки

- Текущий ChatGPT каталог реально вызывает `dev_tasks`, `dev_context` и `dev_read_file`; текущий MCP_Lab Beads read path возвращает четыре ready tasks.
- `dev_git_status` различает staged, unstaged, untracked и clean состояния.
- Existing `dev_read_file` сохраняет committed default и безопасно читает выбранный worktree только по явному запросу.
- Existing `dev_submit_patch` принимает content patch напрямую; disposable fixture доказывает add/modify/delete, а исходный checkout и существующие untracked файлы не меняются.
- Stale attempt/base/worktree digest и конкурентная запись дают typed conflict, а не потерю данных.
- Traversal, symlink/hardlink escape, соседний workspace, секреты и служебные каталоги закрыты.
- Проверка исполняется только по operator-approved test profile через Broker/Worker и закреплённый `expected_tree`.
- Existing `dev_review` проверяет тот же exact tree; изменение patch после проверки отвергается.
- Existing `dev_publish_preview` показывает target/diff; draft PR создаётся только после approved review и отдельного подтверждения; retry не создаёт дубликат.
- OpenSpec MCP wrappers используют только зарегистрированный workspace и native pinned adapter; archive требует confirmation.
- Codebase Scout не отвечает по stale/missing receipt; `codebase_status` объясняет блокировку, а direct file read остаётся fallback.
- Beads task listing/ownership работает без ослабления ACL/ownership; native ownership remains single authority.
- `AGENTS.md` выбранного проекта обновлён и проверен через hosted MCP.
- Не добавлено новых сервисов, баз данных, registry или дублирующих Git/snapshot механизмов.

## 10. Проверенное состояние на момент RFC

- Live ChatGPT MCP Lab status: Core `ready`, State `ready`, product `0.1.0`, MCP interface `v7`, build stamp `b92158b0dbcdb8031b9ca4d2ce3002d7d2a79bf6ee35b056e1e097ddaf761a91`, 12 registered workspaces, 8 available worker slots, no queued/running runs at check time.
- Live component inventory: Beads 1.3.4, OpenSpec 2.3.0 and Codebase Memory 0.12.1 installed project-locally; all report `qualification=partial` and `integrity_verified=false`. Superpowers 7.0.2 is agent-side, not installed in the Core; its manifest qualification is `qualified`, but live inventory reports `installed=false` because it belongs in the selected agent harness.
- Actual ChatGPT calls in this session: `dev_tasks(MCP_Lab)` returned four ready tasks; `dev_context(mcplab-accept)` returned task metadata; `dev_read_file(MCP_Lab, README.md)` and `AGENTS.md` returned committed file contents at workspace revision `eeff9c8d1714f3c8b913a9ae71d211de865bde62e4439a799ed267f879d7bb74`.
- Live v7 catalog exposes `dev_read_file`, `dev_submit_patch`, `dev_review`, `dev_publish_preview`, `dev_claim`, `dev_complete`, `codebase_search` and `codebase_trace`. This is the actual connected contract, not the public GitHub `main` source inspected separately.
- `codebase_search` for MCP_Lab failed in this session; the latest repository roadmap records `missing/no_index_receipt` for this workspace. The index must be rebuilt from a clean exact revision before graph search is relied on.
- Current live catalog has no `dev_git_status`, final `dev_publish`, OpenSpec MCP operations or `codebase_status`. These are the remaining MCP surface gaps; OpenSpec native CLI adapter already exists.
- The public GitHub `main` `src/mcp_lab/server.py` inspected for this RFC does not contain all tools exposed by the live v7 catalog. Reconcile deployed build, local source and GitHub history before rollout; do not build a new image from stale source.
- `git.py`, `projects.py`, `state.py`, `orchestrator.py`, `broker.py`, `openspec.py`, `beads.py` and `codebase.py` already provide the primitives; this RFC must reuse them.
- This PR is an architecture/RFC and roadmap update. The remaining API extensions, qualification tests and complete hosted workflow have not yet been implemented or verified.
