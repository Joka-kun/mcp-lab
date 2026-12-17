# MCP Lab roadmap

## Стратегическая цель · Rust-only runtime

**Единственный интеграционный PR: #281.** Не открывать параллельные PR для Core, Broker, Worker, Docker или отдельных оптимизаций. Полезные изменения сначала переносить в этот PR; остальные PR закрывать как superseded после проверки их содержимого.

**Rust Worker recovery barrier · `bfc9641e`:** ранее проверенный кандидат `3f3f8c5a` интегрирован атомарно: только explicit `Supervisor::recovering` допускает реконструкцию ранее выданных attempts, admission закрыта до `finish_recovery`; удалён лишний `recovery_closed`. Дерево 717→717 файлов, ровно два ожидаемых blob changes. На точном опубликованном коммите mini-PC: 55 ordinary tests PASS, 1 replay ignored штатно, отдельно 11 traces / 24 audited calls PASS, Clippy --all-targets -D warnings и fmt PASS. CI `94b9afc7` ранее остановился на rustfmt resource_report.rs, исправлено `93554293`, rustfmt файла PASS на `bfc9641e`. Full CI/parity, durable journal и Docker E2E открыты, performance не измерялась. Production не изменён.

**Rust parity oracle · `a4aaf9e5`, `0c6f9cff`:** общий STDIO Session отклоняет duplicate object keys (включая nested result) и не-JSON constants NaN/±Infinity до интерпретации ответа. Mini-PC, локальный кандидат от `19248914`: baseline 6 subtest FAIL → GREEN, 3/3 targeted tests PASS (malformed frames, valid control, descriptor drift), diff check PASS. Опубликованные blobs совпадают с локальными. Без новых файлов/зависимостей; это усиление общего тестового oracle, не production parser или доказательство полноценного workflow. Full CI/parity pending; 14 workflow operations остаются fail closed. Production не изменён.

**Rust project_import cleanup · `d2cb2817`:** очистка stale staging и rollback теперь используют pinned parent FD через `/proc/self/fd`, а не подменяемый catalog pathname; удалено дублирующее поле staging_path, новых зависимостей нет. Mini-PC, candidate от `48d76f71`: regression RED (удалён sentinel в подставленном каталоге) → GREEN. Full unit suite: 181 PASS / 1 FAIL (quota exceeded при oversized Beads fixture) / 11 ignored. Rebase на `4b1cacc5`: compile PASS; повторные filesystem tests blocked by /tmp quota (8 FAIL, 9 PASS, 2 ignored), не считать зелёным CI. Опубликованный blob 125b361b идентичен локальному. Это устранение конкретной parent-path race, не доказательство полной crash recovery или защиты от всех filesystem races. Параллельное неполное дерево `07c3428d` (715 удалённых файлов) восстановлено `0518e3c` без потери queue optimization; дерево проверено. Production не изменён.

Текущее состояние подтверждено исходниками: production Core/Broker/CLI и Docker build остаются Python/uv; Rust Core в `experiments/core-rs` пока экспериментальный. Все 89 дескрипторов присутствуют, но полной матрицы реальных вызовов и побочных эффектов нет. `dev_workflow.rs` содержит 14 fail-closed заглушек; обычный fixture-путь `dev_tasks.rs` использует JSON store, а отдельный native-owner режим проверяется только на изолированном Beads 1.3.4 fixture и ещё не квалифицирован как production owner. Release gate сообщает `release_ready=false`; Rust Worker содержит in-memory supervisor и экспериментальный Unix-socket клиент существующего Broker; сквозной production dispatch и Docker E2E ещё не квалифицированы, отдельного Rust Broker runtime пока нет.

### Текущая проверка

**Rust Beads · `b22d328`:** пропуск индексации графа при конечной зависимости, устранение повторного поиска исходной задачи, регрессия add/retry/reverse link/cycle. Mini-PC, release microbenchmark на базе `94b9afc`: прежний квадратичный обход из родителя `2be68dc` против индексированного на цепочках 128/512/2048/4096 узлов — медианы 0.037604→0.012422, 0.296801→0.030277, 3.405523→0.131928, 15.434884→0.278170 ms (9 чередующихся серий ×10 отказов цикла). Новый leaf fast path: 4096 задач, 9 чередующихся серий ×1000 idempotent add, 42.095851→4.535098 µs (9.282×). Только in-memory fixture, без I/O; RSS/production throughput не измерены. Временный benchmark-код не опубликован. Интегрированная база `f8d31c6` + exact tested blob: 222 Core PASS, 11 ignored, Clippy -D warnings/diff check PASS; Worker на `94b9afc` 54 PASS, 1 replay ignored. Новых файлов/зависимостей нет; production не изменён.


**Rust workflow strict receipts · `f8d31c63`:** один recursive Serde parse для SQLite и legacy receipts, отклоняющий duplicate keys на всех уровнях (status, attempt id, review decision, escaped-key aliases). RED на `d17f498a`: конфликтующие status принимались. GREEN: 6/6 workflow tests; сохраняются byte limit, insertion order, обычные JSON types, без второго parse, новых файлов/dependencies нет. Mini-PC, локальный кандидат от `d17f498a`: 215 Core PASS / 11 ignored, 54 Worker PASS / 1 ignored, Clippy Core --all-targets -D warnings, rustfmt изменённого файла и diff check PASS; опубликованный blob идентичен. Первичный full Core run с длинным TMPDIR дал 28 fixture/path errors, повтор с обычным /tmp PASS; guards не ослаблялись. Это защита receipt reader, не native workflow mutation parity; full differential CI и E2E не подтверждены. Производительность не измерялась, production не изменён.

**Rust Documents Unicode casefold · `c1535fb9`:** переиспользован `project_name::fold` с существующей Unicode 15 таблицей для проверки защищённых имён, суффиксов при read/list и сортировки. Cached sort keys вместо повторного fold при сравнении. Mini-PC, isolated crate с точным listing helper и project_name/table: baseline 2 FAIL (доступ к casefold-защищённым именам, неверный suffix/order), candidate 2 PASS, тесты отформатированы Rustfmt. Полный путь documents_read и интеграционный CI отдельно не квалифицированы; ускорение не измерялось. Первый publish отклонён 409 из-за смены HEAD; повтор после проверки неизменного blob успешен. На `d17f498a` secret scan PASS, CI pending, parity in progress. Live capacity 6 slots, 0 running/queued; Workers v2 read_only/Dolt missing. Production не изменён.

**Rust access oracle · `36a37147`:** Full profile без writable fixture получает явный static refusal для шести файловых операций (import/move/merge preview/apply/store migrate/rollback) до аргументов и I/O, без изменения role ceiling. RED на `19248914` (project_import generic refusal), GREEN на локальном кандидате и опубликованном exact HEAD через release stdio; существующий oracle со сравнением filesystem snapshots не ослаблялся. На опубликованном коммите 210 Core PASS / 11 ignored, 52 Worker PASS / 1 ignored, release build PASS, файл main.rs 106679 bytes и blob `18a902a5` проверены. Clippy/diff/rustfmt изменённого файла PASS на кандидате; полный Core fmt на опубликованном снимке FAIL в resource_report.rs (параллельное изменение), role-denial oracle и остальные differential gates ещё открыты. Новых зависимостей/файлов нет; performance не измерялась; production не изменён.

**Rust migration staging · `7a3c0a79`:** копирование и digest verification используют один pinned staging inode; success требует совпадения имени с inode, error cleanup использует общий remove_pinned_directory и сообщает отказ очистки. RED на `e16bbfcd` с выделенным прежним staging path: удалён sentinel подменённого дерева. GREEN: отказ при подмене после success/failure, обе копии сохранены, обычный сбой убирает свой stage. Mini-PC: 8/8 migration tests, 209 Core PASS / 11 ignored, Clippy --all-targets -D warnings, rustfmt изменённого файла и diff check PASS. Опубликованный blob идентичен локальному. Без новых файлов/зависимостей; граница mkdir→pin и последующая публикация rename не образуют durable transaction, production performance не измерялась. CI/parity и Docker E2E остаются открытыми. Production не изменён.

**Rust Worker receipt parsing · `f411f655`:** lifecycle exchange validates stdout/stderr as UTF-8 JSON strings using a borrowing Serde visitor and discards their owned copies; generic BrokerClient.call retains full response. Duplicate envelope/result/error keys still rejected, parallel single-entry map optimization preserved. RED→GREEN on 3 MiB logs, malformed UTF-8, surrogate escapes, duplicate logs, invalid log type; real Unix socket generic/exchange tests. Mini-PC, integrated base `36a37147`: 54 ordinary Worker tests PASS, 1 replay ignored in ordinary run; separately 11 traces / 24 audited calls PASS via disposable Python Broker. Clippy/fmt PASS. Earlier strict-parser microbenchmark on base `d709e7ea` before merging map-entry change: 7 alternating samples ×100 unescaped 3 MiB JSON parses, median 0.348350→0.304080 ms (−12.7%, 1.146×), not E2E; no extra owned 3 MiB log strings, escaped text may need decoder scratch; RSS not measured. Published 51 988 bytes verified identical via four checked chunks; no new dependencies/files. Full CI/parity, live Docker and production lifecycle not qualified; production unchanged.

**Rust Queue · `12160496`:** исправлено накопление SQLite VM steps в кэшированных statements, включая rowid probe. RED на `76d8f18`: одинаковый запрос с 24k повторных событий ошибочно показывал 3243→6486 VM steps; после сброса счётчиков перед выполнением метрика стабильна на повторных запросах, с обычным и расширенным scan budget. На `95018a37` + патч: 7/7 queue tests, 206 Core PASS, 11 ignored, fmt/Clippy/diff check PASS. Это исправление измерений, не доказательство ускорения runtime; сохранён параллельный оптимизированный DISTINCT fallback. Новых файлов/зависимостей нет. Native Beads PR workspace permission_denied; полный CI/parity не подтверждены.

**Rust workflow attempt identity · `70468ddc`:** stored_run сверяет SQLite attempt_id с последней попыткой JSON, наряду с ID/status и лимитом payload. Legacy import использует ту же проверку и отклоняет нестроковый ненулевой ID, вместо молчаливого NULL. Regression: current accepted, stale/foreign/missing index rejected, malformed ID rejected. Mini-PC, локальный кандидат от `96e8bfb5`: 5/5 workflow_runs tests PASS, rustfmt изменённого файла, Clippy --all-targets -D warnings и diff check PASS; опубликованный blob идентичен. Без новых файлов/зависимостей; это fail-closed фундамент будущего CAS lifecycle, не порт самих мутаций. Полный differential CI, native Beads и production E2E не подтверждены; производительность не измерялась. Production не изменён.

**Rust workflow log stability · `0e6eab70`:** independent RED on `96e8bfb5`: read window accepted an appended log. Concurrent fix on `5caeb22c` uses exact bounded window and shared file-version guard; preserved it and expanded existing regression for both full-size windows after append and same-size overwrite. Mini-PC, isolated checkout: 7/7 workflow_results tests PASS, Clippy --all-targets -D warnings, fmt and diff check PASS. Published blob identical to tested file; diff-tree exactly one file, +23 test lines, no new dependencies/files. Initial publish rejected on concurrent HEAD change; retried after verifying unchanged blob. No full CI/parity or measured throughput/RSS claim; production unchanged.

**Rust Documents path budget · `b8f39360`:** исправлен unsigned underflow на допустимом 1024-character path (`saturating_sub`); validation и child listing считают Unicode code points как Python. Mini-PC, isolated crate с фактическим doc_parts/list_document_entries: baseline 2 FAIL (debug panic и потеря корректного Unicode child), candidate 2 PASS, тесты отформатированы Rustfmt. Проверены границы 1022/1023/1024/1025 и лимит 32 компонентов. Full CI/parity и performance measurement не подтверждены. На `22b6a95f`: Secret scan PASS, Rust parity in progress, CI cancelled. Live capacity 5 slots, 0 running/queued; Workers v2 read_only/Dolt missing. Production не изменён.

**Rust migration cleanup · `fdcfaa8e`:** общий remove_pinned_directory для верхнего и вложенного каталогов; повторное открытие `.` на pinned FD вместо pathname, проверка inode до рекурсии и до удаления имени, вложенный lookup с NO_XDEV. RED на `202c9a12`: при замене каталога после pin удалялся sentinel чужого дерева; GREEN сохраняет оба дерева. Mini-PC, локальный кандидат: 7/7 migration tests, 197 Core PASS / 11 ignored, Clippy --all-targets -D warnings, rustfmt изменённого файла и diff check PASS. Опубликованный blob идентичен локальному. Без новых файлов/зависимостей; fsync вложенных родителей остаётся в конце обхода. Это устранение повторного pathname-open, не атомарная гарантия для конкурентного unlink/rename и не durable journal. Full CI/parity и production E2E не подтверждены, performance не измерялась. Production не изменён.

**Rust Beads · `f5a8bf8`:** тест атомарного сохранения выполняется при лимите 4 KiB вместо почти 8 MiB записи в /tmp; реальный лимит 8 MiB и расширение escaping проверяются отдельно через io::sink, включая точную границу и +1 байт. Production ceiling не менялся. Изолированная база `d709e7e` + проверенный blob: 202 PASS, 11 ignored, 0 failed, 0 filtered; Clippy -D warnings и diff check PASS. Ранее воспроизводившийся EDQUOT больше не блокирует этот тест. Реальная производительность production не измерялась.


**Rust Documents directory listing · `788185ae`:** недопустимые UTF-8 имена больше не превращаются в lossy alias другого файла; валидное имя заимствуется из directory entry, dot entries не увеличивают счётчик. Mini-PC, isolated crate с фактическим listing helper/rustix: baseline FAIL (две одинаковые записи, 7 и 5 bytes), candidate PASS (только корректная запись 5 bytes); изменённые участки отформатированы Rustfmt. Отдельная проверка границы 5000 entries и полный CI/parity не выполнялись; пропуск invalid UTF-8 — намеренный fail-closed выбор для JSON API. CPU/RSS не измерены. На `abf3ad1f` три CI runs cancelled; live capacity 5 slots, 0 running/queued, Workers v2 read_only/Dolt missing. Production не изменён.

**Rust backup SQLite quick_check · `841e42a0`:** проверка читает первую строку по ссылке и требует ровно одну строку `ok`; убраны сбор Vec<String> и выделения под строки, ранний отказ на ошибке. Mini-PC, isolated crate с rusqlite 0.44 bundled: baseline/candidate PASS на обычной базе и двух NULL-нарушениях NOT NULL в изменённой тестовой схеме. Первый эксперимент с CHECK constraints не годится как regression: read-only quick_check возвращал ok и на прямом пути, и на /proc/self/fd, при RW connection фиксировались нарушения; это не специфическая Rust ошибка. Новый тест отформатирован Rustfmt. Полный CI/parity, transaction-safe restore и замеры CPU/RSS не подтверждены. На `96e8bfb5`: Secret scan PASS, CI/parity cancelled. Live capacity 5 slots, 0 running/queued; Workers v2 read_only/Dolt missing. Production не изменён.

**Rust workflow log snapshot · `ec0da325`:** bounded log prefix/tail теперь использует fstat до и после чтения того же FD, shared same_file_version; изменения размера/режима/identity отклоняются, evidence fallback сохранён. Размер окна заранее ограничен 2 KiB/16 KiB, один Vec вместо геометрического роста. RED на `96e8bfb5`: appended log принят; candidate regression PASS для append/truncate/chmod, стабильного пустого/малого/большого файла и точных prefix/tail. Mini-PC: 194 Rust tests PASS, 11 ignored, 7/7 workflow results tests, fmt/Clippy PASS. Опубликованный blob byte-identical; новых файлов/зависимостей нет. Это stricter fixture behavior under concurrent writes, не production workflow port; performance/RSS не измерены, full differential CI не квалифицирован.

**Rust workflow P0 · `19248914`:** независимый RED на `a6226a46` — `dev_review` принимал незавершённый `awaiting_candidate` без результата проверки. Преждевременные мутации также не связывали владельца с текущей попыткой и не выполняли реальную публикацию. Параллельный forward fix `1c814a3` восстановил fail-closed; добавлен отдельный regression test на реальном приватном writable SQLite fixture: review/local publish/complete отклонены, payload и число событий неизменны. На `96e8bfb` + этот тест: 194 Core PASS, 11 ignored, fmt/diff check PASS. Локальный вариант отката прошёл Clippy; дублирующий rollback не опубликован. 14 workflow stubs остаются блокером, а не завершённым переносом. Полный CI и native Beads owner не квалифицированы; production не изменён.

**P0 Rust workflow contract · `1c814a3e`:** независимый аудит `8c19fab7` показал, что заявленные 14/14 implementations не обеспечивают ownership/session, verified tree, approved review, confirmed publication и atomic state transition. `dev_review` присваивал verified без проверки Worker/Git, `dev_complete` закрывал submitted task (это прямо закреплено в новом тесте), `dev_publish_local` сообщал published без Git publication; SQL update не записывал workflow event. Возвращён прежний fail-closed слой, удалены ложные mutation helpers, сохранены последующие shared bounded JSON changes (`f1ec5bdc`). Mini-PC, локальный кандидат от `15f8cb1`: 3/3 workflow unit PASS, Clippy --all-targets -D warnings PASS, diff check PASS. Первая сборка на старом HEAD блокировалась обрезанным fixture.rs, parallel repair `a6226a4` сохранён. Публикация атомарная с base tree и exact HEAD lease: 717→717 файлов, только 3 ожидаемых blob changes, все hash совпадают с локальными. Это защитный откат, не функциональный порт; 14 операций остаются не квалифицированы. Полный CI, native Beads и durable Broker E2E не подтверждены. Production не изменён.

**Rust rollback receipt · `6b31110a` / `b3877f5b`:** descriptor-relative no-follow/no-cross-mount directory resolution, bounded regular-file read (единый MAX_RECEIPT 128 KiB со status), reject hard links и pinned-directory unlink после успешного rollback. RED: valid symlink receipt ранее разрешал rollback; GREEN: symlink file/directory, hardlink, oversized JSON отвергаются до мутаций, обычный rollback PASS. Mini-PC, локальный кандидат от `7641a36a`: 193 PASS / 11 ignored; fmt изменённых файлов и diff check PASS на интегрированном кандидате. Clippy `-D warnings` на `c3798569` блокируют неиспользуемые FAIL_CLOSED/fail_closed в dev_workflow.rs; не подавлялись. Оба опубликованных blob совпадают с проверенными; полная CI/parity, durable journal и race recovery остаются открытыми. Production не изменён.

**Rust Core · `a6226a4`, `f1ec5bd`:** восстановлены обрезанные импорты fixture с сохранением новых проверок стабильности файла. Общие bounded JSON writers для Beads, Host, Lab Update и Workflow import; сохранены лимиты, escape expansion, newline и error mapping; удалены неиспользуемые FAIL_CLOSED/fail_closed. Mini-PC, base `7641a36` + exact tested blobs: 193 PASS, 11 ignored, 1 filtered (oversized Beads save: EDQUOT /tmp также на исходной базе без патча), Clippy -D warnings и diff check PASS. Шесть файлов опубликованы атомарно с проверкой SHA всех blobs и expected branch HEAD. Production не изменён; throughput/RSS не измерены.


**Rust Worker ambiguous receipts · `554b0251`:** duplicate keys в IPC envelope и непосредственных result/error объектах отклоняются до интерпретации lifecycle. RED на `ac96bde3`: повторный ok приводил к ошибочному StartRefused(Admission); candidate GREEN для 5 malformed frames через Unix socket, слот сохранён, reconciliation Status без нового Start. Mini-PC isolated checkout: 48 ordinary tests PASS, 1 replay ignored в обычном прогоне; отдельно 11 traces / 24 audited calls PASS, Clippy/fmt/diff PASS, doc tests PASS после переноса TMPDIR (квота /tmp). Первичный regression run с длинным TMPDIR не поместился в Unix socket SUN_LEN; повтор с обычным путём воспроизвёл дефект. Опубликованный blob идентичен локальному, diff-tree ровно 1 файл, новых dependencies/files нет. Вложенные данные глубже result/error не используются этим lifecycle guard; production E2E и performance measurement не подтверждены. Production не изменён.

**Rust fixture read stability · `d2cb2817`:** общий open_checked_file возвращает исходный fstat вместе с FD; bounded read резервирует размер+1, проверяет длину и same_file_version после чтения. RED на `ac96bde3`: appended receipt принят; candidate отклоняет append/truncate/chmod после validation, стабильный/пустой/точный размер читаются. Mini-PC: 10/10 fixture tests PASS, fmt/Clippy PASS; полный unit run 182 PASS, 1 FAIL из-за /tmp quota, 11 ignored; отдельный повтор этого теста в /tmp PASS (TMPDIR вне /tmp штатно запрещён). Это fixture hardening, не production state or SQLite transaction change; RSS/latency не измерены. Публикация `92f3b187` обрезала начало файла из-за 32 KiB stdout limit; параллельный forward repair восстановил полный файл, на `d2cb2817` verified byte-for-byte 33 019 bytes через два фрагмента. Новых файлов/зависимостей нет; full CI/parity открыты.

**Rust Git worktree regression · `4b1cacc5`:** на восстановленном `b6b1f1b8` воспроизведён ложный отказ при non-UTF-8 Linux filenames. Независимый локальный fix обрабатывает bytes/OsStr без lossy conversion, сохраняет запрет hardlink и nested `.git`; 176 Core PASS / 11 ignored, 47 Worker PASS / 1 ignored, Clippy Core PASS. Параллельный эквивалентный fix вошёл в PR раньше, опубликован только отдельный regression test. На точном опубликованном `4b1cacc5` targeted test PASS, файл 138039 bytes; на промежуточном `83467e6b` + патч 182 PASS, 1 FAIL (EDQUOT в oversized Beads fixture), 11 ignored; target и Clippy PASS. На опубликованном снимке появились два dead-code warnings dev_workflow.rs, full CI ещё не квалифицирован. Также независимо восстановлен локальный dev_tasks.rs после обрезания 32 KiB, ASCII test PASS; parallel restoration `1ecfb608` сохранена вместо дубликата. Ошибочное неполное дерево `07c3428d` восстановлено другими участниками `0518e3c0`, 717 blobs. Production не изменён; throughput не измерен.

**Rust backup source hardlinks · `e28aea53`:** `open_regular` отклоняет не принадлежащий текущему UID и multi-link source до открытия соответствующего destination; обычный copy не изменён. Mini-PC, isolated crate с точными `open_regular`/`copy_tree`: baseline 2 PASS/1 FAIL (hardlink accepted), candidate 3/3 PASS; regression проверяет неизменность существующего destination и external source, затем positive copy. Rustfmt изменённого участка PASS. Проверка чужого UID добавлена, отдельно с другим UID не тестировалась. Full CI/parity, transactional backup/restore и race-hardening остаются открытыми; performance не измерялась. На `ac96bde3` Secret scan PASS, CI/parity pending. Live capacity 5 slots, 0 running/queued; Workers v2 read_only/Dolt missing. Production не изменён.

**Rust Worker recovery barrier · `b205b4d3`:** отдельный `Supervisor::recovering` закрывает admission до `finish_recovery`; stop во время восстановления не сообщает clean drain даже при нулевом числе известных попыток и позволяет учесть уже выданные attempts без новых Start. Две regression checks; mini-PC, кандидат от `0518e3c0`: 49 Rust tests PASS, 1 Broker replay ignored, fmt/Clippy --all-targets PASS, опубликованный blob идентичен. Без новых файлов/dependencies; caller всё ещё обязан перечислить authoritative journal, durable orchestration не реализован. Отдельно проверено восстановление дерева PR `0518e3c0` после массового удаления в `07c3428d`: diff с родителем ошибочного коммита содержит только `src/mcp_lab/run_store.py` и `tests/test_orchestrator.py` (58 insertions, 8 deletions). Не использовать create_tree без base_tree_sha, проверять полный diff и fast-forward lease перед публикацией. Production не изменён; полный CI и E2E не подтверждены.

**Rust migration rollback · `622feb1f`:** проверка всех recorded stores до первого rename и создания retired directory. RED на изменённом OpenSpec после валидного Beads; GREEN сохраняет обе исходные копии, quarantine и receipt, затем успешно откатывает после восстановления ожидаемого digest. Mini-PC, локальный кандидат от `bbc6afc4`: 175 PASS / 11 ignored, Clippy и diff check PASS; после интеграции с `0357d548`: 182 PASS / 11 ignored, опубликованный blob идентичен проверенному. Ранний build блокировали квота /tmp и чужая синтаксическая ошибка dev_tasks.rs; повторная сборка на свежей базе успешна. Это preflight, а не durable journal/atomic rollback при crash или конкурентном rename; production E2E и CI не подтверждены. Без новых зависимостей/файлов. Production не изменён.

**Rust Git status · `af5a39f8`:** потоковый parser требует завершающий NUL для непустого porcelain `-z` и не принимает внутреннюю пустую запись за конец списка. RED на `0518e3c0`, затем 4/4 targeted PASS; полный локальный Core на `0518e3c0` + этот патч: 175 PASS, 11 ignored, fmt/Clippy/diff check PASS. Новых файлов и зависимостей нет; full CI актуального HEAD не подтверждён. PR Beads workspace остаётся permission_denied; production не изменён.

**Rust native process capture · `f95fef49`:** shared stdout/stderr byte budget теперь ограничивает геометрическое резервирование Vec; при необходимости возвращается свободная ёмкость соседнего потока, без потери данных. RED на `bbc6afc4`: 131 072 bytes capacity при лимите 100 003 bytes. Candidate PASS на трёх реальных subprocess captures (stdout, stderr, mixed) и regression reclaim; при точном заполнении observed combined capacity ≤100 003 bytes (−23,7% vs baseline single stream). Mini-PC: 176 Rust tests PASS, 11 ignored, fmt/Clippy PASS; после параллельной правки wall-clock assertion повторно 11/11 targeted PASS, опубликованный blob идентичен. Это Vec capacity, не RSS, allocator overhead и latency не измерены. Production timeout и output length limit не изменены; новых файлов/зависимостей нет. Full CI/parity остаются открытыми.

**Rust Host transport · `14c0134`:** общий дедлайн подключения, отправки и чтения Unix-socket; неблокирующее подключение, отказ при заполненном backlog, явная обработка ошибок чтения, без автоматического повторения операций. Регрессии: медленная выдача ответа и истёкший бюджет при готовом сокете. Mini-PC, изолированный checkout `bbc6afc` с патчем: 176 PASS, 11 ignored, Clippy и diff check PASS. Первый прогон заблокирован повреждённым промежуточным dev_tasks.rs; актуальная ветка уже восстановлена. Рабочий host gateway не изменён и не использовался для тестов; production parity/RSS не квалифицированы.


**Queue ledger parity · `0518e3c0`:** Python baseline использует тот же bounded reverse scan (1024) + indexed distinct run IDs, что Rust queue ledger. Dense history regression RED→GREEN; 2/2 recent-run tests PASS, SQLite 3.54.1. VM steps: 24k duplicates 72 029→3 246; 120k 360 029→3 246 (−99,1%). Результаты и fallback order совпадают, новых индексов/зависимостей нет. Ранее падающий candidate cursor budget test на `75545646` PASS после параллельного `NOT INDEXED` fix. Публикация `07c3428d` ошибочно создала неполное Git tree; немедленный forward repair `0518e3c0` восстановил все файлы. Проверка diff от `599822f0` до `0518e3c0`: ровно 2 ожидаемых файла, оба blob совпадают с проверенными; force-push не использовался. Full CI/parity не подтверждены; production не изменён.

**Rust owner-update · `1c431339`:** общий Tokio deadline охватывает connect/write/read; удалён `into_split`, request buffer освобождается после write. Лимиты и caller-safe ошибки сохранены. Mini-PC, isolated crate с точным helper: 1 async test/5 scenarios PASS (success, refusal, incomplete frame, invalid ok, response timeout), rustfmt изменённого участка PASS. Нет замера latency/RSS, полного CI/parity или production update E2E; production не изменён. Live capacity 5 slots, 0 running/queued; Workers v2 read_only/Dolt missing. На `0518e3c0` CI/parity pending, secret scan in progress; интеграционный PR draft.

**Rust Worker recovery capacity · `715b26f9`:** восстановление уже выданных попыток допускает active > текущего slot_limit без нового Start; новый admission заблокирован при active >= limit, duplicate/shutdown guards и journal commit сохранены. Caller должен восстановить все issued attempts из authoritative journal до новых admission. Mini-PC, isolated archive: baseline regression FAIL (`SlotsFull`), candidate 47 Rust tests PASS, отдельно 11 traces / 24 audited calls PASS, rustfmt и Clippy --all-targets PASS. Три файла опубликованы атомарно; без новых dependencies/files. Durable journal orchestration, Docker E2E и performance measurement не подтверждены. Production не изменён.

**CI Secret Scan · `2ea2a2c6`:** восстановлен ранее удалённый обязательный workflow Gitleaks 8.30.1 с pinned archive SHA-256, full Git history и двумя режимами проверки (git history + working tree), PR/main/weekly. На CI `1c7f5676` shared check явно сообщил `SKIP gitleaks (precondition not met)` — удаление workflow не было безопасной дедупликацией. Восстановленный файл byte-identical к предыдущей версии; запуск нового workflow ещё не подтверждён, локальный gitleaks отсутствует в PATH. Независимый audit queue: TTL HEAD cache воспроизвёл отказ 2/2 views; после удаления cache новый regression PASS. На SQLite 3.54.1 global recent query превышал 16k VM budget до параллельного `ad30094`, после него 10/10 queue tests PASS на `998720e`. Альтернативный workspace-only SQL тоже прошёл 10/10, но не опубликован во избежание дублирования. Production не изменён.

**SQLite candidate watermark · `ec29be74`:** независимый RED на `adf661d1` воспроизвёл прежний VM-budget failure (SQLite 3.54.1 выбирал SCAN workflow_events_run). Эквивалентный `NOT INDEXED` уже опубликован параллельным участником, дублирующий patch не нужен. Mini-PC, 8 192+ foreign events: watermark 4 в обоих вариантах; приблизительно 52 100 → 2 300 VM steps (−95,6%), медиана 7 × 100 запросов 189,61 → 13,80 мкс (13,74×), range scan по INTEGER PRIMARY KEY. Это microbenchmark одного SQL watermark, не E2E. В расширенном тесте `ec29be74` оба режима (без/с ANALYZE) проходят неизменный бюджет 16 000 VM instructions, всего 5 targeted queue tests PASS на локальном кандидате. Измерение выполнено отдельно: после многократных benchmark-вызовов progress callback в той же connection сработал раньше из-за накопленного VM work, поэтому квалификация использует fresh connections. Полный CI и Rust-only runtime не квалифицированы; production не изменён.

**Rust Documents · `75545646`:** после bounded read того же FD сверяются размер и shared `same_file_version` (inode/dev/size/mtime/ctime/owner/mode/nlink); I/O error отделён от превышения лимита. На mini-PC, isolated crate с rustix и точным helper: baseline FAIL (изменённый файл принят), candidate PASS (стабильный файл, append и truncate после initial fstat); rustfmt изменённого участка PASS. Full Core/CI/parity и performance measurement не подтверждены. CI run 49979967718 на `9e62d8c1` остановился на rustfmt test_profiles.rs; форматирование без изменения логики исправлено `998720ed`. Live status 5 slots, 0 running/queued, Workers v2 read_only/Dolt missing. Production не изменён.

**Rust Worker recovery API · `3abbd36c`:** `Supervisor::recover_check` восстанавливает ранее выданную попытку с original key/known worker ID и cancellation intent; первый запрос Status, без повторного Start. Общий constructor с reserve_check, проверка capacity/shutdown, stale ticket rejection, journal commit retry. Mini-PC, isolated archive: 46 Rust tests PASS, отдельно 11 traces / 24 audited calls PASS, rustfmt и Clippy --all-targets PASS. Два файла опубликованы атомарно; без новых dependencies/files. Требуется интеграция durable journal, exclusive attempt ownership, restart orchestration и production Docker E2E; runtime performance не измерялась. Production не изменён.

**Rust Codebase Memory Git snapshot · `ab8c4380`:** SHA-256 и preview теперь используют тот же stripped stdout, что Python `_run`, включая Python whitespace; dirty status больше не расходится из-за внешних пробелов и LF. На mini-PC, isolated crate с фактическим `native_process.rs` и реальным Git: baseline FAIL на preview, candidate PASS включая clean/dirty и digest, rustfmt изменённого участка PASS. Первая сборка упёрлась в квоту `/tmp`, повтор в disposable каталоге ~/.cache успешен и очищен. Это конкретное расхождение, не устранение всех 13 предыдущих differential failures; full CI/parity не подтверждены. Производительность не измерялась. Live capacity 5 slots, 0 running/queued; Workers v2 read_only/Dolt missing. Production не изменён.

**Queue cursor regression · `db74d7da`:** независимый RED на `a0df5ac9` воспроизвёл принятие старого курсора после внешнего Git commit в обоих views (`candidates`, `unfinished`). Параллельный fix `029c710b` устранил TTL cache; расширен существующий regression `9a512b2f` на оба views, свежий HEAD и stale_base. На локальном кандидате от `dfe0a55d`: 4/4 targeted Python tests PASS, diff check PASS; проверенный blob совпадает с опубликованным. Отдельный SQL VM-step budget test на более раннем кандидате остался FAIL (SQLite interrupted), лимит не ослаблялся. /tmp quota потребовала TMPDIR в собственном checkout для Python unit tests. Полный differential CI и Rust-only E2E не подтверждены.

**Rust Beads fixture · `bb83918`:** сохранение JSON потоково через ограниченный writer и 64 KiB BufWriter вместо полного сериализованного Vec (лимит 8 MiB с учётом escaping), с прежней атомарной публикацией и очисткой временного файла. Убрано клонирование новой задачи и повторные подсчёты длины текста. Регрессия: oversized save сохраняет предыдущий файл и не оставляет временных файлов. Mini-PC: 168 PASS, 10 ignored, Clippy и diff check PASS. Сравнение буферов 8 MiB/64 KiB не является измерением RSS или production throughput; native Beads не заменён.


**Rust Worker bounded frame allocation · `0605ccbf`:** общий append_frame_payload для request/response, ограничение Vec capacity в пределах 4 MiB с резервом newline; тест нерегулярных чанков и реальная Unix socket pair проверка границы. Изолированный rustc probe старого роста Vec на mini-PC: payload 4 194 303 bytes, capacity 6 242 304 bytes; новый тест подтверждает capacity ≤4 194 304 bytes (снижение потолка ~32,8% в данном сценарии, не RSS всего процесса). 43 Rust tests PASS, отдельно 11 traces / 24 audited calls PASS, rustfmt и Clippy --all-targets PASS. Без новых зависимостей/файлов. Production E2E и полный CI отдельно; production не изменён.

**Release discovery · `2653595d` / `b8e87a90` / `e6058d4c` / `1e7dd9cd`:** исправлен release workflow и три инструкции (AGENTS, CONTRIBUTING, reference), чтобы пакетные relative imports работали и вне основного CI. Mini-PC, отдельные процессы Python на `06622bdc` с исходниками checkout: discovery без `-t .` — 1268 cases/6 import errors, с `-t .` — 1464 cases/0 import errors. Это загрузка тестов, не их выполнение. Все четыре опубликованных blob совпали с локальными, diff check PASS. Попытка атомарной публикации отклонена при параллельном обновлении HEAD; отдельные CAS-коммиты вошли в тот же PR. CI parity требует исправлений access, Git worktree, project import; HEAD cursor cache уже устранён `029c710b` параллельным изменением. Production не изменён.

**Queue freshness · `029c710b` / `9a512b2f`:** удалён пятисекундный Python HEAD cache, который принимал cursor после смены Git HEAD и сохранял устаревшие stale_base. Python остаётся независимым oracle для Rust. Regression на реальном Git и SQLite: RED на `06622bdc` → GREEN, ещё три scoped queue tests PASS. Отдельный test_candidate_cursor_survives_old_scoped_activity... падает на SQLite VM-step budget и до, и после патча; не ослаблялся. CI `1c7f5676` также выявил ошибки access oracle, Git status, project import; шесть ImportError discovery уже исправлены параллельным изменением scripts/ci/run-checks.sh. Полный differential CI новой ветки не квалифицирован. Без новых файлов/зависимостей; production не изменён.

**Rust Beads fixture · `2be68dc7`:** индекс заимствованных ID и HashSet для проверки циклов зависимостей вместо повторного линейного поиска; ленивый поиск задач без промежуточного массива совпадений и клонирования ID. Регрессия на цепочке 4096 задач, отказ цикла без мутаций и положительный контроль. Mini-PC, изолированный checkout: 164 PASS, 10 ignored, Clippy и diff check PASS. Асимптотика обхода O(N+E) в среднем, production CPU/RSS и native Beads owner не квалифицированы этим изменением.


**Rust Worker borrowed request · `3ea1873a`:** `TicketRequest` сериализует существующие nested fields по ссылке через Serde SerializeMap, не клонируя Value tree ради operation/lookup; reserved identity guard, 4 MiB framing и shared I/O budget сохранены. Serde уже в Cargo.lock, добавлена прямая зависимость без новых packages. Mini-PC, isolated archive: 41 Rust tests PASS, отдельно 11 traces / 24 audited calls PASS, rustfmt и Clippy --all-targets PASS. Три файла опубликованы атомарно с проверкой HEAD; новый regression test с 3 MiB nested payload. Выигрыш CPU/RAM не измерялся; production E2E и CI остаются отдельными gates. Production не изменён.

**CI discovery · `06622bdc`:** в общем `scripts/ci/run-checks.sh` оба запуска unittest discovery используют `-t .`, сохраняя package-relative imports. CI `1c7f5676` (run 49977240939) завершился 6 import errors, 1266 tests, 19 checks PASS/1 FAIL/1 skipped. На mini-PC isolated Python fixture: baseline ImportError, candidate PASS; `bash -n` PASS. Полная suite не запускалась локально. Rust parity run 49977240807: 13 failures (access 5, Git worktree 5, queue 1, project catalog 1, workflow contract 1); native Beads owner skipped. Не ослаблять oracle, отдельно проверить SDK error envelope, fixture permissions и реальные side effects. Live status 6 slots, 0 running/queued; Workers v2 read_only/Dolt missing. Production не изменён.

**Локальная квалификация точного Rust HEAD `19ece8f5` · mini-PC:** Core — 163 tests PASS / 10 ignored; Worker — 40 PASS / 1 ignored. Для обоих crates `cargo fmt --all -- --check` и `cargo clippy --locked --offline --all-targets -- -D warnings` PASS; Core release build PASS. Дополнительно `check_live_observer.py` — 5/5 PASS; `check_broker.py` — 11 traces / 24 audited calls PASS через приватный Rust replay socket, без Docker и live Broker. Это локальная проверка экспериментального дерева, не production E2E. На этом exact HEAD GitHub Rust Core parity — IN PROGRESS, CI — PENDING; production не менялся.

**Rust Worker peer credentials · `dccda214`:** Linux SO_PEERCRED до первого write поверх owner-private socket/inode guard; UID peer совпадает с effective UID Worker, `untrusted_peer` не definitive start refusal. 40 Worker tests PASS (1 ignored) на опубликованном коммите, Clippy/fmt/diff PASS на кандидате. После исправления обрезания транспорта проверены полный размер 38940 bytes и Git blob `85731c30`. Без новых зависимостей или публичных параметров. Same-UID процесс эта проверка не отличает; production E2E и полный CI открыты. Независимая квалификация `6f3fc193`: Core 155 PASS / 9 ignored, Worker 35 PASS / 1 ignored, Clippy обоих PASS. PR workspaces read_only/permission_denied, 8 slots, 0 running/queued. Production не изменён.

**Rust Worker IPC · `2bb6d3c3`:** сериализованный запрос освобождается сразу после записи, буфер ответа — после десериализации. До 4 MiB request buffer раньше освобождается на один вызов (верхняя граница, не замер RSS). Регрессия с 3 MiB payload в обе стороны через Unix socket, Worker 39 PASS/1 ignored (Broker replay), fmt и Clippy --all-targets -D warnings PASS на локальном кандидате от `459c7d8`; опубликованный broker.rs blob идентичен проверенному. В прежнем CI отказ `cargo fmt` в dev_workflow.rs, на следующей локальной базе форматирование Core прошло. Интеграционный CI и production E2E не квалифицированы. Worker slots не означают запущенных агентов. Production не изменён.

**Rust Codebase Memory · `330e2d78`:** проверка бинарника теперь использует shared streaming SHA-256 (64 KiB), размер 1..512 MiB проверяется до чтения, actual bytes bounded; final symlink/nonregular и изменение metadata во время чтения отклоняются. Mini-PC, isolated crate: unit PASS (regular/empty/oversized sparse file/symlink/directory), release build и rustfmt изменённых участков PASS. Изолированные процессы на файле 64 MiB: SHA-256 identical, Linux VmHWM 67 572→2 444 KiB (−96,4% peak RSS). Первоначальный замер `/usr/bin/time` недоступен, использован `/proc/self/status`. Не production RSS/throughput; full CI/parity не подтверждены. CI `b420d034` остановился на rustfmt `dev_workflow.rs`, parallel fix проверен локально без дублирующего commit. Live capacity 7 slots, 0 running/queued; Workers v2 read_only/Dolt missing. Production не изменён.

**Rust Worker endpoint hardening · `5a3dfdaa`:** проверка типа, UID, режима 0600, числа ссылок Unix-сокета, привязка имени к открытому directory FD, повторная проверка inode/device после connect. Небезопасный endpoint отклоняется до отправки запроса. Использованы дополнительные features существующего rustix, новых crates нет. Mini-PC, isolated archive: 38 Rust tests PASS, 11 Broker traces / 24 audited calls PASS, rustfmt и Clippy --all-targets PASS. Три файла опубликованы атомарно; полный CI, аутентификация peer process, Docker E2E и benchmark не подтверждены. Production не изменён.

**Rust capacity · `1a4eac10`:** быстрый путь точной CPU-арифметики расширен на смешанные десятичные масштабы: checked u128 alignment и вычитание вместо поразрядного цикла; при переполнении сохраняется точный fallback. Без новых зависимостей. На mini-PC, кандидат от `a40f076b`: 155 Rust unit tests PASS, 9 ignored, fmt/Clippy PASS; 25 920 смешанных комбинаций проверены против прежнего digit oracle. Опубликованный blob совпал с проверенным. Изолированный rustc -O microbenchmark одинаковых 2,56 млн сравнений, медиана 7 прогонов: 54,34 → 22,15 мс (−59,2% времени, 2,45×). Это исключительно синтетическая арифметика, не throughput MCP Lab. Full parity, Broker/Docker E2E и production cutover остаются открытыми.

**Rust Worker protocol parity · `76536822`:** удалён отдельный test receipt parser; 11 трасс реального disposable Python BrokerService воспроизводятся через приватный Unix-сокет и фактический Rust BrokerClient, проверяются request operation/lookup и lifecycle. Противоречивые success/error envelopes отклоняются, malformed admission не освобождает слот. Mini-PC, isolated archive: 37 обычных Rust tests PASS, отдельно 11 трасс / 24 audited calls PASS, rustfmt и Clippy --all-targets PASS. Три файла опубликованы атомарно после проверки HEAD и сохранения параллельных изменений; новые зависимости отсутствуют. Docker launcher mocked, production E2E, peer authentication и замеры производительности не завершены.

**Rust workflow results · `32073f98`:** проверка формы capability (32 lowercase hex + dot + 64 lowercase hex) заменена на линейный байтовый автомат с постоянным состоянием и ранним отказом для строк <97 байт. Проверка известных токенов сохранена; 840 комбинаций границ/разделителей/префиксов сопоставлены с прежним regex, дополнительно проверены вложенные JSON и known-token. На mini-PC: 6/6 targeted tests и Clippy --all-targets -D warnings PASS, опубликованный blob совпадает с локальным. Нет новых файлов/зависимостей; ускорение всей системы не измерено. Параллельный CPU-capacity патч `6efeb73` уже реализовал аналогичную независимую оптимизацию; дублирующий локальный патч не опубликован.

**Rust workflow receipt · `9fcf8902`:** устранена запись недоступных после импорта SQLite payload: legacy JSON меньше 1 MiB может увеличиться при нормализации чисел (1e1 → 10.0). Сериализация вынесена до SQLite writer transaction, проверяется итоговый размер. Regression RED→GREEN на реальном SQLite: ни run, ни event не записываются при отказе; read-only и повторный импорт нормальной записи сохранены. Mini-PC, кандидат от `a40f076b`: 155 Rust unit PASS, 9 ignored, fmt/Clippy PASS. Опубликованный blob совпал с проверенным. Новых файлов/зависимостей нет; время удержания writer lock сокращено структурно, не измерено. Полный интеграционный CI и production workflow lifecycle остаются открытыми.

**Rust backup · `8849c6ad`:** исключение `backups` теперь применяется только к корню копируемого дерева; вложенные одноимённые каталоги больше не теряются незаметно. Hash reader использует общий `lower_hex`, без 32 промежуточных форматированных строк на SHA-256. На mini-PC, isolated crate с исходными filesystem calls: baseline 1 PASS/1 FAIL (nested backup missing), candidate 2/2 PASS; rustfmt полного `lab.rs` PASS. Full CI/parity, performance measurement и transactional restore/recovery остаются открытыми. Workspace Workers v2 всё ещё read_only (Dolt missing); на live status 8 slots, 0 running/queued. Production не изменён.

**Rust capacity · `6efeb73b`:** для одинаковых десятичных масштабов и нулевых слагаемых сравнение CPU-бюджетов использует checked_sub вместо поразрядного вычитания; fallback сохраняет точную арифметику для разных масштабов. 5 120 сравнений с прежним алгоритмом, включая u128::MAX и крайние экспоненты, PASS. Локально на кандидате от `e6c375f3`: 150 Rust unit PASS, 9 ignored, fmt/Clippy PASS. Изолированный rustc -O microbenchmark: 1 024 000 целочисленных сравнений на прогон, 7 чередующихся пар, медиана 18,372 → 1,695 мс (10,84×). Не является E2E throughput; последующие изменения других участников и интеграционный CI отдельно квалифицируются. Без новых зависимостей/файлов. Production не изменён.

**Broker/Worker retention:** устранено преждевременное удаление Worker в состоянии `cancelled` без финального exit code; предварительное чтение результата не помечает его полученным. Состояние и результат снимаются под одним lock. Regression RED→GREEN; 127/127 Broker tests, 28/28 Rust Worker tests, fmt/clippy PASS, 11 disposable Broker traces / 24 audited calls PASS, включая retention pressure. Локальный кандидат `c00fa142`; полный CI и production E2E не квалифицированы. Новых файлов и зависимостей нет.

**Rust Core UTF-8 · `a6852981`:** единая проверка `String::from_utf8` вместо двойной валидации корректных данных; повторно используется owned buffer, lossy fallback сохраняет стандартную семантику. На mini-PC, isolated rustc -O: 65 792 одно-/двухбайтовых комбинации и дополнительные Unicode/invalid cases PASS, rustfmt изменённого участка PASS. Медиана 7 серий по 128 вызовов (подготовка буфера исключена): ASCII 1 MiB 38,521→19,371 мкс (−49,7%), Unicode ~1 MiB 514,083→260,602 мкс (−49,3%), invalid 1 MiB 305,560→309,066 мкс (+1,1%). Это microbenchmark декодирования, не production throughput; full CI/parity не подтверждены. Workspace Workers v2 `8ab5de5a` также read_only, Dolt missing; 8 slots, 0 running/queued на момент проверки. Production не изменён.

**Rust Worker bounded connect · `24b5d0ca`:** неблокирующий Unix connect через rustix (уже используется в Core), общий elapsed budget для connect/write/read; заполненный accept backlog возвращает transport timeout, не definitive start refusal. `Cargo.toml`, `Cargo.lock` и transport опубликованы атомарно с проверкой HEAD. Mini-PC, isolated crate: 20/20 unit tests PASS, rustfmt PASS, Clippy `--lib -- -D warnings` PASS. Новый direct dependency для Worker: rustix 1.1.6 (event/net). Полный CI/parity, реальный Docker E2E, аутентификация endpoint/peer и измерения CPU/RAM остаются незавершёнными. Production не изменён.

**Независимая квалификация Worker на `a40f076b`:** чистый detached checkout на mini-PC, Rust 1.99.1: `cargo test --locked -j 2` — 35 PASS (20 unit + 9 check + 6 lifecycle), 0 FAIL, 1 trace ignored штатно; `cargo fmt --all -- --check` и `cargo clippy --locked --all-targets -j 2 -- -D warnings` — PASS. Отдельно `check_broker.py -v` под pinned Rust через `rustup run 1.99.1` — PASS, 11 traces / 24 audited calls. Первый запуск `uv run` не нашёл cargo в PATH; повтор с явной toolchain завершён успешно. Полный Docker lifecycle, durable journal/restart и production CPU/RAM не проверялись. Результат относится только к указанному снимку, не к последующим коммитам.

**Rust SQLite sidecars · `790ab676`:** вместо полного обхода каталога три точечных no-follow lookup WAL/SHM/journal через существующий `Directory::lexists`; регрессия для dangling symlink, каталога на месте journal и посторонних имён. На изолированном кандидате `0071ec98` + патч: 144 Rust unit PASS, 9 ignored, fmt/Clippy `-D warnings`/diff check PASS; опубликованный blob совпал с проверенным. Изолированный Python/Linux syscall-level microbenchmark (5 серий × 250 вызовов, отсутствующие sidecars, mini-PC): 0 entries scan 1.31 / lookup 1.86 μs, 100 — 13.51 / 1.83 μs, 2000 — 273.21 / 1.84 μs. Это оценка двух способов файлового поиска, не Rust MCP throughput. На `2608ae80` отдельно Worker 33 tests PASS, 1 ignored, Clippy PASS; независимый slow-response тест на прежнем коде воспроизвёл превышение лимита 180 ms, параллельный эквивалентный deadline fix сохранён вместо дублирования. Bounded connect, production E2E и CI всего интеграционного HEAD остаются открытыми.

**Rust Codebase Memory · `34008fff`:** `git_snapshot` теперь проверяет returncode обеих Git-команд; повреждённый индекс не считается успешным clean snapshot. Регрессия с реальным Git и исходным `native_process.rs` в изолированном crate на mini-PC: baseline FAIL, candidate PASS. Удалено клонирование буфера документа до 256 KiB и дублирующий HEX encoder; rustfmt изменённых функций PASS. Полная компиляция/CI и performance benchmark не подтверждены. Production не изменён.

**Rust Worker protocol · `39c5ecde`:** успешный envelope без object result отклоняется; `cancelled=false` допускается только для terminal states текущего Python Broker; проверка canonical worker ID не выделяет повторную строку. На mini-PC, isolated crate с точными исходниками кандидата: 17/17 unit tests PASS, Clippy `--lib -- -D warnings` PASS, broker.rs отформатирован rustfmt. В этот прогон входят и тесты общего I/O deadline из параллельного изменения. Integration tests, общий CI/parity, bounded connect и production E2E ещё не подтверждены; производительность не измерялась. Production не изменён.

**Rust Worker Broker I/O:** один общий elapsed budget для частичных write/read вместо сбрасываемых socket timeouts; успешный JSON result извлекается из envelope без deep clone. Добавлены проверки trickle-response и истёкшего бюджета на готовом сокете. Connect пока отдельный blocking шаг; request serialization и production Broker/Worker E2E остаются отдельными задачами. Изменения опубликованы для проверки CI; локальная компиляция и benchmark не подтверждены.

**Rust backup · `6cbfa3ab`:** `copy_tree` отклоняет не-UTF-8 имена вместо lossy-конвертации, исключая подмену соседним файлом с U+FFFD и аллокацию имени. Regression test с двумя конфликтующими Linux filenames: на исходном коде FAIL, на исправленном PASS в изолированном Rust crate (mini-PC, реальные rustix filesystem calls); `rustfmt --check` полного `lab.rs` PASS. Полный CI/parity не подтверждён; транзакционность backup/restore и crash recovery остаются отдельными P0. В проверенном live status доступны 8 worker slots, 0 running/queued; PR281 Integration, worker hub и Workers_20261217 по-прежнему не имеют writable Beads/OpenSpec. Production не изменён.

**Rust Beads fixture · `f5595ec7`:** запрещены переходы в `in_progress` без claim и выход из назначенного `in_progress` в обход handoff; writable guard до создания lock; исключены полное клонирование задач при CAS и сохранение при idempotent no-op create/update/dependency. Mini-PC, isolated checkout: 145 tests passed, 9 ignored, Clippy/fmt/diff check PASS. Это fixture hardening, не native owner/lease qualification; performance gain not benchmarked.


**Rust workflow stub cleanup:** 14 незавершённых обработчиков больше не материализуют повторный JSON с токенами и patch contents; строковая валидация заимствует исходные данные, проверка массивов не копирует элементы. Fail-closed ошибки и все 14 блокеров release gate сохранены. На точном кандидате поверх `d2ce4ce6`: 143 Rust unit PASS, 9 ignored, fmt и Clippy --all-targets -D warnings PASS; отдельно проверен статический список блокеров. Новые непересекающиеся изменения после локальной проверки не входят в этот прогон; итоговый CI обязателен. Полноценный workflow lifecycle ещё не портирован, production не изменён. Worker slots не равнозначны запущенным агентам.

**Rust native process I/O · `38116d9d`:** ожидание завершения лидера через Linux pidfd в существующем poll loop, вместо пробуждений каждые 20 мс при простое. Таймаут, общий лимит stdout/stderr и остановка process group сохранены; при недоступном pidfd остаётся bounded polling. Без новых зависимостей/файлов. На mini-PC: 9/9 targeted Rust tests, cargo fmt и Clippy --all-targets -D warnings PASS; опубликованный blob идентичен проверенному. Полный CI и измерение CPU/latency на актуальном HEAD не подтверждены. Сборка потребовала отдельного TMPDIR из-за квоты /tmp; production не изменён.

- **SQLite ABI regression:** CI на `0acb6d12` завершился 38 отказами в differential suite: Python создал schema v12, Rust принимал v10 (позже v11), а `lab_status` отдельно сообщал v10. Rust переводится на единую точную константу v12 для fixture/observer/backup/status; Python oracle использует реальную baseline schema и проверяет отказ на предыдущей/будущей версии. Проверка нового HEAD ещё не завершена. Рабочий v10 registry не мигрируется и production не переключается.

**Rust scoped queue · `df10b87f`:** удалена жёсткая привязка `EXISTS verified` к общему индексу `workflow_events_run`; SQLite выбирает частичный `workflow_events_verified_run` при наличии и использует общий индекс на v10. Изолированный SQLite 3.46.1, 400 runs × 200 events: результат watermark одинаков; v12 — 305 083 → 4 844 VM steps (−98,4%), медиана 40 запросов 8,31 → 0,08 мс; v10 — одинаковые VM steps. Это SQL microbenchmark, не production throughput. Добавлен Rust regression test для обоих вариантов индекса; `rustfmt --check` на mini-PC PASS, компиляция и CI ещё не подтверждены. Совместимость реестра v12 остаётся отдельным release gate.

**Кодовый HEAD перед этим обновлением roadmap:** `bfe04c8fb21fd6d396f1decb1fce8b8e714c659a4fe68b5e448f38242a153709` (PR #281, 276 commits, 228 files). После SQLite schema v11→v12 добавлены partial index `(run_id, sequence) WHERE status='verified'` и проверка query plan после `ANALYZE`; `bfe04c8` убирает промежуточный массив при выборе страницы Beads. Commit `60456652` добавляет единый `Fixture::require_writable()` до файловых/Git side effects и regression snapshot oracle для шести mutating handlers. Это Python baseline optimization, не Rust parity и не production cutover. Текущий коммит обновления roadmap станет следующим HEAD.

В PR #281 реализованы следующие hardening-изменения:
- `project_import`: каноническая проверка пути через закреплённые directory FD, no-follow parent traversal, приватный staging-каталог, advisory lock, очистка зависшего staging, rollback при ошибке регистрации и публикация через no-replace rename.
- `project_move`: descriptor-relative source/destination, `RENAME_NOREPLACE` для переноса и rollback, проверки вложенных/пересекающихся workspaces и linked worktrees под SQLite writer transaction; rollback errors surfaced вместо молчаливого игнорирования.
- `workspace_repair`: проверка target через тот же ограниченный catalog resolver.
- `git_worktree`: устранён `Box::leak` в fallback статусов; используются статические строки.
- Beads search: пропущенные pagination rows проходят ту же валидацию без проекции полей, preview и SHA-256; добавлен regression test.
- Rust Worker cancellation: cancellation state остаётся предварительным до подтверждения успешного cancel; при ошибке выполняется повторная проверка Status, добавлены тесты rollback/confirmation.
- Rust Worker polling (`5c2897a4`): identity допуска переиспользуется для ticket, монотонная sequence не допускает stale reply/overflow; одна Arc-аллокация на round trip исключена. На mini-PC: 19/19 Rust tests, fmt/clippy PASS, 10 disposable Broker traces / 19 audited calls PASS. Production throughput/CPU/RSS не измерены; E2E Broker/Docker остаётся открытым. PR #309 закрыт без merge после ревизии некорректного cache key; ветка сохранена.
- Beads/OpenSpec migration: bounded no-follow tree copy/digest и закреплённые directory operations.
- `project_git_merge_apply`: CAS через `update-ref` с нулевым old OID, обнаружение точного результата после crash, атомарное сохранение plan receipt через temp+fsync+rename; тесты на stale preview, collision, recovery и повторный apply.
- Fixture write capability: `Fixture::require_writable()` — единый guard, используемый `Fixture::write()` и вызываемый до первых побочных эффектов в `project_import/move`, `project_git_merge_preview/apply` и `workspace_store_migrate/rollback`.
- `merge-tree` parser сохраняет все conflict paths, включая newline в именах; добавлены проверки некорректного и неполного вывода.
- Release gate динамически перечисляет fail-closed `dev_workflow` handlers; текущий список — 14 функций.
- Добавлен независимый MCP integration oracle для traversal/symlink import, nested workspace, linked worktree и failure-injection rollback move с положительными контролями.

**Проверки:**
- Последний полностью завершённый Rust build/test gate: HEAD `793365f4` — 128 Rust tests PASS, Clippy PASS, release build PASS, Worker lifecycle PASS. Это более ранний кодовый HEAD, не текущая версия.
- На HEAD `2c180f2b` Rust tests/Clippy/release build, Worker lifecycle и bwrap/Beads fixture preparation завершились успешно; differential suite была отменена последующим push, benchmark evidence не создан.
- На HEAD `184ff45f` parity упал только на `cargo fmt --check`; native.rs formatting fix вошёл в `f52e46b`, merge-plan storage после этого переведён на rooted directory FD. На code HEAD `bfe04c8` Secret Scan **PASS**, CI и Rust Core parity **PENDING**. Write-capability regression suite из `60456652` ещё не квалифицирована CI на точном текущем HEAD; PASS не заявляется.
- Native Beads owner qualification — **BLOCKED** на hosted runner. Workflow явно сообщает BLOCKED и оставляет release gate false; opt-in `native-owner` job требует self-hosted runner с user namespaces. BLOCKED не засчитывается как PASS.
- Локальная CLI-оптимизация на базе `9424ce7`: прямой JSON для `workspace list` и буферизация stdout без изменения формата или доступа к реестру. На 1000 строк, 201 паре свежих процессов (tmpfs), p50 6,335 → 3,251 мс, p95 8,412 → 5,461 мс; на 3 строках ускорение не подтверждено. Воспроизведение: `experiments/core-rs/bench_registry_cli.py`. Это замер CLI, не production/CI.
- Локальная оптимизация `project list/show` на базе `677b754`: типизированный JSON без промежуточного дерева, с прежним порядком ключей CLI и без изменения формата MCP. На 1000 смешанных строк, 251 паре свежих процессов (tmpfs), `project list` p50 5,942 → 4,376 мс, p95 8,620 → 5,960 мс. Это локальный замер (`bench_registry_cli.py --inventory project`), не production/CI.
- Локальная настройка `workflow list` на базе `740d03b`: короткая серия повторов в большой истории остаётся на ограниченном обратном проходе, длинная переключается на индекс. На 10 000 запусках и 1600 повторах, 251 паре (tmpfs), p50 13,655 → 2,801 мс, p95 16,799 → 4,067 мс. Это fixture-замер `bench_workflow_list.py`, не production/CI.
- Локальная настройка индексного fallback `workflow list` на базе `15f8cb1`: при переходе к следующему ID сразу берётся его последнее событие, отдельный `MAX(sequence)` больше не нужен. При 10 000 запусках и 24 000 повторах p50 10,359 → 7,855 мс; при 120 000 повторах 10,849 → 8,522 мс (151 парный запуск, tmpfs, `bench_workflow_list.py`). Формат и порядок сохранены; не production/CI.
- Локальная настройка запуска MCP на базе `f038e51`: режимы observer и native owner декодируют только разрешённые им дескрипторы по именам встроенных файлов, не меняя маршруты, порядок или схемы. По 151 паре, холодные initialize + tools/list: observer p50 2,263 → 1,860 мс, owner 2,309 → 1,910 мс, full 3,303 → 3,263 мс. Это fixture-замер `bench_catalog_startup.py`, не production/CI.
- Rust `documents_list/read` на базе `f2621ae`: восстановлено открытие корневого FD для no-follow обхода. Listing переиспользует тот же Unicode casefold для проверок, суффикса и сортировки. В сравнении с той же сборкой только с исправлением FD, на 179 видимых файлах p50 1,454 → 1,167 мс; с 4500 дополнительными неподдерживаемыми файлами 6,006 → 5,456 мс (151 парный вызов, tmpfs, `bench_documents_list.py`). Это fixture-замер, не production/CI.
- Benchmark harness теперь запускает `--bench` и `--bench-concurrent` и загружает JSONL artifacts на том же runner. Artifact для текущего HEAD ещё не получен. CPU, allocations и disk I/O явно остаются **NOT MEASURED**.
- Полный differential parity и парные performance measurements на точном implementation HEAD пока не подтверждены.

**Оставшиеся P0:**
1. `project_move`: ordinary failure rollback уже реализован через `MoveRollback` и no-replace descriptor-relative rename; rollback failure surfaced. Durable move-intent journal и restart recovery после process crash между filesystem rename и SQLite commit отсутствуют.
2. `project_import`: private staging, Git verification и rollback при registration failure уже реализованы, но crash после публикации final target и до registry commit всё ещё может оставить orphan. Stale staging cleanup и rollback пока используют path-based `remove_dir_all`.
3. `workspace_store_migrate`/rollback: bounded no-follow copy и descriptor-relative `RENAME_NOREPLACE` есть, но отсутствует durable multi-kind prepare/commit journal с recovery между quarantine, target promotion, registry binding и receipt publication. При ошибке следующего kind предыдущий может остаться перемещённым без общего receipt.
4. `project_git_merge_apply`: exact-result recovery и atomic rooted plan storage теперь есть; добавить crash/fault-injection тест между `update-ref` и receipt commit. Denied-write side-effect snapshot oracle для `project_git_merge_preview/apply` добавлен; CI на текущем HEAD ещё не завершён.
5. Независимая access matrix сравнивает Python/Rust для всех 89 tools × 3 profiles; no-side-effect snapshot oracle теперь покрывает `project_import`, `project_move`, `project_git_merge_preview/apply`, `workspace_store_migrate/rollback` при `MCP_LAB_SPIKE_WRITABLE=0`. Окончательная квалификация зависит от CI на точном HEAD.
6. Native Beads owner qualification и полноценный production task/lease lifecycle остаются неподтверждёнными; `experiments/worker-rs` теперь содержит bounded Unix-socket client к существующему Python Broker, typed receipts и восстановление status/result/cancel по idempotency key после потери start reply. Это transport slice, не Rust Broker runtime и не production Worker: durable run writer, restart recovery, scheduler, Docker launch и MCP integration ещё отсутствуют.
7. Полный функциональный parity всех реальных MCP handlers, permissions и side effects не доказан; 14 fail-closed `dev_workflow` stubs остаются прямым блокером.
8. Production CLI, Broker, HTTP/Tunnel и Docker/Compose runtime остаются Python. Rust Core пока экспериментальная реализация; Python удалять и production переключать нельзя до end-to-end parity.

**Параллельная работа:** сохраняется один интеграционный PR #281 (сейчас единственный открытый PR в репозитории). Единственный writable Beads workspace — основной MCP_Lab checkout `c7ae8cf` на ветке `opt/arch-cleanup-and-perf-20261217`; worktree dirty и не является PR branch. PR checkout workspaces остаются `read_only`: `.beads` path не принадлежит текущему пользователю либо отсутствует Dolt; store migration preview отказал, root/permission обход не выполнялся. PR HEAD `bfe04c8` и root HEAD `c7ae8cf` разошлись от общего предка `6be7d09`: PR ahead 380, root ahead 1. Native Beads `mcplab-d646655f37672651`, Broker `mcplab-d8dce161d5129cee`, Worker `mcplab-8205533134fe1be6` и hot-path task `mcplab-51643e6906b9f6b2` закреплены на root base `c7ae8cf`; у hot-path run `75c267e4` нет candidate patch, lease истёк, интегрировать его нельзя. Permission oracle `mcplab-70c6aaa6c68f1cd0` остаётся на более старой базе `6be7d09`. Эти runs нельзя автоматически интегрировать: нужен чистый PR-bound writable Beads workspace и точный base SHA. Home Lab показывает 4 worker slots, но 0 реально выполняющихся workflow runs; task claims не являются запущенными фоновыми агентами. Никакие dirty files, root/permission обходы или production paths не менялись.

Это не release qualification и не разрешение на merge.

### Этапы перехода

- [ ] P0 безопасность: независимая permission oracle, write capability, path/symlink confinement, атомарные receipts, транзакционные Git/registry операции и fault-injection.
- [ ] Реальный Rust-паритет всех 89 MCP-инструментов, трёх профилей, prompts/resources и всех побочных эффектов; удалить заглушки и fixture JSON как замену Beads.
- [ ] Native Beads task/lease lifecycle и полноценный dev workflow.
- [ ] Rust Broker + интегрированный Rust Worker: admission, Docker lifecycle, cancellation, audit и recovery.
- [ ] Rust CLI, installer, updater и диагностика; затем Rust-only Docker/Compose/CI/Tunnel.
- [ ] Проверяемая миграция состояния, единственный writer, backup/restore/rollback.
- [ ] Парные p50/p95/p99, throughput, CPU, RSS, startup и concurrency benchmarks на одинаковом workload.
- [ ] Удалить Python/uv из production и финальной сборки; временный Python oracle удалить после переноса differential tests.

**Cutover запрещён**, пока release gate не подтвердит 89/89 реальных операций, полную permission/side-effect matrix, stdio/HTTP/Tunnel/Broker/Docker E2E, migration/restore/rollback, отсутствие Python runtime и успешные CI/security/performance проверки на одном точном HEAD.


Updated 2026-12-17 · [Changelog](CHANGELOG.md) · [Architecture](docs/architecture.md)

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

- [x] Reuse the Rust observer's read-only v10 registry for operator
  `workspace list`, `project list/show` and `workflow list`. Check the
  non-/tmp layout independently of disposable fixtures. See OpenSpec
  `connect-rust-live-registry`. No primary routing, writer or installer switch.

- [x] Rehearse one isolated Rust task owner and atomic recovery on closed
  disposable v10 data. See OpenSpec `qualify-rust-task-owner`. Native writes
  and `bd backup` run only in the opt-in owner mode. No live task leases,
  worker dispatch, primary cutover or production restore are qualified here.

- [x] Rehearse native Rust ready-task discovery and search on closed Beads 1.3.4
  snapshots. See OpenSpec `read-native-beads-snapshot`. Live task ownership,
  leases and worker dispatch remain blocked pending coordinated native writes.

- [x] Add an opt-in [Rust observer](experiments/core-rs/README.md) to compare
  the operational v10 registry and Broker health over private stdio. Verified
  inventory and health in observation receipt rust-observer-658458b2cd9e. Keep the
  full service on Python until all native release checks pass in PR #281.

- [x] Add Beads 1.4.0 to the trusted Linux version catalog for opt-in staging.
  Keep 1.3.4 as the default until the operator qualifies the one-way store migration.
- [x] Pin uv 0.13.16 for source installs, Docker, CI and releases without changing `uv.lock`.
- [x] Reject unknown `dev_claim` arguments before claiming a task or recording a run.
- [x] Continue verified and other runs from their original Beads issue,
  with review, revision, approval and evidence shown separately from task status.
- [x] Check native readiness before claiming Beads work, release failed
  first admissions and distinguish waiting for a patch from active verification.
- [x] Preserve explicit Worker resource limits in one-shot Beads intake and
  document opt-in CPU tiers without changing deployment defaults.
- [x] Return actionable MCP errors for workspace file refusals and expose
  the accepted `dev_read_file` revisions (`head` and `worktree`) in its schema.
  Keep native Git diagnostics out of workspace tool responses in every profile.
- [x] Explain how to submit a changed patch without first retrying the saved
  candidate; report active verification through `dev_results`.
- Historical local Python CI: 1,289 tests, 2 skipped. The skips required a non-interactive
  sudo broker and a configured pinned Beads binary, respectively.
- Latest GitHub main CI on 2026-12-16 (`23610a0`): 1,444 tests completed; 20
  qualification checks passed and one was skipped (`gitleaks`, precondition not met).
  The separate Secret Scan passed. This qualifies that source snapshot, not the live host or tunnel.
- Isolated Docker Worker qualification: all 77 orchestrator tests passed,
  including process-death recovery. Full container suite ran 1,287 tests
  with 12 environment-dependent skips. Production was unchanged.

- [x] Order `workflow list` and `dev_queue` receipts by last activity, counting
  each run once even after repeated updates.
- [x] Read Core and Broker status from a single Compose snapshot while keeping
  the live Core probe separate.
- [x] Look up project bindings by workspace in `dev_workspace_context` and
  new `dev_claim` requests without sorting the registry.
- [x] Preserve run and event history when adding the schema v10 workspace
  and event indexes. Resolve current worker image permissions on each call
  and drop the redundant per-cycle budget cache.
- [x] Validate skipped Beads search rows but build previews and hash descriptions
  only for the requested page.
- [x] Run local CI `all` once against a single SHA-stamped Compose build;
  check both lifecycle scripts and tag only the tested image ID.
- [x] Keep local Beads completion tied to the exact reviewed artifact and
  preserve review evidence after the task is closed.
- [x] Guard sensitive file directories and require the full MCP profile
  before persisting a Git merge plan.
- [x] Qualify local CI only for the published head on its sole approved base
  with at least one successful test.
- [x] Keep local publication retries read-only, preserve exact branch names
  and verify the resulting local merge ref before reporting success.
- [x] Retain the newest candidate through temporary admission refusals and
  Beads readiness changes; preserve already generated patches on retry and
  never return the previous verified result for a different submission.
- [x] Keep store migration reversible through SQLite and filesystem failures;
  preserve live migration receipts and reject incompatible registry restores.
- [x] Rehearse registry and native Beads recovery for both embedded layouts
  and report the backup destination reset required after native restore.

- [x] Avoid scanning all workflow history for a candidate queue watermark
  when recent events suffice, without changing existing cursors or schema.
- [x] Use the existing event index for unfinished queue pages without changing
  pagination or schema. Parse `.env` once per host `status` or `doctor` call.
- [x] Give new chats one Beads workflow: discover overlapping work, help its
  owner or resume the same task, and verify compatible integration candidates
  separately. Show first-task provisioning guidance on an empty workspace.
- [x] Keep automatic worker CPU budgets within the detected quota, while
  allowing one standard worker when at least one CPU is available.
- [x] Estimate additional Worker slots by approved profile in an optional
  queue view, distinguishing missing observations from exhausted resources.
- [x] Record validated limits and launcher timing in existing private Broker
  audit rows without changing Worker admission or inferring resource usage.
- [x] Refill the worker queue without rescanning a saturated backlog and
  reserve aggregate capacity for workers still staging their checkout.
- [x] Account fractional CPU requests exactly in queue and Broker budgets
  (100 × 0.13 fits in 13 CPUs), independently of Docker's effective quotas.
- [x] Specify when a CPU-wide job can pause queue refills. The default of
  zero keeps backfill unlimited.
- [x] Reduce repeat reads in host diagnostics and receipt counts without
  changing how unreadable directories and symlinked receipts are handled.
- [x] Reuse the lightweight version probe during CLI startup without building
  the full parser or recomputing an explicitly configured environment path.

- [x] Prepare the Scout runtime only when a native coverage or graph query
  will run; status-only requests still check the binary, receipt and Git.
- [x] Skip unused diff statistics in workspace orientation while
  retaining exact Git freshness and Scout coverage checks.
- [x] Reuse the validated change directory for OpenSpec artifact reads and
  writes, including spec deltas, and reject a moved destination before write.

- [x] Compare exact candidate changes with committed HEAD and requeue an
  eligible stale candidate on the same Bead. Keep previous approvals historical
  and require verification and review on the new base.
- [x] Refuse automatic Compose rollback before moving state or starting the
  baseline when private Beads stores or migration receipts are not backed up.

## Next qualification

- Establish a current-main baseline on the target host: p50/p95/p99, peak RSS,
  idle CPU, PID and I/O pressure, concurrent-agent throughput, indexing and
  recovery. CI now provides same-runner fixture benchmarks for startup, latency,
  RSS and concurrency; CPU, allocations and disk I/O are still not measured.
  The 2026-12-08 host snapshot is historical and belongs to a different revision.
- Resolve the Docker-only deployment contract. The launcher currently keeps a
  host `uv` environment under `$HOME/.local/share/mcp-lab/venv`, while the default
  state root is `/var/lib/mcp-lab/.state`. Qualify a project-local/containerized
  path or explicitly retain the host bootstrap as a documented exception.
  Rootless Broker ADR 0028 remains Proposed; do not claim rootless qualification
  before target-host socket, ACL, restart, backup and rollback checks pass.
- Stage upstream updates independently: OpenSpec 2.4.1, Codebase Memory 0.13.0
  (including its one-time reindex), Superpowers 7.1.0 and tunnel-client 0.0.23.
  Keep Beads 1.3.4 as the default until the one-way 1.4.0 store migration is
  rehearsed. MCP SDK 2.3.0 is current, but the complete SDK/tunnel matrix remains
  unqualified.
- Rust Core PR #281 current: 89/89 descriptors; prompts/resources empty-catalog and unknown-item errors verified in all three profiles; explicit `AccessClass` map covers every descriptor. [Independent permission checks](experiments/core-rs/check_access_parity.py) compare Rust policy decisions against Python guards and invoke every Python `require_write` tool under `read_only` and `project_management`, checking exact denial responses and unchanged fixture state. The invocation oracle includes the `documents_collections` regression, `project_attach` exception and `lab_backup` create/restore actions. Implementation HEAD `d5e51caf` has Secret Scan **PASS**; Rust Core parity and CI are **PENDING**. No earlier success is carried forward. Full-profile successful invocation matrix and authenticated HTTP/Tunnel authorization remain unqualified. Rust `host_sudo` is fail-closed until trusted MCP approval round-trip exists.
- Rust Core dispatch indexes the ordered MCP catalog and stores each tool's existing access class at startup. CI now runs `check.py --bench` and `--bench-concurrent`, capturing same-runner Python/Rust startup, first/warm latency, RSS, concurrent throughput and p50/p95/p99 as JSONL artifacts. These are fixture-level comparisons, not production workload qualification; CPU, allocation counts and disk I/O remain **NOT MEASURED**. The opt-in `benchmark_indexed_dispatch` still measures only dispatch lookup and classification.
- Keep Rust Core PR #281 experimental until native Beads/Dolt lifecycle and single task-state owner; end-to-end authorization checks including argument-dependent exceptions; fixture write/path confinement for `dev_tasks` and project Git import/move/merge; atomic backup/restore across registry, Beads and Codebase Memory; canonical Codebase Memory receipt publication; Broker/Docker/Compose/Tunnel E2E; mixed-load admission/fairness and p95/p99 all pass the release gate. Keep Docker Bake PR #299 unmerged until real image builds show a measurable benefit.
- Remaining P0 transactionality in `experiments/core-rs/src/extras.rs`: `project_import` clones into hidden per-parent staging under an advisory lock, removes stale staging on retry, verifies before publication, uses descriptor-relative no-replace rename and rolls back when registry registration fails. Retry can recover a crash after publish but before registry commit by recognizing the same repository; durable import intent/receipt and startup reconciliation are still missing. `project_move` checks nested/overlapping registered workspaces and non-empty `.git/worktrees` under the SQLite writer transaction, uses `RENAME_NOREPLACE` for forward and reverse moves, and surfaces rollback failures; failure-injection covers registry-write rollback. It still has no durable recovery if the process dies between filesystem rename and registry commit. `project_git_merge_apply` now checks the previewed target HEAD, uses compare-and-swap ref creation, recognizes only the exact expected tree/parent/subject after a crash, and atomically persists the receipt; `check_project_catalog.py` covers stale preview, branch collision, recovery and idempotent retry.
- Beads/OpenSpec tree traversal is handled by `store_migration.rs` with descriptor-relative no-follow reads, bounded streaming SHA-256/copy, symlink/special-file rejection, and depth/entry/path/byte limits. Apply consumes the exact canonical preview digest; failed staging copies are cleaned. Source/quarantine/target renames now use pinned-parent descriptor-relative `RENAME_NOREPLACE` helpers. Remaining P0 is crash consistency: the migration receipt is published after filesystem moves and registry binding, without a durable prepare/commit intent. A crash between quarantine, target promotion, DB binding and receipt publication can strand stores. Add durable intent states, atomic fsync-backed receipts, idempotent startup recovery and fault injection for every crash window.
- Hosted CI explicitly marks native owner qualification **BLOCKED** and skips `check_native_owner.py`; an opt-in `workflow_dispatch` job runs the exact nested `unshare + bubblewrap --unshare-user` chain and native oracle on a self-hosted runner with user namespaces. Until that job passes, native owner is **NOT TESTED** and `release_ready=false`. Worker lifecycle tests and disposable Broker traces are invoked by CI, but do not yet qualify real Broker UDS/Docker E2E. `check_beads_restore.py` still uses a fixture `bd` stub; it does not qualify real Beads/Dolt backup/restore or transactional rollback.
- Rust PR #281: [local transport checks](experiments/core-rs/check_local_transports.py)
  cover authenticated loopback Streamable HTTP and the private stdio child on
  one read-only fixture workspace. Hosted Tunnel routing, full-profile calls
  and cutover are unqualified. See OpenSpec `qualify-rust-local-transports`.
- Reconcile the 15 active OpenSpec changes and the live Beads store before opening
  new work. Three active change folders have all task checkboxes complete but
  remain unarchived; do not duplicate their scope.
- Close the Infrastructure Control Plane transport gap: local Docker operations
  currently execute `docker` inside Core although Compose withholds the Docker
  socket; remote SSH also executes inside Core while its network is disabled.
  Route local Docker through Broker and remote SSH through a narrowly scoped
  network-capable gateway. Keep Core isolated and add real Compose end-to-end tests.

- Compare v10 queue reads and write costs on representative datasets.
  Keep a pre-migration snapshot: v9 cannot open a v10 registry.
- Exercise real cross-chat interruptions and recovery over a shared transport.
- [Worker receipt experiment](experiments/worker-rs/README.md): bounded Rust Unix-socket Broker client with 4 MiB framing, read/write deadlines, ticket-owned request identity, typed refusal/receipt parsing and key-based recovery after a lost start reply. Eight transport regression tests complement the lifecycle suite and ten-trace replay with Python BrokerService and simulated Docker. Real Broker UDS/Docker E2E, durable attempt recovery, scheduler and MCP integration remain release blockers; this does not qualify a production Worker.
- Qualify mixed-language workloads and resource limits on additional hosts.
- Rehearse a full backup restore on a separate machine.
- Rehearse guarded Compose rollback with private Beads stores on a separate
  deployment.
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

- Перф: мемоизация Beads-исполняемого в `beads._reader`, переиспользование снапшота брокера в `_fail_impossible_queued`, частичный индекс `workflow_events_verified` (схема v11) для `candidate_page`.
