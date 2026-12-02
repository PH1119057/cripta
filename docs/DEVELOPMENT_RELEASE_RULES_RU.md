Warning: truncated output (original token count: 66363)
Total output lines: 3411

# CRIPTA — development / release / PostgreSQL rules

**Версия:** 2.23 · 2026-12-02
**Статус:** routed canonical process contract

Читать перед patch, source mutation, Git, PostgreSQL migration, packaging,
release, deploy, service restart, rollback и production forensic.

Общие source-of-truth / Hard Stop правила задаёт
`docs/CRIPTA_ASSISTANT_WORK_RULES_RU_*.md`.

## 1. Scope

Этот документ владеет подробной process-механикой разработки и релиза.
Trading policy здесь не определяется.

Нумерация разделов локальна для этого документа и непрерывна; она не делится
с RESEARCH_COMPUTE или WORK.

## 2. Каждый patch/package имеет exact Git identity

Production package обязан указывать минимум:

```text
patch_id
patch_version
build/revision
created_at
source_repository
release_ref
release_commit
release_tree_sha
expected_baseline_commit
baseline_policy
prerequisites
changed_files
deleted_files
EXISTING_MODIFY / NEW_FILE
does_change
does_not_change
required_services
restart_services
prechecks
targeted_tests
payload_sha256
```

release_commit — exact commit, из которого построен deploy-affecting payload.
expected_baseline_commit — exact baseline, относительно которого рассчитан patch.
payload_sha256 подтверждает bytes, но не заменяет Git identity.

Классификация путей выполняется только относительно фактического baseline.

## 3. Один логический patch — одна пользовательская версия

Запрещено превращать каждую ошибку подготовки в новую «production-версию» вида `V1.1 … V1.14`, если торговый/production payload по смыслу остаётся тем же.

Использовать два уровня:

```text
LOGICAL PATCH VERSION = V1
PREPARATION BUILD      = RC1 / RC2 / BUILD_01 / BUILD_02
```

Новая production semantic version нужна только если изменился утверждённый resulting contract или production payload.

Ошибка toolchain, installer, quoting, permissions, packaging, test harness, transport или diagnostics — это `PREPARATION_BUILD_FAILURE`, а не новая функциональная версия продукта.

## 4. Перед упаковкой обязательна единая Installation Readiness Matrix

До создания пользовательского ZIP разработчик обязан один раз собрать полную матрицу среды.

Минимум:

```text
SOURCE_HEAD
REMOTE_HEAD
WORKTREE_STATE
repo_owner
git_metadata_owner

test_python
production_python
uv
pytest
ruff
mypy
required_python_modules

postgres_socket
database
table_owner
migration_role
runtime_role
required_privileges
schema_constraints

systemd_services
live_paths
source_live_mapping

git_fetch_url
git_push_url
git_push_principal
ssh_alias_resolution
credential/deploy-key path
non-mutating auth check

temp_root
backup_root
disk_space
filesystem_permissions
```

Нельзя узнавать эти параметры по одному только после очередного падения installer.

## 5. Для каждого шага фиксировать Execution Context

До выполнения сложного installer workflow должна быть таблица:

```text
STEP
ACTOR / UNIX USER
INTERPRETER
DEPENDENCIES
READ TARGETS
WRITE TARGETS
REQUIRED PRIVILEGES
ROLLBACK OWNER
```

Пример классов:

```text
overlay tests        -> test Python / locked env
DB schema check      -> postgres + system Python
DB migration         -> postgres
runtime DB smoke     -> runtime role cripta
Git add/commit       -> repository owner cripta
Git push             -> фактический credential owner
service restart      -> root/systemd
```

Нельзя предполагать, что один Unix-user подходит для всех стадий.

## 5.1 Server-side script authoring начинается с actor/path contract

До написания executable server-side script разработчик обязан перечислить все
его filesystem mutations и назначить exact actor для каждой операции.

Минимальный authoring contract:

```text
SCRIPT / SERVICE
EFFECTIVE_ACTOR
READ_PATHS
WRITE_PATHS
CREATE_CHILD_PARENTS
RENAME_DELETE_PARENTS
SYSTEMD_SANDBOX [если есть]
DB_ROLE [если есть]
EXPECTED_OWNER/GROUP/MODE/ACL
PREFLIGHT_COMMAND
```

Правила:
- `mkdir(parents=True)` не считается безопасным только потому, что конечная
  подпапка обычно уже существует: parent, который script способен создать,
  должен быть writable exact actor'ом;
- fixed output path нельзя выбирать по удобству разработчика; он должен
  соответствовать current server profile или иметь отдельный approved path
  contract;
- root может подготовить OS-level path только с exact scope и обязан выставить
  final metadata до первого write менее привилегированного actor;
- script не должен зависеть от root HOME, root-only temp directory, случайной
  supplementary group или текущего interactive shell;
- если persistent systemd service пишет на filesystem, permission preflight
  должен быть воспроизводим до start; для критичного create-parent path
  рекомендуется fail-fast `ExecStartPre`;
- новый server script без actor/path matrix = `PREPARED=NO`.

Current production host actor/path snapshot хранится только в
`docs/CURRENT_PROJECT_MAP_RU*.md §1.4`. Он перепроверяется перед mutation и не
превращается в вечный архитектурный default.

## 6. Toolchain определяется до patch, а не во время падений

Перед упаковкой проверить Python compatibility, uv exact version, locked dependency install, pytest, pytest-asyncio, Ruff, mypy, Hypothesis, project imports и system-only modules, которые используют installer helpers.

Если инструмент недоступен — fail до live mutation.

Нельзя последовательно выпускать новые архивы только потому, что каждый следующий обнаружил `Ruff missing`, `Python missing`, `uv parser wrong` или `venv missing dependency`. После первого toolchain failure выполняется полный toolchain audit всего класса.

## 7. Self-test обязан работать в том interpreter, где он реально запускается

Если installer запускает helper как `$TEST_PYTHON helper.py --self-test`, self-test обязан быть проверен именно в `$TEST_PYTHON`.

Если self-test не использует production dependency, helper не должен импортировать её eagerly.

Принцип:

```text
pure self-test
-> stdlib-only / locked test env

real DB mode
-> lazy import DB driver
-> system production Python
```

Нельзя проверять helper только через `py_compile` и считать import/runtime contract доказанным.

## 8. Git-first release order и temp overlay

Единственный допустимый общий порядок production changeset:

```text
BASELINE / FORENSIC
-> ISOLATED WORKTREE / TEMP OVERLAY
-> FULL CHECKS
-> EXACT COMMIT
-> PUSH
-> INDEPENDENT REMOTE COMMIT VERIFICATION
-> BUILD PACKAGE FROM VERIFIED COMMIT       [если package нужен]
-> PACKAGE IDENTITY / INTEGRITY CHECK
-> BACKUP / ROLLBACK CHECKPOINT
-> DEPLOY EXACT VERIFIED COMMIT
-> POST-DEPLOY / RUNTIME VERIFICATION
```

ZIP/installer — transport/install rail, а не альтернативный source of truth.

Deployment разрешён только из exact Git commit, уже существующего в GitHub main
или owner-approved release ref. Uncommitted worktree, локальный ZIP или sidecar
SHA256 authority не создают.

Если используется ZIP:

```text
MANIFEST.release_commit = independently verified release commit
payload bytes <-> release_commit = proven
expected baseline = verified
```

До independent remote SHA verification production deploy запрещён.

## 8.1 Presentation-only Dashboard UI release — независим от trading runtime

OWNER DECISION 2026-10-05:

Presentation/read-model-only изменение Dashboard не является изменением
торгового runtime и не должно останавливать реальную торговлю.

```text
presentation/read-model Dashboard
-> Git-first verified Dashboard commit
-> fail-closed scope validation
-> atomic Dashboard asset/read-model deploy
-> Dashboard verification

НЕ ТРЕБУЕТ:
mainnet gate = 0
Execution OFF
Strategy deactivation
restart Entry/Exit/private runtime
restart trading services
```

Для этого существует отдельная identity:

```text
DASHBOARD_UI_COMMIT
DASHBOARD_UI_ROOT = /srv/cripta/dashboard-ui
```

`DASHBOARD_UI_COMMIT` не заменяет `INSTALLED_COMMIT` / `LOADED_COMMIT`:
application/trading runtime и Dashboard presentation/read-model bundle
версионируются независимо.

Independent Dashboard scope разрешён для:
- HTML/CSS/presentation JavaScript;
- read-only Dashboard projections/aggregations/formatting, которые только читают
  уже существующие runtime/DB facts и формируют operator read-model;
- export formatting тех же read-only фактов.

Scope **не имеет права менять**:
- authentication/authorization;
- POST/control/mutation handlers, request payloads или control endpoint
  semantics;
- Strategy/Entry/Exit/Execution behavior;
- gates, permissions, LIVE-arm/re-arm;
- exchange mutation;
- decision/execution-affecting JavaScript;
- non-Dashboard runtime service/unit/config semantics.

Если меняется только static asset — restart Dashboard не нужен.
Если меняется approved read-only Dashboard backend — разрешён restart только
`cripta-dashboard.service`; trading services restart запрещён.

Любое control/auth/mutation/decision-affecting изменение не считается
Dashboard read-model change и идёт через обычный runtime release contract.

Canonical UI-only deploy rail обязан:
- брать bytes только из exact verified Git commit, уже опубликованного на
  approved GitHub ref;
- fail-closed проверять presentation/read-model scope;
- не изменять `mainnet gate`, StrategyActivation или execution permissions;
- до/после доказывать неизменность trading gate/permissions;
- не останавливать и не перезапускать trading services;
- для static asset, читаемого на каждый HTTP request, не перезапускать даже
  dashboard service без необходимости;
- для read-only backend change перезапускать только Dashboard и доказывать, что
  PIDs/NRestarts trading services не изменились;
- атомарно переключать только Dashboard presentation/read-model bundle;
- сохранять exact `DASHBOARD_UI_COMMIT` и source/live hash evidence.

Full runtime installer обязан сохранять эту физическую независимость и
подключать runtime Dashboard к current UI asset, а не возвращать presentation
asset под общий trading-runtime lifecycle.

### 8.1.1 Permanent Dashboard-only release decision — 2026-11-20 (#871)

**OWNER DECISION:** разовый Dashboard-only релиз #869 становится постоянным
контрактом, а НЕ постоянным разрешением запускать произвольный root script.
Именно **штатный fixed no-argument Release Controller** должен выбирать
`DASHBOARD_PRESENTATION_RELEASE` по точному операционному diff, запускать
существующий проверяющий `cripta-deploy-dashboard-ui`, фиксировать rollback/
hash evidence и не изменять runtime `INSTALLED_COMMIT` / `LOADED_COMMIT`.

GitHub `main` содержит также тесты и документацию, но их **доказанное
неисполняемое** изменение не является trading executable delta. При сочетании
Dashboard presentation/read-only projection + таких doc/test изменений
выбирается **Dashboard-only**, не `FULL` и не ожидание `DISARMED`. Наличие открытой позиции или ордера не меняет тип релиза, не требует закрытия позиции и не служит основанием для отказа в установке (§44–46).
Pure docs/test changes без UI delta не дают права на какой-либо service deploy.
Исполняемые test fixtures, импортируемые production, и нераспознанные файлы
нельзя исключать только по названию или префиксу.

Безопасный UI scope: `operations/dashboard/index.html`,
`operations/dashboard/app.py` только по точному существующему read-only
AST/verifier contract, и отдельно проверенные presentation assets.
`operations/dashboard/*.py` не является автоматическим whitelist:
другие executable Python модули, API/auth/control/mutation, SQL/migration,
strategy/Entry/Exit/Execution, shared ABI, systemd и runtime dependencies
не проходят UI-only classification.

Перед/после: текущий GitHub tree, approved CI (`scope`/`quality`),
`DASHBOARD_UI_COMMIT`, exact installed/loaded trading identities, immutable
asset bytes, откат и неизменность mainnet/permissions/activations/ARM,
MarketSource/Dispatcher/MAYAK/Observer/Entry/Exit/Private/Supervisors,
PostgreSQL PID/NRestarts и схемы. Для static-only даже Dashboard PID
сохраняется. Любая несопоставленная executable change:
`RELEASE_SCOPE_BLOCKED`, без автоматического FULL fallback; отдельный
положительно обоснованный coordinated release остаётся возможным по §50.6.
Бэкэнд Dashboard считается полностью независимым только после
физического разделения projection и control owners (ARCH §50.1).

Implementation и deployment этой ревизии доказываются отдельно:
docs/main ≠ installed Release Controller; запрещено считать прошлый
одноразовый `sudo script_run` постоянным штатным каналом.

## 9. Strongest practical gate

По возможности:

```text
syntax
py_compile
Ruff
mypy
new tests
affected tests
full pytest
component tests
headless smoke
DB source-schema precheck
service-specific smoke
```

Gate должен быть scoped правильно. Нельзя заставлять новый patch «чинить» старый unrelated Ruff debt. Для legacy debt используется regression rule `NEW_DIAGNOSTICS=0`, если полная очистка не является scope задачи.

## 10. Expected non-zero не является аварией shell

Команды, где ненулевой exit code ожидаем и анализируется, нельзя оставлять под общим `set -e` / `ERR trap` без явной обработки.

Использовать локальный контроль `rc` или эквивалент. Нельзя получать installer failure из-за ожидаемого `Ruff rc=1`, если логика специально сравнивает baseline и patched diagnostics.

## 11. PostgreSQL schema — runtime truth, её нельзя угадывать по коду

Перед schema-sensitive patch read-only forensic обязан определить:

```text
table owner
columns
constraints
constraint definitions
existing enum/token values
indexes
foreign keys
runtime grants
migration grants
actual historical rows
```

Использовать `pg_get_constraintdef`, `has_table_privilege`, `to_regclass`, `information_schema` / `pg_catalog`.

Нельзя предполагать, что Python mapping автоматически совместим с существующим CHECK constraint.

## 12. Canonical token обязан проходить storage contract

Если код вводит/использует канонический token, проверить весь путь:

```text
PRODUCTION CODE
-> DB CHECK / ENUM
-> HISTORICAL ROWS
-> ANALYST / READ MODEL
-> UI
-> TESTS
```

Один canonical state — один canonical token.

Например, `OWNER_MODIFIED_STOP` не должен быть правильным в protection truth, но запрещён storage CHECK. Нельзя обходить несовместимость подменой на `UNKNOWN` или `OWNER_MANUAL_STOP`, если бизнес-смысл другой.

## 13. DB migration actor и runtime actor разделять

DDL и historical backfill выполняются только ролью, имеющей на это право. Runtime-role получает только минимально нужные права.

```text
postgres / migration role
-> DDL
-> historical UPDATE/backfill

cripta runtime role
-> operational SELECT / INSERT / UPDATE only when explicitly approved by exact canonical SQL grants and required by the runtime contract
-> no DDL, migration or historical UPDATE unless an independently approved migration actor/contract allows it
```

Перед migration проверить реальные права, а не узнавать о `permission denied` после backup/apply.

Для ChatGPT текущий approved server-management rail — SentinelX. Его service principal не считается автоматически repository owner, runtime actor или migration actor. Перед PostgreSQL operation фиксировать `SentinelX actor -> effective Unix actor -> interpreter -> DB role`; runtime/read/research smoke выполняется доказанным `cripta` actor/role path, DDL/backfill — только migration actor. Wrong-user failure не является основанием менять grants.


## 13.1 Operation-first PostgreSQL actor selection and evidence separation — OWNER DIRECTION 2026-11-14

**Сначала определить операцию и назначенного для неё исполнителя, только затем проверять права.** Запрещено использовать удобную текущую роль, получать предсказуемый отказ и на этом основании предлагать повысить права `cripta`/системному пользователю или отказаться от задачи. Для каждой DB-sensitive работы до запуска фиксировать:

```text
TASK / OPERATION = SELECT | OPERATIONAL_DML | DDL | MIGRATION | BACKFILL | GRANT_AUDIT
OBJECT / SCHEMA / EXACT PATH
CANONICAL_OPERATION_OWNER
TOOL / MANAGEMENT_RAIL
EFFECTIVE_UNIX_ACTOR
POSTGRESQL_CURRENT_USER / ROLE
CANONICAL_SQL_PRIVILEGE_CONTRACT
ACTUAL_DB_GRANTS / OBJECT_OWNER = CHECKED HERE | NOT CHECKED HERE
REQUIRED_OWNER_APPROVAL / RELEASE_GATE
```

- **DDL, migration, schema repair, historical backfill** — только approved migration actor и DB role (обычно system/DB `postgres`), с проверкой actual rights/tool rail, backup и migration approval. Не выполнять работу мигратора от runtime `cripta`, а также не приписывать Unix `postgres` автоматически статус DB superuser: это разные сущности.
- **Runtime Consumer/Service, Entry/Exit, application DML** — только их штатный effective actor/DB role (обычно `cripta`) с exact canonical SQL GRANT и actual DB verification. `SELECT`, `INSERT` и `UPDATE` разрешены только там и тем субъектам, где они явно предусмотрены контрактом и доказаны; `UPDATE` для штатной source-session записи нельзя молча запрещать общим утверждением «runtime only SELECT». Исторический backfill не становится runtime DML.
- **Проверка прав** — read-only `pg_catalog`/`information_schema`, `has_table_privilege`, owner, GRANT и `current_user` с exact approved connection; отдельно smoke мигратора и отдельно Consumer согласно операциям, а не один чужой успешный smoke.

Строго различать три источника доказательств:

```text
TEST_FIXTURE_GRANTS          = сконструированные grants в изолированном тесте
CANONICAL_SQL_GRANTS        = GRANT/REVOKE из current GitHub source/migrations
PRODUCTION_EFFECTIVE_GRANTS = фактическая production ACL / owner / role inheritance
```

`TEST_FIXTURE_GRANTS` с моделью `SELECT`-only при ином `CANONICAL_SQL_GRANTS` — это `TEST_MODEL_DIVERGENCE / FINDING`, а не доказанный дефект `PRODUCTION_EFFECTIVE_GRANTS`. Если actual host ACL не проверена — `NOT CHECKED HERE`; нельзя объявлять её PASS или FAIL. Отрицательные тесты с урезанными grants допустимы, но не заменяют позитивные тесты с canonical SQL privileges. Исправление теста, изменение SQL grant и production GRANT — разные изменения с независимыми owner/actor/release gates; новых привилегий без доказанной необходимости не выдавать.

**Concurrency/transaction race, source epoch, transactional serialization и DB locks — отдельная проблема корректности, не проблема GRANT сама по себе.** Даже административный DB actor не сериализует независимые транзакции автоматически. При подтверждённой гонке проверять ownership, consumer/producer transaction boundaries и DB-enforced protection по отдельному утверждённому cross-component contract; не устранять её выдачей superuser, широкого sudo или произвольного UPDATE.

При первом отказе сначала перепроверить верность выбранного штатного actor по матрице выше; если actor неверен — исправить маршрут до вывода «невозможно». Только реальное отсутствие разрешённого tool/actor/authorization пути классифицируется как BLOCKED по §19.5–19.6. Owner intent не отменяет настоящих security/DB/release/LIVE gates. Этот раздел **не выдаёт новых прав** и **не заявляет current production ACL проверенными**.

## 14. Backup должен быть доступен тому actor, который его пишет

Root-only temp directory нельзя использовать как destination для команды, выполняемой от `postgres`, если `postgres` не может туда писать.

До backup проверить directory owner, mode, effective writer, output file creation и free space.

Предпочтительно root shell открывает output, а `postgres` пишет через inherited fd/stdout, либо заранее используется каталог с узкими корректными правами.

## 14.1 Retention deploy rollback backups

`/data/cripta/script_archive/release_backups` хранит локальные rollback checkpoints,
создаваемые непосредственно перед verified deploy. Это не основной системный
backup и не Research dataset/result archive.

Owner decision 2026-10-01:

```text
NORMAL RETENTION
  current deployed release
  + exactly 1 latest previous deploy rollback backup

CONTROL CHECKPOINT
  allowed only for explicitly approved major system restructuring:
  DB structure/migration, major service topology, large runtime contour change,
  or equivalent high-impact release
  + must be explicitly marked by the deploy
  + maximum lifetime = 7 * 24h
  + after expiry it is deleted by the next successful deploy retention pass
```

Правила:
- обычный deploy не сохраняет цепочку старых rollback snapshots «на всякий
  случай»;
- после успешного deploy retention оставляет только самый свежий deploy backup;
- дополнительно может временно сохраняться максимум один marked
  `CONTROL_CHECKPOINT`, если он ещё не старше 7 суток;
- если newest deploy backup сам является control checkpoint, дополнительный
  предыдущий control checkpoint не сохраняется;
- expired control checkpoint не защищается от удаления;
- control checkpoint создаётся только явным owner-approved release decision,
  а не автоматически из размера changeset;
- retention выполняется только после успешного deploy/runtime safety checks,
  чтобы не удалить предыдущую rollback point при failed cutover;
- backup deletion ограничивается exact `release_backups` root и каталогами
  canonical timestamp/release naming contract;
- основной verified system backup
  `/data/cripta/backups/system/<timestamp>` имеет отдельную retention policy и
  этим правилом не удаляется.

Current installer contract:
- `CRIPTA_RELEASE_CONTROL_CHECKPOINT=0|1`;
- при значении `1` обязателен непустой
  `CRIPTA_RELEASE_CONTROL_REASON`;
- installer пишет marker `CONTROL_CHECKPOINT` с UTC creation/expiry metadata;
- maximum protected age = 604800 seconds.

## 14.1.1 Retention immutable runtime release artifacts

`/srv/cripta/runtime/releases/<release_commit>` хранит immutable runtime
артефакты exact Git releases. Эти каталоги не являются rollback backup,
Project Source или отдельным source authority: исходный код остаётся
восстановим из GitHub `PH1119057/cripta:main`, а rollback deploy использует
отдельный contract §14.1.

Owner decision 2026-10-31:

```text
RUNTIME RELEASE RETENTION
  current installed release
  + exactly 1 immediate previous deployed release
```

Правила:
- immediate previous release определяется только exact
  `EXPECTED_BASELINE_COMMIT` текущего verified deploy, а не mtime,
  алфавитной сортировкой или «последним похожим» каталогом;
- prune разрешён только после успешного cutover, service liveness/runtime
  checks и записи exact `INSTALLED_COMMIT`; failed/pre-cutover deploy не
  удаляет historical runtime artifacts;
- prune ограничен exact root `/srv/cripta/runtime/releases` и только его
  direct-child каталогами, имя которых строго соответствует
  `[0-9a-f]{40}`;
- direct-child symlink, файл, каталог с неканоническим именем или иной
  неожиданной записью = `HARD_STOP=YES` для prune; неизвестный объект не
  удаляется;
- current release и exact `EXPECTED_BASELINE_COMMIT` никогда не удаляются
  retention pass текущего deploy;
- перед prune exact `/srv/cripta/runtime/current` обязан разрешаться в
  `.../releases/$RELEASE_COMMIT`; mismatch блокирует prune;
- удаление не распространяется на
  `/data/cripta/research/tooling/releases`,
  `/srv/cripta/dashboard-ui/releases`, rollback/system backups, Research
  data, Git worktrees или PostgreSQL data;
- installer обязан печатать audit markers для retained/pruned runtime release
  paths и итоговое количество удалённых generation;
- изменение этого retention contract является owner decision и не даёт права
  на LIVE/OWNER ARM, Exchange mutation или удаление иных data classes.

## 14.2 Retention verified system backups

`/data/cripta/backups/system/<UTC timestamp>` — основной локальный verified
system backup. Он шире deploy rollback checkpoint: содержит полный PostgreSQL
dump `cripta`, архив project/runtime surface под `/srv/cripta`, shared
reports и критичные system/nginx/TLS/credential configs. Heavy datasets и
Research runs в него намеренно не входят.

Owner decision 2026-10-01:

```text
SYSTEM BACKUP RETENTION = exactly 2 latest verified generations
```

Правила:
- retention применяется только после успешного создания и verification нового
  system backup;
- удаляются только каталоги canonical timestamp-form
  `20??????T??????Z` внутри exact `/data/cripta/backups/system`;
- два newest verified поколения сохраняются, более старые удаляются;
- incomplete `.<timestamp>.tmp` не считаются verified generation и удаляются
  существующим cleanup trap;
- deploy rollback retention из §14.1 независим и не считается одной из двух
  system-backup generations;
- heavy datasets / Research evidence требуют отдельного data/research backup
  решения и не считаются покрытыми system backup только потому, что project
  runtime сохранён.


### 14.2.1 P90L90-only system-backup allowlist — OWNER DECISION 2026-11-13 (#642)

ARCH §61 supersedes the presumption that all old report ZIPs under
`/srv/cripta-share/reports` must be copied into every operational system
backup forever. The required backup is a **restore-tested allowlist** of
current P90L90 Strategy/Entry/Exit/Execution, signed MAIN/SUB financial and
position/protection evidence, needed exact market-source causal lineage,
PostgreSQL roles/config, current immutable release and critical operating
credentials/configuration. Preserve the two newest verified system
backup generations until the replacement mechanism and independently tested
restore are proven.

The currently installed `research/server/backup/backup.sh` still creates a
`project.tar.gz` containing all shared historical reports. This owner
decision alone does NOT change its runtime behavior. Source changes require
one scoped Git-first code/test/release, backup manifest coverage for required
readers and restoration proof. Do not automatically copy old August/September
V1/M3/R1 ZIP, reproducible raw market files, duplicate derived JSON or
unbounded research caches into each backup. Do not prune an old generation
before a new verified generation and independent rollback check.

## 15. Migration + backfill должны быть атомарны

Если технически возможно:

```text
BEGIN
-> validate source schema
-> DDL
-> backfill
-> post-DB assertions
-> COMMIT
```

Ошибка должна вернуть исходные schema/data автоматически.

## 16. Rollback обязан проверять не только bytes, но и metadata/state

После rollback проверить source hashes, live hashes, source/live equality, file owner, file mode, `.git` ownership, worktree state, DB schema, DB rows, services active, gate state, open positions и pending commands.

`ROLLBACK=COMPLETE` можно печатать только после этих проверок.

## 17. Source/live copy сохраняет metadata

При apply и rollback source/live файлов сохранять owner, group и mode. Нельзя временным root-copy превращать рабочий source в root-owned. Для atomic replace metadata временной копии выставляется до rename.

## 18. `.git` — отдельный защищённый объект

Нормальное состояние server checkout:

```text
.git owner/group = repository owner
index owner/group = repository owner
```

Ни installer, ни diagnostics не имеют права оставлять root-owned Git metadata. После любой root-level операции рядом с repository проверять ownership `.git`.

## 19. Read-only означает семантически read-only

Надпись `READ_ONLY=YES` недостаточна. Некоторые команды чтения меняют служебное состояние.

Критический пример: `git status` может обновить `.git/index` stat-cache.

Поэтому все read-only Git-команды на server checkout выполняются только через эквивалент:

```bash
sudo -u cripta env GIT_OPTIONAL_LOCKS=0 git -C /srv/cripta/source_checkout ...
```

Запрещено запускать обычный `git status` из root diagnostic script.

Read-only forensic должен отдельно проверять, что bytes и metadata не изменены, а DB-доступ действительно только SELECT.

## 19.1 Filesystem permission preflight выполняется ДО server-side mutation

Перед любым script/install/research/service action, который будет создавать,
писать, переименовывать или удалять filesystem object, обязательна exact
permission matrix:

```text
STEP
EFFECTIVE_ACTOR
PATH
OPERATION = READ | WRITE | CREATE_CHILD | EXECUTE | RENAME | DELETE
PARENT_PATH
OWNER / GROUP / MODE / ACL
SYSTEMD_SANDBOX [если применимо]
PREFLIGHT_RESULT
EXPECTED_POST_OWNER / GROUP / MODE
```

Проверка выполняется именно от фактического Unix actor либо через доказанный
`runuser -u <actor>` / equivalent. Проверка от root, SentinelX service
principal или другого пользователя не доказывает права `cripta`, `postgres`
или service user.

Стандартный read-only helper:

```bash
operations/infrastructure/cripta-permission-preflight \
  --actor <user> \
  --check create-child:<exact_parent>
```

Installed equivalent: `/usr/local/sbin/cripta-permission-preflight`.
Helper не исправляет права и не создаёт payload; он только fail-closed
проверяет exact actor/path.

Script не получает статус `PREPARED` до PASS этой матрицы.

## 19.2 Проверяется право на операцию, а не только mode целевого файла

Минимальная filesystem semantics:

- READ требует traversal по всем parent components + read на target;
- CREATE/MKDIR требует write + execute на фактическом parent directory;
- WRITE existing target требует write на target и traversal parents;
- RENAME/DELETE требует write + execute на соответствующих parent directories;
- EXECUTE требует execute/traverse и доступ к interpreter/dependencies;
- ACL и supplementary groups являются частью effective permission state;
- `sudo`/shell redirection и child process могут иметь разных effective
  writers — writer определяется по фактической операции, а не по строке команды.

Root-created temp/backup/work directory нельзя передавать `cripta` или
`postgres`, пока owner/group/mode/ACL не выставлены до первого write этого
actor. Предпочтительно создавать рабочий каталог сразу final actor'ом.

## 19.3 Systemd permission состоит из двух независимых gates

`ReadWritePaths=` / `ReadOnlyPaths=` / `ProtectSystem=` определяют sandbox,
но не выдают Unix DAC/ACL права.

Для systemd service, который пишет на диск, до deploy обязательны одновременно:

```text
SERVICE User/Group/SupplementaryGroups = VERIFIED
SYSTEMD SANDBOX WRITE PATH             = PASS
UNIX OWNER/GROUP/MODE/ACL              = PASS
EXACT CREATE/WRITE PARENT              = PASS AS SERVICE USER
```

Если service создаёт output directory, рекомендуется fail-fast `ExecStartPre`
через canonical permission-preflight exact writer/path. Наличие
`ReadWritePaths=/path` при `test -w /path = false` не является PASS.

## 19.4 Permission failure — preparation defect, а не повод расширить права

При `PermissionError`, `EACCES`, `EPERM`, `permission denied` или
read-only filesystem error:

```text
STOP
-> identify exact effective actor
-> inspect full parent traversal + ACL + supplementary groups
-> inspect systemd sandbox where applicable
-> audit all write targets of the same script/service
-> apply one least-privilege exact-path repair
-> rerun preflight as actual actor
-> only then rerun workload
```

Запрещено как автоматический repair:
- `chmod 777`;
- recursive `chown/chmod` без exact scope;
- запуск всего workflow от root только потому, что service user получил DENIED;
- выдача лишней group/DB/sudo privilege вместо исправления exact path contract.

После permission repair обязательны metadata/ACL postcheck и реальный
create/write smoke тем actor'ом, которому предназначена запись, если такой
smoke безопасен для данного пути.


## 19.5 SentinelX / effective actor: обязательный маршрут доступа

**Сначала §13.1: classify operation → canonical actor → tool/Unix/DB grants → owner approval.** `SELECT`-only тестовая fixture не является доказательством production ACL, а отказ нештатного actor не является запретом требуемой операции.

Этот раздел определяет **процедуру выбора способа доступа**, а не раздаёт
дополнительные полномочия. Актуальные Unix users, filesystem roots и snapshot
фактически подтверждённых операций — в `CURRENT_PROJECT_MAP §1.4`.
При расхождении с сервером сначала фиксировать `CHECKED HERE / FINDING`.

Три независимых уровня разрешений:

1. **Tool policy:** SentinelX host online + operation/capability + allowlisted
   prefix/path. `command_not_allowed` означает отказ policy/parser агента,
   а не Unix `EACCES`.
2. **Unix / DB effective actor:** фактические UID/GID/groups, traverse/read/write
   права на exact path, systemd sandbox и, отдельно, PostgreSQL role/grants.
3. **Project authorization:** read-only forensic, source mutation, DB migration,
   deploy и LIVE-arm имеют разные owner approvals и канонические gates.
   Успех уровней 1–2 не даёт права на уровень 3.

**Штатное редактирование admin-конфигурации SentinelX — CHECKED HERE
2026-11-09, Issue #470.** В установленном агенте `0.11.14`
(`sentinelx_core/handlers/edit.py`) редактор имеет **два различных**
маршрута. Вызов `sentinel_edit(path="/etc/sentinelx/config.yaml",
sudo=false)` проверяет `file_ops.access=rw` и закономерно получает
`path_not_allowed`, поскольку `/etc` сейчас разрешён только для чтения.
Это **не** доказывает потери отдельного административного маршрута.
Штатный `sentinel_edit(..., sudo=true)` использует существующий
operator-controlled `sudoers` gate для защищённого файла; `file_ops`
не расширяется. Он не даёт произвольных root-прав и не отменяет
независимое разрешение владельца на exact изменение.

Для уже owner-approved точечной записи в `allowed_commands`:
сначала проверить exact actor/host и capabilities; вызвать структурированный
`sentinel_edit` с `sudo=true, mode="replace", count=1,
validator_preset="yaml", diff=true, dry_run=true` и проверить единственный
diff. Затем теми же аргументами и `dry_run=false` выполнить правку,
проверить YAML, сохранённый backup, применить конфигурацию через уже
разрешённый `sentinel_restart(service="sentinelx-cloud-core")` и после
переподключения подтвердить `sentinel_ping` и **точный новый префикс**
в `sentinel_capabilities(detail="full")`. При потере соединения во время
self-restart сначала проверить состояние — не повторять mutation вслепую.
Никогда не добавлять generic `sudo`, не менять `/etc` на `file_ops rw`
и не использовать другой actor/скрипт как обход запрета. При реальном
отказе sudoers/tool-security — `HARD_STOP` с классификацией по §19.6.
Эта запись документирует проверенный штатный канал, а не создаёт
автоматическое разрешение на будущие deploy/LIVE/Exchange mutations.

**Проверка точной команды SentinelX до запуска (OWNER DECISION 2026-10-24).**
Аккаунтный или интерфейсный режим «полный доступ» не является доказательством
`exec_mode=unrestricted` для конкретного подключённого host/agent и не
отменяет upstream tool-security gate ChatGPT/OpenAI. Читать фактические
`sentinel_capabilities(detail=full)` непосредственно перед нетривиальным
`sentinel_exec`: команда с префиксом `git` и команда с префиксом
`sudo -u cripta git` — **разные** записи allowlist. Разрешение одного
не доказывает разрешение другого; наличие `sudo -u cripta python3` не
даёт права запускать Git через Python/subprocess вместо отклонённого
префикса. При `command_not_allowed` фиксировать точный недостающий
префикс, ответ инструмента и дату без заявления, что сервер/сам GitHub
недоступен. Не подменять нужного effective actor управленческим
`sentinelx`, root или другим tool/transport ради обхода ограничения.
Специализированный структурированный read-only Git snapshot может быть
дополнительным наблюдением только в фактическом actor/security context,
но не заменяет обязательное Git forensic от `cripta` по §50.4.

Матрица маршрутизации:

| Задача | Инструмент | Фактический actor | Ограничение |
| --- | --- | --- | --- |
| GitHub `main` и документация | GitHub connector, `ref=main` | GitHub identity | Только remote — authority; SHA подтверждать отдельно |
| Состояние сервера, unit, PID | SentinelX `capabilities`, `service_status`, `exec: systemctl show` | `sentinelx` (management reader) | `active` != runtime behavior verified |
| Git forensic на source mirror | `sudo -u cripta env GIT_OPTIONAL_LOCKS=0 git -C /srv/cripta/source_checkout ...` при allowlist | `cripta` | Не выполнять root Git или команды, меняющие index |
| Protected runtime state | SentinelX `exec` с allowlisted `sudo -u cripta python3 -c '...'` | `cripta` | Только выборочные read-only операции и безопасный вывод |
| Research raw archives / dataset provenance (read-only) | SentinelX `exec` только через уже разрешённый `sudo -u cripta python3 -c '...'` с отдельным коротким smoke | `cripta` | Точный dataset path, `os.geteuid()` и `os.stat`/readability проверяются в ОДНОМ effective-actor context до SHA256/QC; обычный `stat` через `sentinelx` не проверяет доступ `cripta`. Не читать секреты, не расширять права, не обходить tool-security block |
| PostgreSQL read forensic | `sudo -u cripta python3 -c 'import psycopg; ...'` | Unix `cripta`, DB role проверяется `current_user` | Только SELECT/metadata; подключение к `dbname=cripta user=cripta` доказать smoke |
| PostgreSQL DDL/backfill | Approved migration rail | Exact authorized migration actor/role | Права и backup проверить до DDL; runtime `cripta` не подменяет мигратора |
| systemd/unit/path mutation | Approved server-management rail | `root` для exact OS steps | Actor/path matrix и explicit deploy approval |
| Runtime/research file writes | Approved service/installer/job | Exact service `User`, обычно `cripta` | §5.1 + §19.1–19.4; не наследовать права SentinelX |
| Торговая мутация | Только canonical Execution path | Real execution service identity | LIVE gates и explicit owner approval; диагностика прав их не заменяет |

Для `sentinel_exec` отправлять **одну разрешённую команду**: chained shell
`;`, `&&`, pipes, shell quoting и вложенный `sudo` могут быть отклонены
ещё policy/parser layer. Нельзя интерпретировать такой отказ как неисправность
Unix permissions. `script_run` также проходит отдельный host/product security
gate; его отказ не разрешает обходить policy либо менять `config.yaml`.

Рабочий read-only пример, проверенный 2026-10-15 на host `robot`:

```bash
sudo -u cripta python3 -c 'import os; print(os.geteuid()); print(os.readlink("/srv/cripta/runtime/current"))'
sudo -u cripta python3 -c 'import psycopg; c=psycopg.connect("dbname=cripta user=cripta"); print(c.execute("select current_user,current_database()").fetchone())'
```

Это **два независимых вызова**, не один multiline/chained `exec`.
Python/psycopg доступность, DB schema и права обязаны подтверждаться
в фактическом actor/interpreter контексте. В диагностическом выводе запрещены
secrets, env credentials, private tokens и персональные данные. Не открывать
целиком `/etc/cripta/*.env` ради проверки identity; читать только явно
утверждённые несекретные поля или использовать status metadata.

Для read-only dataset provenance **сначала выбрать actor из матрицы**, а не выполнять удобный host-level `stat` под actor управления. `whoami` в отдельном host-management вызове доказывает только actor того вызова; он не является проверкой доступности raw archive для `cripta`. Если конкретный `sudo -u cripta ...` вызов заблокирован OpenAI upstream, классифицировать его как `BLOCKED_UPSTREAM_OPENAI / RESEARCH_ACTOR_PATH_NOT_CHECKED`: исполнение на host не доказано. Автоматически не повторять вызов и не менять actor, payload или tool для обхода защиты. Новая попытка по отдельной явной команде владельца рассматривается по §19.6.1 при условии, что текущий tool-security gate допускает её; запрещённый платформой вызов не выполняется.

`Permission denied` классифицировать только после определения exact actor
и target path. Если `sentinelx` не может читать `/var/lib/cripta`,
сначала выбрать already-approved `cripta` read path, а не предлагать
`chmod/chown`, расширять sudo или изменять SentinelX policy.
Если ни один approved путь не существует: `BLOCKED` с exact отказом,
без самостоятельного расширения доступа.

Для любой mutation отдельно требуются `SCRIPT/SERVICE, EFFECTIVE_ACTOR,
READ_PATHS, WRITE_PATHS, CREATE_CHILD_PARENTS, RENAME_DELETE_PARENTS,
SYSTEMD_SANDBOX, DB_ROLE, EXPECTED_OWNER/GROUP/MODE/ACL, PREFLIGHT_COMMAND`;
затем §19.1–19.4 и server snapshot MAP §1.4. `ReadWritePaths=`
не доказывает Unix write permission. Успешный read-only smoke
не считается разрешением на mutation.

### 19.5.1 Долгие research jobs не привязываются к вызову SentinelX

SentinelX управляет краткими допустимыми preflight, job submit и status
запросами. Research/replay/OOS/long compute выполняется автономным
**долговечным server job** через существующий approved research intake/runner
либо отдельно утверждённый systemd service/job rail. Не держать тяжёлый
расчёт в длительном `sentinel_exec`/tool call: отключение/restart агента
или другой чат не должны завершать вычисление.

До запуска доказать exact actor/path/ACL/service sandbox, approved supervision,
параметры/source SHA, ID, logs/checkpoints/heartbeat/result manifest.
Tool timeout/disconnect = UNKNOWN до server PID/job/manifest reconciliation,
не новый автоматический запуск. Действующие tool-policy, writes и owner
approval не расширяются. Detailed owner: RESEARCH_COMPUTE §8.1.

## 19.6 Ошибки tool access — обязательная классификация, не server permission

Для каждого отказа фиксировать: точную операцию, actor, exit/returncode, исходное сообщение, достигла ли команда host, и `CHECKED HERE` либо `NOT CHECKED HERE`. Не говорить «SentinelX не дал доступ», если фактически ошибку вернул защитный уровень OpenAI.

| Наблюдаемый отказ | Доказанный уровень | Допустимое действие |
|---|---|---|
| `Этот вызов инструмента был заблокирован системами безопасности OpenAI` | OpenAI tool-security gate; host execution НЕ доказано | Записать факт; без обхода защит, без предположений о конкретном сработавшем правиле |
| `The tool failed internally` / connector internal error без security-denial token | Outcome и достижение target неизвестны; кандидат на временный transport/orchestrator failure, но не доказанный security denial | Сначала reconcile job/result/live state; затем bounded retry §19.6.1 только при безопасной повторяемости |
| `command_not_allowed` | SentinelX command allowlist / parser | Проверить capabilities/§19.5 и точную форму уже разрешённой команды; не расширять policy самостоятельно |
| `Permission denied` / `EACCES` из реального host stdout/stderr | Unix filesystem gate для конкретного effective actor/path | Read-only actor/path preflight; до mutation §5.1, §19.1–19.4 |
| `agent did not respond` / timeout / job_id | Неопределённый транспорт/исполнение; не доказан ни отказ Unix, ни падение host | Проверить job notifications, host/PID/result manifest; не дублировать тяжёлый job |
| HTTP `429` (подтверждённый rate limit, не quota/billing exhaustion), `500` / `502` / `503` / `504`, network reset, временная ошибка соединения GitHub/OpenAI API/другого API | Потенциально временный отказ; неизвестно, исполнен ли запрос | Сначала проверить фактический результат и `error.code`/`Retry-After`, затем bounded retry ниже, только если безопасно |
| `returncode=0` с корректным output | Конкретная команда завершилась | Не распространять этот PASS на другие paths/actors/mutations |

### 19.6.1 Ограниченные повторы временных отказов — OWNER DECISION 2026-10-23

**Различать временный сбой доставки/сервиса и явный запрет операции.**
Ранее успешно выполнявшаяся задача, включая одинаковый скрипт на разных
монетах, не считается неисправной только по одному отказу. Однако успех
для других монет также не доказывает, что текущий отказ — именно сетевой:
нужны точные tool/actor/path, код отказа и сведения о достижении host.

Отказ классифицируется машинным токеном из §19.6.3, а не свободной
формулировкой исполнителя. Пока exact class не установлен, mutation остаётся
`OUTCOME UNKNOWN`; независимая read-only/code/test работа продолжается, если
она не зависит от отклонённой операции и не меняет её actor/tool/transport.

Если отказ классифицирован как **временный transport/API/service failure**
(например подтверждённый временный rate limit `429`, HTTP `5xx`, network reset, временное отсутствие ответа),
для безопасно повторяемой операции сделать **до пяти повторных попыток
после исходной**, с возрастающими интервалами **10, 30, 60, 120 и 300 секунд**.
После каждой попытки проверить полученный ответ, а при неопределённом исходе
— durable result/job ID, манифест или фактическое состояние до новой mutation.
Это локальный backoff при временной ошибке инструмента, **не** разрешение
опрашивать длительные research jobs чаще периода, установленного
`RESEARCH_COMPUTE`, и не обещание background-контроля без рабочей задачи/канала.
Если tool/исполнитель не умеет выдерживать интервалы, нельзя подменять
backoff пятью немедленными вызовами; сохранить checkpoint и организовать
разрешённое отложенное продолжение.

Для **неидемпотентного** запроса (создание файла/заказа, Git commit,
research job, deploy, DB write и др.) timeout или потеря ответа означают
`OUTCOME UNKNOWN`, а не разрешение создать то же повторно. Повторять
проверку состояния можно; повторять саму mutation — только после
независимого подтверждения, что исходная не была выполнена, и после
повторной проверки actor/path/owner approval, необходимых для этой mutation.
Не восстанавливать «неудачную монету» новым run при существующих partial
artifacts, lock/job или завершённом результате.

**Автоматические повторы не распространяются** на:
- OpenAI upstream `BLOCKED_UPSTREAM_OPENAI`: выполнить запись отказа;
  **не применять автоматический backoff**. Отказ отдельного вызова не доказывает
  постоянную недоступность операции. Для нового явного распоряжения владельца
  действует ограниченный ручной retry ниже; не менять tool, actor, права,
  transport или payload ради обхода защиты;
- SentinelX `command_not_allowed`: проверить capabilities и документированную
  форму разрешённого маршрута, но не отправлять тот же отвергнутый вызов
  пять раз и не расширять policy самостоятельно;
- Unix `EACCES`/`EPERM`, отказ авторизации GitHub `401`/`403`, явный
  запрет ресурса: остановить mutation, зафиксировать точные права/условия;
  backoff без изменения причины не заменяет авторизацию.

**Ручной повтор по прямой команде владельца — OWNER DECISION 2026-10-24.**
Если владелец после отказа явно говорит «повтори», «попробуй ещё раз» или
эквивалентно распоряжается повторить **ту же операцию**, это однозначное
разрешение на одну новую попытку, без повторного запроса согласия и без
дискуссии о постоянной недоступности по единственному отказу. Сначала
проверить, не была ли предыдущая неидемпотентная операция уже выполнена,
и сохранить её exact actor/path/ref и результат. Затем **если текущий
инструмент и платформа позволяют отправить эту операцию**, сделать одну
обычную попытку тем же разрешённым маршрутом при всех остальных
действующих gates. Не изменять actor, payload, credential, transport,
полномочия или название операции для обхода tool-security. При повторном
явном security-denial остановиться, сохранить evidence и сообщить
`BLOCKED_UPSTREAM_OPENAI`; не считать это `EACCES` или постоянным запретом
всего GitHub/сервера. Owner approval не отменяет ограничений платформы,
не санкционирует deploy, migration или LIVE-arm.

После пяти исчерпанных **временных** повторов сообщить точный уровень
ошибки, проверенный результат или unknown outcome, уже выполненные
части, источник evidence и допустимое следующее действие.
Не утверждать, что GitHub недоступен, только потому что SentinelX
отклонил отдельную серверную команду: инструменты и уровни отказа
проверяются независимо. Не рекомендовать перезапуск агента без
доказательства именно agent failure.

Проверенная схема read-only: `sentinel_capabilities` → одна allowlisted `sudo -u cripta python3 -c '...'` команда → точный результат. Пример smoke: `sudo -u cripta python3 -c 'import os; print(os.geteuid())'`; ожидаемый uid проверять фактически, не считать постоянным. Длинные исследования — через утверждённый job/compute contract, короткий smoke и версионированный source; без нового обходного transport. Если OpenAI повторно блокирует разрешённую работу, сохранять обезличенные evidence для owner/support escalation; внутреннее правило блокировки неизвестно.

### 19.6.2 ChatGPT, OpenAI API и клиентская сеть — OWNER DECISION 2026-10-23

**Разделять четыре независимые границы доставки и исполнения:**

1. **Браузер владельца ↔ сервис ChatGPT/OpenAI.** Wi-Fi, провайдер,
   VPN, расширения и WebSocket могут нарушить отправку сообщения,
   отображение ответа и уведомления. Потеря клиентского соединения
   не доказывает сбой уже принятой серверной tool operation или
   исследовательского job; его исход устанавливается по result/job evidence,
   а не по состоянию UI.
2. **ChatGPT/OpenAI orchestration ↔ вызов инструмента.** Аргументы
   GitHub/SentinelX-инструмента формируются серверной средой ChatGPT,
   а не отправляются непосредственно из браузера владельца. Ошибка
   проверки tool arguments/schema, ошибка доставки tool result и
   OpenAI tool-security block — разные события. Внутренний точный
   маршрут OpenAI без trace считать NOT CHECKED HERE.
3. **OpenAI API, если он действительно вызывается в данном workflow.**
   Ошибка API/SDK/HTTP не тождественна сбою браузера ChatGPT или
   отказу стороннего инструмента. OpenAPI — название спецификации
   описания интерфейсов, не синоним OpenAI API. Нельзя приписывать
   каждому вызову ChatGPT или GitHub прямое обращение к OpenAI API.
4. **Tool connector ↔ GitHub / SentinelX / host.** Указывать exact
   connector, tool, actor, request/job ID, ответ и доказательство достижения
   target. Отказ SentinelX command_not_allowed не означает сбой GitHub;
   плохой Wi-Fi клиента не является доказанной причиной upstream tool block.

Для сообщения «неправильный запрос» / «ошибка OpenAI» зафиксировать
timestamp, участок, имя tool/endpoint (без секретов), исходное сообщение,
HTTP status, error.type/error.code, request ID, Retry-After (если доступны),
и достиг ли вызов target. Отсутствующие поля = NOT CHECKED HERE; не
приписывать ошибке HTTP-код только по формулировке UI.
Для клиентской сети использовать безопасную диагностику браузера и
официальную status-страницу OpenAI, но не выдавать догадку за evidence.

| Наблюдаемая ошибка | Классификация и действие |
|---|---|
| ChatGPT UI network error, WebSocket disconnect, пропажа ответа | Проверить связь и состояние чата/инструмента; до повторной mutation проверить результат на target |
| Tool schema/argument validation, HTTP 400 BadRequestError | Проверить имя инструмента, поля, типы, схему, размер запроса и допустимые параметры; неизменённый ошибочный вызов по таймеру не повторять |
| OpenAI API 429 c rate_limit_error / slow_down | Использовать Retry-After, снизить частоту; только для безопасных повторов применять §19.6.1 с учётом внутренних повторов SDK |
| 429 с credit_balance_exhausted, organization_spend_limit_exceeded, project_spend_limit_exceeded, organization_usage_limit_exceeded или иным quota/billing limit | Не transient: повтор без исправления лимита не поможет; самостоятельно менять credentials, project или billing запрещено |
| OpenAI API transport exception/timeout, HTTP 500/503 или иной подтверждённый transient 5xx | Проверить, не исполнен ли запрос; затем §19.6.1 и Retry-After, не дублируя job или mutation с неизвестным исходом |
| HTTP 401/403 или явный security denial | Записать точный уровень отказа и остановить запрещённую операцию; без смены actor, ключа, transport или маскировки payload ради обхода |
| BLOCKED_UPSTREAM_OPENAI | Не выполнять автоматический retry. При отдельном явном «повтори» выполнить процедуру ручной попытки §19.6.1, только если текущий tool-security gate её допускает; повторный отказ зафиксировать и остановиться |

Пять попыток из §19.6.1 — верхняя граница при доказанной временной ошибке,
а не требование повторять любой OpenAI-отказ. При Retry-After длиннее
базового интервала использовать не меньшую задержку; не умножать
повторы SDK и внешнего orchestration бесконтрольно. Если удерживать
backoff нельзя, сохранить checkpoint и использовать разрешённую
отложенную проверку. При результате SUCCESS продолжать с последнего
подтверждённого шага, а не перезапускать весь workflow.

Для публичной документации и Issue сохранять лишь безопасные
обезличенные evidence: время, доступный error code, request ID при
необходимости. Не публиковать API keys, cookies, auth headers, secrets,
полные приватные HAR/logs или токены.

Официальная техническая справка (не отдельный канон):
[ChatGPT errors](https://help.openai.com/en/articles/7996703-troubleshooting-chatgpt-error-messages),
[ChatGPT network](https://help.openai.com/en/articles/9247338-network-recommendations-for-chatgpt-errors-on-web-and-apps),
[OpenAI API errors](https://developers.openai.com/api/docs/guides/error-codes).


### 19.6.3 Машиночитаемая классификация и замещающее evidence — OWNER DECISION 2026-12-02

Controller/orchestrator обязан сохранять один из точных terminal tokens:

```text
TOOL_TRANSIENT
APPLICATION_BLOCKED
SECURITY_DENIED
OUTCOME_UNKNOWN
COMPLETED
```

Для каждого вызова сохраняются `operation_id`, tool/surface, exact actor,
payload hash без secret values, attempt number, started/finished monotonic time,
request/job ID, side-effect class, host reached (`YES/NO/UNKNOWN`) и result.
Retry budget определяется token, а не общим словом `BLOCKED`:

- `TOOL_TRANSIENT` — bounded backoff §19.6.1;
- `APPLICATION_BLOCKED` — причинный ремонт приложения, не blind retry;
- `SECURITY_DENIED` — без автоматического retry; после одной отдельно
  приказанной неизменённой попытки exact tool path прекращается;
- `OUTCOME_UNKNOWN` — только reconciliation, mutation не дублировать;
- `COMPLETED` — PASS относится только к exact operation/actor/target.

`SECURITY_DENIED` блокирует конкретную operation через конкретную tool surface,
а не автоматически всю задачу. Исполнитель обязан продолжить независимые
разрешённые read-only, forensic, source и test этапы. Нельзя менять actor,
payload, encoding, credential, transport или дробить операцию для обхода.

Если обязательное signed/read-only evidence недоступно агенту после повторного
denial, допустим независимый human-operated canonical proof. Человек запускает
утверждённую команду в каноническом runtime/venv; агент не управляет этим
запуском и затем проверяет только обезличенный receipt. Минимум receipt:

```text
generated_at_utc
operation / environment
non-secret account identity fingerprints
positions / open orders / pending commands
permissions / ARM / mainnet state
executable commit + executable SHA256
return code
receipt SHA256 / approved signature
```

Receipt не содержит API keys, secrets, auth headers, private-key material или
credential paths. Screenshot допускается только как дополнительное evidence и
не заменяет signed receipt. Заранее утверждённый narrow read-only attestor может
выдавать тот же receipt. Создавать/перенастраивать attestor или service rail
после denial исключительно для обхода exact block запрещено: это отдельный
owner-approved implementation/review/release cycle. До receipt dependent
production mutation остаётся `NOT VERIFIED`, но незатронутая работа не
останавливается.

## 20. Git sync — только exact changeset

Запрещено `git add -A` и `git add .`.

Обязательный порядок:

```text
status
-> classify
-> exact expected paths
-> exact hashes where meaningful
-> git add -- <explicit paths>
-> staged name/status check
-> staged diff --check
-> commit
-> push
-> verify remote SHA
```

Неизвестный untracked path = hard stop.

## 21. Publisher context и deploy-host разделяются

Repository mutation (add/commit/index/worktree) выполняется от repository owner.
Push выполняется из отдельно разрешённого publisher context.

Deploy-host НЕ обязан иметь GitHub write credential. GitHub `main` является publication authority; после публикации server operational mirror и локальное зеркало владельца синхронизируются существующими approved механизмами GitHub/server/local sync. Исполнитель не должен пытаться вручную мутировать read-only server checkout только ради доставки уже опубликованного changeset; он проверяет, что mirror дошёл до exact GitHub commit, а при задержке диагностирует штатный sync mechanism.

Нормальная роль production/deploy host:

```text
READ / FETCH / VERIFY RELEASE IDENTITY
+
DEPLOY / RESTART / VERIFY RUNTIME
```

Наличие GitHub write credential на deploy-host — отдельное security decision,
а не installer prerequisite.

Credential/key/SSH aliases, Deploy Key names и другие sensitive transport
details не являются канонической архитектурой и не хранятся в mandatory
pre-read.

При этом non-secret current production actor/path profile разрешён и обязателен
в `CURRENT_PROJECT_MAP §1.4`, потому что он нужен для безопасного server-side
authoring. Такой snapshot всегда датирован, считается operational state, а не
архитектурой, и перепроверяется перед mutation.

## 22. Push transport проверяется ДО commit/publish

Publisher context до publish проверяет exact:
remote/push ref, principal, non-interactive auth и remote SHA.

Если push transport не доказан, changeset не объявляется publish-ready.
Проверка deploy-host read/fetch identity выполняется отдельно и не требует
write credential.

## 23. Нельзя создавать новый credential без доказанной необходимости

Сначала выполняется read-only forensic существующих approved transports и
principals. Отсутствие credential у одного Unix-user не доказывает отсутствие
approved publisher context.

Новый credential создаётся только по отдельному security decision с минимальными
правами.

## 24. Privileged Git не является нормальным release path

Privileged transport допустим только как явно доказанный исключительный
publisher context и не должен выполнять add/commit/checkout/reset/worktree
mutation.

После такой операции обязательны ownership check, clean worktree и independent
remote SHA verification.

## 25. Source checkpoint не считается завершённым без remote verification

После push необходимо независимо прочитать GitHub `REMOTE_HEAD` и сравнить:

```text
REMOTE_HEAD == SOURCE_HEAD
```

Локальное сообщение `push succeeded` не заменяет отдельную remote verification.

## 26. Production checkpoint различает четыре версии

Нормальное сос…26363 tokens truncated…ть следующий пункт Fix list как
новую самостоятельную задачу; он проходит новый §52.1/§52.8 scope lock.

**Safety exception:** если попутно найден непосредственный риск открытой
позиции, необратимой Exchange mutation, credential compromise, corruption/data
loss или unsafe active writer, разрешён только минимальный bounded containment:
DISARM/close gate/stop unsafe writer/preserve existing protection/data/evidence.
Containment не даёт права сразу чинить второй defect; repair идёт следующей
отдельной задачей после безопасного checkpoint либо по явной reprioritization
владельца.

### 52.10 Serialized completion: deploy, runtime proof, stability, then next task

Patch/test/merge не закрывают CORE-задачу. Обязательная completion chain
(это gates задачи, а не замена process-state vocabulary из GLOSSARY §15):

~~~text
ROOT CAUSE DIAGNOSED
-> PATCH IMPLEMENTED
-> TARGETED + IMPACTED TESTS PASS
-> GITHUB MERGE / REMOTE VERIFIED
-> DEPLOYED EXACT RELEASE
-> RUNTIME LIVENESS VERIFIED
-> RUNTIME BEHAVIOR VERIFIED (если применимо)
-> STABILITY GATE PASS
-> COMPLETE / CLOSED
~~~

STABILITY GATE задаётся до mutation и должен быть проверяемым: relevant
service/owner health, отсутствие новых scoped faults/deadlocks/errors за
подходящий bounded cycle/window, выполнение acceptance path и сохранённый
rollback. Универсальное «подождали N минут» не заменяет event/cycle evidence.

Если behavior proof зависит от будущего события (например первого real fill),
задача остаётся незакрытой с явной пометкой awaiting runtime evidence.
Разрешены read-only наблюдение/forensic и safety containment, но **новая
независимая CORE mutation задача не начинается**, пока текущая не закрыта либо
владелец явно не прервал/переприоритизировал её.

После stable checkpoint применяется §40: STOP. Следующая разработка начинается
как новая задача, а не продолжение текущего changeset.

### 52.11 Audit coverage и owner-facing checkpoint

Любой audit/review перед формулировкой «готово», «всё нормально», «все проверки
пройдены» обязан показать границу покрытия:

~~~text
PROVEN CAUSAL PATHS
NOT PROVEN / NOT EXERCISED PATHS
RUNTIME LIVENESS
RUNTIME BEHAVIOR
OPEN BLOCKER / RISK
FIX LIST / TECH DEBT
~~~

Нельзя переносить PASS одного слоя на другой. В частности:
unit/integration/CI не доказывают production behavior; PREARM не доказывает
first fill/Exit/restart; systemctl active не доказывает service behavior.

Для долгой owner-visible разработки первый checkpoint содержит кратко:

~~~text
ПРОБЛЕМА
ЧТО ДЕЛАЮ
ОЖИДАЕМЫЙ РЕЗУЛЬТАТ
~~~

Каждый существенный checkpoint и финал обязан отвечать минимум:
ПОЧИНЕНО / НЕ ПОЧИНЕНО / ТЕКУЩИЙ BLOCKER / СЛЕДУЮЩЕЕ РАЗРЕШЁННОЕ ДЕЙСТВИЕ.
Промежуточный tool log не заменяет законченный статус.

## 53. Bounded runtime self-recovery — OWNER DECISION 2026-11-04 (Issue #415)

ARCH §54 разделяет OWNER authorization и technical readiness. Runtime recovery
не является deploy, fresh OWNER ARM или Strategy activation.

### 53.1 Recovery classes

Каждый автоматически восстанавливаемый service/unit обязан иметь reviewed
`RECOVERY_CLASS` и exact release-bound allowlist. Минимальные классы:

```text
SAFE_RESTART
STATEFUL_RECONCILE_RESTART
MANUAL_ONLY
```

`SAFE_RESTART` допускает bounded restart только когда service не владеет
неопределённой Exchange mutation и его state восстанавливается из durable
sources. `STATEFUL_RECONCILE_RESTART` требует перед resume новых Entry
обязательный post-restart reconciliation/identity/protection proof.
`MANUAL_ONLY` не перезапускается автоматически.

### 53.2 Runtime Recovery Supervisor и Recovery Broker

Behavior-health owner обнаруживает stale/blocked behavior отдельно от
`ActiveState=active`. При recoverable fault он создаёт durable recovery
operation. Отдельный least-privilege `Recovery Broker` может только выполнять
reviewed START/RESTART для exact allowlisted unit и exact loaded release.

Существующий §51 `Service Start Broker` остаётся START-only и не расширяется
молча. Recovery Broker — отдельная capability с отдельным allowlist/audit/
actor-path contract.

Запрещены arbitrary shell/unit, daemon-reload, permission repair, recursive
ownership changes, infinite restart loops и restart всего workflow от root.

### 53.3 Bounded attempts и escalation

Recovery policy обязана задавать finite attempts, backoff/cooldown, heartbeat
deadline и terminal `BLOCKED` reason. После исчерпания budget сервис не
перезапускается бесконечно; состояние сохраняется, OWNER получает точную
причину и evidence.

Process-alive не равен behavior-ready. Для hung-but-running service recovery
может быть инициирован только по exact behavior-health contract.

### 53.4 Automatic technical resume

После успешного восстановления Stable Control Core может восстановить только
`TECHNICAL_READY`/derived effective NEW Entry permit для того же exact
OWNER-authorized release/Strategy/account scope. Это не создаёт и не продлевает
execution permission или LIVE-arm.

Resume запрещён при OWNER DISARM, release/scope drift, unresolved ambiguous
mutation, unknown exposure, unproven identity/protection/Exit ownership или
текущем Entry-blocking lifecycle fault для affected scope (TC §4.13).
Historical OPEN/CRITICAL label либо delivery backlog сам по себе недостаточен.
После deploy/release change по-прежнему требуется
fresh explicit OWNER ARM.

### 53.5 Exit-first availability

Existing StrategyPosition, Exchange protection, reconciliation и Universal
Exit не выключаются техническим Entry block. Recovery план при открытой
позиции обязан отдельно доказать, что Exit owner/position supervision/private
mutation owner восстановлены; новая Entry остаётся BLOCKED до этого.

### 53.6 Required implementation evidence

До production cutover обязательны:
- writer inventory и removal/redirect всех competing gate writers;
- pure Stable Core transition/invariant tests;
- scheduler permutation/race tests;
- crash + hung behavior fault injection;
- bounded restart tests по каждому RECOVERY_CLASS;
- exact same-release automatic technical resume test;
- explicit negative tests: owner DISARM/release change/ambiguous mutation never auto-resume;
- open-position Exit continuity/restart-recovery test;
- shadow parity before mutation cutover;
- full quality + lifecycle/PostgreSQL CI;
- controlled deploy without automatic OWNER ARM.

Статус этой записи: CANON only; implementation remains pending.

## 54. Ввод scope-aware Entry admission — OWNER DECISION 2026-11-04

Owners: TC §4.13 (admission semantics), ARCH §55 (capability/ownership),
GLOSSARY (`ENTRY_BLOCKER`, `ENTRY_PREPARATION_WAIT`, `NON_BLOCKING_INCIDENT`).

1. До source mutation зафиксировать точные current checks/writers/consumers,
   affected scopes, причинную связь каждого blocker с текущим Entry и matrix
   ARCH §55.1. Не выбирать blockers по одному лишь тексту/severity старой ошибки.
2. Один canonical classifier/readiness adapter получает fresh typed evidence
   от прежних owners, публикует одинаковый scoped verdict для Dashboard, ARM,
   Entry и account Execution. Proof producers/Strategy/financial authorization
   не передаются этому adapter. Старые aggregate counters остаются diagnostic.
3. До снятия любого blanket check доказать новый consumer path и отсутствие
   capability gap. Не обойти gate через ручной ACK, UPDATE fault state, фиктивный
   delivery PASS, очистку исторических slots/reservations или permissive default.
4. Shadow parity обязан объяснять различия: исторический backlog допускает
   независимый текущий Entry только при доказанных текущих proofs; текущая
   ambiguity/protection/capacity/identity проблема не превращается в warning.
5. Негативные tests: stale/missing/unknown mandatory proof; uncertain mutation;
   slot/capital race; per-account/per-symbol isolation; unknown scope текущего
   риска; changed release/DISARM; blocked signal expiry/no late replay; старое
   critical notification не блокирует unrelated scope; ACK не разрешает вход.
6. Проверить полный путь StrategySignal -> durable Entry result -> scoped
   admission -> existing executor/protected position -> Exit; Entry block
   не прекращает сопровождение. Сохранять все old incident/delivery identities.
7. Scope check, quality/lifecycle/disposable PostgreSQL CI, verified release и
   независимый runtime readback обязательны. Нет deploy/OWNER ARM в docs changeset.

Текущее правило raw `pending_or_unacknowledged=0` в installed prearm producer
не исправляется записью этого контракта. Это известный implementation gap;
без tested replacement physical gate не обходится. Canon approval, source
implementation, deployment и фактический scoped behavior фиксируются отдельно.

Уточнение OWNER DECISION 2026-11-04 (TC §4.13.5): закрытые сделки влияют
на новые Entry исключительно через фактические HARD_STOP события применимого
SECOND48 exact StrategyVersion. Другие причины закрытия, UNKNOWN и неполная
атрибуция/история/доставка не являются admission blockers. Для них не требуется
отдельный proof отсутствия влияния. Текущие exposure/команды/ресурсы проверяются
независимо; исторические ошибки остаются видимыми без подделки фактов.

## 55. Trading contour verification after admission audit — 2026-11-05
Перед release проверить один и тот же account-state predicate из prearm и
реального candidate callback. Required cases: CLOSED-position old CRITICAL does
not veto; current/unknown position fault still blocks; temporary account refusal
persists a negative real attempt with no order/PAPER effect and commits source
cursor; next independent account proceeds; native/5m Exit still advances; source
or binding corruption still fails closed; no false OPEN or stale consent replay.
One-click modal must reflect exact request phases and actual final gate readback.
Source tests/prearm do not prove actual Exchange fill/TP/trailing. Real smoke
remains explicit owner-only diagnostic under TC §4.8, never automatic ARM.

## 56. Gateway-ready release / source repair — OWNER DECISION 2026-11-05

Scope: ARCH §58 / TC §4.16 five-step gateway plan. Docs publish first, executable
code/SQL/tests/installer in a separate core branch. No Strategy/Exit-policy rewrite.
Migration actor postgres owns correction schema/view and exact guarded repair;
cripta gets SELECT only on correction/view, retains SELECT/INSERT originals.
No UPDATE/DELETE/TRUNCATE grants. Exact original row precondition, preserved
original JSON/provenance, independent provider confirmations, idempotent rerun,
negative drift/unknown/exposure cases and disposable PostgreSQL proof required.
Installer runs migration after shared source schema; no ad hoc production UPDATE.
In-process preparation retry reads one newer exact-release durable readiness
request; only canonical coordinator writes that existing operation table.
Release acceptance requires installed/source/loaded identity, fresh source epoch,
all five candidate contexts and complete technical coordinator PASS with gate,
permissions and arms still OFF. Financial ARM remains separately owner-triggered.
CI must exercise the actual shared fault predicate from all execution boundaries,
closed-tail provisional/conflict cases, retry without automatic budget reset,
one-modal truth, immutable correction/read-view/permissions and migration rerun.

## 57. Resolved mutation recovery implementation — 2026-11-05

Owners: TC §4.17, ARCH §59. Docs before executable changes, separate docs/core
changesets. postgres installer actor owns additive SQL/function/audit schema;
cripta gets no direct DELETE/UPDATE on latch or audit history. Control script
uses installed exact release, connected explicit owner authorization, independent
signed-FLAT proof and a fresh read-only preflight; filesystem writes NONE.
Before mutation prove actual actor/function ACLs and state under §§5.1,19.1–19.4.
One SERIALIZABLE transaction rechecks exact latch epoch, account/UID/generation,
all-off authorization, CLOSED lineage and quantity-complete executions/current
fault classification; record original latch and proof before deletion.
Disposable PostgreSQL tests must cover successful real lineage, immutable audit,
repeat no-op, changed epoch, non-flat/stale/wrong identity, partial/missing/foreign
executions, unresolved commands, current/unknown fault and active gate/arm.
Existing diagnostic/WS recovery paths and Strategy semantics remain untouched.
Publish/install through verified release controller, then independently read
back latch removal, preserved position/history and technical readiness. Do not
claim a successful real Entry/trailing from this maintenance operation.

**Owner-approved 2026-11-08 native TakeProfit extension:** merge TC §4.17
and ARCH §59 canonical change first, then executable SQL/tests on a separate
`core/` branch. Preserve bot-command close path unchanged. For an exchange
native TP, require original protected trigger and proven `Filled` Bybit order
with exact account/connector, `positionIdx`, TP source markers,
reduce-only/close-on-trigger, distinct proven opposite-side executions and
full position quantity; reject ambiguous/foreign/partial/extra history,
StopLoss, manual or synthetic command. Same serializable SECURITY DEFINER
function and immutable audit. Mandatory disposable PostgreSQL positive and
negative tests, complete CI, owner-authorized reviewed migration/deploy,
postrelease runtime readback; no LIVE permission or Exchange mutation.

## 58. Observer PostgreSQL-first / independent Entry-Exit cutover — OWNER DECISION 2026-11-07

**CANON owners**: ARCH §60 — source/data/ownership and BEFORE→AFTER;
TC §4.18 — actual trading/admission semantics;
OBS §7.10 — physical observational duties; GLOSSARY §44 — exact
terms; INDEX §69 — routing. Эта секция управляет **процессом
внедрения**, не создаёт вторую архитектуру и не выдаёт LIVE rights.

Последовательные гейты (каноническое изменение утверждено владельцем,
но не даёт разрешение пропускать testing/release):
1. **Exact task discovery (§50.4)**: действующие Issue #470/#466/#469,
   PR #484 (scoped private IPC diagnostics), другие открытые ветки и
   server worktrees/dirty/lock/job; зафиксировать owner/consumer
   матрицу, exact GitHub main/base и исторические source epochs.
   Не продолжать через force/reset/нечётко совпадающую ветку.
2. **Manifest / read-only forensic**: по каждому active EntryPlan/
   ExitPlan/MFE и текущей открытой позиции проверить SQL real
   source row/count/UTC start/end, 5m/15m closed bars, PREV7D
   warmup/ATR seed, SECOND48 HARD_STOP, per-symbol native
   checkpoint, market publicTrade coverage, signed Bybit MAIN/SUB
   positions/SL/TP/orders. Отличать unknown/missing source
   evidence от реальной потери всех рыночных данных.
3. **Data producer/migration**: при необходимости только approved
   PostgreSQL actor; exact durable native journal schema, source
   ID/InstrumentIdentity, native seq/execId, unique key, raw
   amount bounds, retention by current consumer/open Exit and
   audit obligations, append-only lineage/QC. Перед изменением
   server-side writer проверить DEV §5.1/§19.1–19.4 и MAP §1.4:
   exact Unix actor/path/owner/group/mode/ACL/systemd sandbox,
   FS READ/WRITE/CREATE/RENAME/DELETE permissions, PG role/schema,
   resource/space/backup/rollback; source commit ≠ deploy.
4. **Bounded PG-first market preparation**: existing canonical
   `analytics.closed_candles`/effective correction view,
   `analytics.market_minutes`, actual SECOND48 ledger; REST
   only exact gaps with original timestamps/provenance.
   No duplicate MarketSource owner, per-Strategy candle copy,
   fabricated native seq, historical late real Entry order.
5. **Position-first protected runtime**: before admitting new
   Entry, prove signed private account/position/SL/TP/fills,
   ownership, MFE/Exit continuity and independent protected
   execution. Historical repairs run independently; OPEN
   source/Exit ambiguity stays blocked only in truly affected
   required dependency. Do not stop Exit to fix Entry.
6. **Scoped readiness parity**: old Observer/global gate →
   one canonical TC §4.13/§4.18 classifier with identical
   evidence for Dashboard, OWNER ARM and per-candidate
   Execution. Preserve financial issuer, mainnet DISARM,
   exact release/Strategy permission and account/slot/margin
   constraints. Only after full positive/negative parity
   may legacy global status-only veto be retired; never
   replace it with `True` default.
7. **RED tests before fix → GREEN**: disposable PostgreSQL
   exact native journal/checkpoint atomicity, restart and
   dedup of same-seq execIds, 21h gap with actual archive
   vs no authentic archive; closed candle and REST missing
   tail; deterministic no backdated execution; one account
   or instrument ordinary Entry denial does not kill
   global market transport/other consumers/Exit; first-fill
   partial fills and Bybit protection; source integrity/
   mutation ambiguity still fail-closed; exact release drift/
   lack of OWNER ARM blocks. Linux+Windows CI, static
   scope/capability review, shadow comparison, RUNTIME
   BEHAVIOR independent of systemd liveness.
8. **GitHub-first staged deploy**: CANON merge first →
   code/migrations reviewed & CI → exact installed release →
   observed source+DB+loaded+account/Exit evidence →
   scoped readiness canary → explicit owner financial ARM
   separately, never automatically. A draft PR or docs
   merge is not production behavior verification.
9. **Repair monitoring**: per source/symbol/account
   required/actual rows, freshness, REST attempts, bounded
   retry, source gaps, native journal/retention and storage
   growth, on-disk bytes and required Exit status; no
   runaway automatic 2s ERROR restart for permanent
   missing provenance, no auto-clear of durable faults.

`OWNER_DECISION=YES`; `CANON=AFTER MERGE`;
`IMPLEMENTATION_ACCEPTANCE=NOT YET VERIFIED`;
`DEPLOYED=NO`; `RUNTIME_BEHAVIOR_VERIFIED=NO`;
`LIVE_ARM=NO`.

## 59. Поэтапная консолидация MarketSource и всех trading consumers — OWNER DECISION 2026-11-10 (#470)

**Scope / order:** реализация ARCH §60.5 / OBS §7.10.5 / TC §4.19 в существующем Issue #470 **после** документационной ревизии. Операционная матрица конкретных сервисов — CURRENT_PROJECT_MAP checkpoint 2026-11-10. Не создавать параллельную ветку/повторный job для уже выполняемого #470/1; DEV §50.4 task discovery обязателен перед каждым scoped patch.

**Owner scope correction 2026-11-10:** R01–R05 текущее source-only implementation universe = ровно пять торгуемых `APTUSDT, ARBUSDT, DOTUSDT, INJUSDT, LTCUSDT`; не требовать 20-symbol producer/REST/WS/PG coverage и не запускать второй сбор «на перспективу». Все нужные feed families для этих пяти определяются manifest фактических потребителей, а не универсальным дефолтом. Старый MAYAK 20-symbol контур — отдельный существующий BEFORE consumer/capability: не выключать его, не урезать и не объявлять R11/R14 PASS до доказанного переноса или нового явного решения владельца. Эта коррекция не разрешает server ABI cutover, data purge, restart, owner ARM или Exchange mutation. Source-authoring и disposable tests допустимы без физического включения нового сбора.

Acceptance phases с отдельными объективными evidence и STOP при недоказанном replacement:
1. **Inventory BEFORE:** точные GitHub/source/installed/loaded/operational-delta SHA; systemd service → physical public/private Bybit connections → PostgreSQL read/write tables → decision consumers; active StrategyPlan/ExitPlan per symbol/timeframe/source manifest; pending and OPEN positions/Exchange protection from authorized signed owner; stage/dirty worktrees and existing PR/jobs.
2. **Capture capability matrix:** единственный Native MarketSource owner должен собирать весь required public feed union для Entry, Exit, MFE, MAYAK/Dispatcher and other approved market consumers. Exact topic/catalog, per-symbol cadence, spot/linear separation, raw native source identity, closed candles, optional OI/book/liquidation features and producer actor rights documented BEFORE service rewrite. Do not conflate native seq/execId with a one-second sampled ticker.
3. **PG common publication:** immutable canonical tables (native events and closed bars), additional typed PG facts, versioned `publication_id` read-model referencing originals, atomic ingest/checkpoint/publication, exact coverage/freshness/status manifest. DB actor, schema, migration, disk/WAL/retention/backup and rollback contract verified according to §5.1/§19/§50.5 before any write. No unbounded raw duplication.
4. **Entry cutover:** native PG delivery to Universal Entry Observer / Engine with post-commit wakeup and durable replay; common closed-bar geometry+ATR; integrate per-consumer current readiness. Entry Consumers keep existing decision/command PG contract, no independent market socket.
5. **Exit cutover:** same canonical native market facts for postfill/MFE and same closed bars for L5-3; independently preserve source/position Exit ownership, IPC first-fill proofs until tested replacement; avoid loss of live Exchange trailing/SL/TP.
6. **Execution and other public-readers cutover:** R1 independent REST kline geometry and P90 public lastPrice mutation check replaced with approved shared publication/current freshness safety equivalent, while signed account/private Exchange confirmation is unchanged. MAYAK raw spot/linear public WS, Position Supervisor REST ticker/orderbook/kline and related producer/consumer lines replaced only with demonstrably equivalent common-source capabilities and retained context/audit.
7. **Parity and fail-closed tests:** same immutable publication referenced by Entry and Exit, no two active public market writers for same identity, every original trade retained, closed bar consistency and seed parity, R1 invalidation, P90 first-fill/partial fill/MFE, 513+ same-seq IDs, 21–34h gaps, historical archive provenance, bounded restart, 0 current false READY, independent MAIN/SUB signed inventory/SL/TP and scoped negative isolation, 1s publication target with measured event→commit→decision p50/p95/p99 and pressure/WAL.
8. **Release and decommission:** docs CANON merge → reviewed minimal core slices/tests → GitHub protected main/CI → exact controlled deploy → source+loaded runtime behavior proof. Disable only duplicate market *capture capability* after every dependent Entry/Exit/other reader is served by equivalent replacement and OPEN position is protected. Separate management release consent vs owner financial LIVE ARM. Rollback may restore previous producer/consumer path without fabricating continuity; preserve old data/epochs.

**Must-not-remove capabilities:** independent credential-owning Private Runtime MAIN/SUB and signed Exchange truth; universal Entry/Exit decision ownership; durable command/execution ledger; account-scoped Lifecycle/Safety; strategy context producer MAYAK until its full market+feature capability has a proven replacement; and exact source/position/restart evidence. A daemon may become redundant only after BEFORE→AFTER producer/consumer accounting and runtime acceptance. `systemctl active` and PG source ingestion alone are insufficient.

`OWNER_DECISION=YES`; `CANON=AFTER_MERGE`; `SERVICES_REWRITTEN=NO`; `DEPLOYED=NO`; `RUNTIME_BEHAVIOR_VERIFIED=NO`; `LIVE_ARM=NO`.

### 59.1 Операционный roadmap R00–R14 и доказательный отчёт готовности

Канонический список стабильных этапов и поимённых сервисов — `CURRENT_PROJECT_MAP`, секция «Roadmap R00–R14: единая витрина». Точный GitHub task tracker: Issue #470; docs PR #557. Нельзя создавать второй аналогичный roadmap/status owner в GitHub или отдельный конфликтующий рабочий workflow.

Каждый последующий owner-facing статус миграции содержит:
- `CHECKED_AT_UTC`, exact `REMOTE_HEAD`, `SOURCE_HEAD`, `INSTALLED_COMMIT`, `LOADED_COMMIT` (если физически проверен), operational deltas и действительные Issue/PR/job IDs;
- компактную строку для **каждого R00–R14**, без пропусков, по шести колонкам: `C` canon в current GitHub main, `M` manifest/owner-consumer contract, `I` implemented and source reviewed, `T` targeted/CI tests, `D` exact installed release, `R` runtime behavior; статусы `PASS / PARTIAL / BLOCKED / NOT_STARTED / NOT_CHECKED_HERE / N/A`;
- один проверенный основной blocker и одно следующее разрешённое действие для каждого неготового критичного этапа. Если объём мешает, дополнительные объяснения только к изменившимся или заблокированным пунктам; **все идентификаторы R00–R14 показывать каждый раз**;
- всё ещё открытые реальные позиции и обязательства Exit/protection в отдельном current proof gate, без спекулятивных signed Bybit account reads или повторения ранее запрещённого upstream call.

Только `C=M=I=T=D=R=PASS` для *применимых* ворот и действительных upstream dependencies означает `READY`. Наличие старого функционального сервиса (`systemctl active`) не означает `I/T/D/R PASS` для нового MarketPublication consumer path. Текущий CI green на docs PR не означает торговую реализацию.

**Порядок milestone:** MS0 docs published → MS1 full consumer manifest/source parity → MS2 one common producer+PG-publication → MS3 independently protected P90 OPEN/Exit, other Exit → MS4 Entry and Execution → MS5 MAYAK/Dispatcher/Position/analytics/UI → MS6 no duplicate public decision readers and independent runtime/rollback proof. Последовательность не отменяет исходный приоритет семи задач Issue #470; самостоятельный технический shadow proof может выполняться раньше, но live Entry financial ARM запрещён до обязательного Exit.

При смене состояния компонента обновлять только после фактического evidence, с датой, точной release/SQL/query/log/proof и состоянием rollback. Unverified/degraded outcome остаётся `BLOCKED` либо `NOT_CHECKED_HERE`, не «почти PASS». No background promise: отчёт по обращению пользователя или через реально созданный отдельный notification/automation contract, без заявления о самопроизвольной отправке сообщений.


### 59.2 Поэтапное исполнение утверждённого roadmap без перескоков — OWNER DECISION 2026-11-11 (#470)

Для roadmap `UNIFIED_MARKET_PUBLICATION_20261110` владелец устанавливает
**строго последовательное продвижение R00 → R01 → … → R14**.
Текущий этап — первый этап, для которого не выполнена хотя бы одна
применимая приёмка. Предварительно подготовленный/merged код будущего
компонента остаётся технической заготовкой, не продвигает статус.
Один этап завершён только после доказанных C/M/I/T/D/R, либо обоснованного
`N/A` для конкретных gates. Запрещено переходить к следующему до
отдельного checkpoint закрытия предыдущего; при блокировке —
`HARD_STOP` на текущем этапе с точным вопросом владельцу.
Результаты фиксируются в единственном Issue #470, не создавая
параллельный tracker. Каждый owner-facing рабочий отчёт — полная компактная
матрица R00–R14 и точные изменения статуса, не только один/два пункта.

Это **правило управления задачей**, не изменение физической последовательности
работы собственного сервиса. Требования независимой защиты уже открытой
позиции по TC/ARCH/DEV и signed Exchange safety применяются в любой момент.
Техническая приёмка R07 не включает допуск новых финансовых Entry, если
обязательная R09/Exit protection ещё не проверена. При настоящей циклической
зависимости и конфликте с каноном — `CANON_CONFLICT=YES`,
`OWNER_DECISION_REQUIRED=YES`; не объявлять зависимость PASS фиктивно.

**R01 implementation contract (owner-approved 2026-11-11):** OBS
§7.10.5.1 и `operations/monitoring/required_public_feeds.json` задают
ровно 120 five-symbol per-consumer требований и source-only TTL/quality.
Его `M=PASS` требует exact checked-in source contract и полноту
BEFORE-анкет; `I/T=PASS` — valid parser/union/history/negative CI.
`D=PASS` означает проверенную **установку неактивного operator-owned
конфигурационного файла** в exact approved path, а `R=PASS` —
read-only parser/readback со стороны реального `cripta` actor,
с exact байтами и file identity; R01 не требует запускать R02–R05
producer union для физической приёмки конфигурации. При этом
`CRIPTA_SOURCE_UNION_CAPTURE=0`, source session/PID и LIVE остаются
неизменёнными. До установки: exact actor/path permissions, parent create,
atomic replace, ownership/mode, backup/recovery и approved management rail
по §5.1/§19.1–19.6, плюс affected security/Exits preflight.

Фактический проход R02 и native producer code upgrade остаётся отдельным
`NATIVE_MARKET_SOURCE_CODE_CUTOVER_RELEASE` по §50.5.1: original
5-symbol native cursors, GAP/rollback, independent signed OPEN protection,
loaded identity. Ни один R01 quality TTL не даёт права автоматически
менять Strategy Entry TTL/Exit action, MARКET prices or Bybit exchange.

**R04 progression correction, OWNER DECISION 2026-11-11 (#470):**
Для уже выполненного физического R04 действует более позднее точечное
уточнение OBS §7.10.5.5: владелец принимает измеренный ресурсный риск
под собственное операционное управление; дальнейшее расширение, очистка
или перенос дисков **не входят** в поручение ChatGPT и root free-space
forecast не является самостоятельным блокером закрытия R04. Собрать
объективный R04 C/M/I/T/D/R checkpoint по выполненному source/quality/
Observer/safety evidence и только после защищённого канонического merge
снять старый дисковый STOP. Фактические ENOSPC/DB failures остаются
fail-closed. R05 начинается отдельно и не активируется автоматически;
полная приёмка R05, все consumer и LIVE gates сохраняются.

### 59.3 R04 сопутствующее сокращение MAYAK 20→7 — owner-approved release boundaries (2026-11-11, #470)

Действующий **MAYAK v2** допускается переключить со старого 20-symbol observation universe на ровно `APTUSDT,ARBUSDT,DOTUSDT,INJUSDT,LTCUSDT,BTCUSDT,ETHUSDT`. Пять native/R04 symbols не расширять; R05 publication остаётся inert до своей отдельной приёмки. Implemented config/code обязаны брать один exact validated symbol set; избыточные default/EnvironmentFile/overrides и duplicate subscriptions не должны молча возвращать 20 symbols.

До физического изменения: DEV §50.4 сверить branch/job/dirty/worktree; current actual `cripta-mayak-v2.service` unit/environment и `MAYAK_V2_SYMBOLS`, code load/release identity, 20→7 consumer dependency matrix, source/fault epoch, last immutable snapshot and BTC/ETH anchors. RED→GREEN тесты exact seven/13 exclusions, duplicate/unknown symbol rejected, source subscription budgets (SPOT 10 and LINEAR 30), first WARMUP and Dispatcher context/coverage. Controlled management release/rollback, observed PG/status/quality and independent signed Exit obligations mandatory; no direct unreviewed unit edit, restart or new writer. Changing a running native producer in the same full release still requires §50.5.1 source GAP/cursor evidence.

Owner tolerates finite storage growth and authorizes a smaller incoming panel, **not** corruption or unbounded disk exhaustion: production PostgreSQL/WAL/backup capacity, actual new R04 write rate and safe bounded retention remain real preflight gates. No speculative deletion of already stored context/irreplaceable trade records; separate provenance-preserving archive/purge after checked readers and backup only. No release invocation from mere documentation/source sync. `OWNER_DECISION=YES`; `MAYAK_SCOPE_AFTER=SEVEN`; `SOURCE_NATIVE_SCOPE=FIVE`; `DEPLOYED=NOT_VERIFIED`; `LIVE_ARM=NO`.

### 59.4 R06 fresh-publication Entry consumer cutover — OWNER DECISION 2026-11-12 (#470)

Уточнение OBS §7.10.5.6 заменяет прежнюю гипотезу «полный no-order replay всей старой сессии» в плане R06. Выполнить **один end-to-end scoped проход**: проверка current R05 publication и exact P90 5m/15m/ATR, positive+negative parity, новый idempotent cursor-bootstrap только после отделения старого Entry source и authenticated safety, затем release/rollback и runtime. Стартовать с будущей новой 5m publication, не с Observer technical ACK. Сначала source/canon/negative PG16 тесты, затем защищённый GitHub, управляемый релиз, actual source/installed/loaded + runtime QC. Если физический gate FAIL, оставаться SOURCE_ONLY/old-path безопасно, не делать partial silent cutover. Условия actor/parent permissions, signed OPEN/pending и STOP до первого filesystem write по §5.1/§19, §50.4/§50.5.1 остаются обязательными. Действующий R07 и LIVE не включать.

### 59.5 R07 cross-owner transaction serialization — implementation/release gates 2026-11-14 (#470)

ARCH §60.5.2 владеет contract, TC §4.19.1 — financial/Exit separation, OBS §7.10.5.7 — MarketSource producer. Implementation order: (1) current exact GitHub main + DEV §50.4 active worktree/job discovery, (2) preflight actual `postgres` migration actor versus `cripta` runtime DB privileges, service effective Unix actor, table/index/trigger dependencies, installed/loaded release, signed OPEN Exit and backup, (3) reversible additive PostgreSQL DDL guard **only** via approved `postgres` migration channel, (4) independently attest enabled trigger and key version under SELECT-only runtime access while preserving existing source journal/old producer compatibility, (5) deploy exact Consumer source under release controller after full CI and mainnet disarm proof, (6) two-connection race tests/MAIN and N SUB/producer GAP/restart and independent Exit runtime evidence, (7) separate explicit owner ARM remains REQUIRED for any later financial test.

Consumer также берёт source table `ROW EXCLUSIVE NOWAIT` в command transaction, а не `ACCESS SHARE`: первый совместим с обычными INSERT/UPDATE и другими Consumer, но блокирует concurrent `DISABLE TRIGGER` DDL. Для table-lock нужны уже предусмотренные SQL grants роли `cripta`; это read/lock operation без записи и **не причина** выдавать новые права. The SourceEpoch guard cannot reuse source producer's existing lifetime advisory lock; source epoch transition acquires EXCLUSIVE transaction lock, Consumer acquires SHARED inside command transaction **before** last proof, while a shared row lock protects exact R06 checkpoint until command commit. Fail-closed if guard absent, disabled or mismatch, no advisory lock, timeout/deadlock or unknown commit. Source owner retains UPDATE rights needed for journal state; Consumer receives no new grants; do not try migrating production DDL with `cripta` when `postgres` is authorized. Source/Runtime actor permissions and production ACLs are verified at their respective stages, not inferred from synthetic fixture. Migration SQL must never be triggered automatically by source sync, CI or service restart. Explicit owner trigger only after maintenance and releases; no stateful production DB action from this documentation.

Full R07 `C/M/I/T/D/R=PASS` needs both source/canonical and physical release proofs; an offline R07 CI green never closes D/R, never advances R08 and never arms Exchange. R06 source-only remains NO-ORDER until separately approved financial producer and Exit protection.



### 59.6 R11 seven-symbol MAYAK observational capture/consumer release — OWNER DECISION 2026-11-14 (#470)

ARCH §60.5.1.1 и OBS §7.10.5.8 разрешают ровно BTCUSDT/ETHUSDT только как R11 MAYAK observational anchors в **существующем single-owner** MarketSource, в дополнение к пяти P90 instruments. Ни P90 native trading journal/Entry/Exit/Execution Strategy universe, ни signed Bybit private truth, ни LIVE-arm не расширяются. Одна проверенная source configuration объединяет exact five trading requirements и отдельные BTC/ETH MAYAK-only requirements; запрещено выдавать BTC/ETH trading consumer requirements или включать без exact manifest/fingerprint.

Gate: (1) full #470 PR/worktree/writer/job continuity, (2) isolated additive source-only manifest/parser/event/PG16 schema and original publication tests, provider sequence/epoch reset/GAP/REST failures, (3) readonly DB preflight and no-start migration only authorized `postgres`, native effective Unix `cripta` write permissions, backup, capacity and rollback, (4) controlled SINGLE native producer ABI/source epoch transition with five trading cursors intact, (5) MAYAK & Dispatcher seven-coin feature equivalence against original feeds; BTC/ETH anchoring, 5–900s causal features, WARMUP and config_fingerprint, source/no-source negative and restart/lag tests, (6) only then controlled MAYAK public WS retirement with safe rollback, same source/installed/loaded identities and signed independent OPEN protection. Trade and financial-arm changes require **another** owner decision. No silent release or DDL from GitHub docs PR. R11 CLOSED only with C/M/I/T/D/R proven; separate R14 final consolidation not implied.


### 59.7 P90 source→consumer→Execution→Exit→Gateway: постоянная причинная карта и release gate (OWNER DECISION 2026-11-19, #865)

**Канонический owner и основание.** Владелец требует иметь в действующей
документации не сокращённый обзор, а полную прослеживаемую схему всех
P90 производителей, потребителей, разрешений, таблиц, IPC, блокировок,
доказательств и переходов. **До** production cutover кандидат должен
проходить серверные интеграционные тесты по этой схеме. Источник точной
торговой семантики, защиты и подтверждённых лимитов — TC §7.6.5,
§4.8–4.8.4 и §4.15; архитектурные границы — ARCH §7.1, §60;
контракты source — OBS §7.10; DB/Unix/agent — SECURITY, DEV §5.1/§19,
текущий actor/path — MAP §1.4. Эта секция — canonical owner
**связей и предрелизного доказательства**, НЕ новый финансовый writer.
Исходная инвентаризация выполнена по GitHub main
`f20270e835202d5609e7a7b980d8e6565903d261` (датированный
source checkpoint от 19.11.2026; не вечное требование LOADED_COMMIT).
Issue #865 — evidence / историю отказа; содержимое таблицы в Issue не
второй authority. После изменений topology эту таблицу менять вместе с
целевым кодом, до разрешения merge.

#### 59.7.1 Схема направленных потоков

~~~text
Bybit PUBLIC LINEAR (5 symbols) [без credential]
 -> A. Native MarketSource один active producer/PG advisory lock
 -> B. Immutable original trades + current/closed MarketPublication, epoch
      |-> C. R06 SOURCE_ONLY Observer/candidate (NO ORDER)
      |    -> D. MAIN/SUB Universal Entry (financial)
      |    -> E. Entry admission, slot/capital, request, command
      |    -> F. MAIN/SUB Private Runtime -> Bybit real order/fill
      |    -> G. signed initial SL/TP and StrategyPosition OPEN/PROVEN
      |                              |
      |                              +-> L. First-fill 15-sec Exit
      |                              +-> M. opted-in persistent TRAIL035
      |                              +-> N. continuous R06 Exit/MFE/5m
      |-> H. immutable post-fill R09 source -----------L
      |-> I. fresh R10 execution quote (<2s) --------M
      |-> J. native MFE+closed 5m --------------------N
Bybit PRIVATE MAIN / SUB
 -> K. credential-bound Private Runtime signed position/order/IPC
      |-> G (SL/TP proof)
      |-> L/M (exact account, positionIdx, SL/TP, pending, freshness)
L/M -> O. Exit Engine + Execution Port -> Exit Decision/Request
    -> P. account Private Runtime Bybit trading-stop POST
    -> P2. signed /v5/position/list readback + protection evidence
N   -> O (dynamic Exit observations/decisions)
L/M/N/P2 -> Q. Universal Exit Consumer status aggregator
Q + P2 -> R. Lifecycle/Position/Safety owners and faults
Q/R + MAIN/SUB Entry/source/ARM -> S. Runtime gate for NEW Entry
Q/R/source/Private + release -> T. Dashboard prearm and explicit OWNER ARM
GitHub protected main -> U. Verified candidate -> pre-release tests
 -> Release Controller -> installed/loaded runtime -> all A..T
~~~

**Не путать владельцев.** R06 SOURCE_ONLY не владеет Entry order,
Observer не открывает Exchange. Credential-free Exit не выполняет
Bybit POST непосредственно. Dedicated MAIN и SUB Private Runtime
не взаимозаменяемы. MAYAK/Dispatcher в P90_MINIMAL остаются
`PAUSED_BY_DATA_SCOPE` и не являются emergency источниками.
`Claim heartbeat`, положительный `ExitDecision`, Exchange ACK и
фактический signed readback `trailingStop>0` — **разные** доказательства.

#### 59.7.2 Матрица событий, IPC, таблиц и ownership

| ID / событие | Истинный writer / конкретный исполнитель | INPUT → OUTPUT: database / IPC / файл | Точный gate и lock | Следующий consumer / обязательное свидетельство |
|---|---|---|---|---|
| A. Public source | `cripta-native-public-trade-source.service`, `operations/monitoring/native_public_trade_source.py` | Approved Bybit publicTrade / candles → оригиналы и `analytics.native_public_trade_source_sessions` | Один физический producer, PG lock, source epoch, no second WS | B/H/I/J: по 5 LINEAR instrument, sequence continuity и source identity |
| B. Publication | Native MarketSource / единственный PG writer; `public_market_source_union_capture.py::_ScopedStatePipe`, `market_publication.py::publish_market_source_second` | `analytics.public_market_source_seconds` → immutable `analytics.market_publications`, exact session/producer_commit/frame; P90_MINIMAL scoped book/ticker loss → cutoff → successor publication | Один внешний committed PG boundary (`autocommit`, IDLE, не savepoint); field-time/TTL и original-to-publication provenance. Native FIFO сохраняется; `_publication_lock` → queue lock сериализует discard и outer COMMIT (не SELECT/INSERT). Pending loss с pre-loss ref → rollback/retry. Успешный overflow enqueue ждёт нового committed publication_id, boundary после loss-second, affected ref absent либо proven post-loss; ON CONFLICT не ACK. Wait fence ≤0.25s, receipt ≤3s; typed timeout → stop reader, durable GAP перед same-process reconnect; если writer не завершил GAP/failure path за 3s, только public producer fail-stop exit 70 → existing systemd restart и new epoch под PG advisory lock. Unknown COMMIT не replay; при недоступном PG durable GAP остаётся NOT VERIFIED до recovery. | C/I/J и Position R12: новый RR snapshot после successful overflow не принимает pre-loss affected ref; unrelated native/other dataset сохраняются, existing TTL unchanged; ранее начатый RR snapshot не отзывается задним числом. Actual PG16 rollback, commit-first consumer, timeout/GAP and recovery regressions + server candidate/runtime proof |
| C. No-order Entry facts | `cripta-universal-entry-observer.service`, R06 source-only | R06 PG native future-only candidate, `strategy_entry.p90_scoped_native_consumer_checkpoints` | Только чтение verified source, никакого financial request, нет historical replay | D: current future-only signal + causal refs |
| D. Financial Entry | MAIN и SUB `cripta-universal-entry-consumer*.service`, `r06_financial_promotion.py` | Candidate + `strategy_entry.p90_r06_financial_promotion_checkpoints` → `strategy_entry.execution_requests` | MAIN/SUB strategy binding, account ARM, mainnet=ON, permissions, future-only baseline, SECOND48 | E/F: одна законная новая заявка со ссылкой на publication |
| E. Slot & capital | Universal Entry admission, bound account | `runtime.capital_reservations`, `runtime.exchange_position_slot_claims`, request/dispatch | Строгий однонаправленный one-way slot, 10 USDT, isolated 1x, MAIN cap 20/SUB cap 30; pending/unknown prohibit duplicate | F: idempotent account-scoped command без второй позиции |
| F. Bybit Entry | `cripta-private-runtime*` с credential MAIN/SUB | `runtime.trade_commands`, Bybit order/fills, `runtime.position_ownership`, `runtime.hot_positions` | Сверенная credential→connector→TradingAccount, actual fill vs ACK, account lock/reconcile | G: OPEN/PROVEN, fill_price, qty, positionIdx, order/fill provenance |
| G. Initial protection | Тот же credential private owner | Bybit Full SL/TP → `runtime.position_ownership.initial_protection_evidence`, `initial_protection_confirmed_at`, durable opted-in policy | Signed Bybit position/orders, qty/idx/side, reduceOnly/closeOnTrigger; no ACK-only proof | H/K/L/M/N: защищённая позиция и immutable ExitPlan |
| H. Immediate original source | `p90_real_independent_exit.py`, R09 postfill source | Immutable postfill original source window | 15 секунд от protection, exact epoch and time coverage; stale=typed refusal | L: доказанная граница first-fill, не бессрочное удержание owner |
| I. Current executable quote | `r10_execution_publication.py::read_r10_execution_quote` | `analytics.public_market_source_seconds` в REPEATABLE READ READ ONLY | ONE ACTIVE source session, same publication, LTP/bid/ask field age ≤2s, no invented timestamp | M/P: свежая безопасная цена для активации TRAIL035 |
| J. MFE & 5m | Native originals + `p90_r06_exit_owner.py` | `strategy_exit.exit_observations` high-watermark and closed 5m | One causal per-boundary progression, immutable source lineage | N: continuous RAW L5-3 exit независимо от slow firstfill |
| K. Signed private | MAIN/SUB `private_runtime.py` signed IPC via `P90PrivateProofClient` | Bybit position/list, orders, account mode/UID → account-specific proof | Correct actor/credential, connector, qty/side/idx/SL/TP, source epoch, pending mutation, freshness | L/M/P: matching public/private at same temporal snapshot |
| L. First-fill TRAIL035 | `p90_real_independent_exit.py::run_p90_exit_once` from Universal Exit consumer | G+H+K → ExitObservation/Decision/Request, `runtime.connection_events` refusal | Account advisory + position row lock; 15s immutable window; typed `FIRST_FILL_UNVERIFIED` | O/P: durable result; expiry does **not** terminate M/N |
| M. Persistent TRAIL035 | `p90_real_persistent_trail.py::run_p90_persistent_trail_once` #860 | Opted-in OPEN position + I + K + second independent signed re-GET → current observation | Same account-first lock; exactly approved new-fill marker, no unknown/pending child command, no original-source substitute | O/P: one SET_TRAILING or typed BLOCKED, no blind re-POST |
| N. Continuous Exit | `p90_r06_exit_owner.py::run_p90_r06_exit_once` | `runtime.position_exit_claims` heartbeat, `strategy_exit.exit_observations`, dynamic 5m TP | Account+position lock and immutable ExitPlan; heartbeat does **not** prove native trail | O/Q/R: continuously PROVEN ownership and causal MFE/exit |
| O. Exit decision | Universal Exit Engine + `p90l90_real_exit_execution.py` / ExecutionPort | Observation+ExitPlan → `strategy_exit.exit_decisions`, `strategy_exit.execution_requests`, `runtime.trade_commands` | Account/position lock, protection/identity & pending guard, release/source/fingerprint | P: queued exact account command with no double execution |
| P. Bybit trailing | Credential-bound Private Runtime SET_TRAILING handler | Bybit `POST /v5/position/trading-stop` Full idx0 distance/tick → signed GET `/v5/position/list` and protection evidence | Validate qty/side/SL/TP before+after; confirm `trailingStop>0`, unknown ACK needs reconcile | Q/R: Exchange-confirmed independent native trail, not just ACK |
| Q. Exit overall status | `universal_exit_consumer.py::run_once/_p90_status` | L/M/N status → `/var/lib/cripta-p90-r06-exit/status.json` | Separate `firstfill`, `recovery`, `continuous`, `trailing_confirmed` obligations; no false READY | R/S/T: documented state with release, freshness, actual protection |
| R. Safety/lifecycle | Lifecycle/Position Supervisors | `runtime.lifecycle_faults`, `runtime.effective_protection_evidence`, `runtime.position_exit_claims` | Detect absent SL/TP, stale/missing Exit claim, changed position qty; false old fault != new scoped failure | S/T: durable fault & updated protection, no silent clear |
| S. Gate for new Entry | `release_arm_safety.py::check_release_arm_invariant` / guard | Owner readiness → `control.release_arm_incidents`, `control.execution_gate_events`, `control.execution_gates` | Fail closed on actual hazard; stop NEW Entry, do not cancel existing Exchange protection/Exit | T: scoped reason, exact source/account/owner proof |
| T. Owner Gateway | Dashboard `p90l90_real_prearm_evidence.py::prepare_p90l90_real_v3_prearm_evidence` | Service+current/flat/ARM/account/source/Exit evidence, staged gate | Current strict flat state: fresh exact `READY_FLAT` and both accounts FLAT; OPEN-position rearm is separate TC/ARCH owner contract | Authenticated OWNER ARM only after full independent technical readiness |
| U. Release owner | GitHub protected main → `cripta-release-controller.service` / verified installer | Exact immutable candidate `/srv/cripta/runtime/releases/<SHA>` before symlink → installed/loaded runtime | Hash/CI/rollback/source ABI, candidate test *before* service stop, no auto ARM | All A–T match candidate commit; postrelease behavior and signed proof separately |

#### 59.7.3 Точные разрывы #865 / запрет «просто подправить статус»

1. При первом DOT fill/SLTP firstfill был `P90_FIRST_FILL_EXIT_UNVERIFIED`,
   потом `P90_REAL_EXIT_FIRST_FILL_ORIGINAL_SOURCE_WINDOW_EXPIRED`. Для
   постоянного M нужно получить actual current source+private proof, а
   не повторять expired H или менять 15s.
2. M даёт `R10ExecutionPublicationUnavailable`, `CURRENT_PROOF_STALE`,
   `PRIVATE_IPC_POSITION_INTERNAL_UNVERIFIED` в отдельных попытках.
   Нужен один same-cycle источник/приватное доказательство с точной
   кодовой точкой отказа. Изолированный SELECT не доказывает то же событие.
3. #860 unit test строил заранее согласованные объекты quote/private.
   Он не проходил реальную цепочку I+K→M→O→P→Bybit signed readback.
4. Существующий `p90_firstfill_blocked` способен поставить общий
   `P90_R06_EXIT_OWNER_BLOCKED` при живом N; L,M,N,P — независимые
   obligations. Объявить READY только по живому N при неподтверждённом
   TRAIL035 запрещено.
5. `READY_FLAT` Gateway и `RUNNING` для OPEN позиции — разные
   predicates; не менять AUTH/ARM из-за ошибки диагностики.
6. Успешный §4.8.3 diagnostic REAL в MAIN/SUB (10 USDT/1x, SL/TP ±0.2%)
   доказывает *общий* контур, но не P90 TRAIL035. TC §4.8.4
   подтверждает этот account scope без автоматического Bybit POST.

#### 59.7.4 Серверный pre-release test rail и доказательные уровни

**Owner-решение:** не использовать один GitHub CI или flat prearm как
основание готовности к торговому релизу. Код-кандидат должен проходить
обязательную серверную проверку *до* остановки любых работающих CORE units,
до миграции production PostgreSQL и до переключения symlink.

~~~text
reviewed branch + GitHub CI
  → protected main / exact SHA+tree
  → immutable candidate /srv/cripta/runtime/releases/<SHA>
  → candidate runtime .venv (фиксированные hashes)
  → C0 source graph + C1 deterministic integration tests
  → C2 independent PostgreSQL16 + restricted role + mock AF_UNIX (mandatory)
  → FAIL/BLOCKED: release stops BEFORE service stop/DB migration
  → PASS: штатный Release Controller may deploy with all original gates
  → actual signed postrelease readiness (MAIN/SUB, Entry, Exit, status)
  → only separately approved LIVE diagnostic / genuine eligible P90 fill
  → C3 signed Exchange fill/protection/trailing/close behavior and stability
~~~

**Test levels, not interchangeable:**
- `C0_SOURCE_GRAPH`: executable candidate source graph, named owner/function/
  state keys, candidate commit identity; no running process needed.
- `C1_CAUSAL_SIMULATED`: candidate Engine + mock original public quotes,
  signed-private IPC and fake Exchange with separate actors; firstfill success
  and expiry→recovery, no fresh quote, bad UID/qty/SLTP, pending/unknown
  mutation, denied trailing readback, repeated call, two-account isolation,
  continuous Exit and runtime-gate status checked. It is TEST, not Bybit.
- `C2_DISPOSABLE_PG`: отдельный Unix-user `cripta` PostgreSQL 16 cluster
  на private AF_UNIX socket, физический `PGDATA` вне production; fixtures
  с ограниченной DB role `cripta` и test-admin `postgres`, два независимых
  соединения, настоящий R10 READ ONLY, реально конкурирующие account locks,
  pending/unknown Exit и настоящая AF_UNIX передача между тестовыми процессами.
  Producer IPC использует **синтетический** private response: C2 проверяет
  клиент, peer/nonce/binding и отсутствие поддельного Exit, **не** реальные
  signed Bybit GET. Fixture покрывает выбранный subset таблиц; полная
  production-equivalent schema и PRIVATE worker credential behavior пока
  `NOT EXERCISED` и не могут наследовать PASS от C2.
- `C3_LIVE_EXCHANGE`: owner-authorized real MAIN/SUB diagnostic 10 USDT/1x
  via *existing* TC §4.8.3 authenticated route, **or** authorized genuine
  P90 trial for actual TRAIL035 (different contracts), with signed Bybit
  pre/post readback; never estimated from C1/C2. New external real
  accounts require separate owner scope. No arbitrary command can fake owner
  action, and no mainnet mutation from CI.

**Execution owner and locations:** versioned source files are
`operations/infrastructure/p90_causal_release_preflight.py`,
`operations/infrastructure/p90_causal_pg16_testenv.py`,
`tests/test_p90_causal_release_preflight_865.py`,
`tests/test_p90_causal_pg16_865.py`. The verified installer must archive
and Git-blob-verify BOTH test files along with `src/` and `operations/`;
source-checked runner from exact candidate executes under `runuser -u cripta`
in `/srv/cripta/runtime/releases/<SHA>`, after candidate locked `.venv`
build and BEFORE managed service stops, production SQL or runtime symlink.
Both C0/C1 and the C2 PG source/role/lock/mock-peer suite are mandatory;
no `pytest` system dependency; `PYTHONDONTWRITEBYTECODE=1`.

**Exact testenv actor/path contract (DEV §5.1):**
- effective Unix actor = `cripta` (checked UID 107 on robot); test-cluster
  internal **only** PostgreSQL test-superuser role = `postgres`, restricted
  test runtime role = `cripta`. Production `postgres` OS actor and DB
  `cripta` are never invoked or granted permissions by this runner;
- READ = exact candidate code+tests, verified candidate `.venv`, PostgreSQL
  binaries `/usr/lib/postgresql/16/bin/{initdb,pg_ctl,postgres}`; no Bybit
  credentials, no production PostgreSQL socket, no `runtime/current`
  imports inside verified release;
- WRITE/CREATE = **only** own `/data/cripta/research/testenvs/p90_causal_pg16/`
  directories `cluster/`, `socket/`, `logs/`, `runs/`, `.c2.lock` and
  audit temporary JSON; all created by `cripta` mode 0700/umask 077;
- RENAME = own runs `.tmp` to `.json` via atomic `os.replace`;
  DELETE = disposable `cripta_integration` **test-cluster** database on
  verified same PGDATA and its fixture rows, and consumed manifest tmp
  only; cluster files are retained as testenv, no production path touched;
- network = PostgreSQL `listen_addresses=''`, test-only private Unix socket
  under mode-0700 root at port 6546, no public TCP; fake P90 private IPC
  uses random **synthetic** account identity and Linux abstract AF_UNIX;
  systemd `Sandbox` = not a new unit, running as the bounded release child;
- before any test DB destructive create/drop, compare `SHOW data_directory`,
  socket, port, no TCP, PG16 version and test role. Strict single-run flock;
  if existing test cluster running or identity unknown, STOP and reconcile;
  PG cluster stops in `finally` and manifest records its stopped state.
  No recursive mode change, no root actor for test workload.

The test checkout in RESEARCH is evidence only and never a release authority;
source SHA, testenv manifest and actual host result must be distinct.
The runner does **not** install or restart production PostgreSQL and does not
run REAL Bybit. Any missing test file/dependency, failed assertion, stale
source or unexpectedly running test cluster blocks BEFORE production stop.
No permissions/tool-policy bypass.

**Existing verified test assets — reuse, do not reinvent.** Repository already
has `tests/postgres_trade_lifecycle_bootstrap.sql`,
`tests/test_p90_real_firstfill_two_connection_postgres.py`,
`tests/test_p90_real_restart_postfill_guard_postgres.py`,
`tests/integration/p90_ws_recovery_disposable_setup.sql`,
and `.github/workflows/trade-lifecycle-postgres.yml` with PostgreSQL 16,
real test-role grants, transaction/restart/negative cases and
`CRIPTA_TRADE_LIFECYCLE_TEST_DSN`. These are *existing* disposable
integration facilities, not missing infrastructure. Use their full
actual schema/role semantics, preserving their checks
`dbname=cripta_integration`, server PostgreSQL ≥16 and
`CRIPTA_P90_POSTFILL_E2E_REQUIRED=1` (missing DSN must FAIL, not SKIP).
GitHub-hosted disposable CI execution does not substitute for the
owner-required **server** candidate run.

**Permanent server testenv — CHECKED HERE 2026-11-19, BRANCH-STAGED ONLY:**
Independent PostgreSQL16 `/data/cripta/research/testenvs/p90_causal_pg16`
created by current Unix `cripta` with private socket and no TCP.
On GitHub branch head `072d17428f9c4826efccb05aa6b9bdda786f38cf`
(actual **stage checkout**, not production release), test suite executed
on robot with 12/12 PASS; manifest
`runs/20261119T170230Z_175b508fca.json` and `cluster_stopped=true`
are durable nonsecret evidence. Earlier 10/10 at `856feb83...` is historical
subset evidence. Test code remains in Draft PR #868; GitHub main and installed
production runtime remain separately checked. This **does not** prove that
production installer ran the new candidate release hook. When the PR head
changes, rerun tests on its exact new checkout SHA. C2 mock private peer
is not authenticated Exchange GET, and the whole chain A–U is not yet
proven end-to-end by this subset; C3 is `NOT EXERCISED`.

**Blocking semantics:** C0/C1 are mandatory once installed; if a
change requires C2 for correctness, absence of working C2 blocks the
claim of complete pre-release causal validation. `C3` cannot run
before deploy on immutable candidate without live mutation; it is
a separately owner-authorized post-release proof, not silently PASS.
A green C0 is not C1 and a successful C1 is not Exchange verification.
Current open-position Exit bug #865 remains NOT FIXED until complete
candidate causal test AND real Exit behavior, irrespective of this rule.

**Audit & rollback:** emit for each step PASS/FAIL/NOT_RUN with exact
candidate_sha/phase, fail before any systemd stop/SQL/symlink if a
mandatory stage is not PASS. Release Controller must preserve original
backup/cutover/rehydration security. After successful install, compare
REMOTE/SOURCE/INSTALLED/LOADED, bound MAIN/SUB private/Entry/Exit/safety
owner PIDs and heartbeat, independently signed account/source and
position/protection; test the actual applicable Gateway path. For a
genuine eligible first fill, actual Exchange `trailingStop>0` with
matching SL/TP and a healthy following Exit window is needed to call
TRAIL035 `E2E_VERIFIED`. If no eligible fill: `NOT EXERCISED`.


#### 59.7.5 Offline Git-verified full runtime candidate rehearsal, не deployment

До испытания настоящего installer cutover разрешён **только** независимый
предрелизный прогон runtime payload на Data SSD. Script source:
`operations/infrastructure/p90_causal_candidate_archive_865.py`.
Точный rehearsal root — `/data/cripta/research/testenvs/p90_causal_candidate_865/<SHA>`;
worktree — уже зарегистрированный
`/data/cripta/research/worktrees/p90_causal_c2_865_20261119`.
Скрипт из exact clean PR checkout проверяет full SHA и status, `git archive`
из exact commit тех **же runtime paths**, что у обычного installer,
затем применяет canonical `verify_release_candidate_git.py` к
EVERY tracked blob/type/mode до создания `.venv`. Только после PASS
строит локальную `venv --system-site-packages`, запускает
`pip install --only-binary=:all: --require-hashes` из **самого candidate**
`operations/runtime/runtime_requirements.lock`, импорт-проверку и
`p90_causal_release_preflight.py --staged-candidate` с реальным
изолированным C2. Это verified **full runtime archive subset**, не весь
production installer workflow, не импорт из current и не доказательство
runtime cutover/Exchange.

**Actor/path matrix, DEV §5.1 и §19:** effective Unix writer `cripta`,
проверенный на robot UID 107. READ: exact Git worktree и archive blobs,
locked requirements, project current Python interpreter *только для вызова
builder*, Ubuntu PG16 test binaries и DDL из собственного source
код-кандидата. WRITE/CREATE: `/data/cripta/research/testenvs/p90_causal_candidate_865/`
`.build.lock`, `<SHA>/` (tar-extracted immutable Git-source bytes +
`INSTALLED_COMMIT` + локальная `.venv`), `runs/*.tmp`.
RENAME: atomically own `runs/*.tmp → runs/*.json`; DELETE: none
(candidate retained for forensic, never blindly replaced). Parent
`/data/cripta/research/testenvs` проверяется actor-owned/mode 0700.
Tested child C2 writes/deletes only its separate explicitly scoped
`p90_causal_pg16` fixture/PGDATA DB as documented §59.7.4.
Systemd sandbox: no new unit (bounded approved management command).
DB actors: local `cripta` Unix hosts disposable PG16; test-DB
`postgres` DDL only on verified private PGDATA/socket, test `cripta`
for selected operational DML and read-only Exit queries. Production DB
actors or credentials never invoked. Git worktree and candidate source
are read-only; GitHub API controls future source edits.

**Failure handling:** unexpected candidate directory, dirty worktree,
incorrect SHA, stale manifest, low free Data SSD (<2 GiB), lock
contention, archive mismatch, pip/hash/import failure, missing tests,
C0/C1 or C2 failure = FAIL, no service stop/restart/real Gate/Bybit.
Don't relaunch a failed/in-flight build until reconciling its manifest
and exact candidate path; no automatic recursive deletion/chown/chmod.
Durable manifest in `.../runs/<run_id>.json` distinguishes `PASS`,
`FAIL`, target commit, no Exchange mutation and no production action.

The production installer NEVER passes `--staged-candidate`; it
retains its strict `/srv/cripta/runtime/releases/<SHA>` identity,
rebuild/rollback, backup and full release safety. Offline rehearsal PASS
therefore **не доказывает** on-host production installer behavior,
systemd/DB migration or loaded release. Последующие release и C3 Bybit
контролируются отдельными gates.

**C2 permission parity:** separate current source SQL from test role:
`20261108_native_public_trade_source_sessions.sql` requires
`cripta SELECT,INSERT,UPDATE` on active sessions, and
`20261110_market_source_publication.sql` /
`20261110_public_source_compact_seconds.sql` permit `SELECT,INSERT`
without UPDATE/DELETE. C2 must check positive **operational INSERT/UPDATE**
and negative permissions. Its `runtime.position_ownership` synthetic
reader-only fixture deliberately does *not* model all production grants:
`TEST_FIXTURE_GRANTS != CANONICAL_SQL_GRANTS != PRODUCTION_EFFECTIVE_GRANTS`.
The complete production-equivalent PostgreSQL 16 lifecycle bootstrap and
credential-local private actor are still open evidence, and no extra
production privilege is implied by fixture tests.

**PRODUCTION_EFFECTIVE_GRANTS read-only smoke 2026-11-20:** the exact
Unix actor `cripta` connected by local PostgreSQL socket as
`current_user=cripta, current_database=cripta, inet_server_addr=NULL`;
in READ ONLY transaction `has_table_privilege` returned:

| Target | SELECT | INSERT | UPDATE | DELETE |
|---|---|---|---|---|
| runtime.trade_commands | YES | YES | YES | YES |
| runtime.position_ownership | YES | YES | YES | NO |
| strategy_exit.exit_decisions | YES | YES | NO | NO |
| strategy_exit.execution_requests | YES | YES | NO | NO |
| strategy_exit.execution_dispatches | YES | YES | NO | NO |
| analytics.native_public_trade_source_sessions | YES | YES | YES | NO |
| analytics.market_publications | YES | YES | NO | NO |
| analytics.public_market_source_seconds | YES | YES | NO | NO |

These are **observed effective ACL**, NOT a request to broaden
permissions. The server test C2 for these exact eight modeled relations
must assert the same matrix and exercise a positive native session
`INSERT/UPDATE`, positive publication `INSERT` and positive
position ownership `UPDATE`, plus ownership `DELETE` refusal.
Prior C2 `SELECT`-only ownership fixture incorrectly classified actual
runtime `UPDATE` as forbidden; this was a **TEST_MODEL_DIVERGENCE**,
not evidence of production rights failure. All additional real
production schema constraints/trigger semantics/role hierarchy are
`NOT CHECKED BY C2`; the existing independent full PostgreSQL CI
suite is a separate protection, not a substitute for server runtime
causal E2E.


#### 59.7.6 CI PostgreSQL 16 original-migration parity on isolated server

A separate `operations/infrastructure/p90_causal_fullschema_865.py`
runner replays exactly the **66 ordered SQL migration files** listed in
`.github/workflows/trade-lifecycle-postgres.yml`, following
`tests/postgres_trade_lifecycle_bootstrap.sql` and the already documented
`runtime.connection_events` fixture expansion. All bootstrap and CI
workflow bytes must be archived and Git-blob-verified with candidate code;
the list is parsed strictly, count/fingerprint exact and files resolved
relative to that candidate. This is the **GitHub CI lifecycle schema subset**
up through its last listed migration, NOT an automatic claim that it covers
every later production migration or trigger.

Test environment: the exact same already approved and isolated
`/data/cripta/research/testenvs/p90_causal_pg16` cluster. Exact actor
`cripta`; local PG16-test superuser `postgres` only within this private
PGDATA/socket; no `sudo postgres`, production socket, real account keys,
systemd or Exchange. READ: candidate `operations/sql/*.sql`, bootstrap,
CI list and exact private runtime function. WRITE/CREATE/DELETE: only
`cripta_integration` inside independently proven test PGDATA, plus
`runs/*.tmp` manifest, test log and existing `.c2.lock`; RENAME = own
JSON temp to result. The test must validate the PGDATA/socket/port/no-TCP
identity **before** creating or dropping this disposable database, hold
the exclusive testenv flock and stop the test cluster in a finally block.
Any unexpected script/path, failure of one migration, missing runtime
schema/role privileges, or first-fill recovery SQL mismatch => FAIL,
not SKIP. Production ACL is *read-only compared* but never copied by
issuing GRANT to production.

Acceptance is independent of the existing subset synthetic C2. After
all migration DDL, it must execute the **actual candidate
`private_runtime.py::resolve_prestart_entry_commands` SQL** under
the disposable `cripta` role and assert it returns no false evidence for
a synthetic absent Entry/account. Retain count of actually created tables,
migration progress index, exact candidate SHA and durable manifest.
A PASS in this CI schema reproduction does NOT prove credential-local
Private Runtime, pending network Bybit commands or C3 live.

**CHECKED HERE 2026-11-20 — branch-staged validation only:** host robot,
exact Git stage SHA `de7f51754cb9bb26e25865d3888b6da54e9a06bb`,
job `job_df46d3dea191`, `66/66` original CI migrations,
`53` modeled tables, `prestart_actual_code_sql=PASS`, no production
DB or Exchange mutation, `cluster_stopped=true`. Durable manifest
`/data/cripta/research/testenvs/p90_causal_pg16/runs/20261120T002748Z_a5ce019570.json`.
This is executable evidence for **the exact CI 66-migration schema**, not
later migration parity, actual private Bybit readback or full live chain.
After this proof the **PR branch** candidate runner now requires this stage
after C0/C1 and synthetic C2 but BEFORE any production service/DB/symlink
cutover. It is still NOT DEPLOYED, and the **new combined archive SHA**
must pass its own full on-host rehearsal before merge or release.


**Timeout/host pressure containment (CHECKED HERE 2026-11-20):**
Original offline SHA `203de26796f04abbb870d5bcc1d594cd7c10f4f1`
checked 767 Git blobs, lock-installed `.venv` and imports, but its parent
subprocess budget of 110 seconds elapsed before combined C2+66 migration
completion; job `job_ce1389ca278c` returned `FAIL:TimeoutExpired`,
manifest `.../p90_causal_candidate_865/runs/20261120T003408Z_cc4753aa0b.json`.
That forced timeout **orphaned the isolated PG16**, not production DB.
The leftover cluster was positively proved at exact actor `cripta=UID107`,
PGDATA `.../p90_causal_pg16/cluster`, private socket `.../socket`,
port 6546, `listen_addresses=''`, PG16 and test-only role/db
`postgres/postgres`. Then same `cripta` actor performed only
`pg_ctl -D <exact-test-PGDATA> -m fast -w stop`;
stop RC=0, subsequent `pg_ctl status` RC=3, no
`postmaster.pid` or test Unix socket. **Production was not restarted.**
The failed artifact remains immutable forensic evidence and is never
overwritten.

Remediation in the branch: candidate test child logs are streamed into
`.../p90_causal_candidate_865/runs/<run_id>.preflight.log` and the
bounded overall causal test timeout is 420 seconds (outer approved
server job 600s); on child timeout, wrapper kills only its own child
and stops any surviving **test** PostgreSQL only after strict
physical PGDATA/socket/no-TCP/port/role/version/effective-actor evidence.
Unmatched or busy cluster => `BLOCKED/UNKNOWN`, never guessed cleanup.
The next candidate SHA must prove the new wrapper behavior by actual
host execution before the offline full-schema gate can be marked green.
