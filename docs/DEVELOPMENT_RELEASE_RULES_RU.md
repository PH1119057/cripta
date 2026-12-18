# CRIPTA — development / release / PostgreSQL rules

**Версия:** 2.44 · 2026-12-18
**Статус:** routed canonical process contract

**OWNER DECISION 2026-12-18 — scope/priority change (SM-01–SM-07, #865):** целевой interaction contract ARCH §62. Новая CORE задача сменила прежний приоритет дальнейшей архитектурной модернизации; §50.7.2–4 / CODEX-002 evidence сохраняются, но прежний граф 28 lanes/legacy roles не является целевой архитектурой. Не дублировать или отменять claimed job, не присваивать WIP #1256; unknown production mutation outcome reconciled before зависимый deploy. Для нового состава компонентов применять permanent generic release/registry rail с точными DB semantic contracts и actor/ACL/rollback; обязательный robot acceptance §50.7.4, financial gates, §52.8–52.11 и single-writer остаются. Canon update -> isolated implementation/testing -> reviewed release -> actual cutover, затем retire legacy services после доказательства capability coverage. Отключение старых AppServer/Gateway/Supervisor не распространяется на PostgreSQL/OS/release/backup infrastructure. No legacy adapter as target requirement.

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
CAPABILITY_ID / COMMAND_SCHEMA
EFFECTIVE_UNIX_ACTOR
POSTGRESQL_CURRENT_USER / ROLE
CANONICAL_SQL_PRIVILEGE_CONTRACT
ACTUAL_DB_GRANTS / OBJECT_OWNER = CHECKED HERE | NOT CHECKED HERE
SIDE_EFFECT_CLASS = READ_ONLY | WRITE | ADMIN | FINANCIAL
REQUIRED_OWNER_APPROVAL / RELEASE_GATE
DENIAL / RECOVERY ROUTE
```

This section is the single canonical owner of the general
`operation -> actor -> capability` routing matrix. SECURITY owns capability
shape and wildcard restrictions; META owns owner-facing refusal; MAP §1.4 is
only the dated physical snapshot.

| Operation class | Canonical effective actor | Capability family target | Mandatory boundary |
|---|---|---|---|
| GitHub authority/read or PR publication | connected GitHub identity | `github.repository.read` / separately authorized write | Remote SHA and repository scope; host Git is independent |
| Source-mirror Git forensic | repository owner `cripta` | `git.read.source` | exact repository; safe read subcommands; `GIT_OPTIONAL_LOCKS=0` |
| Protected runtime/file read or hash | exact data owner, normally `cripta` | `filesystem.read.runtime` / `filesystem.hash.runtime` | allowed roots; no secret expansion; bounded output |
| Service/unit status and bounded logs | management reader or exact approved privileged reader | `service.status.cripta` / `service.logs.cripta` | enumerated read verbs, CRIPTA units and time/output bounds |
| PostgreSQL runtime forensic | Unix `cripta`, exact runtime DB role | `postgres.audit.runtime` | reviewed query IDs; read-only transaction; prove `current_user` |
| PostgreSQL administrative/schema audit | Unix `postgres`, exact audit DB role | `postgres.audit.admin` | reviewed query IDs; read-only transaction; no DDL implication |
| Runtime application DML | owning service actor/role, normally `cripta` | component-specific runtime capability | canonical SQL grants + production ACL + transaction contract |
| DDL, migration, schema repair, historical backfill | approved migration actor/role, normally `postgres` through release rail | reviewed migration ID | backup, exact source, lock, reconciliation and release gate |
| Runtime/research filesystem write | final service/job writer | component/job-specific write capability | §§5.1,19.1–19.4 actor/path/sandbox preflight |
| systemd/unit/path mutation | exact approved OS management actor | reviewed management procedure | exact targets/diff/rollback; no generic root shell authority |
| SentinelX policy edit/restart | approved SentinelX administrative rail | `sentinel.policy.edit` | SECURITY policy-mutation contract; denial alone is insufficient |
| Exchange/financial mutation | canonical Execution identity | exact trading capability | all LIVE/financial/identity/reconciliation gates |

Capability IDs above define the target classification, not current physical
implementation. Until separately migrated, actual SentinelX enforcement remains
its exact prefix policy and must be checked live. Unknown operation class,
actor, capability or side-effect class is `NOT CHECKED HERE`, never permission
to choose a convenient actor or create a wider wildcard.

- **DDL, migration, schema repair, historical backfill** — только approved migration actor и DB role (обычно system/DB `postgres`), с проверкой actual rights/tool rail, backup и migration approval. Не выполнять работу мигратора от runtime `cripta`, а также не приписывать Unix `postgres` автоматически статус DB superuser: это разные сущности.
- **Runtime Consumer/Service, Entry/Exit, application DML** — только их штатный effective actor/DB role (обычно `cripta`) с exact canonical SQL GRANT и actual DB verification. `SELECT`, `INSERT` и `UPDATE` разрешены только там и тем субъектам, где они явно предусмотрены контрактом и доказаны; `UPDATE` для штатной source-session записи нельзя молча запрещать общим утверждением «runtime only SELECT». Исторический backfill не становится runtime DML.
- **Проверка прав** — read-only `pg_catalog`/`information_schema`, `has_table_privilege`, owner, GRANT и `current_user` с exact approved connection; отдельно smoke мигратора и отдельно Consumer согласно операциям, а не один чужой успешный smoke.

**Actual migration actor admission — OWNER DIRECTION 2026-12-09 (#511).**
Проверка Unix actor должна выполняться внутри фактического защищённого
процесса permanent Release Controller, а не переносить PASS внешнего
`sudo -u postgres` или root shell. Для существующего migration path
`runuser -u postgres` требуется root UID и фактическое наличие
`CAP_SETUID` / `CAP_SETGID` в effective, permitted и bounding наборах
(`/proc/self/status`), затем fixed identity-only probe ожидаемого UID,
затем отдельная read-only проверка DB actor/schema. `User=root` и
unit `CapabilityBoundingSet` не являются доказательством effective authority.
При отсутствии capability или невозможности проверить status блокировать
fresh activation до импорта/backup admission/остановки службы; повторно
проверять capability перед каждым SQL intent. Сохранять только безопасное
машиночитаемое evidence, не raw stderr/credentials. Это необходимая, но
не достаточная проверка: identity и DB grants остаются отдельными gates.

Отсутствие capability — факт effective-actor boundary, а не само по себе
доказательство политики, которая его сформировала. Не возвращать
capability и не менять actor/transport ради обхода denial. Действуют
§19.5–19.6, durable journal и reconciliation gate.

**OWNER DECISION 2026-12-09 20:31 Almaty, #511 — исправление контракта
management actor.** В systemd 255.4 upstream `src/core/exec-invoke.c`
ветка `keep_seccomp_privileges` после `enforce_user()` при явном
`User=root` снимает `CAP_SETUID` из effective/permitted, если capability
не объявлена ambient. Это соответствует actual host evidence MAP §1.4,
не является отказом PostgreSQL ACL и требует проверки на изолированном
systemd стенде и после установки. Владелец явно одобрил узкую коррекцию
существующего permanent management actor: точный reviewed unit
`cripta-release-controller.service` может сохранять только необходимый
`CAP_SETUID` через `AmbientCapabilities=CAP_SETUID` при прежнем
`User=root`, `Group=root`, `NoNewPrivileges=yes` и неизменных прочих
директивах. Это capability процесса, а не ограниченный ядром выбор UID;
его использование по-прежнему ограничено reviewed фиксированными
management procedures. Не добавлять другие ambient capabilities,
не расширять bounding set, sandbox paths, sudo/PAM, DB grants или
полномочия runtime/trading.

Действующий запечатанный management installer v3 не принимает такой
unit delta. Сначала отдельное проверенное административное обновление
существующего launcher через approved root-sealed staged generation,
тот же lock, проверку Git/CI, exact prior/target bytes, backup,
атомарную promotion, readback и rollback. Старые поколения и receipts
сохраняются; допускается только точно утверждённый unit delta, не
произвольное изменение security contract. Source merge сам по себе не
разрешает запуск нового installer и не доказывает его installation.

После установки обязательны actual same-process capability/UID proof
и подтверждение неизменности остальных protective properties.
Historical rejected SQL journal сохраняется без редактирования; новая
admission требует отдельного точного reviewed binding к отказу, actual
новой management identity, доказательства отсутствия предыдущей
mutation, fresh backup, source/lock/actor/DB read-only gates. Не
считать эту запись разрешением на blind retry или снятие reconciliation
fence. ARCH §54.1.1, SQL, financial/LIVE и ownership инварианты неизменны.
Issue #511 остаётся OPEN до реальной активации и проверок.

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

### 14.1.2 Component-local rollback checkpoint — OWNER DECISION 2026-12-05 (#849)

For an independently scoped component release, backup scope is exactly the
reviewed release mutation scope (§50.6 / §50.7.1). A fresh full-system backup
or a repeated checksum scan of its PostgreSQL/project/configuration archives
is not a component-release gate. Do not start a full dump for a code-only
component deployment. The independent disaster-recovery schedule and the
two verified system generations in §14.2 remain unchanged.

The rollback checkpoint records the previous exact immutable artifact and
its verified manifest/closure/dependency identity, affected unit bindings,
configuration and metadata/markers, and the reviewed affected DB scope.
Reuse the protected existing artifact by reference when its bytes, identity,
availability and rollback retention are proven; do not copy unchanged
release trees or unrelated owners. Preserve the prior generation throughout
cutover, acceptance and applicable rollback. Verify durable checkpoint bytes
before mutation and recheck the relevant scope on resume. A missing or
tampered rollback artifact/checkpoint is a technical blocker.

For code-only changes without release-owned SQL mutation, DB backup scope
is NONE. For a release-owned DB change, record and verify the precise affected
schema/data and adequate scoped recovery/restore evidence before mutation.
Existing append-only Observer adoption keeps immutable history, its exact
pre/post checkpoint evidence and transactional reconciliation; code rollback
must not rewind production trading/market rows or erase an accepted adoption.
A shared/legacy transition whose component-local rollback is not yet proven
retains its existing reviewed rollback requirements until that scope is
proven; it is not a reason to impose a system-backup gate on independent
successor releases. Broader backup is justified only by a genuinely broader
reviewed mutation/recovery scope. No change to the scheduled system backup,
retention, DB/Unix roles, trading gates or actual Exchange objects.

Acceptance: independent successors can prepare and switch with a missing or
stale system-backup marker; no full-system archive reads/hashes on that rail.
Verify prior-artifact/checkpoint rejection, affected DB recovery, resume,
rollback and untouched neighbors. Reuse existing evidence by exact identity;
do not turn operational market/trading readiness into a backup prerequisite.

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
не расширяется. Он не даёт произвольных root-прав. Действующая owner
authorization точечного административного изменения проверяется ниже.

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
отказе sudoers/tool-security — остановить exact repair rail, классифицировать
по §19.6 и продолжить независимую работу; escalation только по §19.6.4.
Эта запись документирует проверенный штатный канал, а не создаёт
автоматическое разрешение на будущие deploy/LIVE/Exchange mutations.

**OWNER DECISION 2026-12-05 / 2026-12-06 — SENTINEL_POLICY_GAP.** Если
capabilities подтверждают, что единственный недостающий prerequisite — узкий
prefix для уже owner-approved exact operation, сначала проверить canonical
actor, target paths, side-effect class, Unix/DB grants и отдельную доступность
штатного административного rail. Owner заранее одобрил только минимальную
регистрацию такого prefix в рамках этого поручения; исполнитель не спрашивает повторное согласие.
Выполнить разрешённый structured allowlist repair по описанной процедуре:
проверить exact capabilities, dry-run + один ожидаемый diff + YAML validation,
применение + backup/readback, restart только SentinelX, ping + подтверждение
точного prefix, затем продолжить исходную операцию при всех остальных gates.
`SENTINEL_POLICY_GAP` != `OWNER_ACTION_REQUIRED`. Parser mismatch, неизвестная
capability, новый actor/path/operation class или explicit security denial не
являются доказанным policy gap. Не регистрировать wildcard, generic sudo,
более широкий prefix или меняющий scope доступ. Не изменять policy для обхода
явного tool-security/sudoers запрета. Если штатный repair rail не допускает
точечное изменение, прекратить этот путь; не подменять actor/tool/transport.
Новое полномочие — отдельное решение владельца; не считать его уже выданным.
Это уточнение применяется также к §19.6/§19.6.1; общий запрет произвольного
расширения policy сохраняется.

**Проверка capability и текущей точной команды SentinelX до запуска
(OWNER DECISION 2026-10-24 / 2026-12-12).** Сначала выбрать operation,
canonical actor и target `CAPABILITY_ID` по §13.1 и проверить его
`COMMAND_SCHEMA` по SECURITY. Пока typed capability families физически не
внедрены, дополнительно обязателен current exact-prefix check; это transition
constraint, а не целевая модель накопления incident-specific команд.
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

Общая routing matrix живёт только в §13.1. Этот раздел добавляет текущую
tool/actor verification procedure; research-specific execution принадлежит
RESEARCH_COMPUTE, а dated host facts — MAP §1.4. Не копировать матрицу в
bootstrap или incident report.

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
| `command_not_allowed` | SentinelX policy/parser; `SENTINEL_POLICY_GAP` только при доказанном narrow missing prefix | Capabilities, canonical form, §19.5; штатный repair при действующем разрешении, иначе §19.6.4; не обходить denial |
| `Permission denied` / `EACCES` из реального host stdout/stderr | `UNIX_PERMISSION_GAP` для exact effective actor/path | Read-only actor/path preflight, исправить причинный permission contract только в утверждённом scope; §5.1, §19.1–19.4 |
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
  форму разрешённого маршрута; для уже owner-approved exact operation пройти
  `SENTINEL_POLICY_GAP` repair из §19.5 и затем продолжить, но не отправлять
  отвергнутый вызов пять раз и не расширять actor/target/mutation class;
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
явном security-denial остановить exact path, сохранить evidence
`BLOCKED_UPSTREAM_OPENAI` и применить §19.6.4; не считать это `EACCES` или постоянным запретом
всего GitHub/сервера. Owner approval не отменяет ограничений платформы,
не санкционирует deploy, migration или LIVE-arm.

После исчерпания bounded retry сохранить exact evidence, продолжить
независимую работу и применить §19.6.4; owner escalation только при
доказанной необходимости. Не прекращать задачу после первого transient.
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
| BLOCKED_UPSTREAM_OPENAI | Не выполнять автоматический retry. При отдельном явном «повтори» одна попытка §19.6.1, только если tool-security допускает; повторный отказ прекращает exact path, не независимую работу; §19.6.4 |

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

Controller/orchestrator различает operation disposition и task status:

```text
TOOL_TRANSIENT
SENTINEL_POLICY_GAP
UNIX_PERMISSION_GAP
APPLICATION_BLOCKED
SECURITY_DENIED_EXACT_PATH
OUTCOME_UNKNOWN
OWNER_ACTION_REQUIRED
TERMINAL_HARD_STOP
COMPLETED
```

Первые operation dispositions не являются terminal task status.
`OUTCOME_UNKNOWN` требует reconciliation до повторной mutation;
`SECURITY_DENIED_EXACT_PATH` прекращает только запрещённый путь. Последние
три task dispositions определяются по §19.6.4, не по одному tool response.
Существующие machine tokens `SECURITY_DENIED`, `BLOCKED_UPSTREAM_OPENAI`
сохраняются как compatible source evidence для `SECURITY_DENIED_EXACT_PATH`;
не переименовывать runtime/API/DB identifiers этим DOCS changeset. Process
states из GLOSSARY §15 не заменяются этой operational классификацией.

Для каждого вызова сохраняются `operation_id`, tool/surface, exact actor,
payload hash без secret values, attempt number, started/finished monotonic time,
request/job ID, side-effect class, host reached (`YES/NO/UNKNOWN`) и result.
Retry budget определяется token, а не общим словом `BLOCKED`:

- `TOOL_TRANSIENT` — reconcile, automatic bounded backoff §19.6.1 только при safe retry;
- `SENTINEL_POLICY_GAP` — exact capabilities + approved narrow repair §19.5;
- `UNIX_PERMISSION_GAP` — exact actor/path/ACL/sandbox preflight, §19.1–19.5;
- `APPLICATION_BLOCKED` — причинный ремонт приложения, не blind retry;
- `SECURITY_DENIED_EXACT_PATH` — без автоматического retry и обхода; §19.6.1;
- `OUTCOME_UNKNOWN` — только reconciliation, mutation не дублировать;
- `COMPLETED` — PASS относится только к exact operation/actor/target;
  task completion требует всех acceptance gates.

`FAILURE_LAYER` уточняет disposition, но не расширяет стабильный controller
enum выше: `ACTOR_MISMATCH` выбирает canonical actor до permission conclusion;
`COMMAND_SCHEMA_REJECTED` требует canonical form/policy classification;
`DB_GRANT_GAP` относится к correct DB role/current_user/grant/owner proof и
маршрутизируется как permission gap; `SECURITY_POLICY_CHANGE_REQUIRED` означает
отдельную administrative decision, а не уже разрешённый narrow
`SENTINEL_POLICY_GAP`.

`SECURITY_DENIED` блокирует конкретную operation через конкретную tool surface,
а не автоматически всю задачу. Исполнитель обязан продолжить независимые
разрешённые read-only, forensic, source и test этапы. Нельзя менять actor,
payload, encoding, credential, transport или дробить операцию для обхода.

Обычная разработка в локальном repository worktree и публикация проверенного
Git changeset через GitHub являются штатным source-authoring route, а не
обходом SentinelX/server-side denial. SentinelX управляет host operation;
он не является обязательным редактором исходников. Если отклонён exact
server-side write, запрещено тайно переупаковывать тот же payload и повторять
его другим actor/tool/transport. Но разрешено продолжить самостоятельную
разработку того же причинного исправления в обычном worktree, написать новый
проверяемый changeset, пройти review/CI и только затем отдельно запросить
разрешённый deploy. Security denial нельзя использовать как бессрочный запрет
на GitHub development или как основание требовать ручного написания кода от
владельца.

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

### 19.6.4 Pre-owner blocker reporting gate — OWNER DECISION 2026-12-05 / 2026-12-06

`PRE_OWNER_BLOCKER_GATE` (META §11.1/§17.3) обязателен до owner-facing refusal.
`OWNER_REPORT_PENDING=YES` — checkpoint, не task status. State machine:

```text
OBSERVED_ERROR -> CLASSIFY_EXACT_LAYER -> RECONCILE_TARGET_STATE
-> TARGETED_CANON_REREAD -> APPLY_EXISTING_RECOVERY_ROUTE -> VERIFY_RESULT
RECOVERY_PASS -> CONTINUE_FROM_LAST_CONFIRMED_STEP
RECOVERY_EXHAUSTED + MANDATORY_DEPENDENCY -> OWNER_ACTION_REQUIRED or TERMINAL_HARD_STOP
ALL_ACCEPTANCE_GATES_PASS -> COMPLETED
```

| Disposition | Required transition |
|---|---|
| TOOL_TRANSIENT | Reconcile target, then automatic bounded retry §19.6.1 if safe |
| SENTINEL_POLICY_GAP | Approved narrow §19.5 repair, readback, continue |
| UNIX_PERMISSION_GAP | Verify actor/path/permission contract, including Unix ACL/sandbox or mapped DB grant layer; authorized causal repair |
| APPLICATION_BLOCKED | Reproduce and repair defect, regression/preservation tests |
| SECURITY_DENIED_EXACT_PATH | No automatic retry/bypass; independent work; explicit retry §19.6.1 only |
| OUTCOME_UNKNOWN | Reconciliation only; no duplicate mutation |
| RECOVERY_PASS | Continue original task, not a completion report |
| RECOVERY_EXHAUSTED | Check remaining mandatory dependency, independent stages, then escalate |

`STOP_OPERATION` прекращает exact affected operation; `STOP_RELEASE` запрещает
release до PASS gates, но не causal repair/test. `TERMINAL_HARD_STOP` означает
доказанную невозможность зависимой задачи в разрешённых границах, не global stop.
Не ослаблять mandatory security, architecture, finance, Exchange, backup/rollback,
position/Exit protection и LIVE gates. Для уже подтверждённого риска немедленно
выполнить допустимое containment и обязательную SECURITY notification, не ждать
retry budget. Неизвестный non-idempotent production outcome — немедленный STOP
для зависимой mutation и reconciliation; допустима немедленная owner escalation.

Owner-facing `OWNER_ACTION_REQUIRED=YES` только для genuinely new owner decision/
permission, неизвестного non-idempotent production outcome, immediate safety/data/
rollback risk либо исчерпанных штатных recovery/retry/reconciliation путей, если
оставшийся path действительно обязателен и требует действия владельца. Если
действия владельца нет, но mandatory dependent task не может продолжаться —
`TERMINAL_HARD_STOP`. Завершённая задача — `COMPLETED`, не blocker. Исправимый
code/test/CI/installer fault или разрешённый policy gap не является основанием
для escalation. Первый `SECURITY_DENIED` не повторяется автоматически и не
становится глобальным Hard Stop. Исторический denial относится к exact attempt,
не к независимым разрешённым операциям.

```text
SENTINEL_POLICY_GAP != OWNER_ACTION_REQUIRED
SECURITY_DENIED_EXACT_PATH != GLOBAL_HARD_STOP
FIXABLE_FAILURE != TERMINAL_STATUS
RECOVERY_PASS != TASK_COMPLETED
CANON_READ != CANON_EXECUTED
```

Terminal receipt: exact task/operation, token, actor/scope, source SHA, evidence,
reconciliation result, recovery route/actions/results, independent work finished,
remaining mandatory dependency and owner action (if any). Before interruption
save WIP/checkpoint via §50.4; no assumed background execution. Honest progress
updates do not request intervention or certify task completion. This section
clarifies earlier failure-report wording; not an additional implementation or
permission contract and not proof that a model follows the state machine.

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

Нормальное состояние обязано различать:

```text
REMOTE_HEAD
SOURCE_HEAD
INSTALLED_COMMIT
LOADED_COMMIT
```

Нельзя писать просто «версия установлена», если не доказано, что реально загруженные сервисы соответствуют опубликованному source checkpoint.

## 26.2 OWNER DECISION 2026-10-19 — trading-scoped R1 SOURCE_LIVE_IDENTITY

Для R1 pre-arm торговый release identity определяется **установленным exact Git
release и bytes исполняемого торгового контура**, а не требованием равенства
постоянно меняющегося GitHub `main` установленному commit.

- `REMOTE_HEAD == SOURCE_HEAD` проверяется отдельно; `INSTALLED_COMMIT == LOADED_COMMIT
  == release state` обязателен и не подменяется документальным коммитом.
- Delta между установленным release и GitHub `main` по `docs/**`,
  `research/**`, `tests/**`, `README.md`,
  `AGENTS.md` не запрещает новые входы **при сохранении прочих LIVE gates**.
  Research не может непосредственно исполняться или загружаться trading runtime.
- Любой delta в `src/**`, trading `operations/**`, release dependencies,
  security, config и **неизвестном пути** — fail-closed до проверенного deploy.
  Это консервативная граница, а не разрешение новых каталогов в обход gate.
- Изменение исполняемого trading code, runtime control, зависимостей и effective
  actor всегда проходит обычный release/CI/rollback. Разрешение документальных
  commits **не** разрешает обойти `PAPER_REAL_DECISION_PARITY`, reconciliation,
  position ownership, risk gates либо owner LIVE-arm.
- Presentation-only Dashboard changes, затрагивающие auth/control/mutation,
  не входят в исключение и требуют full release.
- Delta в `operations/dashboard/**` допускается для `SOURCE_LIVE_IDENTITY=PASS`
  только когда exact Dashboard path-set уже независимо прошёл DEV §8.1,
  current production `DASHBOARD_UI_COMMIT` указывает на verified deployed commit,
  этот commit достижим из current `SOURCE_HEAD/REMOTE_HEAD`, а после него до
  current source нет нового undeployed Dashboard delta. Само наличие Dashboard
  commit в GitHub main без deploy evidence не является исключением.
- Любой undeployed/unknown Dashboard delta, auth/control/mutation Dashboard delta,
  `src/**`, trading `operations/**`, release dependency, security/config или
  неизвестный путь остаётся fail-closed. При сомнении классификации —
  `HARD_STOP=YES`.

Canonical owner классификации пути — этот раздел; Trading Contour §4.7
использует результат gate и не дублирует allowlist.

## 26.1 Operational delta не маскируется под full release

Если отдельный verified file/unit/config был применён из Git commit без полного
package/release deploy, `INSTALLED_COMMIT` не переписывается фиктивно на этот
commit.

Обязательно дополнительно фиксировать:

```text
OPERATIONAL_DELTA_COMMIT(S)
AFFECTED_LIVE_PATHS
SOURCE_HASH / LIVE_HASH или exact loaded unit content
DEPLOYED_EVIDENCE
LOADED_EVIDENCE [где применимо]
```

`LOADED_COMMIT` продолжает обозначать exact application/runtime build, если
его bytes не менялись. Operational unit/config delta указывается отдельно.

Состояние с operational delta допустимо как временный технический checkpoint,
но для real-arm `SOURCE_LIVE_IDENTITY=PASS` запрещён, пока все
decision/execution-affecting production artifacts не сведены обратно к одному
exact verified release composition и не пройдены соответствующие tests/runtime
checks.

MAP/current runtime report обязан показывать четыре базовые identity и все
активные operational deltas; фраза «installed/current release» без этого
недостаточна.

## 27. Installer rail

Канонический ZIP root:

```text
MANIFEST.json
install.sh
SHA256SUMS.txt
README_RU.md optional
payload/...
```

Wrapper directory запрещён.

cripta-apply-incoming является только transport/staging/install mechanism.
Он:
- не создаёт source authority;
- не выбирает release commit;
- не делает git push;
- не превращает локальный ZIP в release;
- обязан прочитать MANIFEST.release_commit;
- обязан fail-closed проверить package/baseline/release identity;
- обязан оставить INSTALLED_COMMIT равным exact verified release_commit.

Production package запрещено применять, если release_commit missing, remote
commit не verified, baseline mismatch либо payload нельзя доказуемо связать с
release_commit.

## 28. Final ZIP проверяется после последнего изменения

После последней упаковки проверить:

```text
MANIFEST.release_commit
MANIFEST.expected_baseline_commit
release commit exists on approved remote ref
release tree SHA
payload <-> release_commit correspondence
ZIP SHA256
ZIP CRC
internal SHA256SUMS
root structure
manifest version
absence of wrapper/garbage
executable bits
```

После вычисления final SHA архив больше не менять.

## 28.1 Public repository / secret-scan gate

Если repository public либо changeset затрагивает credentials/security/release
infrastructure, security checkpoint требует full-history secret scan approved
tool'ом (например gitleaks/trufflehog или эквивалентом).

Scan должен охватывать Git history и текущие paths, включая config/,
operations/, patch_backups/, archive/historical payloads.

Отсутствие scanner/tooling = NOT CHECKED, а не PASS.

Public/private visibility является owner decision. Operational state,
credential identifiers/paths и security-sensitive details не публикуются в
каноне без необходимости.

## 29. После первого preparation failure проверять весь класс

Пример: `Ruff missing` означает проверить весь toolchain, а не только Ruff. `DB permission denied` означает проверить owner/grants всех реально изменяемых DB objects. `Git ownership drift` означает проверить весь `.git`, root Git calls, copy semantics и diagnostics.

## 30. После двух последовательных preparation failures — Preparation Freeze

Если один и тот же logical patch дважды подряд не дошёл до green apply из-за ошибок подготовки:

```text
PREPARATION_FREEZE=YES
```

Запрещено немедленно выпускать следующий build.

Сначала обязательны full environment matrix, full toolchain audit, full DB schema/permission audit, full Git transport/auth audit, full backup/rollback permission audit и все installer helper self-tests в exact interpreters.

Только потом собирается следующий release candidate.

## 31. Один forensic -> один repair

Нельзя делать серию `repair V1 -> repair V2 -> repair V3 -> repair V4`, если нет нового независимого факта.

Правильный порядок:

```text
READ-ONLY FORENSIC
-> exact root cause
-> class-wide evidence
-> ONE fail-closed repair
-> postcheck
```

## 32. Диагностика не должна сама создавать новый инцидент

Перед выдачей diagnostic script разработчик обязан проверить:

```text
does git read mutate index?
does command create cache?
does command alter atime/mtime?
does psql really run SELECT only?
does systemctl command mutate?
does temporary output affect source?
does sudo change effective HOME / credentials?
```

Если read-only script способен изменить repository metadata, он не имеет права называться read-only.

## 33. Дорогие проверки не отменяются, но инфраструктура должна кэшироваться

Финальный ZIP всё равно проходит strongest practical gate.

Но запрещено бесконечно заново скачивать одинаковый toolchain из-за каждой подготовительной опечатки.

Разрешено и рекомендуется использовать content-addressed uv cache, stable tool bootstrap cache, download cache и immutable lockfile-based environment reuse при сохранении воспроизводимости final overlay.

## 34. Пост-deploy completion chain фиксирован

Commit/push/remote verification происходят ДО production deploy по §8. После
deploy нельзя «догонять GitHub» тем же changeset.

Стандартный post-deploy путь:

```text
loaded release identity
-> source/live mapping + exact hashes
-> DB/schema/grants evidence
-> service/runtime evidence
-> gate/permission state
-> repeated runtime check
-> RUNTIME LIVENESS VERIFIED / BEHAVIOR VERIFIED as applicable
-> BLOCKED/FAILED if required evidence is absent
-> STOP
```

Если после deploy требуется изменить source, это новый changeset и он снова
проходит §8 от isolated worktree до GitHub до следующего deploy.

Нельзя после стабильного checkpoint начинать новый произвольный аудит без
отдельной причины.

## 35. Re-arm никогда не является побочным эффектом patch

Patch/install/commit/push не имеют права автоматически enable LIVE, re-arm gate, open position или enable symbols.

После stabilization checkpoint `GATE=DISARMED` сохраняется до отдельного явного решения владельца.

## 36. Тесты не подгонять под implementation

Если test падает, определить: production wrong или test contract stale.

Нельзя менять expectation только ради green и нельзя возвращать старую архитектуру ради старого теста. Если canonical docs изменились, architecture/governance tests должны быть осознанно приведены к текущему contract.

## 37. Запрещённая production-логика не прячется под `if False`

Если функция `NOT_PROVEN / DISABLED_BY_CONTRACT`, запрещённый исполняемый production path не должен просто лежать в коде «на будущее», если владелец отдельно это не утвердил.

## 38. LF/CRLF не путать с code drift

На сервере:

```text
core.autocrlf=false
core.eol=lf
```

Различать `byte-identical`, `newline-only` и `real content drift`. Нельзя молча нормализовать source.

## 39. Source/live mapping не угадывать

Live paths берутся только из installer/deployment contract. Verifier использует тот же mapping. Нельзя сравнивать случайно похожие файлы и объявлять `SOURCE_LIVE=EQUAL`.

## 40. После stable checkpoint остановиться

Если доказано deploy PASS, post-deploy verify PASS, services в ожидаемом state, source/live match, DB contract PASS, GitHub synchronized, worktree clean и gate в requested state — этап завершён.

Не начинать новый аудит, research или re-arm без отдельной команды владельца.

---

## 41. Статусы работы нельзя смешивать

Канонические определения process-state terms
`PREPARED / RUNNING / COMPLETE / FAILED / BLOCKED` находятся только в
`docs/CRIPTA_GLOSSARY_RU*.md §15`.

Для разработки, research, patch, миграции, длительного расчёта и установки
использовать именно эти состояния без локального переопределения.

Они не заменяют evidence/status vocabulary META:
`CHECKED HERE / NOT CHECKED HERE / FINDING / RESEARCH RESULT / OWNER DECISION /
CANON / IMPLEMENTED / DEPLOYED / RUNTIME VERIFIED`. Runtime verification при
этом всегда раскладывается на LIVENESS и BEHAVIOR по GLOSSARY. Например
`COMPLETE` для test run не означает `DEPLOYED`, а установленный файл не
доказывает ни runtime liveness, ни runtime behavior.

Запрещено считать PID оболочки доказательством вычисления, `exit_code=0` доказательством корректности данных, наличие output-файла доказательством полноты, а установленный файл — доказательством `LOADED/RUNNING`.


## 42. SOURCE / RUNTIME / RESEARCH filesystem contours

OWNER DECISION 2026-09-29 задаёт target physical layout:

```text
SOURCE_ROOT        = /srv/cripta/source_checkout
RUNTIME_CODE_ROOT  = /srv/cripta/runtime
RESEARCH_ROOT      = /data/cripta/research
ARCHIVE_ROOT       = /data/cripta/script_archive
```

`SOURCE_ROOT` — synchronized operational mirror GitHub `main`: published source,
docs и repository metadata. Он не является live runtime root и не является
research output root.

`RUNTIME_CODE_ROOT` — target root executable production release composition.
До coordinated runtime migration legacy live paths остаются действительными
только если перечислены в current MAP. Нельзя переносить active runtime
каталоги простым `mv`; required path changes проходят обычный
Git/test/release/deploy/runtime-evidence chain.

`RESEARCH_ROOT` находится на `/data`. Новые research worktrees, run outputs,
temporary outputs, source snapshots, manifests и research caches на системном
диске запрещены. Raw/shared datasets могут находиться в другом exact approved
root на `/data`.

`ARCHIVE_ROOT` хранит historical/offloaded artifacts и не является executable
source ни для runtime, ни для нового research run без явного restore/equivalence
шага.

Границы зависимостей:

```text
SOURCE -> RESEARCH     allowed read/copy with provenance
SOURCE -> RUNTIME      only verified release/deploy
RESEARCH -> SOURCE     only through reviewed Git changeset
RESEARCH -> RUNTIME    direct dependency forbidden
RUNTIME -> RESEARCH    import/load/execute forbidden
ARCHIVE -> *           only explicit restore/forensic, never implicit
```

Filesystem migration обязана быть staged и reversible:

```text
CANON TARGET
-> current-reference forensic
-> actor/path preflight
-> copy/rename with preservation
-> byte/hash equivalence
-> update consumers
-> test
-> deploy/reload where applicable
-> runtime evidence
-> only then remove legacy source path
```

Compatibility symlink разрешён только как explicitly dated migration bridge,
с owner/path/expiry в MAP. Он не должен скрывать продолжающиеся новые writes в
legacy contour.


# Приложение A. Исторические incident lessons — current ownership

Подробный dated разбор инцидента 2026-09-05/06 остаётся в Git history.
Его постоянные правила уже принадлежат основному нормативному тексту и здесь
не дублируются:

| LESSON GROUP | CURRENT OWNER |
|---|---|
| baseline, transform, toolchain, interpreter, package build | §§2–7, §28 |
| expected non-zero, tests, regression baseline | §§9–10, §§29–36 |
| PostgreSQL schema/token/actor, backup, permissions, rollback | §§11–19.4 |
| Git metadata, push actor, transport and credentials | §§20–25 |
| preparation freeze, bounded forensic and one repair | §§29–33 |

Эта свёртка не отменяет ни одного правила: нормативны указанные current
sections; historical incident rows не являются самостоятельным authority.

---

# Приложение B. Обязательный pre-package checklist

```text
ARCHITECTURE_PRE_READ=PASS

CURRENT_GITHUB_HEAD=<sha>
SERVER_SOURCE_HEAD=<sha>
REMOTE_SOURCE_EQUAL=YES

RELEASE_REF=<ref>
RELEASE_COMMIT=<sha>
RELEASE_TREE_SHA=<sha>
REMOTE_RELEASE_COMMIT_VERIFIED=YES

MANIFEST_RELEASE_COMMIT=<sha>
MANIFEST_RELEASE_COMMIT_MATCH=YES
EXPECTED_BASELINE_COMMIT=<sha>
BASELINE_MATCH=YES

WORKTREE_EXPECTED=YES

ENVIRONMENT_MATRIX=PASS
TOOLCHAIN_MATRIX=PASS
DB_SCHEMA_MATRIX=PASS
DB_PRIVILEGE_MATRIX=PASS
GIT_TRANSPORT_MATRIX=PASS
BACKUP_PERMISSION_MATRIX=PASS
EFFECTIVE_ACTOR_PERMISSION_MATRIX=PASS
SYSTEMD_WRITE_PERMISSION_MATRIX=PASS
SERVER_SCRIPT_PERMISSION_PREFLIGHT=PASS

OVERLAY_TRANSFORM=PASS
HELPER_SELFTESTS=PASS
FINAL_OVERLAY_GATE=PASS

PAYLOAD_MATCHES_RELEASE_COMMIT=PASS
FINAL_ZIP_SHA256=PASS
FINAL_ZIP_CRC=PASS
INTERNAL_SHA256SUMS=PASS

DEPLOY_HOST_GITHUB_WRITE_CREDENTIAL_REQUIRED=NO
```

Если хотя бы один обязательный пункт не проверен:
NOT_READY_FOR_USER_INSTALL.

---

# Приложение C. Обязательный release/deploy checklist

```text
WORKTREE_CHANGESET=EXACT
GIT_METADATA_OWNER=EXPECTED
TESTS=PASS

COMMIT=CREATED
PUSH=PASS
REMOTE_RELEASE_COMMIT_VERIFIED=PASS

MANIFEST_RELEASE_COMMIT_MATCH=PASS      [если package rail используется]
PAYLOAD_MATCHES_RELEASE_COMMIT=PASS     [если package rail используется]

BACKUP=PASS
EFFECTIVE_ACTOR_PERMISSION_PREFLIGHT=PASS
DEPLOY_EXACT_VERIFIED_COMMIT=PASS

INSTALLED_COMMIT=<release_commit>
SOURCE_LIVE=EQUAL

SERVICES=<explicit expected state>
DB_CONTRACT=PASS
RUNTIME_SMOKE=PASS
LOADED_COMMIT=<exact runtime build/source commit>
OPERATIONAL_DELTA_COMMITS=<NONE|explicit verified set>
GATE=<explicit expected state>

WORKTREE=CLEAN
CHECKPOINT=STABLE
STOP=YES
```

INSTALLED_COMMIT и LOADED_COMMIT не копируются из MANIFEST автоматически.
Они подтверждаются отдельной post-deploy/runtime проверкой.

## 43. Owner-visible incremental development checkpoints

OWNER DECISION 2026-10-04: длительная development/release работа не выполняется
как один непрерывный multi-hour проход без промежуточного owner-visible
checkpoint.

Обязательная единица работы:

```text
ONE STAGE
-> exact goal
-> bounded mutation scope
-> exact verification
-> owner-visible checkpoint
-> only then NEXT STAGE
```

Правила:

1. Один stage должен иметь одну понятную цель. Нельзя без необходимости
   объединять в один непрерывный проход UI change, schema investigation,
   migration authoring, service redesign, deployment и LIVE readiness.

2. После завершения stage обязательно сообщить владельцу:
   ```text
   STAGE = PASS | BLOCKED | FAILED
   CHANGED
   CHECKED HERE
   GITHUB / DEPLOY / RUNTIME status
   NEXT STAGE
   ```
   Переход к следующему независимому stage не должен скрывать уже достигнутый
   stable checkpoint.

3. Потеря tool connection, timeout или delivery failure не означает, что stage
   надо повторить. Сначала выполнить read-only recovery:
   ```text
   inspect authoritative state
   -> classify what completed
   -> resume from last proved checkpoint
   ```
   Mutation не повторяется вслепую.

4. Git publication является отдельным checkpoint. После publication exact
   `REMOTE_HEAD` проверяется до следующего operational stage.

5. **Source sync + exact verified deploy являются одной operational stage** для
   обычного Git-first release:
   ```text
   verify REMOTE_HEAD
   -> sync operational mirror to exact commit
   -> verify SOURCE_HEAD
   -> deploy exact verified release
   -> verify INSTALLED_COMMIT / LOADED_COMMIT
   -> checkpoint
   ```
   Их нельзя искусственно растягивать на два owner-facing этапа, если между
   ними нет реального blocker / owner decision.

6. PostgreSQL migration выполняется как отдельная mutation только когда текущий
   release действительно содержит schema/data migration. Уже доказанная
   migration не является поводом заново исследовать DB во время несвязанного
   UI change. Release installer всё равно обязан применить required idempotent
   migration согласно exact release contract.

7. Локальное UI изменение не расширяет scope автоматически. Если задача —
   добавить/изменить кнопку, таблицу или отображение существующего control
   contract, обязательны targeted UI/control tests и release verification.
   Повторный research, redesign DB, изменение Strategy semantics или
   архитектурная переработка разрешены только при найденном concrete blocker,
   который кратко фиксируется владельцу до расширения scope.

8. Если в ходе stage найден новый blocker, который требует другого
   архитектурного/торгового решения, текущий stage получает `BLOCKED`;
   нельзя молча уходить в многочасовую соседнюю разработку.

9. После stable checkpoint применять §40: остановиться и сообщить результат.
   Следующий stage начинается как новая bounded unit of work.

Для текущего owner workflow нормальная крупная последовательность:

```text
CANON / DEVELOPMENT RULE
-> IMPLEMENTATION + TARGETED TEST
-> GITHUB PUBLICATION
-> SYNC + DEPLOY [единый stage]
-> REQUIRED MIGRATION [только если release её содержит]
-> RUNTIME/UI VERIFICATION
-> отдельный OWNER ARM, если он вообще требуется
```

Это process rule не изменяет trading policy и не ослабляет fail-closed
release/LIVE gates.



## 44. Installer и торговая независимость — OWNER DECISION 2026-10-08

Installer имеет только release/backup/schema/service ответственность; наличие любых
Exchange positions/orders, StrategyPosition и queued/running trading commands
не запрещает deploy и не разрешает installer исполнять, исправлять или удалять
торговые команды. Gate, execution permissions, live-arm sessions installer
не открывает, не закрывает и не модифицирует.

После переключения и запуска штатный private-runtime reconciliation получает
актуальные позиции, ордера и protection **от Bybit к БД**. Никакого replay
локального снимка на Bybit. Installer только наблюдает успешную свежую сверку
и сообщает об отсутствии evidence как operational finding без вмешательства
в торговые объекты. Сохранение transactional delivery/идемпотентности
незавершённых команд — обязанность Execution/Lifecycle.

Любой release по-прежнему требует exact Git commit, backup/rollback,
совместимых DB migrations, import/runtime/schema tests и сохранения owner-arm
state; сервисы нельзя считать защищёнными только потому, что они active.

### 44.1 БЕЗУСЛОВНАЯ НЕЗАВИСИМОСТЬ РЕЛИЗА ОТ ТОРГОВОГО ИНВЕНТАРЯ — OWNER CLARIFICATION 2026-12-05 (#849 / #865)

**ОТКРЫТЫЕ ПОЗИЦИИ, ОРДЕРА И НЕЗАВЕРШЁННЫЕ ТОРГОВЫЕ КОМАНДЫ НЕ ЯВЛЯЮТСЯ УСЛОВИЕМ ДОПУСКА, ОСТАНОВКИ, ПОВТОРА ИЛИ ОТКАТА ТЕХНИЧЕСКОГО РЕЛИЗА, RESTART ИЛИ BACKUP.**

Это обязательное прямое указание владельца, уточняющее §§44–46, 50.6
и 50.7.1, а не новый торговый контракт.

- По действующему торговому контракту начальные SL/TP устанавливаются
  непосредственно на Bybit вместе с Entry (TC §7.6.3); Execution
  подтверждает фактическую защиту по правилам TC. Защита находится на бирже,
  а не в памяти CRIPTA. Exit меняет уровни согласно immutable ExitPlan.
  Временный перерыв сопровождения во время штатного обновления принят
  владельцем как эксплуатационный компромисс; он не повод ждать FLAT.
  Это правило не утверждает, что фактическая доходность или исполнение
  SL/TP всегда совпадут с планом, и не является live-attestation позиции.
- Release Controller / installer / backup не владеют торговым инвентарём.
  Не запрашивать signed FLAT, zero positions/orders/commands, одинаковость
  торговых снимков до/после, подтверждение финансовой готовности или
  ожидание закрытия сделок как условие технической операции. Не требовать
  создания реальной сделки ради проверки release rail. Нельзя переносить
  эти требования в preflight, startup, stability window, rollback,
  соседний компонент либо повторный релиз под другим названием.
- Технический релиз проверяет только software/source/artifact/ABI/schema,
  actor, backup/rollback, physical unit/loaded identity, scoped ownership,
  собственную функциональность компонента и сохранение границ соседей.
  Installer не отменяет, не создаёт, не переносит SL/TP, не закрывает
  позиции, не переписывает pending commands и не меняет ARM/permissions.
  Доказанный технический дефект или неизвестный outcome самой установки
  сохраняет соответствующий технический gate. Неизвестный outcome
  торговой команды изолируется её Execution/Lifecycle owner, а не
  превращается в общий запрет установки.
- После restart/cutover соответствующий Private Runtime/Execution/Lifecycle
  owner получает свежий полный аутентифицированный paginated Exchange
  snapshot и историю order/execution/fill за пропущенный период:
  позиции, ордера, действующую защиту, частичные исполнения, закрытия,
  комиссии, фактический PnL и ownership/ExitPlan lineage. Bybit → БД,
  idempotent reconciliation и recovery epoch по §45 / ARCH §§46–47.
  Закрытие или изменение позиции за время простоя — штатное событие;
  нельзя требовать равенства прежнего и нового торгового инвентаря.
  Неполный снимок не равен FLAT, неизвестные результаты не выдумываются.
  Ни один stale local snapshot не переигрывается на биржу.
- Installer наблюдает recovery и отражает отдельно technical deployment,
  собственное runtime behavior и trading recovery/readiness.
  Временная недоступность Bybit — operational finding / RECONCILING /
  scoped readiness BLOCKED, не основание отменять исправную установку.
  Требуемое runtime behavior не объявляется проверенным до фактических
  свидетельств. New Entry admission, защита, неизвестные торговые
  outcomes и OWNER ARM остаются независимыми обязанностями их owners.
  Observer, Dashboard и backup не получают private credentials или
  signed financial gates только потому, что участвуют в release.
- Исполнитель не повторяет владельцу вопрос о допустимости обновления
  при OPEN и не представляет отсутствие реальной открытой позиции для
  испытания как deployment blocker. Регрессионные сценарии OPEN,
  pending, partial fill/close и recovery проверяются детерминированно
  и на изолированном C0/C1/C2 по §59.7. C3 — отдельная торговая проверка,
  не условие технического релиза. Никакого нового максимального времени
  простоя, торгового порога или автоматического ARM это уточнение не вводит.

## 45. Routine restart recovery contract — OWNER DECISION 2026-10-08

Installer installs exact verified software, regardless of positions/orders, without Exchange mutations. Restarted Execution/Lifecycle must reconcile current Exchange-to-DB inventory, paging all results, and historical order/execution events, then record a recovery epoch; installer only observes recovery. Tests must cover 60 concurrent positions, opens/closes during downtime, pagination, delayed WS events, duplicate recovery, two independent connectors, ambiguous pending mutations and partial Exchange read. Never infer an empty account from an incomplete snapshot.

## 46. Release-bound REAL Entry admission and operator CRITICAL — OWNER DECISION 2026-10-09

This section supplements §44 and §45. Existing Exchange positions/orders,
StrategyPosition, pending execution commands, Exit and reconciliation **never**
block the installer. Installer remains release/backup/schema/service-only and
does not mutate mainnet gate, execution permissions, LIVE-arm sessions or trading
objects as an implicit side effect.

For an application/trading runtime release transition, the independent owner-
authorized control plane must inhibit **new REAL Entry admission** before
switching LOADED_COMMIT. The inhibition must not interrupt existing Exchange
protection, Exit, position supervision, private-runtime reconciliation, or
resolution of pending/ambiguous commands. It must not manufacture an Exchange
mutation or relabel an open position as a deployment blocker.

OWNER DECISION 2026-10-15 — historical flat-inventory retirement condition:
**SUPERSEDED by OWNER DECISION 2026-10-21**. Requiring zero Exchange
positions/orders, zero pending commands, zero reservations/slot claims or a
current StrategyExecutionBinding before retiring a previous-release LIVE-arm
session incorrectly coupled **new Entry authorization** to independent
existing-position/Exit lifecycle. These conditions are not retirement gates.
The former proven-flat criterion has no current normative effect.

OWNER DECISION 2026-10-21 — superseded Entry authorization on release switch:
Once a verified application LOADED_COMMIT changes, all prior-release ACTIVE
LIVE-arm sessions are invalid for **new REAL Entry** immediately by exact
release identity, irrespective of existing Exchange positions, protection,
pending orders/commands, reservations, ownership, historical bindings or
current account inventory. The independent Lifecycle/control plane (never
the installer) retires these old ACTIVE rows to CLOSED when the global
mainnet new-Entry gate is OFF and the current exact LOADED_COMMIT is proven.
For each retirement it durably preserves the original session identity,
old and current release hashes, timestamp and reason
`RELEASE_SUPERSEDED_ENTRY_AUTHORIZATION_ONLY`. It neither assigns an
unproven TradingAccount to a legacy Strategy-level arm nor claims that
positions/orders were flat. UNKNOWN Exchange exposure does not prevent
retirement of expired **Entry authorization**.

Retirement is strictly a control-plane/archive action: it cannot close,
cancel, change or reassign any Exchange order/position, protective stop,
pending command, capital reservation, physical slot or Exit owner. Execution,
Lifecycle and Universal Exit continue independent fresh authenticated Exchange
reconciliation and exact position/ExitPlan recovery under §44–45 and ARCH §46.
Recovery success or a closed historical arm never auto-enables mainnet,
execution permissions or Strategy activation and never grants a new LIVE arm.
Unproven fresh release readiness blocks **new REAL Entry only**, with an
explicit, scope-specific reason; it does not roll back a successful installer
merely because an Exchange position is open. No new polling service is added:
the existing Lifecycle Supervisor performs retirement in its normal cycle.

Once LOADED_COMMIT changes, release-bound LIVE-arm sessions from a different
application commit are **not transferable**. Reopening new REAL Entry requires
exact-release readiness evidence and a **new explicit OWNER ARM**, never silent
installer re-arm. No prior owner approval or boolean mainnet gate alone
authorizes Entry against a mismatched release.

A persistent control-plane health invariant must independently check:
- global mainnet gate and active Strategy/Execution permission;
- exact installed/loaded application release identity;
- release-bound ACTIVE LIVE-arm sessions for all effective REAL Strategy scopes;
- the actual consumer's REAL Entry admission readiness (including explicit
  `REAL_EXECUTION_SELECTED_BUT_NOT_ARM_READY` rejection).

On mismatch, failure or unavailable prerequisite with new REAL Entry ostensibly
enabled, fail closed for **new** Entry and emit durable operator CRITICAL with
stable identity, actual reason, release/session IDs, affected symbols, detection
time and recovery state. It must not wait for a new trading signal or require
that a normal EntryDecision be recategorized as a lifecycle fault.

The authenticated portal must show a conspicuous **red top-of-screen banner**
while the CRITICAL remains active, irrespective of audio setting, tab, reload,
browser session or acknowledgement. Acknowledgement records operator awareness,
not fault resolution. Banner resolves only after independent fresh recovery
evidence; it must state plainly that existing positions and Exit continue.
Audio is supplemental and subject to browser policy.

Release tests must cover: open position + pending order + deploy, commit
mismatch with gate ON, silent/no-signal periods, stale/not-ready admission,
durable CRITICAL creation/deduplication/recovery, banner after refresh with
sound disabled, failed/incomplete reconciliation and preserved Exit. Never
claim release readiness merely because systemd reports services active.


### 46.1 Automatic post-deploy readiness with manual OWNER ARM — OWNER DECISION 2026-10-20

The owner requires release completion to drive an automatic, bounded
post-deploy verification using existing owners, rather than leaving stale
LIVE-arm incidents for the operator to diagnose. Do not move trading-state
mutation into the canonical installer: it remains release/backup/schema/
service-only as specified above. Orchestrate through the independent
owner-authorized control plane / Lifecycle Supervisor.

Report a durable, operator-visible exact-release state:
DEPLOYED, RECONCILING, BLOCKED(reason, scope, evidence, time), or
READY_FOR_OWNER_ARM. Validate remote/source/installed/loaded identity,
required services, schema and consumers, authenticated complete fresh
Exchange inventory and identity, reconciliation, existing position/Exit
continuity, ambiguous commands and claims, authorized account bindings,
per-scope Strategy settings/permissions, release-bound admission and
exchange/account capabilities before READY. Existing exposure is never a
flat-account prerequisite and must not block the installer; the independent
runtime may report a specific unresolved protection/Exit fault as BLOCKED
for new-entry readiness while continuing Exit. Superseded Entry-only LIVE-arm
sessions retire independently under §46, including with open positions and
without a current legacy StrategyExecutionBinding. Do not clone, migrate or
silently open new-release arm sessions.

READY_FOR_OWNER_ARM is a technical pre-arm status, NOT approval of financial
risk, not LIVE readiness for execution without owner action, and never
automatically sets the mainnet gate or creates/extends OWNER ARM. The operator
must explicitly authorize exact Strategy/account/release scopes; re-evaluate
freshness and safety atomically at that action and reject stale or mismatched
evidence. A partial, UNKNOWN or failed check is BLOCKED with precise cause;
existing position protection, Exit and reconciliation continue unchanged.
Readiness reporting/notifications may not claim delivery unless configured and
verified. Implementation requires tests across stale arm, missing binding,
multiple accounts, one-way/hedge policy, lost connection, exit ownership,
restart, dashboard display and manual authorization boundaries.

## 47. Parallel development and serialized production deploy — OWNER DECISION 2026-10-11

Parallel development, independent feature branches, tests, review and publication
of nonconflicting changes are allowed. GitHub `PH1119057/cripta:main` remains
the sole source authority; a developer must verify the current remote base and
reconcile concurrent upstream changes before publishing. Never force-push over
another contributor's work or silently overwrite an intervening changeset.
Conflicting modifications require explicit integration and applicable tests;
a later commit must include already accepted changes rather than implicitly
reverting them.

Здесь **нет repository-wide mutex и состояния «`main` занят другой задачей»**.
Открытая CORE-ветка/PR, выполняющаяся разработка или продвижение remote `main`
не блокируют отдельные `docs/*`, `research/*` либо иной непересекающийся
workstream. Продвижение `main` означает обычный refresh/reconcile ветки перед
publication/merge, разрешение только фактических конфликтов и повтор affected
checks. Оно не требует ждать завершения несвязанной ветки. Ожидание допустимо
только при доказанном пересечении изменяемых файлов/контрактов, одной и той же
task/worktree/publisher identity, required GitHub gate либо production deploy
lock; предполагаемый будущий конфликт не является блокером.

**Publishing source is not deploying production.** Documentation-only changes
may be published while another release is being prepared, provided they do not
silently change active canon, mandatory routing, release content or LIVE rights.
Such publication changes `REMOTE_HEAD` / `SOURCE_HEAD` and must not be
misrepresented as a new `INSTALLED_COMMIT` or `LOADED_COMMIT`.

Production deploy is a **single-writer operation** across all contributors,
operator sessions, automations and deploy entrypoints targeting the same
production environment. Before any filesystem, database schema, service or
release-pointer mutation, the installer must acquire one effective exclusive
cross-process deploy lock. The lock covers preparation-dependent state
validation, installation, migrations, service restart, post-deploy verification
and final completion/rollback. A second deploy must fail closed or wait visibly;
it may not interleave with the first. Lock ownership, release SHA and lifecycle
must be auditable. Stale/abandoned lock handling requires verified owner/process
and state evidence, not blind removal. Lock correctness must be tested across
two independent concurrent deploy invocations and failure/rollback paths.

Each installation pins an exact GitHub-verified release composition. Immediately
before acquiring mutation rights it rechecks `REMOTE_HEAD`, `SOURCE_HEAD`,
expected baseline, `INSTALLED_COMMIT`, active operational deltas and any
in-progress release; if assumptions changed, stop and require a fresh
integration/release plan. Changes published after a release SHA was selected
do not silently enter that release. Concurrent documentation updates do not
justify bypassing exact application release composition checks.

A deployment lock is **not** a trading lock and does not itself alter the
mainnet gate, LIVE-arm, existing positions, protective orders or Exit owner.
The §44–§46 separation and explicit owner re-arm rules remain mandatory.
Until the effective lock rail and its concurrency tests are verified, report
`DEPLOY_SERIALIZATION=NOT_VERIFIED` and do not claim concurrent deployment
safety merely from this documentation decision.

## 48. Identity/key/storage migration gate — OWNER DECISION 2026-10-16

Any migration from the current single-account identities to ARCH §49 is treated
as a major PostgreSQL/runtime contract change. Destructive cleanup is the final
stage, never discovery.

Required order:

~~~text
R0  READ-ONLY DB/source dependency map
R1  additive identity schema/columns/registries
R2  register current proven Venue/MarketSource/TradingAccount identities
R3  proven-only backfill
R4  preserve ambiguous legacy identity as UNKNOWN/LEGACY
R5  account-scope private state / position / order / execution keys
R6  introduce StrategyExecutionBinding / ExecutionLeg
R7  market-source/instrument identity cutover
R8  compact analytical representation + consumer migration
R9  dual-read/parity/restart/recovery verification
R10 new constraints + prove legacy writer/reader path unused
R11 retention/deletion only after equivalence and backup gates
R12 physical PostgreSQL space reclaim by an approved method
R13 at least 7 days disk/runtime/research observation
~~~

### 48.1 Additive before destructive

The first production migration must preserve the old readable path while new
identities are introduced. Existing columns/keys/tables are not renamed,
dropped or repurposed as the first step.

Backfill may assign a concrete trading_account_id only when exact evidence proves
the account. Historical NULL/ambiguous/BYBIT:UNIFIED-era facts that cannot be
proven to a unique future account remain explicit LEGACY/UNKNOWN; symbol/time
proximity is not sufficient.

Dual compatibility must have one declared authority and deterministic parity.
Uncontrolled permanent dual-write truth is forbidden. If temporary dual write
is required, reconciliation/equality checks and retirement criteria are part of
the migration.

### 48.2 Consumer and key cutover gate

Before enforcing new account-scoped keys, inventory and test all readers/writers
including runtime, Dashboard, reports, archive/export, replay/research,
Lifecycle Supervisor and release/pre-arm checks.

Order/exec identifiers are scoped according to exact adapter/provider semantics.
Do not globally widen/narrow uniqueness by guess.

Before an ordinary in-service old-identity retirement, and before any REAL
authorization following a staged cutover, all eight gates are mandatory:

~~~text
NEW_WRITER_PATH                 = PASS
NEW_READER_PATH                 = PASS
ACCOUNT_SCOPE_PARITY            = PASS
MARKET_SOURCE_PARITY            = PASS
RESTART_RECOVERY                = PASS
REPORT_REPLAY_RESEARCH          = PASS
LEGACY_REQUIRED_READERS         = 0
BACKUP_ROLLBACK                 = PASS
~~~

A narrowly scoped offline migration exception follows. It does not turn the
eight requirements into optional criteria for trading.

### 48.2.1 Staged offline single-account-to-multi-account cutover — OWNER DECISION 2026-10-27

The owner has authorized a **breaking infrastructure release** to replace
historical single-account global primary keys with account-scoped unique
identities, with REAL disabled. Production implementation is allowed to be
verified **after** an atomic offline schema/software cutover rather than
pretending that the old single-account system already meets all target
two-account runtime gates. This is a temporary transition protocol, **not**
the regular LIVE release procedure or permission to ship an untested migration.

Bounded release intent:
- Legacy R1 MAIN data remain historical, with their true existing
  account/provenance; old strategies do not gain new binding/activation.
  `LEGACY_UNKNOWN` remains explicitly unknown. Do not relabel, discard,
  truncate, reconstruct arbitrary foreign keys or infer historic owners.
- The new architecture is TradingAccount-isolated private state and
  StrategyActivation -> ExecutionLeg -> TradingAccount binding. Reporting
  aggregates net account-scoped executions into the exact Strategy result.
  One Strategy using several SUB accounts is target capability, not a claim
  that the current PRIMARY-only implementation already supports fan-out.
- Registration of an operator-supplied provider UID with
  `OWNER_ASSERTED_PENDING` is a provisional identity record. It is not
  signed connector verification or REAL admission; do not silently promote
  it to `SIGNED_VERIFIED`.

Required **BEFORE** any staged production schema/service mutation:
1. Fresh exact GitHub main/release composition, installed/loaded identities,
   no uncertain concurrent publisher, dirty worktree, maintenance job or lock.
   Source changes must be tested and published via the standard §8 Git-first
   route; the installer must accept one exact verified approved release.
2. Owner-authorized `STAGED_OFFLINE` plan and controlled maintenance window.
   Independently check Exchange open positions/orders for every affected
   account, plus local hot inventory, protective-order ownership and active
   jobs. No unexplained open Exchange exposure may be left without a safe
   ongoing Exit/reconciliation owner when the installer stops services.
3. Global mainnet gate OFF; no enabled REAL execution permissions, active
   LIVE-arm or real attempts. Keep new REAL/Entry disabled through migration
   and all post-cutover checks; no automatic arm or trade smoke.
4. Independently restore a consistent recent full production backup, with
   owner/roles/WAL/dependent material needed for an actual rollback. Prove
   exact backup/read/write actor, path, disk headroom and rollback steps from
   that restore. Keep the archive immutable. An untested `pg_dump` command
   or an old clone rehearsal alone is insufficient.
5. Verify all five new account-scoped indexes, preserved PK/FK dependencies,
   all existing row counts/provenance, old-writer quiescence and minimum
   offline tested two-account writer/reader/schema/restart smoke. Verify the
   installed candidate and its migration on an isolated copy. Do not run
   a schema mutation against still-running old-code writers.
6. Enumerate all currently active and restart-managed readers/writers; either
   prove they tolerate the target schema or explicitly keep them stopped
   until fixed and checked. Do not restart an unverified legacy writer.
   Record the exact rollout/rollback decision point and owner.

**DURING** the staged release:
- Under the exact authorized PostgreSQL migration actor apply only the
  versioned, fail-closed, transactional physical-key migration; keep
  all original private rows, fees, trades, audit and legacy lineage intact.
  Change no Strategy policy, Exchange order, secret, API account or LIVE arm.
- Install source and schema as one exact composition; separate
  `SOURCE_HEAD`, `INSTALLED_COMMIT`, `LOADED_COMMIT` and
  `OPERATIONAL_DELTA_COMMIT(S)`. Do not mark cutover PASS merely because
  systemd reports active.
- Check row parity, ownership, source lineage, read compatibility and
  restart/reconciliation separately for MAIN and SUB, with account-local
  failure isolation. Verify the rollback point **before** enabling
  dependent writers.
- A failed mandatory post-check is not permission to guess ownership or
  accumulate unbounded new data. Keep trading OFF; stop affected writers,
  either repair within the explicitly protected reversible offline window
  using a new exact reviewed changeset, or restore the verified baseline.
  Do not claim deployed/runtime verified until behavior passes.

**AFTER** staged installation, before ANY REAL/MICRO_LIVE:
all eight §48.2 gates must be explicitly PASS for the exact loaded version;
one Strategy-many-account fan-out needs separate consumer/e2e proof before
claiming that feature. Owner arm and Exchange smoke remain separately gated
by TRADING_CONTOUR, and are never implied by this cutover.

### 48.3 Destructive retention/reclaim gate

Retention/purge follows ARCH §48 only after the identity migration and compact
analytics consumers are proven. Deleting rows is not proof of filesystem space
reclaim. PostgreSQL reclaim method must be chosen from current table/index/free
space/lock evidence and must not blindly use a rewrite operation when disk
headroom is insufficient.

Any irreversible deletion requires a verified restore path to the retained
backup/cold evidence appropriate to that data class.

All normal actor/path/DB-role, backup, release, service and LIVE-arm rules in
this document still apply. Migration/deploy never re-arms LIVE automatically.

#### 48.3.1 PostgreSQL native lifecycle, exceptional R12 and two FULL modes — OWNER DECISION 2026-12-11 (#642)

ARCH §61.7 owns storage lifecycle. Ordinary AUTOVACUUM/VACUUM, bounded retention
and safe partition retirement are normal independent maintenance: schedule
diagnostics, policy evaluation, bounded cleanup and autovacuum, never an
unconditional VACUUM FULL. No trading inventory/FLAT precondition for ordinary
technical operations, consistent with §44.1. Keep financial/causal protection
and exact actor/lock/recovery rules. FULL is a targeted relation rewrite, not
a default whole-database procedure. The existing maintenance owner implements
one reusable rail with distinct diagnostics, admission, execution, reconciliation
and recovery; source/install/authorization/actual result remain separate.

**Default capacity policy (owner-approved 2026-12-11):** System SSD trigger
80% used, target 70%; minimum expected net physical benefit 5% of measured
filesystem capacity across the eligible batch (not 5% of a table, and not
an asserted guaranteed reclaim). Measure actual filesystem capacity/available
bytes consistently, relation heap/TOAST/index bytes, internal reusable space,
growth, WAL, locks and last verified rewrite/result. Evaluate whether normal
reuse will avoid growth; no-op if unjustified. The batch threshold is not
a requirement that each individual relation yield 5%. Retain exact per-table
results. Hysteresis avoids churn; a diagnosed need may be reviewed independently
in an owner-requested/manual or current one-time recovery operation. No
fixed recurring FULL calendar or invented minimum interval.

**AUTOMATIC FULL:** trigger only on justified need and independently verified
safe window, not on timer alone. Existing control/Entry owner first inhibits
new admission and drains in-flight activity; obtain fresh exact MAIN/SUB
Exchange inventory proving no positions, orders or unresolved commands,
including local pending/ambiguous execution; recheck after inhibition to
avoid the race. Unknown inventory is not FLAT. Quiesce only proven conflicting
writers/readers/timers; keep unrelated services and private signed read
capability when possible. A scheduler may defer/re-evaluate when window
absent; no forced close/cancel, no new ARM.

**MANUAL FULL:** an explicit authenticated owner/administrator request chooses
the exact scope and is not conditioned on FLAT/no orders. An OPEN position
does not by itself block technical maintenance. Apply TC §4.19.4 for
position protection, planned pause of dynamic Exit if necessary, warning and
Exchange-authoritative recovery. No forced close/cancel, order submission
or modification, silent permission/ARM changes. Owner accepts the bounded
technical pause, not unknown/unprotected exposure or loss of data. Administrator
authority must be actual authenticated and authorized, not a CLI label.
If protection is uncertain, keep required protection owner available and
select nonconflicting scope or resolve the actual safety gap; do not invent
a blanket technical inventory gate under another name.

**Current one-time R12 (Issue #642):** explicit owner approval 2026-12-11
to complete physical cleanup of accumulated bloat after this canon is
published, accepting necessary temporary service downtime or accidental
service failure as a recoverable event, not a standalone release blocker.
Warn owner before stopping affected internal trading services (exact scope
and expected operational impact); no repeated generic confirmation for
this bounded operation. No unrelated shutdown, no permission to ignore
actual risk or waive recovery/actor/Exchange protection gates. Preserve
the existing PR #1086 work and reconcile its admission with this contract.
Perform exact relation-by-relation selection, not indiscriminate database
FULL. This owner exception is limited to current R12, not future automatic jobs.

**Common execution sequence:** current GitHub/main + installed actor/source,
exact current relation/OID/physical bytes, data class/consumer/FK/trigger and
protected scope, independently verified appropriate recovery path on separate
volume, sufficient peak rewrite+index/WAL/sort/other growth headroom,
bounded lock/statement limits, actual conflicting actor exclusion. Use
existing proven immutable backup/restore receipts where their exact bytes,
scope, recovery capability and compatibility remain valid; verify only the
new/current affected evidence needed to close a gap. Physical-only rewrite
does not change logical rows: prove current scope/linked rows/catalog and
appropriate tested recovery, independently of unrelated mutable inventory;
do not demand a repeated whole-db restore solely because current timestamps
advance. If the prior archive does not cover necessary current irreplaceable
data, obtain the missing scoped checkpoint; preserve full-cluster gates
for DEV §49 and destructive/wide changes under ARCH §61.2.1.
Do not claim an old scoped proof covers new/different data or treat a
logical compact scratch rewrite as measured worst-case production peak.

Acquire actual maintenance/deployment exclusion; inhibit new Entry via its
owner if required, drain conflicting jobs naturally, fence reviewed service
starts where needed, record original state before mutation. PostgreSQL 16
actual postgres actor, one relation per attempt, durable intent before
DDL, sampled space/lock guard, bounded cancellation of own SQL. After each
rewrite verify logical row/linked/catalog preservation, relation/DB/PGDATA/WAL
and filesystem before/after separately; restore affected service state and
verify behavior, then reconcile trading owners per TC §4.19.4 / §45.
Unknown outcome means reconcile before any retry. Failures pause the affected
scope, not unrelated work; preserve journal, archive and current protection.
No blanket DROP, CASCADE, fsync disabling, PGDATA manipulation, or hidden
financial mutation. Keep ARCH §48.3 seven-day stability acceptance.

Partition schema/consumer migrations belong to CORE/cross-contour per
§50.1, with additive tested migration, parity, rollback and release.
This documentation establishes policy, not an installed coordinator,
verified production job or authorization to bypass existing security gates.

## 49. One-time emergency PostgreSQL System SSD recovery — OWNER DECISION 2026-10-18

ARCH §50.0 permits a one-time physical cold-copy and clean operational PostgreSQL rebuild before logical R10b/R11/R12 completion. Not permission for row deletion, strategy/source changes, identity/key reinterpretation or LIVE.

Mandatory BEFORE mutations: fresh GitHub main; installed/loaded release and operational deltas; exact OS mount/volume/path inventory; all systemd service/timer/job writers and dependencies; independently verified Bybit open positions and orders with fail-closed Exit owner shutdown; mainnet gate=0 and zero active LIVE-arm; tested logical backup AND separately tested full physical cluster rollback including WAL, roles, configs, tablespaces, owner/mode/ACL; exact writer/path/sandbox permissions under §5.1 and §19.1–19.4; sufficient Data capacity with margin; explicit minimal operational DB table/role/consumer/recovery manifest and rollback trigger. Missing gate is HARD STOP.

Sequence: (1) disarm writers and timers in dependency order; prove no writes/clients; stop production PostgreSQL cleanly. (2) remove only verified stopped validation PGDATA under /data/cripta/pg_restore_validation_20261018, retain checked logical archive. (3) copy full stopped production PGDATA from /var/lib/postgresql/16/main plus external configuration under /etc/postgresql/16/main and all required WAL/tablespaces to Data; preserve metadata, verify bytes/hashes and isolated boot/rollback. (4) only after complete recovery proof, retire original System SSD cluster reversibly and make room. (5) build new minimal operational PG on System SSD; transfer only fully inventoried indispensable state, irreplaceable history/fees/ownership/audit and correct roles, grants, constraints, triggers; test consumer equivalence and restart/recovery. (6) restart passive/read-only CRIPTA services in dependency order, verify liveness AND behavior, then remaining permitted services; observe storage for seven days. LIVE remains OFF pending separate explicit owner arm.

Never move running PGDATA, drop unique history, change Strategy/Entry/Exit/analytics code, use uncontrolled root/recursive permission escalation or silently deploy a different release. Archive and new operational DB are distinct. Source sync is not deploy. R10b/R11/R12 status remains NOT COMPLETE until independent canonical gates PASS.
## 50. Изоляция Git workstreams и границы публикации — OWNER DECISION 2026-10-22

**Authority неизменен:** единственный канонический publisher — GitHub `PH1119057/cripta:main`. Research, docs, core code, operational maintenance и Dashboard остаются в одном репозитории; это разделение процесса, НЕ перенос capability, source roots или stores. Изолированные ветки/worktrees не дают отдельного authority; публикация в `main` не является deploy, а deploy не является LIVE-arm. Existing worktrees/branches/PRs не удаляются, не переписываются и не сливаются автоматически.

### 50.0 Canonical repository root topology — OWNER DECISION 2026-11-15

Target top-level project layout в GitHub repository:

```text
.github/     GitHub/system repository infrastructure
docs/        current canonical/project documentation
engine/      target root всего активного CORE engine/code/config/tests/operations
research/    active Research source/methods/tests/tooling
archive/     historical/retained non-current artifacts
```

Root files имеют точный active allowlist:
`.gitattributes`, `.gitignore`, `.python-version`, `README.md`, `AGENTS.md`,
`pyproject.toml`, `uv.lock`, `bybit_workbench.spec`. Последний остаётся
активным Windows packaging input до отдельной packaging-path migration. Любой
другой новый project file или directory в repository root запрещён: он должен
иметь owner и жить в canonical/transitional root либо быть явно system-managed.

Это **target topology**, а не утверждение о завершённой миграции. До отдельного
tested path migration существующие `src/`, `operations/`, `scripts/`,
`tests/`, `config/` остаются transitional physical CORE roots,
потому что их используют imports/CI/package/release/runtime contracts.
`research_tools/`, `patches/`, `patch_backups/` классифицированы как
inactive legacy и уже перенесены в `archive/` owner-approved cleanup 2026-11-15. Нельзя переименовать активные roots ради красоты без
одновременного обновления всех consumers и tests.

Historical Pxx/EO/SE/ENTRY_BOT/PATCH-like directories, old root patch/readme/
launcher/dashboard files и иные доказанно неактивные legacy artifacts не
являются active project roots. После exact
dependency/reference classification их штатное место — `archive/**`; такой move
должен сохранять bytes/Git provenance и не превращать archive в executable
dependency. Scope checker обязан распознавать canonical `archive/**` и exact
approved legacy-root housekeeping, но остаётся fail-closed для любого иного
unknown top-level path.

Отдельный repository source root `production/` выведен из target/transitional topology owner-approved consolidation 2026-11-15: его current `dispatcher_v2` Python modules принадлежат единому `src/bybit_workbench/**`; retired profile-based `strategy_dispatcher` source сохраняется только под `archive/legacy_strategy_dispatcher_source/**` и не является active package. Installed runtime может сохранять старый release до отдельного verified deploy; source merge не доказывает runtime cutover.

До завершения physical `engine/` migration branch/path scope ниже продолжает
описывать текущие transitional physical roots; это migration compatibility, а
не постоянное разрешение разрастаться корню.

Каждая независимая работа начинается от проверенного актуального remote `main`, имеет ровно один task owner, отдельную тематическую ветку и isolated worktree. Перед публикацией проверить новый remote head, разрешить изменения upstream без force push и без перезаписи чужих изменений, явно перечислить изменённые пути, выполнить относящиеся к задаче тесты и сохранить research evidence. При совпадении изменяемых canonical файлов параллельных задач один editorial integration owner последовательно разрешает PR; изоляция веток не устраняет текстовые конфликты в одном файле автоматически.

`Актуальный remote main` — это проверяемая и обновляемая база, а не глобальная
блокировка на время чужой работы. Независимый workstream может начаться от
текущего `main`, продолжаться параллельно и перед merge принять новые upstream
commits обычной Git-интеграцией. Временная integration branch или ожидание
чужого merge нужны только для конкретного доказанного пересечения, а не потому,
что в репозитории уже открыт другой PR.

### 50.1 Четыре стандартных типа веток — MAINTENANCE added by OWNER DECISION 2026-12-05

- `research/<task>`: только `research/**`, `tests/research/**`, `scripts/research/**`; source snapshot / manifests / large run outputs по RESEARCH_COMPUTE §17 — на data-disk, без vendor datasets и outputs в Git. Исключение: точный `operations/dashboard/instrument_research_catalog.json` допускается только с независимой владельческой регистрацией `owner-approved-ledger-registration`, отдельным QC и контрактом RESEARCH_COMPUTE §23. Это не разрешает менять Dashboard code.
- `docs/<task>`: только `docs/**`, root `README.md`, `AGENTS.md` и точный derived `operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt`. Изменения по INDEX §17; authoring/верификация канона не равны patch или runtime release. Исследовательский исполнитель не вправе параллельно переписывать эти файлы своей research веткой.
- `maintenance/<task>`: только target paths `operations/maintenance/**`, `tests/maintenance/**`, `scripts/maintenance/**`, `.github/scripts/maintenance/**` и `.github/workflows/maintenance-*.yml`. Workstream владеет reusable non-trading host/DB/service housekeeping: retention/compaction, backup/restore verification, disk/WAL/log/cache cleanup, bounded inventory/diagnostics и их собственными installers/tests. Он не владеет trading runtime, shared application modules, DB schema migrations, Strategy/Entry/Exit/Execution, canonical docs, research data/methods, Dashboard либо общим Release Controller.
- `core/<task>`: executable `src/**`, shared/application `operations/**` за исключением maintenance target paths, `tests/**` за исключением `tests/research/**` и `tests/maintenance/**`, `scripts/**` за исключением `scripts/research/**` и `scripts/maintenance/**`, shared CI `.github/workflows/**` / `.github/scripts/**` за исключением maintenance target paths, и exact active build root files (`pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`, `.gitattributes`, `bybit_workbench.spec`). Canonical docs, чужие research outputs и isolated maintenance files не менять. Любой опасный trading/control/mutation change сохраняет полные release, rollback и LIVE gates.

`maintenance/<task>` — отдельная краткоживущая task branch от актуального
`main`, а не постоянный fork и не второй source authority. Existing
maintenance-like files вне target paths остаются CORE до отдельной tested
migration; нельзя молча переклассифицировать или переместить их ради имени.
Изменение shared dependency/build files, DB migrations, runtime imports либо
общего Release Controller является CORE/cross-contour change, а не
MAINTENANCE escape hatch.

Publication, installation и выполнение maintenance job разделены:

```text
SOURCE MERGED
!= MAINTENANCE TOOL INSTALLED
!= MAINTENANCE JOB AUTHORIZED
!= MAINTENANCE JOB EXECUTED / VERIFIED
```

Установка/обновление maintenance tooling должна использовать отдельный generic
component rail и не переключать global trading runtime, не рестартовать
торговые службы и не менять финансовые gates. Сам retention/compaction/cleanup
job по-прежнему требует exact actor, permission preflight, backup/rollback,
concurrency/lock, applicable ARCH §61 retention и server/DB mutation gates.
Merge source или install utility не разрешают destructive execution.

**Implementation state:** current source содержит fail-closed classifier для
`maintenance/*`, positive/negative scope tests, maintenance CI definitions и
generic maintenance component rail. Эти source facts не доказывают GitHub
required-check enforcement, production installation, loaded identity или
runtime behavior; они проверяются и фиксируются отдельно:

```text
MAINTENANCE_CANON=YES
MAINTENANCE_SCOPE_ENFORCEMENT=SOURCE_IMPLEMENTED
MAINTENANCE_SCOPE_TESTS=SOURCE_PRESENT
MAINTENANCE_CI_SOURCE_PRESENT=YES
MAINTENANCE_COMPONENT_RAIL=SOURCE_PRESENT
MAINTENANCE_GITHUB_ENFORCEMENT=NOT_CHECKED_HERE
MAINTENANCE_PRODUCTION_INSTALLED=NOT_CHECKED_HERE
MAINTENANCE_LOADED_IDENTITY=NOT_CHECKED_HERE
MAINTENANCE_RUNTIME_BEHAVIOR=NOT_CHECKED_HERE
MAINTENANCE_PRODUCTION_EXECUTION=NOT_AUTHORIZED_BY_THIS_DOCS_CHANGE
```

Точный scope checker является **implementation**, а не вторым владельцем архитектуры. Неизвестные пути и переименования проверяются по обоим старым/новым путям и блокируются fail-closed. Смена имени ветки не может заменить approved cross-contour review.

### 50.2 Межконтурные changesets

Если один необходимый changeset затрагивает более одного контура (например, CANON UPDATE + CI implementation либо maintenance utility + shared dependency), используется `cross/<task>` с отдельным явным OWNER DECISION, `owner-approved-cross-contour` review marker и проверкой всех affected routes; это не general escape hatch. При касании research catalogue дополнительно нужен `owner-approved-ledger-registration` и record-level QC. Маркер не заменяет реальное подтверждение владельца, applicable canon update и GitHub review; другие неклассифицированные пути остаются запрещёнными.

### 50.3 Merge gate / legacy / завершение

GitHub scope check выполняется в trusted base context без выполнения кода из PR. Проверяется полный список changed paths, включая удалённые/renamed; partial/truncated GitHub file list = BLOCKED. PR в `main` проходит CI и scope; **обязательность** обеспечивается только после включения required check и защищённого `main` (GitHub branch protection/ruleset). Пока эти настройки не проверены, `MERGE_ENFORCEMENT=NOT VERIFIED`; успешный workflow не доказывает, что GitHub физически запрещает обход. Прямой push в `main` должен быть заблокирован настройками репозитория, а не только документом.

Старые ветки, включая старые незавершённые PR, подчиняются новому gate при новой публикации: либо переводятся в scoped workflow через согласованную интеграцию, либо остаются на рассмотрении; **никакой автоматической очистки/force update**. После merge сохраняются Git SHA, результат QC, branch/run provenance и необходимые snapshots; удалять только по отдельному проверенному cleanup plan. Release identity и LIVE controls — DEVELOPMENT_RELEASE §26 и §35 без изменений.

### 50.4 Новый чат: task continuity и запрет дублирующих веток — OWNER DECISION 2026-10-22

При смене ChatGPT-чата незавершённая задача **НЕ становится новой задачей**. Новый исполнитель после mandatory/routed pre-read **до создания ветки, worktree, PR, server writer или повторного запуска job** обязан установить точную identity задачи и найти её предыдущее состояние. Этим пунктом владеет DEVELOPMENT_RELEASE; META/WORK/bootstrap дают только обязательные указатели.

Discovery в порядке:
1. Проверить актуальный GitHub `main`, открытые Issue/PR (включая draft и закрытые без merge), task ID/название/затрагиваемые пути, remote/local ветки и возможный уже опубликованный replacement/merge.
2. Проверить через одобренный read-only rail зарегистрированные серверные `git worktree list --porcelain`, точные branch/HEAD/base, `git status`, staged/modified/untracked, применимый `git diff`, наличие source snapshots и непубликовавшихся коммитов. GitHub **НЕ видит незакоммиченные байты** локального worktree. Mirror `/srv/cripta/source_checkout` не превращается в writer и не используется как рабочий checkout.
3. Проверить durable checkpoint задачи, реальный статус связанных research/replay/deploy jobs и возможного текущего writer/lock. Слова старого чата, память и имя ветки не доказывают, что job завершён либо worktree свободен. Известный `RUNNING` нельзя дублировать запуском.
4. Сопоставить *точное* намерение, scope, changed paths, source SHA, owner, предыдущий результат и следующий шаг. Одинаковая тема без совпадения task identity не даёт права присваивать чужую ветку.

Если найден **один доказанно совпадающий** незавершённый worktree и подтверждены writer/ownership/permission gates, продолжить **в нём же** с сохранением staged/unstaged/untracked файлов и точной source snapshot, не делать reset/rebase/checkout-clean/force push и не терять уже выполненную работу. Если есть только GitHub branch/PR, можно безопасно продолжить от неё в новом разрешённом isolated worktree только после проверки, что локальные dirty/untracked материалы отсутствуют либо отдельно сохранены и учтены. Для старой ветки с неправильным scope нужен отдельный owner-approved migration plan, а не скрытое переименование.

Если найдено несколько кандидатов, неизвестен активный writer/job, невозможно прочитать server state при подозрении на dirty worktree, расходятся ветка и снимок либо есть конкурирующий publisher **той же task/branch/worktree или тех же непубликовавшихся bytes**: `TASK_RESUME=AMBIGUOUS`, `HARD_STOP=YES`, `OWNER_DECISION_REQUIRED=YES` **для создания/изменения веток и повторного запуска этой же работы**. Дать владельцу найденные exact task/branch/worktree/commit/job IDs и безопасные варианты. Независимая задача с другим scope и isolated worktree не становится `AMBIGUOUS` из-за открытой CORE/DOCS/RESEARCH/MAINTENANCE ветки; она проходит собственный discovery и может выполняться параллельно по §47/§50.1. Не объявлять отсутствие доступа доказательством отсутствия работы.

Только после `TASK_DISCOVERY=PASS` и `EXISTING_TASK_MATCH=NONE` (либо explicit owner decision о новой независимой работе после сохранения старого evidence) разрешено создать новую scoped branch по §50.1. Прежде чем начинать длительную работу или прерывать чат, оставить discoverable durable task checkpoint в связанном GitHub Issue либо существующем PR, с task ID, целью, контуром, branch, точным worktree path, base/HEAD SHA, staged/unstaged/untracked summary, writer/actor, job ID/status, evidence/backup location, проверенными результатами, blockers и **одним следующим действием**. Не класть secrets/raw большие datasets в GitHub. GitHub Issue/PR — указатель продолжения, **не** отдельный source authority и **не** резервная копия dirty files. При завершении закрыть task tracker и снять active status после независимого remote verification; cleanup отдельных worktrees/branches по §50.3.

Новый чат начинает ответ по незавершённой задаче с `RESUME_FOUND / NEW_TASK_CONFIRMED / BLOCKED` и exact evidence, а не с молчаливого `git checkout -b`. Это инструкция исполнителю, **не утверждение**, что CI проверяет все server worktrees или что действует автоматическая межчатовая блокировка: такие дополнительные tools/locks потребуют отдельной implementation/release проверки.

## 50.5 Permanent bounded Release Controller — OWNER DECISION 2026-10-30 / 2026-11-03; revised 2026-11-09 (#470)

**OWNER DECISION 2026-12-13:** §50.7.3 separates verified artifact publication from operational release execution. The exact-latest-main selector and its per-operation CI loop below describe the existing transitional rail until the replacement is installed and accepted for the applicable scope. Preserve the no-argument privileged entrypoint, authenticated deliberate invocation, required CI provenance, actor, lock, backup, rollback and financial boundaries.

Permanent controller is the single approved no-argument management rail for an exact verified Git-first deployment. It does not give financial authorization, trading/Exchange permissions, LIVE or OWNER ARM. It must never start automatically as a side effect of CI, a new main commit or source mirror sync.

**OWNER DECISION 2026-11-09:** Ordinary production code release must NOT require a second per-commit owner-authored GitHub Issue #291 comment/nonce/expiry. The deliberate authenticated management action via the existing scoped SentinelX rail is the deployment trigger; the controller independently validates the published artifact and environment. This replaces the earlier per-request GitHub comment requirement only for release operations. It does not remove or weaken financial approval or exchange-related safety gates.

- Fixed no-argument entrypoint; no arbitrary shell, branch, SHA, path, environment variable or financial action from callers. Management identity/authorization belongs to the approved SentinelX/service-start rail, not a fabricated `--operator owner` flag. Do not add an automatic timer.
- Target is the exact protected canonical GitHub `PH1119057/cripta:main` SHA/tree, with a merged scoped PR and independently PASS required GitHub CI including `scope` and `quality`; missing/incomplete checks block.
- Full application release uses exact installed runtime+tooling baseline; Dashboard-only presentation release uses exact current Dashboard UI baseline. Source checkout must be clean and eligible for exact fast-forward to GitHub main; verify actual effective actor/path/ACL/sandbox and a free single release lock.
- Mandatory backup/rollback integrity, immutable installer bytes, exact Git identity, failure recovery and durable audit of invocation, purpose, target/baseline/result. A failed/unknown mutation must be reconciled before any retry.
- Deterministic release purpose from actual exact changed scope: `EXACT_VERIFIED_SOURCE_RELEASE` for ordinary full application/trading code; `DASHBOARD_PRESENTATION_RELEASE` for DEV §8.1 UI/read-model only; `NATIVE_MARKET_SOURCE_CODE_CUTOVER_RELEASE` for a genuinely changed running native writer ABI with the additional §50.5.1 checks. An ABI change can never fall back to ordinary FULL release.
- Dashboard-only scope validation must exclude auth/control/mutation/Strategy/Entry/Exit/Execution changes, preserve trading service PIDs/NRestarts, mainnet gate, Strategy activation and permissions; only approved Dashboard backend may restart.
- **OWNER DECISION 2026-11-20 (#871):** release purpose selection uses verified **operational executable changes**, not a raw blanket count of `tests/test_*.py` and `docs/*.md`. Reviewed non-production tests/docs may accompany a Dashboard-only change without causing `EXACT_VERIFIED_SOURCE_RELEASE`; the existing Dashboard verifier remains mandatory. Actual production-executable files under `operations/dashboard/` other than approved presentation/read-only surfaces, imported test artifacts, unknown/mixed changes or any code affecting another owner must fail closed for Dashboard and must not silently trigger a full trading-service restart. Pure docs/tests alone are not a deployment. Recheck current owner/SHA/path and required CI; never use an open LIVE gate as a reason to ask for DISARMED on a UI-only release.
- The controller verifies REMOTE_HEAD, SOURCE_HEAD, INSTALLED_COMMIT, LOADED_COMMIT, deployed source/runtime mapping and behavior, not service liveness alone. It cannot silently alter mainnet gate, OWNER ARM, Strategy Activation, Execution permission or Exchange orders.
- Tests must demonstrate a management trigger cannot be synthesized by source sync; wrong baseline/commit/tree/purpose, failed CI/scope, dirty source, moving main, actor/path denial, lock collision, wrong rollback, untrusted unit, injection and stale state all block. Tests must also prove a routine release succeeds *without* Issue #291 approval. Native and Dashboard negative cases remain mandatory.
- Deployment authorization change follows OWNER DECISION -> CANON UPDATE -> IMPLEMENTATION -> TEST -> GITHUB -> DEPLOY -> RUNTIME EVIDENCE. A source merge or this documentation alone does not alter already installed Release Controller behavior.

### 50.5.1 Exact native MarketSource producer cutover — OWNER DECISION 2026-11-09 (#470)

Native producer ABI upgrade is a distinct controlled management operation, never an in-place module swap while an old writer is running. An exact reviewed changed-producer SHA on protected GitHub main, plus a deliberate management invocation, selects `NATIVE_MARKET_SOURCE_CODE_CUTOVER_RELEASE` deterministically. No second Issue #291 comment/nonce is required. The one-writer/GAP/rollback guarantees remain strict.

BEFORE: one independent credential-free Bybit `publicTrade` producer with PG advisory lock and immutable original journal. AFTER: one new producer binary with different PID and WebSocket source session; the old session is durably `GAP`, not claimed seamless.

Preflight must verify exact commit+tree/CI/scope/baseline, writer PID/source commit/session, actor/ACL/systemd sandbox, locked release, backup + additive PostgreSQL migrations and source/Exit parity. Only then stop one old producer PID, prove old lock released and record old source session as `GAP` before symlink/unit code cutover. Start one new writer; verify new loaded commit, new PID/session, ACTIVE source and five fresh original native-symbol cursors beyond the cutover watermark, and that the old writer is no longer active. Service-active status alone is insufficient.

If failure is before code symlink cutover, restore the previous exact installed producer. If after cutover, perform verified code/unit rollback to retained baseline; record a NEW source GAP, preserve PostgreSQL original history and existing Exchange protections/Exit owners. Never create a second writer, synthesize missing native events, modify open positions, reopen financial LIVE or silently change strategy settings. Unknown physical outcome is BLOCKED.

Negative tests: absent/wrong producer, wrong code delta, stale PID/session/commit, wrong Git baseline or CI, no GAP or advisory lock release, concurrent writers, empty/late/missing symbol events, PostgreSQL failure, source/Exit parity failure, before/after cutover rollback, moving main and unknown outcomes. Producer upgrade alone never proves per-scope P90 Entry/Exit readiness; ARCH §60, OBS §7.10 and TC §4.18 still own full consumer/Exit acceptance and owner financial gates.


#### 50.5.1.1 P90_MINIMAL — controlled offline Native MarketSource cutover after disk containment — owner scope 2026-11-18 (#642)

Норма §50.5.1 остаётся безусловной для **работающего** writer. Когда прежний семисимвольный MarketSource намеренно остановлен владельцем из-за подтверждённого риска `ENOSPC`, не разрешается временно запускать старый producer только ради выполнения проверки `ACTIVE old PID`. Для **единственного** временного профиля `P90_MINIMAL` (ARCH §60.5.1.2, OBS §7.10.5.8.1) допускается подготовить отдельный *offline old-source GAP → verified new-source* путь через тот же `NATIVE_MARKET_SOURCE_CODE_CUTOVER_RELEASE`, без нового произвольного CLI, без ослабления GitHub CI/scope/rollback и без финансовых прав.

Перед файловым cutover Release Controller и точный installer должны независимо установить: старый systemd unit `inactive` с `MainPID=0`; последний фактический status-файл producer `STOPPED` с **исходным producer commit**; этот исходный Git commit должен быть предком установленного `INSTALLED_COMMIT`, а **все exact producer ABI paths — побайтово неизменными** между ним и установленным baseline. После отдельного обычного выпуска контроллера `INSTALLED_COMMIT` закономерно может быть новее остановленного producer. Последний durable MarketSource epoch должен принадлежать именно **исходному producer commit** и быть `GAP/OWNER_CONTROLLED_STOP`; нет `ACTIVE` исходной сессии; `mainnet=OFF`, активных Entry permissions и LIVE-arm sessions — 0; локальные hot Position/Order и OPEN/RECONCILIATION_REQUIRED ownership — 0. Эта совокупность **не заменяет** обязательный перед реальным допуском независимый signed MAIN/SUB Bybit exposure/protection proof. Новый exact Git-reviewed unit должен явно декларировать `CRIPTA_SOURCE_PROFILE=P90_MINIMAL` и оба R11 optional/anchors флага `0`; изменённый producer ABI проверяется между baseline и target Git SHA. Неизвестная исходная сессия, сломанный backup/rollback, неготовая защита позиций, чужой writer или расходящиеся source/config/status должны приводить к `BLOCKED`, а не к старту прежнего семисимвольного producer.

Непосредственно перед symlink mutation повторно проверить `inactive/PID0`, отсутствие `ACTIVE` epoch и сохранённый старый `GAP`; старый процесс не стартовать и не «останавливать повторно» ради фиктивного cutover. После установки **один** новый Native MarketSource запускается штатно и обязан доказать новый PID, новый `source_session_id`, target loaded commit, все пять новых native cursors и сохранённый GAP старой сессии; затем отдельно доказать 5m/15m публикации, R06/Exit parity и реальные циклы. При pre-switch ошибке прежний поток **остаётся остановленным**; rollback после перехода проверяется по exact baseline и не запускает автоматически старый тяжёлый R11. Нельзя выдавать техническую readiness за OWNER ARM или подтверждение фактического Bybit Exit.

Изменение release security contract требует `owner-approved-cross-contour`, негативных тестов (активный/другой writer, неверная история GAP, чужой release, LIVE или открытая позиция, неверный unit профиль, ошибочная доступность PG, partial deploy, rollback) и полного exact CI. `DOCS/CODE_MERGE` ≠ `DEPLOYED` ≠ `E2E_LIVE_VERIFIED`. Исключение действительно только для утверждённой стабилизации P90_MINIMAL; прочие Native source cutovers продолжают идти исключительно по §50.5.1.


#### 50.5.1.2 P90_MINIMAL — verified post-cutover forward reconciliation of a partially recorded release — OWNER DECISION 2026-11-18 (#642)

**Goal:** do not roll back a uniquely proven, already functioning five-LINEAR native producer merely because an installer failed *after* immutable runtime/tooling cutover and *before* persisting the final `/var/lib/cripta/release/INSTALLED_COMMIT`. This is a narrowly authorized alternative to the post-cutover rollback sentence in §50.5.1, **not** a generic bypass of release, rollback or financial safeguards. A failed release is not labelled successful retroactively.

**PREPARE (independent read-only evidence required):**

- `LAST_FAILED_RELEASE` identifies the exact interrupted target and timestamp. Both actual `runtime/current` and `research/tooling/current`, their in-directory `INSTALLED_COMMIT` and immutable Git-derived files agree on that target. The external official `INSTALLED_COMMIT` remains explicitly recorded as stale. Source mirror and GitHub main identities, provenance and clean worktree are independently checked; do not invent marker consistency.
- The currently loaded native producer is the **one** actual writer with the interrupted target's exact `source_commit`, nonzero PID, unique `ACTIVE` source session, valid PG advisory-lock/epoch ownership and five advancing LINEAR original cursors. The previous session remains durably `GAP`; no synthetic event or source identity correction. Exact source ABI, P90 manifest and R11-disabled flags agree between the actual loaded writer and immutable candidate. If producer/source lineage or PostgreSQL facts are uncertain: stop, use the verified recovery plan, do **not** start legacy seven-symbol R11.
- `mainnet=OFF`, enabled Entry permissions = 0, all global/account LIVE-arm sessions = 0; `runtime.hot_positions`, `runtime.hot_orders` and active position ownership are flat, with independent signed MAIN/SUB Exchange inventory/protection evidence as applicable. No entry/exit/Exchange mutation or LIVE re-arm is authorized by this recovery.
- Retained exact pre-failure backup and rollback resources, host actors/permissions/sandbox, PostgreSQL schema contract, installer lock and available disk are verified. The interruption is classified as a **post-cutover service-state/recording failure**, not an unknown DB/producer mutation. No arbitrary root script or manual `INSTALLED_COMMIT` write.
- The **next** protected GitHub main target is a reviewed, CI-PASS, scope-classified **ordinary FULL** delta from the actual physical immutable runtime baseline, with **no producer ABI changes**, no changes to Strategy/Entry/Exit/Execution or finance, and exact fix of the relevant systemd dependency. The installer must preserve the existing native PID/session and five-symbol source; intentionally paused MAYAK stays inactive **and disabled** through Dispatcher restart and reboot.

**EXECUTE:** after every PREPARE fact is PASS, deliberately invoke the unchanged, approved no-argument Release Controller once. It uses the actual matching immutable runtime/tooling baseline, performs its usual backup, additive migrations, unit installation and full postcheck, and writes the official `INSTALLED_COMMIT` only on successful completion. Require exact target parity across GitHub/source/current runtime/current tooling/official marker, single-writer proof, mandatory consumer/Exit behavior, active/inactive unit states and stable source epoch. Keep failure and rollback evidence; note the prior failed release in the durable audit instead of erasing its history. An unknown outcome, moved main, missing evidence or another failure requires fresh reconciliation **before** further retry.

This is an **owner-approved exact #642 P90_MINIMAL recovery path**. It does not permit skipping CI, deploying unmerged code, changing the native producer ABI silently, rewriting historical PostgreSQL facts, reactivating R11, wiping a disk, or opening financial gates. No repeat owner question for the same already confirmed scoped action is required.



## 50.6 Independent component release method — OWNER DECISION 2026-11-18 (#849)

ARCH §50.1 is the single architecture authority. For the owner-approved release execution redesign see ARCH §50.1.2 and DEV §50.7.3; existing component-local safety and migration requirements remain mandatory. The previous `EXACT_VERIFIED_SOURCE_RELEASE` / global `runtime/current`/single `.venv`/common `managed_services` lifecycle is a **legacy transitional implementation**, not the default target for independently owned processes. A full release remains available only when a shared dependency/ABI/schema upgrade is **proved** to need a coordinated cutover; component-only changes do not acquire authority to mutate other owners by being merged into `main`.

For each service the deployment planner must publish a reviewed immutable **ComponentReleaseManifest**:

```text
component_id / unit instance / executable entrypoint
source_commit + content digest + immutable artifact path
dependency lock / imported API ABI / DB schema compatibility
prior component installed+loaded identity / candidate identity
READ / WRITE / CREATE / RENAME / DELETE targets, Unix actor, ACL, sandbox
affected PIDs / untouched PIDs / restart expectations
migration actor and migration scope (NONE unless explicitly justified)
rollback candidate + active positions/Exit protection
postcheck: identity, consumer input progression, security, behavior
```

**Path ownership:** exact source delta, including both sides of rename, maps to one or more component owners; shared library, executable security/finance/control, unit template, global dependency, unknown path or SQL requires explicit compatibility review and safe sequential/coordinated release. An unclassified path must **not** be treated as authorization for a blanket production restart. `docs/**`, research-owned outputs and tests are non-executable source changes unless a separately verified runtime dependency proves otherwise. Monorepo main/source synchronization does not install any component automatically.
**Dashboard co-change clarification (#871):** a proven non-executable test/doc diff accompanies the UI candidate as reviewed CI evidence; it is not a new running trading component. A test imported by production or an unknown file is NOT exempt. Exact diff from `DASHBOARD_UI_COMMIT` must also reconcile independently installed component changes rather than either ignore them or force a blanket FULL. A standalone Dashboard update never rolls the global trading `INSTALLED_COMMIT` forward.

**Preparation:** assemble a component-local immutable closure under a protected release root, separate from global mutable `runtime/current`. Verify byte hashes, dependency/ABI parity, clean exact source Git SHA, CI, disk headroom, effective actor/sandbox and all affected mount/parent paths. Packages have independent `COMPONENT_INSTALLED_COMMIT` / `COMPONENT_LOADED_COMMIT` records. The existing global installed release marker remains intact for legacy services. Source/live identity checks must understand a verified per-component release attestation rather than requiring all services to equal the newest Git commit or blindly exempting all component code.

**Activation:** use one authorized no-argument management rail and one mutually exclusive release lock; it selects the target and exact scoped owner deterministically. No arbitrary service name, commit, path or shell from a dashboard/client. Only the component's owned units can be stopped/started; no common symlink swap, no common release.env overwrite, no all-service restart, and no migration batch. A shared ABI upgrade uses explicit compatibility stage with old/new reader+writer proofs and separate authorized migration role. An OPEN position is **not a deployment blocker** and never requires closing the position, clearing orders or waiting for FLAT (DEV §44–46). A release must nevertheless preserve the currently configured Exchange-resident protection, existing-position-first Exit/reconciliation and exact financial safety gates; neither a known OPEN position nor an uncertain outcome authorizes implicit ARM/DISARM, order mutation or abandoning required recovery evidence. Unknown outcome may block only a specific unsafe mutation/cutover, **not the installer solely because exposure exists**.

**Read-model isolation:** `Dashboard presentation` uses existing §8.1 static UI rail. Split read-model queries and control handlers into separate service/runtime/process/DB identities before claiming independent Dashboard backend. Dedicated PostgreSQL SELECT-only role with `CONNECTION LIMIT`, timeouts and query budgets; separate cgroup limits and bounded request concurrency for read-model; control API retains authenticated, audited financial mutation capability; never grant Dashboard projection `postgres` role. Any dashboard-only update must demonstrate `PG_MAIN_PID/NRestarts`, Entry/Exit/MarketSource PIDs/NRestarts, gates/permissions, and schema fingerprint unchanged. Read-model resource exhaustion must degrade Dashboard, not PostgreSQL or trading.

**Negative tests:** Exit-only change => only Exit candidate and zero Entry/ARM/DB mutations; Entry-only => no Exit restart; UI-only => presentation; read-model-only => no DDL/DML/control; unknown/shared path => explicit compatibility decision not implicit full deploy; live open positions; source/installed split; schema incompatible; partial cutover; stale PID; failed/unknown systemd; rollback; SQL actor/ACL denial; OOM, long query, timeout; wrong deployed component hash. Include canary and untouched-neighbor PID parity before moving each current unit off legacy runtime. Do not claim a new release rail DEPLOYED until these are proven in Linux CI, disposable PG and actual host inspection.

**Implementation sequence:** (1) owner/changed-path inventory and pure fail-closed scope planner with tests; (2) immutable service bundle + per-unit pinned ExecStart and independent identity; (3) first safe bounded canary under LIVE-preserving gates; (4) generalize using the same mechanism to all service owners; (5) independent Dashboard projection/control isolation. An architectural document or planner alone cannot deploy and must be labelled `IMPLEMENTED_PARTIAL`.

The current #849 architecture work is specifically **not** permission to change existing live Gateway, actual ARM sessions, Strategy settings, Exchange orders, PostgreSQL schema/roles, or deployed systemd units before each scoped stage has actor/path and rollback proof. Owner-approved architectural rewrite supersedes the former implicit assumption that every executable CORE delta requires a simultaneous full restart, without weakening baseline OpenAI/tool security, LIVE or Exchange protection.

### 50.6.1 Directed compatibility registry: implementation and migration — OWNER DECISION 2026-12-04 (#865)

ARCH §50.1.1 is the architecture authority. This section is the mandatory
implementation/release route. The task is an architecture migration, not an
incident-specific exemption for Observer/Gateway and not permission to restart
the complete trading cohort.

**Required logical model.** Exact physical names may follow repository SQL
conventions, but the model must preserve these separate identities:

```text
component_release
  component_id, release_id, source_commit, artifact_digest,
  dependency_closure_digest, created_at, immutable metadata

component_contract
  component_id, release_id, direction(PROVIDES|REQUIRES), contract_id,
  contract_version/range, schema_behavior_digest, optional flag

deployment_generation
  generation_id, component_id, release_id, state,
  installed_at, activated_at, superseded_at, rollback_of

compatibility_resolution
  generation_id, consumer_component_id, requirement_id,
  selected_provider_component_id/release_id/contract_id/version,
  resolution, reason, checked_at

compatibility_event
  append-only controller audit of prepare/activate/rollback/resolve
```

Equivalent normalized tables are allowed; one overloaded table with an
undirected cohort digest is not. Historical releases/contracts/events are
immutable. Active selection is serialized by the release lock and transaction.
Runtime roles receive only the minimum `SELECT` needed for their own
requirements and active provider resolutions. Migration/controller writer uses
the separately verified migration/control actor; application processes do not
receive registry DML. Test fixture grants do not substitute for production ACL
proof.

**Resolver contract.** Resolve only declared outbound requirements of the
exact consumer. Ignore unrelated components and registry rows. Required
contract version/range and canonical schema/behavior digest must match one
active provider in the same selected deployment generation. An optional
requirement may report DEGRADED without enabling unavailable behavior. Zero,
multiple, stale, unsealed or identity-mismatched providers are typed failures.
Executable commit/digest attests the selected artifact; it never silently
widens the compatible contract range.

**Release Controller transaction.** The generic component rail must:

1. prepare an immutable component artifact and manifest;
2. validate provided/required contracts against the current active graph;
3. prove every affected direct consumer and list unaffected components;
4. write a candidate generation and sealed local receipts without activation;
5. activate component identity plus compatible graph atomically, or restore the
   previous generation/receipts exactly;
6. restart only units whose executable artifact or required contract selection
   actually changes;
7. verify loaded identity, direct input progression, status behavior and
   untouched-neighbor PID/NRestarts;
8. retain previous immutable release and append-only audit for rollback.

No runtime component registers itself. No deploy script edits hard-coded commit
lists or static JSON to make a candidate pass. A source sync/merge is not an
activation. Registry DDL uses backward-compatible expand/contract migration,
bounded locks/timeouts, backup/restore proof and the actor/path rules of §§5.1,
19.1–19.4.

**Failure behavior.** A consumer with an incompatible required input publishes
machine-readable `BLOCKED_INPUT_CONTRACT` including consumer, requirement,
observed provider and expected range/digest. It stops only that dependent lane,
creates no new financial action, keeps health/alert/retry available, and does
not terminate unrelated providers or consumers. Existing-position protection,
Exit and reconciliation continue under their owners. Tests must prove that a
provider never reads downstream consumer versions and that an unrelated
registry row cannot alter its behavior.

**Transitional initial-generation admission.** PR A may classify an inventory
item as `TRANSITIONAL_ACCEPTED` when its exact current release identity, loaded
artifact, actor/ACL/path boundaries and minimal owned function are proven, but
historical PID/start-time/invocation lineage is not reconstructable. The
controller records `TRANSITIONAL_UNVERIFIED` in the lineage evidence and keeps
the item technically registered without calling it compatible or ready.
`OBSERVED_ONLY` (launch/heartbeat without current role proof), wrong identity,
broken function, forged receipt and unknown mutation remain rejected/blocked.
The status does not widen a contract range, create a financial action, enable
ARM, alter existing protection or allow an application process to write the
registry. Every dependent consumer still resolves its own declared provider
contract and can remain `BLOCKED_INPUT_CONTRACT`.

**Bounded migration sequence (maximum two cohesive PRs):**

- **PR A — expand + migrate:** additive schema/ACL, pure resolver, controller
  writer/receipts, backfill from verified installed/loaded identities, shadow
  comparison with legacy decisions, and migration of the exact #865 direct
  consumers. Legacy enforcement remains available for rollback but receives no
  new authority.
- **PR B — contract cleanup:** only after PR A exact deploy and runtime
  acceptance, remove runtime enforcement and release-time writes of broad
  cohort digests/hard-coded historical allowlists/static compatibility JSON;
  retain immutable historical audit/migration evidence.

Do not split these into one PR per component, one controller per incident or
status-only tasks. A proven prerequisite belongs to the same PR until a real
owner/risk boundary requires PR B. PR A may be delivered component-by-component
inside one generic rail, but acceptance remains one causal task.

**Acceptance matrix:**

- implementation-only change with unchanged contract keeps all consumers
  compatible;
- provider contract expansion supports old and new direct consumers during
  coexistence;
- breaking provider contract blocks only declared dependent lanes;
- downstream consumer update cannot invalidate its provider;
- unrelated component/row/digest cannot block Observer, Exit, Private Runtime,
  MarketSource, Entry or Gateway;
- ambiguous/missing/stale provider is fail-closed for new financial actions but
  process health and unrelated existing-position protection remain alive;
- partial registry write, controller crash, activation failure and rollback
  restore the previous exact generation and receipts;
- DB unavailable at start uses only a valid sealed receipt and reports degraded
  control-plane status; it never invents a new resolution;
- forged/stale receipt, wrong loaded artifact and registry/receipt divergence
  are rejected;
- Linux/Python 3.12 targeted+impacted tests, disposable PostgreSQL migration/
  ACL/rollback, exact CI, installed/loaded identity and production runtime
  stability pass. Windows is not a gate under §50.7.

Until PR A is deployed and accepted:

```text
DIRECTED_COMPATIBILITY_REGISTRY = CANON_APPROVED_IMPLEMENTATION_PENDING
LEGACY_COHORT_COMPATIBILITY     = TRANSITIONAL_CURRENT_RUNTIME
```

Do not claim the target DEPLOYED because docs, SQL, resolver tests or CI pass.
MAP and Issue #865 hold dated implementation/deploy evidence.

## 50.7 Lean owner-operated repair and component release — OWNER DECISION 2026-12-03

Цель этого решения — убрать процессный fan-out, а не защиту денег. Для одной
причинной CORE-задачи нормальный маршрут:

```text
ROOT CAUSE
-> ONE COHESIVE CHANGESET / PR
-> TARGETED + IMPACTED TESTS
-> REQUIRED CI
-> BACKUP
-> ONE GENERIC COMPONENT DEPLOY
-> RUNTIME ACCEPTANCE
-> COMPLETE
```

**Одна задача — один changeset.** Обязательная causally dependent prerequisite
того же E2E-пути добавляется в существующий changeset, если не меняет Strategy,
financial semantics или architecture owner. Не создавать новый PR, новый
инцидентный controller или новый task только потому, что очередной gate выявил
исправимый defect. Отдельный changeset нужен лишь для независимого риска,
другого owner boundary или реального безопасного порядка merge/deploy.

**Один постоянный rail.** Целевой operator contract состоит из постоянных
операций `status`, `backup`, `deploy component`, `rollback component`,
`verify`, `disarm` и отдельно gated `arm`. Incident-specific release scripts,
sealed controllers и одноразовые systemd units не являются нормальным способом
ремонта. Новый одноразовый controller допускается только когда доказано, что
generic rail не выражает требуемую безопасную операцию, и после явного owner
decision. Transitional adapter обязан быть минимальным, reviewed и затем
включён в generic rail либо удалён; он не создаёт новый постоянный release
protocol.

**Complete scope once.** До реализации составить единую матрицу обязательных
сценариев, causal gaps, prerequisites и acceptance критериев текущей задачи.
Не открывать новую задачу или повторять полный аудит при каждом исправлении.
Использовать targeted + impacted regressions в цикле разработки; все required
CI/acceptance gates на exact final candidate обязательны. Не отключать CI и
не подменять изменившееся evidence прежним PASS. Отчётность — META §17.7.

**Reuse verified evidence.** Exact immutable candidate, CI result, backup и
compatibility receipt повторно используются, пока не изменились SHA/bytes,
affected contract, target state или установленный freshness deadline.
Не повторять полное чтение канона, сборку, аудит всех файлов, backup или
30-минутную приёмку только ради нового чата/сообщения. Dynamic financial и
Exchange evidence перепроверяется перед зависящей от него mutation; во время
длинной acceptance используется bounded rolling refresh, а не искусственное
требование, чтобы один снимок оставался свежим весь период.

**Platform-relevant CI.** Production и release target — Ubuntu/Linux с Python
3.12. Default `push`/`pull_request` quality gates выполняются только на Linux.
Windows runner, Windows Python matrix и Windows full pytest не являются
обязательным merge/release evidence и не должны запускаться default workflow.
Windows desktop packaging/compatibility проверяется только отдельным ручным
owner-requested процессом, когда изменён именно Windows product surface; его
результат не блокирует Ubuntu trading runtime release. Нельзя добавлять Windows
job обратно в default CI без нового OWNER DECISION. Текущие branch protection
и Release Controller проверяют `scope` и итог Linux workflow `quality`, а не
исторические job names `test (3.12)` / `test (3.13)`.

**Terminal execution instead of status ping-pong.** Исполнитель не завершает
этап сообщением `CI RUNNING`, `JOB RUNNING`, `PREPARED` или `NOT VERIFIED`,
если может безопасно дождаться terminal result и продолжить в текущем task.
Исправимый application defect остаётся активной работой. Hard Stop относится
только к exact небезопасной/запрещённой операции либо к отсутствующему решению
владельца, которое действительно меняет scope; он не превращает временный
tool failure в остановку всей задачи. Milestone job проверяется в текущей
задаче, а не почасовой automation или множеством параллельных запусков.

**Неприкосновенные safety gates:** exchange uncertainty reconciliation,
credential/account identity, single writer/owner, duplicate prevention,
backup+rollback, installed/loaded identity, сохранение существующей позиции и
Exit protection, explicit ARM/DISARM и отдельное owner approval для реальной
финансовой mutation. `SIGNED_FLAT_DISARMED` разрешает технический repair/deploy
в пределах проверенного component scope; он сам по себе не включает торговлю.

Current source содержит component release mechanisms и их tests, но это не
доказывает GitHub enforcement, production install, loaded identity или terminal
runtime acceptance generic rail:

```text
LEAN_RELEASE_RAIL_SOURCE=SOURCE_PRESENT
LEAN_RELEASE_RAIL_GITHUB_ENFORCEMENT=NOT_CHECKED_HERE
LEAN_RELEASE_RAIL_PRODUCTION_INSTALLED=NOT_CHECKED_HERE
LEAN_RELEASE_RAIL_LOADED_IDENTITY=NOT_CHECKED_HERE
LEAN_RELEASE_RAIL_RUNTIME_ACCEPTANCE=NOT_CHECKED_HERE
```

До terminal acceptance использовать существующий проверенный путь без
размножения новых controllers. `SOURCE_PRESENT` не означает `DEPLOYED` или
`RUNTIME BEHAVIOR VERIFIED`.

### 50.7.1 Component release acceptance without false trading coupling — OWNER DECISION 2026-12-05 (#849 / #865)

Owner-approved order: finish the already-running Private Runtime release;
repair the permanent Release Controller before deploying the prepared Observer.
Read-only forensic and this canon preparation may proceed concurrently with
the current acceptance. Do not interrupt that transaction or move its pinned
main while the current release rail still requires exact-main parity.
This is a control-plane repair, not a new trading architecture or a Private
Runtime/Observer functional rewrite.

**Three independent evidence dimensions.** Record separately (1) exact
installed artifact/selected generation, (2) loaded identity and
component-specific runtime behavior, (3) dependent trading readiness and
fresh Exchange/financial evidence. Installation is not proof of behavior;
behavior is not OWNER ARM or C3. A temporary unavailable/stale Bybit read
is not by itself evidence of an installation or component defect. Under §44.1, OPEN
positions, orders and queued/running commands never gate technical
installation, backup, restart or rollback. Do not require unchanged
Exchange inventory or a signed FLAT proof. Preserve exact software/account
binding and physical ownership, leave Exchange protection/trading objects
untouched, and retain independent new-Entry inhibition and recovery under
their actual owners. A missing financial proof blocks the dependent
financial action, not the technical installer. A proven technical
defect or unknown installation outcome still blocks its own technical
transition. Do not assume FLAT or waive any actual financial gate.

**Directed acceptance and scope.** Use ARCH §50.1.1 / DEV §50.6.1:
the consumer verifies its declared upstream contract. Verify only the
selected component's owned function and physically necessary dependencies;
prove unaffected owners keep their approved identity, service state and
function. For Observer, test actual MarketSource/PG publication progression,
source session/provenance, unique Observer owner, retained history and
Observer processing; no repeat Private Runtime deployment or unrelated
financial acceptance merely because its historical request remains in main.
For Private Runtime, verify its own account-scoped WS/REST/IPC, reconciliation
and required recovery behavior. Entry/Exit retain their exact independently
required safety proofs. Dashboard presentation retains its separate rail.
A genuine shared contract/stop-graph dependency is an explicit reviewed
scope, never an arbitrary downstream veto. Registry single writer,
legacy-cohort digest boundary and approved migration order remain unchanged.

**Failure disposition.** Keep exact typed cause, affected component/lane,
phase and outcome; distinguish proven artifact/ABI/actor/identity failure
(before activation: block), proven component regression or unsafe
candidate behavior (contain/verified rollback as required), transient
external read unavailable (warning/degraded; bounded refresh and dependent
readiness unverified), and unknown physical/DB mutation outcome (reconcile
before further side effects). No automatic rollback merely because an
unrelated trading-readiness proof is temporarily unavailable. A live process
alone is not sufficient for component acceptance. A release with required
runtime behavior unverified remains open; do not misreport COMPLETE.
Fatal protection/ownership violations retain the applicable safety action.
Propagate the actual typed reason across process/IPC boundaries; use
unclassified only when classification genuinely cannot be established,
with bounded safe diagnostics, never credentials or raw exchange payloads.

**Reuse and resume.** One permanent scoped rail, one durable intent/outcome
ledger and exact immutable request identity; logical operations status,
backup, deploy, verify, resume, rollback (and existing separately gated
disarm/arm). Preserve the no-argument privileged management entrypoint,
reviewed target selection and lock; these are logical capabilities, not
permission to add a free-form root CLI. Check admission, backup,
candidate, switch, loaded identity, acceptance and rollback independently.
Reuse still-valid CI/artifacts/backup/compatibility/rollback proof by exact
scope, bytes, state and expiry; no repeated live rollback drill solely
because an unrelated component or chat changed. Never reuse expired dynamic
financial evidence; avoid duplicate signed reads when one account-scoped,
temporally coherent proof satisfies the actual requirement. Recovery and
signed freshness remain independent where different facts are required.
Resume from the last proven checkpoint after a transient failure, with
actual physical identity/readback before retry. Preserve immutable history.
A code change is not a prerequisite to retry a transient external failure
once its exact safe state and admission are proven.

**Bounded timing.** Separate physical cutover, component behavior observation,
external-read recovery and financial readiness. Use explicit component/risk
policy and validated controller configuration for observation intervals,
timeouts and bounded retry budgets, with effective values recorded in
evidence. No automatic repeated full release or indefinite lock while an
unrelated prerequisite is unavailable. Exact defaults and changes to existing
mandatory stability windows require separate reviewed evidence and owner
decision; this decision sets no new numeric threshold, does not extend
15-second financial freshness or 2-second market-price freshness, and does
not waive the current in-flight release's acceptance criteria.

**Acceptance for the controller repair.** Reproduce the existing false
coupling on exact source before patch. Negative/preservation tests cover:
Observer-only with healthy unchanged Private Runtime, external GET timeout
and stale signed evidence, simulated protected OPEN position and pending
command (no live-trade prerequisite under §44.1),
wrong account/ABI/source, actual candidate crash/regression, single-writer
loss, before/after cutover interruption, unknown mutation, verified
resume/rollback, idempotent completed request, untouched service identity
and no financial mutation. Verify the management controller's own sealed
installed/loaded identity via its approved installation path. Reuse the
applicable exact CI and server C0/C1/C2 evidence; C3 remains separate.
The next Observer installation is the practical E2E acceptance of this
repair, not permission to change Observer/Private Runtime trading code.
One causal CORE changeset after canon publication (§52); no new
incident-specific controller or unrelated registry/strategy migration.
Until implemented, tested, installed and verified: target only, not a
claim of a repaired production controller.

#### 50.7.1.1 Transitional initial-registry activation — OWNER DECISION 2026-12-15 (#865)

Это уточнение относится только к initial registry generation внутри этапа 2.4
и не создаёт отдельный controller, отдельный registry или новую PR-иерархию.
Оно предназначено для случая, когда старое runtime уже нельзя безопасно
восстановить побайтно/по PID, но текущий компонент можно проверить как exact
техническую роль. Полная compatibility/runtime acceptance остаётся отдельным
результатом.

**Разделение этапов.** RC6 / 2.3 принимает directed endpoint compatibility
только по actual 28/28 shadow/parity. A1–A4 относятся к initial-generation
admission внутри 2.4, а не к замене evidence для 2.3. Отсутствующая историческая
invocation lineage сама по себе не доказывает несовместимость текущего endpoint;
actual directed proof остаётся обязательным. `TRANSITIONAL_ACCEPTED` не
засчитывается как PASS какой-либо недоказанной lane и не закрывает 2.3/2.4,
readiness или C3. Если actual 28/28 недостижим без изменения самого gate,
это отдельное решение владельца, а не редакционная трактовка.

**A1 — admission model and writer.** В Release Controller добавить
типизированные top-level outcomes `ACCEPTED`, `TRANSITIONAL_ACCEPTED`,
`OBSERVED_ONLY`, `REJECTED` и отдельное lineage reason
`TRANSITIONAL_UNVERIFIED`. Сохранить одного writer, immutable audit,
generation/receipt transaction, exact actor/ACL/path gates и backward-compatible
rollback. Не добавлять application-side registry writes и не менять old
historical evidence.

**A2 — inventory classification.** Для каждого компонента отдельно доказать
current source/artifact/loaded identity, actor/rights/DB/filesystem boundary,
minimal owned function и отсутствие financial mutation. Пропущенная старая
lineage фиксируется полями component, reason, checked/skipped evidence,
allowed lanes и closure/expiry event. Один только launch, heartbeat или
наблюдение получает `OBSERVED_ONLY`, а неверный artifact, actor, receipt или
unknown outcome — `REJECTED`/BLOCKED.

**A3 — bounded initial generation.** Атомарно записать одну initial generation
с `TRANSITIONAL_ACCEPTED` только для доказанных технических/наблюдательных
lanes, sealed receipts и machine-readable status. Consumer resolution остаётся
directed: отсутствие полного upstream proof блокирует только зависимую lane;
Entry/Execution/ARM, новая финансовая mutation и изменение existing-position
protection не допускаются. Unrelated components не должны падать из-за этой
классификации, но их реальные dependencies остаются отдельными gates.

**A4 — terminal transition or rollback.** После записи проверить DB/receipt/
physical readback, loaded identity, role behavior, unaffected-neighbor
identity, restart/resume and exact rollback. Затем каждый transitional item
либо повышается в `ACCEPTED` после полного contract/behavior/lineage proof,
либо блокируется при expiry/новом release/defect. Не считать A1–A4 полной
28/28 acceptance: её terminal result отдельно фиксируется как `ACCEPTED`,
`PARTIAL` или `BLOCKED`.

**Mandatory negative matrix:** stale/missing old PID; missing invocation
receipt; current PID mismatch; current role not progressing; wrong artifact or
actor; forged/stale receipt; partial generation write; controller crash;
unrelated registry row; dependent contract mismatch; duplicate start;
restart/resume; rollback; attempted Entry/Execution/ARM/Exchange mutation.
Для каждого теста нужен typed outcome и доказательство, что process не падает
только из-за compatibility mismatch, а зависимая lane остаётся fail-closed.

### 50.7.2 Обязательный roadmap независимых компонентов — OWNER DECISION 2026-12-10 (#849 / #865 / #511)

**OWNER DECISION 2026-12-13:** перед дальнейшими selector-only релизами в 2.3 выполнить причинный repair управляющего процесса по §50.7.3. Это возврат к дефекту release rail, а не отмена принятых стадий 0–2.2 или дробление 2.3. После приёмки нового контроллера завершить текущий 2.3 как его E2E canary; затем 2.4 может записать ограниченную transitional initial generation по §50.7.1.1, а полная 2.4 acceptance остаётся только после 28/28 PASS.

`CORE_COMPONENT_INDEPENDENCE_20261210` — единый порядок оставшейся CORE
работы по #849/#865, PR A = #968; зависимая приёмка #511 и последующий PR B.
Это план исполнения действующих ARCH §50.1–50.1.1 и DEV §50.6.1, §50.7.1,
§59.7, не новая архитектура и не замена исторического R00–R14 (§59.1).
MAINTENANCE (включая диски/retention), RESEARCH и независимые диагностики
не входят в этот scope. Не изменять Strategy, экономику, financial gates,
Exchange protection или OWNER ARM. Не создавать PR на каждый сервис.

**OWNER DECISION 2026-12-14 — приоритет возобновления торговли.**
Целевой результат ближайшего CORE прохода — безопасно восстановленный торговый
шлюз MAIN/SUB и фактическая торговля, а не завершение всей архитектурной
модернизации. Этот порядок приоритета уточняет последовательность ниже, но не
отменяет её технические зависимости, критерии приёмки или незакрытые задачи.

Критический путь: (1) закончить уже допущенный 2.3 / RC6, actual 28/28;
(2) выполнить 2.4 initial registry generation с действующими gates; если
историческая lineage отдельных компонентов не восстанавливается, применить
внутри 2.4 A1–A4 по §50.7.1.1 и получить ограниченный
`TRANSITIONAL_ACCEPTED`, не выдавая его за полную acceptance;
(3) проверить весь текущий торговый контур no-order и exact installed/loaded
dependencies: MarketSource → Observer → Entry → Execution → Exit, Private
Runtime MAIN/SUB, Gateway и обязательные safety/recovery owners;
(4) устранить только доказанные блокирующие причины, включая применимые
consumer cutovers из 3–8, завершить #511 stage 6/7 и фактический PREARM
7/7 по п. 9.2 roadmap ниже; (5) отдельный действующий authenticated OWNER ARM
по TC §4.15–4.16; (6) подтвердить штатный реальный Entry, initial protection,
Exit ownership, сопровождение и выход на действительном сигнале/разрешённом
торговом сценарии; (7) проверить устойчивость работы без ложных блокировок.
Документ не является ARM, разрешением ордера или новым financial writer.

Для каждого оставшегося элемента 3–11 доказать конкретную причинную
зависимость от текущей торговой готовности TC §4.13 и applicable release
gates. Реальная блокировка — текущая работа; доказанно независимое улучшение
— deferred/open до восстановления торговли. Не считать незакрытый ID,
историческую ошибку, отсутствие C3 для ещё не совершённой сделки, неготовую
аналитику или сам факт архитектурного долга самостоятельным запретом ARM.
Не считать отсутствие нового доказательства доказательством отсутствия
блокировки: неизвестная обязательная зависимость требует scoped verification.
Сохранять актуальные accepted evidence, не переустанавливать работающие
компоненты без необходимой причины. До восстановления торговли отложить
необязательные части 3–9, PR B legacy cleanup (10) и полную независимость
(11); обязательные safety/recovery/identity/contract/protection/Exchange
checks, backup/rollback, CI и stability не откладываются. Deferred не равно
ACCEPTED; приёмка PR A/PR B/#849 остаётся по своим полным критериям.
Не менять Strategy, account/symbol/capital/leverage, security/architecture
ownership, обязательные financial gates или делегирование ARM. Не
прерывать/дублировать running RC6 ради смены приоритета. Issue #865 остаётся
единым журналом с причинами обязательности/отложения и следующим действием.
Новых архитектурных инициатив до торговой готовности не начинать, кроме
доказанного причинного prerequisite или обязательного safety containment.

**Последовательность, критерии закрытия и подэтапы.** Один активный
причинный этап; готовые неизменившиеся доказательства переиспользовать.
Подготовка будущих частей не означает прохождения этапа. Перед переключением
каждого consumer доказать upstream compatibility и переходную совместимость
обеих сторон двунаправленного протокола. При bootstrap-зависимости допустим
только минимальный проверенный prerequisite того же текущего этапа через
утверждённый rail; записать причину, scope, rollback и возврат к этапу.
Не объявлять весь будущий этап принятым. Safety containment остаётся
разрешённым по действующему канону, независимо от roadmap.

| ID | Этап | Обязательные подэтапы / terminal acceptance |
|---|---|---|
| 0 | Инвентаризация | 0.1 exact Git/PR/job/lock и 23 logical packages / 24 process instances; 0.2 installed/loaded manifest, dependency closure, actors и уже принятые evidence; 0.3 матрица оставшихся gates и prerequisite, зафиксировать current stage. |
| 1 | Release Controller — ПЕРВЫЙ активный этап | 1.1 полный gap audit существующего generic rail по всем 23 logical components, а не Exit-only; 1.2 permanent status/prepare/backup/deploy/verify/resume/rollback, typed requests и fixed adapters/manifest, exact source/CI/actor/lock, scope/neighbor parity; 1.3 registry writer/receipt integration и транзакционные crash/rollback/negative tests на isolated PG16; 1.4 targeted+impacted CI/C0–C2 и сохранение работающих функций; 1.5 проверенная installed/loaded identity управляющего механизма, штатный production management rail и безопасный E2E canary. Не требовать deployed registry для изолированной проверки его writer. Реальное registry activation — этап 2. |
| 2 | Реестр совместимости | 2.1 additive production schema/ACL, backup/rollback; 2.2 фиксированный сбор actual installed/loaded inventory и receipts, заранее закрыть технические prerequisites (в т.ч. ExitPlan loader, если доказано); 2.3 shadow/parity всех 28 directed lanes с actual endpoint evidence; 2.4 атомарная initial generation, sealed receipts, DB/physical readback и rollback; для exact текущей роли с невосстановимой старой lineage допустим `TRANSITIONAL_ACCEPTED` по A1–A4, но полная 28/28/functional acceptance остаётся открытой до отдельного terminal proof. |
| 3 | MarketSource | 3.1 market-publication, market-quote, postfill-source, native-mfe-closed5m PROVIDES; 3.2 actual source epoch, progression и provenance; 3.3 подтвердить совместимость установленной версии, не переустанавливать без необходимости. Provider не проверяет downstream. |
| 4 | Private Runtime MAIN/SUB | 4.1 четыре REQUIRES: Entry MAIN/SUB command, Exit command, Market Quote; 4.2 Private Proof/Account/Position PROVIDES, exact account isolation, mixed-version coexistence; 4.3 scoped deploy/acceptance only if needed, WS/REST/IPC/reconciliation preservation. |
| 5 | Observer | 5.1 Market Publication и Private Proof; 5.2 R06 checkpoint/status PROVIDES, source-only progression; 5.3 сохранить уже принятую recovery/identity, migrate/verify consumer contract без повторного ремонта без нового дефекта. |
| 6 | Universal Exit | 6.1 шесть REQUIRES: Market Publication, Quote, Private Proof, Private Position, Postfill Source, Native MFE/Closed5m; 6.2 ExitPlan/first-fill/TRAIL035/persistent recovery и Exit command/status, mixed-version IPC; 6.3 exact scoped install/rollback, existing-position-first SL/TP/protection и preservation Entry; 6.4 loaded identity, runtime behavior/stability. C3 отдельно, без искусственного LIVE/ордера. |
| 7 | Entry MAIN/SUB | 7.1 два REQUIRES на аккаунт: R06 checkpoint и Private Account; 7.2 current promotion/baseline checkpoint, Entry health/command, устранить R06_FINANCIAL_SOURCE_CHECKPOINT_IDENTITY_DRIFT через directed contract; 7.3 scoped install/acceptance, account isolation и неизменные financial gates. |
| 8 | Gateway + Lifecycle Supervisor | 8.1 Gateway: R06 checkpoint, MAIN/SUB baseline, Private Proof/Account, Exit status, MAIN/SUB health (8); 8.2 Lifecycle: Observer/Exit status и MAIN/SUB health (4); 8.3 actual scoped readiness, local failure, no false cross-component veto, scoped release/behavior/preservation. |
| 9 | PR A production acceptance + #511 | 9.1 все применимые directed consumer cutovers, registry/receipts, actual runtime and stability; 9.2 #511 stages 6/7 no-order E2E и 7/7 PREARM без ARM; 9.3 доказательный итог PR A по §50.6.1. Отсутствующее C3 не маскировать; отдельно оставить соответствующий financial acceptance OPEN. |
| 10 | PR B legacy cleanup | 10.1 только после точной production-приёмки PR A; 10.2 удалить superseded legacy enforcement/release-time writes broad cohort digests, commit allowlists/static JSON, оставить immutable historical audit; 10.3 scoped regression/release/rollback и runtime parity. |
| 11 | Итоговая независимость #849 | 11.1 доказать scoped Exit/Entry/Observer/Private Runtime updates, unaffected PID/function, local incompatibility, crash/rollback, sealed receipt on DB outage; 11.2 проверить остальные зарегистрированные служебные/наблюдательные компоненты без необязательных переустановок; 11.3 отдельно принять Dashboard presentation / read-only projection / authenticated control boundaries (ARCH §50.1, DEV §50.6); 11.4 final acceptance, remaining C3/readiness explicitly open where applicable. |

**28 directed requirements**: Observer 2, Entry MAIN 2, Entry SUB 2,
Private Runtime 4, Exit 6, Gateway 8, Lifecycle Supervisor 4.
Owner точного каталога — `src/bybit_workbench/p90_component_contracts.py`
в PR A (до merge это candidate source), а не эта сводка. Проверять изменение
каталога и scope до перехода. Прежние частичные работы legacy replacement
сохраняются как PR A evidence, не засчитываются как accepted PR B.

**Датированный исходный checkpoint (2026-12-10, не live assertion).**
BASE `0a9d7e44656ce42ba98be3bebde4b47c8c9c55aa`, PR #968 head
`4f332f66d201ef9f5830ddb0573f123bd781c2fd` DRAFT, 13/13 CI PASS.
24/24 physical process identities / 23 logical packages и sealed dependency
подтверждались в предыдущем scoped audit; полная initial registry activation
и 28/28 actual endpoint acceptance ещё не доказаны. Exit installed
`e5339f15` (предыдущий readback), candidate не установлен; #511 stages
1–5/7 приняты историческим checkpoint, 6/7 не принят, 7/7 ожидает.
Текущий маршрут: 0 — частичная фиксация, 1 — первый активный этап;
остальные — сохранить уже имеющийся WIP/evidence, не начинать новую
mutation до применимых prerequisites. Не считать все 24/24 process
identities доказательством новой compatibility architecture.

**Единственный рабочий журнал:** GitHub Issue #865 (ссылки на существующий
PR #968, #849, #511 и впоследствии PR B). Сам roadmap и критерии — этот
раздел в GitHub main; журнал — append-only dated checkpoints, не второй
канон. Перед каждым substantive проходом по задаче прочитать последний
подтверждённый checkpoint и exact main/PR/job state по §50.4. Новый чат
продолжает первый незакрытый подэтап, а не начинает новый PR. До перехода
доказать acceptance и записать terminal checkpoint. Записывать и проверять
readback в #865 при существенном изменении durable state/WIP/job, evidence/gate,
приёмке или перед прерыванием/передачей; неизменившийся checkpoint использовать
по ссылке. Разговорный ответ и повтор неизменившегося evidence не требуют
новой записи. Краткая отчётность и контроль застоя — META §17.7.
Не коммитить канон на каждый progress report: это создаёт лишний CI и source
drift. Если обязательная публикация checkpoint не удалась, сообщить exact
failure и сохранить доступный WIP, не утверждать запись без подтверждения.


### 50.7.3 Release Controller: отделение выпуска артефакта от исполнения — OWNER DECISION 2026-12-13 (#849 / #865)

`CORE_RELEASE_CONTROLLER_REDESIGN_20261213` — одна causal CORE repair task
в существующей цепочке #865; ARCH §50.1.2 задаёт ownership, этот раздел
владеет operational contract и roadmap. Владелец одобрил все пункты
предложения 2026-12-13 (Issue #865 / checkpoint 7674265305).
Причина: исходник `operations/infrastructure/component_release_request.json`
совмещает reviewed release selection и изменяемую операционную команду;
`component_release_host.py` и adapters требуют exact selector в reviewed
main, последующая команда зависит от квитанции предыдущей.
`.github/workflows/quality.yml` запускает полный Linux CI на push и PR даже
при изменении только селектора. #1130 и #1131 — фактический пример.
Это дефект release orchestration, не отказ SentinelX и не отсутствие
прав на техническое обновление. Не лечить его отключением required CI.

**Разделение authority.**

1. Development/publishing: защищённый GitHub PH1119057/cripta:main остаётся
   единственным источником reviewed executable source, manifest/policy и
   provenance. Изменение кода, schema, dependency, release policy или
   контракта проходит scope, review, required CI и применимые DEV §59.7
   pre-release tests. Publisher отделён от deploy actor; deploy host не
   получает GitHub write credential. Immutable component release manifest
   из §50.6 связывает exact reviewed commit/tree, source/file digests,
   dependency closure, owner/units, ABI/schema, verified tests и rollback
   scope. Catalogue — проверяемая проекция published evidence, не второй
   source authority и не новый runtime registry writer. Нельзя принимать
   произвольный архив или SHA лишь потому, что он существует в Git.
2. Operations: одна explicit authenticated management invocation через
   approved typed SentinelX rail принимает один ограниченный release job
   с exact immutable approved artifact refs, purpose, affected scope,
   actual baseline/expected identities, permitted operation sequence и
   acceptance/rollback policy. Privileged controller сохраняет fixed
   no-argument entrypoint. Реализация transport/inbox должна связать
   авторизованный запрос и точные байты/digest с этой invocation; до
   protected admission входные данные недоверенные. Не считать запись
   файла, merge, CI, source sync, timer или writable inbox authorization.
   Job schema closed/versioned, bounds, enum operations, fixed owner
   mapping, exact protected references, reject unknown fields, arbitrary
   path/unit/SHA/script/SQL/flags/env, injection, symlink/TOCTOU,
   substituted/duplicate/stale job, cross-scope authority, replay and
   revocation. Не создавать generic sudo/shell или новые финансовые
   capabilities; SECURITY и DEV §13.1/§19.1–19.6 действуют полностью.
   Exact actor/capability/physical path и rollback проверяются при
   implementation/migration, а не объявляются установленными в docs.
3. Execution: one permanent controller and existing verified component
   adapters; fixed logical operations STATUS, PLAN, PREPARE, DEPLOY,
   VERIFY, RESUME, ROLLBACK (backup/preflight/compatibility are internal
   required gates). Read-only observations не дают activation authority.
   No free-form workflow code. Plan defines finite allowed ordered
   transitions and typed predecessor receipt references resolved by
   controller from its protected durable evidence; caller cannot invent
   evidence or extend admitted plan. Each side effect has durable intent,
   exact result and readback before next dependent mutation. Hold the
   existing mutually exclusive release lock for protected transitions,
   fence the job scope durably across interruption and reconcile actual
   state before resume. No concurrent publishers of same scope, no
   indefinite lock waiting for unrelated work. Retry only classified
   safe transient failures within bounded policy; unknown outcome ->
   reconciliation, not rerun. Scope-limited rollback restores exact prior
   code/unit/contract and preserved history, not current market/trading
   rows; failure is not success. Installed/loaded identity, actual behavior
   and financial readiness remain separate. Successful PREPARE is its own
   typed completed operation, not an unsuccessful release or whole-job
   ACCEPTED; terminal job status and process exit code must have an
   unambiguous tested mapping.

**Independent main movement and CI.** At admission verify current canonical
main and protected review/provenance of the pinned artifact and controller
closure. Pin exact relevant executable bytes, policy, dependency, ABI,
affected owners, verified baseline and CI evidence; compare changed paths
(including renames), contracts and revocation at applicable mutation gates.
An unrelated docs/research/component change does not invalidate unchanged
evidence or interrupt an admitted job; actual overlap, relevant policy,
contract/schema/dependency change, revoked/unknown artifact, unknown diff
or unresolved physical mutation blocks the affected transition pending
reconciliation and required tests. No implicit latest-version selection
and no blanket deployment. Preserve reviewed previous artifacts for rollback;
do not require a new source commit to restore an admitted exact baseline.
No GitHub write or selector-only PR/CI for prepare, install, observe,
verify, resume or rollback of already verified artifacts. Existing
GitHub required scope/quality remain mandatory. Reuse exact verified evidence
only for the same bytes/closure, policy, target and required checks; do not
skip required PR/main checks or claim equivalence for changed executable
scope. CI optimisation for exact tree equivalence, if needed, must be a
reviewed fail-closed check with negative tests and verified required-check
enforcement, never a broad path-ignore bypass. Dynamic runtime and
financial evidence is freshly verified as required by its own gate.

**Protected invariants.** Existing one controller/one registry writer,
per-component immutable roots, actual upstream compatibility, reciprocal
protocol proof, backup/rollback, exact actors/ACL/sandbox, lock/intent,
unchanged neighbors, unique writer and existing-position Exit protection
are preserved. No forced FLAT, no automatic LIVE/ARM/disarm/order or
Strategy/permission mutation, no bypass of trading gates, no new stable
timer/start from CI. Dashboard remains isolated per §8.1/§50.6.
No shorter mandatory stability windows, synthetic proof promoted to C3
or extension of legacy cohort digest. No active registry before §50.7.2
stage 2.4. Keep fixed privileged management entrypoint and old rail for
the necessary controller bootstrap/verified recovery only until the new
mechanism is proved for the applicable scope; no parallel conflicting
controller or uncontrolled fallback. Retain legacy evidence; remove obsolete
selector-driven operational enforcement only after new rail acceptance
and exact preservation proof, not by premature cleanup.

**Roadmap (one causal repair, no PR per row).** RC0 is the documentation
changeset. RC1–RC5 are one cohesive implementation/release chain under
§50.7/§52; RC6 is its actual end-to-end acceptance using current stage 2.3.
Use one scope/acceptance matrix, targeted regressions while developing,
required final CI and reuse valid previous proof. No additional roadmap
hierarchy, incident-specific controller, duplicated PR, restart of an
accepted component or report-only stop per row. If an essential defect is
found, fix the same causal scope; new source changes do require reviewed CI.

| ID | Этап | Обязательный результат / terminal acceptance |
|---|---|---|
| RC0 | Канон и порядок | Exact reviewed merge этого решения; актуальные ARCH/DEV/INDEX/META согласованы, действующие security/financial gates сохранены. |
| RC1 | Аудит и scope | One full gap/acceptance matrix: existing launcher, adapters, selector and history paths, CI, artifacts, locks, actors, journals, rollback, all 23 logical owners/24 instances; classify retain/replace/retire; reproduce selector-only CI and restart/resume coupling; protected surfaces and precise trust model. No rewrite of unrelated component code. |
| RC2 | Выпуск отдельно от установки | Verified immutable catalogue/provenance and manifest admission; positive exact artifact reuse plus tampered/unreviewed/revoked/wrong owner/baseline/dependency/CI and injection negative tests. Same published code can be prepared, deployed, verified or rolled back without new source commit, PR or CI for operational command. |
| RC3 | Единое исполнение | Authenticated bounded job admission, fixed no-argument controller, closed typed operations, protected durable plan/intent/outcome and receipt chaining; existing adapters implement backup, compatibility, cutover, verify/rollback. One invocation runs the complete admitted sequence through terminal result, no caller-created next selector or manual copy of receipt. Demonstrate same mechanism for the registered owner matrix, not a special Observer/Gateway script. |
| RC4 | Independence/resume/rollback | Pinned reviewed closure and actual affected-scope recheck; tests for unrelated main moving vs relevant overlap/revocation/unknown diff; interruption before/after stop, switch, DB commit and final receipt, process/reboot/response loss, duplicate invocation, concurrent lock, stale evidence, idempotent resume and verified rollback. No silent financial/neighbor changes. Preserve ordinary full/native/dashboard/special legacy semantics wherever still applicable. |
| RC5 | CI, установка и приёмка контроллера | Exact final changeset, diff/actor/security audit, targeted+impacted, required quality/scope/PG and applicable C0–C2, isolated failure/rollback and preservation tests. Install only the management mechanism using existing approved rail; prove protected loaded/installed identity, capabilities/ACL/sandbox, lock, prior backup/rollback, actual host bounded canary/status and no unexpected runtime replacement. |
| RC6 | Реальный E2E на текущем 2.3 | Reconcile actual existing prepared packages/schema and runtime state; one approved bounded job refreshes needed Gateway preparation, reuses applicable Observer evidence, observes required lanes, switches Observer/Gateway only if needed, verifies affected transitions and rollback readiness, and finishes full actual 28/28 shadow. No selector-only Git commit/PR/CI between operations on unchanged artifacts; no repeat Exit installation; preserve other owners and trading gates. Job terminal result, protected receipts and independent runtime/DB/physical readback; 2.3 ACCEPTED only on 28/28, then resume §50.7.2 at 2.4. |

**CHECKED HERE 2026-12-13 (pre-publication checkpoint, not current live
assertion):** main f16054bf9870e2346c2564466260ffede7132cd5,
quality49119860061 SUCCESS; job_33f4182f80e0 production preinitial schema
accepted; job_34a765bcf09a corrected Observer preparation accepted, not
activated; Gateway refresh selector #1131 merged, prepare not launched at
checkpoint 7674265305. Previously accepted Exit and all unchanged 2.1/2.2
evidence retained subject to exact revalidation. Existing 2.3 PARTIAL /
2.4 NOT_STARTED, C3 NOT VERIFIED. No job in progress at the proposal check.
RC0 owner decision approved, canonical only after merge; RC1 initial
causal diagnosis exists, full matrix/implementation NOT STARTED; RC2–RC6
NOT STARTED. This docs-only decision grants no new physical permissions,
does not install a controller or authorize an actual financial action.

**Progress accounting:** single journal Issue #865 with RC0–RC6 IDs,
PASS/PARTIAL/BLOCKED/NOT_STARTED/NOT_CHECKED_HERE, exact evidence and
next allowed action; no invented percentages or separate journal.
Acceptance counts only terminal milestones. RC6 audit measures number of
selector-only source PRs/CI invocations (target 0 after new rail for
unchanged verified artifacts), authenticated job invocations (one for
the admitted sequence), reused vs invalidated evidence, verified runtime
lanes (28/28), unaffected owner parity and remaining safety/readiness
gates. Report actual durations by CI, deploy and stability observation,
not an unsupported time promise. META §17.7 governs concise delta reports
and durable checkpoints. Preserve roadmap state in Issue, not new doc
commits for each result.


### 50.7.4 CORE mandatory server acceptance — OWNER DECISION 2026-12-17 (#865)

Для каждого изменения server runtime целевой сервер, штатный маршрут проверки
компонента и критерии приёмки определяются до публикации. Для CRIPTA целевой
сервер — `robot`; Windows, WSL, локальные тесты, CI и временная Linux-среда
дают только предварительные доказательства. Завершение server-stage требует
фактического запуска на `robot` в предусмотренном каноном окружении. Для P90
применяются также §§59.7.4–59.7.6; остальные компоненты используют свои
канонические server checks.

Server acceptance должна зафиксировать exact candidate и reviewed tooling,
реальную команду, `cwd`, actor/UID, зависимости, import paths, права,
физические файлы, загруженный код, фактическое поведение и стабильность
соседних сервисов. Подменённый runner, вручную сформированные PASS/log/receipt
или test environment, дающий преимущества, которых нет в штатном запуске,
не являются доказательством. До обязательного server PASS зависимый cutover
остаётся остановленным.

CI, server rehearsal, deployment, runtime liveness, runtime behavior и
financial gates фиксируются раздельно. ARM, торговые права, реальные ордера и
сделки не следуют из technical acceptance. После установки проверяются весь
физический deploy/rollback scope, загруженная версия, поведение, стабильность
и recovery. При отсутствии доказательства статус — `NOT VERIFIED`; независимая
разработка продолжается по §50.7. Один причинно связанный ремонт ведётся в
одной ветке и PR, кроме исключений, прямо разрешённых §50.7.

## 51. Generic REAL readiness preparation and bounded service-start broker — OWNER DECISION 2026-11-02 (Issue #343)

ARCH §52 owns capability boundaries. This section owns implementation, actor/path, release and recovery gates.

### 51.1 Actors and privilege boundary

`REAL Readiness Coordinator` executes as normal CRIPTA actor `cripta`. It may read service status, write only its approved durable control records and call the broker protocol. It has no general sudo/root/systemd mutation permission.

`Service Start Broker` is the only new privileged owner. Target deployment contract:

```text
SERVICE                  cripta-real-service-broker.service
EFFECTIVE_ACTOR          root:cripta
READ                     exact runtime identity + /var/lib/cripta/release/INSTALLED_COMMIT
WRITE/CREATE/DELETE      /run/cripta-real-readiness/broker.sock only
SYSTEMD MUTATION         START only, exact source-allowlisted CRIPTA units
DB_ROLE                  none
EXCHANGE CREDENTIALS     none
OWNER ARM / GATE         forbidden
ARBITRARY SHELL/UNIT     forbidden
```

Before install, DEV §§5.1 and 19.1–19.4 must verify exact source/destination paths, owner/group/mode, socket parent, systemd sandbox and the real service users/write paths of every auto-startable unit. `ReadWritePaths=` is not permission evidence. No blanket sudoers rule, `chmod 777`, recursive chown/chmod or Dashboard-as-root is permitted.

### 51.2 Broker protocol and fail-closed start semantics

A request carries a bounded `request_id`, exact 40-hex release and a finite list of unit names already selected by trusted coordinator logic. The broker independently validates syntax, source allowlist and current installed/runtime identity. It invokes systemd without a shell. Only `inactive` + start-eligible may be started. `active` is returned unchanged; `failed`, `activating`, `deactivating`, `unknown`, masked/not-found, identity mismatch or unallowlisted unit returns BLOCKED and causes no other start. No automatic restart/stop/reset-failed/daemon-reload.

Starts are dependency-ordered, bounded by count and deadline, and followed by exact ActiveState readback. `active` alone is not READY: coordinator separately verifies behavior/heartbeat and all trading safety evidence.

### 51.3 Durable preparation and UI contract

Preparation is idempotent by request ID and immutable scope. Reusing an ID with different operator/release/scope is rejected. Only one overlapping active preparation per account/scope is allowed. Persistent states are:
`REQUESTED, CHECKING, STARTING_SERVICES, RECONCILING, VALIDATING, READY_FOR_OWNER_ARM, BLOCKED`.
Each transition records timestamp; BLOCKED records stable reason, scope, evidence reference and whether a safe retry is eligible. Browser disconnect/refresh does not synthesize success/failure; UI reloads the server-side record. Unknown in-flight outcome is checked before retry.

The authenticated Dashboard must disable duplicate submit while active and show plain-language phase/progress in the primary control surface. A terminal failure is visible without opening raw logs, with technical details available separately. Genuine DISARM is always reachable when any factual arm/permission/gate state exists.

### 51.4 OWNER ARM remains separate

Preparation, broker starts, daemon startup, reconnect and deploy never create/extend StrategyActivation, execution permissions, generic/account LIVE arms or mainnet gate. After `READY_FOR_OWNER_ARM`, the same owner-approved UI flow MAY immediately invoke the existing exact OWNER ARM transaction only because the owner explicitly clicked the action; final arm must re-check freshness atomically and fail closed. No persisted readiness is durable financial approval.

### 51.4.1 Development-delegated P90 OWNER ARM rail — OWNER DECISION 2026-11-16

TRADING_CONTOUR §4.15.1 authorizes one temporary exact P90 management rail for
the current stabilization cycle. Implementation constraints are mandatory:

- two separate static oneshot units, ARM and DISARM; they are installed by
  exact verified full release but never enabled or added to managed services;
- runtime actor is cripta; no root trading workflow, no arbitrary shell and no
  Service Start Broker privilege expansion;
- the control program accepts zero CLI arguments and no Strategy/symbol/account/
  stake/leverage/cap input;
- before importing the financial workflow it verifies cripta UID/GID, exact
  unit cgroup, exact owner-decision marker, /srv/cripta/runtime/current
  release identity and /var/lib/cripta/release/INSTALLED_COMMIT;
- direct invocation outside the exact systemd unit is fail-closed;
- ARM calls the same staged/final owner workflow as Dashboard; DISARM calls the
  same canonical disarm owner; no duplicate gate/permission SQL is introduced;
- SentinelX/tool authorization to start these exact units remains an independent
  external security gate. Generic systemctl, shell or other unit start is not
  authorized by this canon;
- every invocation has a durable request/operator identity and is reconciled
  after transport timeout before retry.

Any scope/risk/account/version change invalidates this rail. It cannot be used
to authorize another Strategy or future product behavior without a new owner
decision.

Для disarmed P90 release действует обязательный startup dependency barrier:
сначала восстанавливаются все previously-active MAIN/SUB private runtimes,
затем release ждёт новые после старта COMPLETE/PROVEN flat generations и
credential-local signed private proof обоих аккаунтов, и только после этого
запускает Universal Entry observer. Барьер read-only и не создаёт ARM,
permission, gate или Exchange mutation. При фактически открытом LIVE он не
подменяет существующий restart/recovery contract и не требует flat state.

### 51.5 Tests and release

Required before first production use: allowlist/argument-injection tests; dependency/cycle tests; inactive->start->behavior-ready; active/no-restart; failed/wrong-release/unknown/missing -> BLOCKED; permission denial without escalation; duplicate/concurrent IDs; browser refresh/disconnect; coordinator crash/stale operation recovery; multiple TradingAccounts; existing exposure + preserved Exit; degraded DISARM; no automatic OWNER authorization or fresh OWNER ARM except the exact temporary delegated rail in §51.4.1. Technical resume of an already owner-authorized exact scope is a separate §53 contract and is not implemented by this Service Start Broker. Full quality + disposable PostgreSQL + lifecycle CI must pass. Install uses the verified release process; deploy does not arm. Production verification distinguishes service liveness from behavior and records exact release composition.

### 51.6 Persistent boot admission for the two accepted SUB evidence services — OWNER DECISION 2026-12-16 (#865)

Owner explicitly requests automatic startup of the already accepted account-local
Lifecycle and Position observation instances after OS reboot. This is a
deployment configuration correction, not activation of arbitrary account
templates, an additional trading owner, or a change to the generic broker.

Exact scope: `ACCOUNT_LIFECYCLE_SUB` and `ACCOUNT_POSITION_SUB`, respectively
`cripta-lifecycle-account@ta-853ac5fcd58185697396d33cd57459fa.service` and
`cripta-account-position@ta-853ac5fcd58185697396d33cd57459fa.service`.
Keep their reviewed installed unit fragments and sealed component payloads
unchanged, including the generic templates' intentional lack of [Install].
Persist only the two exact instance wants edges from `multi-user.target`.
Do not enable every template instance, alter credential routing, change
account/Strategy/financial gates, or replace either MAIN supervisor.

Existing OS deployment owner (root) may create those two exact systemd boot
links via reviewed fixed `systemctl add-wants multi-user.target <exact-instance>`
operations after §13.1, §19.1–19.5, exact installed release/account/credential
scope, current state, prior link/target backup and rollback preflight. No new
generic sudo capability. No policy widening or reuse of another actor on denial.
Record prior links (including proven absence); rollback only the links created
by this operation, preserving pre-existing dependencies. Do not stop active
services for boot configuration. For currently inactive instances use the
existing admitted scoped start rail and verify actual signed/account-local
status, fresh observation, no financial effect and preservation of MAIN,
Private Runtime, Observer and Exit. Any failed start or unknown outcome must
be reconciled under §19.6 before further mutation. Persist the two exact boot
edges as part of future scoped release preservation; do not silently remove
them on successor/rollback of unchanged account scope.

Technical acceptance: exact systemd unit and dependency readback, fresh
account-local evidence for both instances, unchanged neighbors and unchanged
financial authorization. Actual automatic start on the next natural reboot
is a separate runtime behavior proof; do not schedule an extra reboot merely
for this test. The boot dependency is not PREARM, OWNER ARM or proof of live
trading readiness. All §51.4–51.5 safety and account isolation checks remain.

## 52. Surgical Change Rule и защита Stable Control Core — OWNER DECISION 2026-11-04 (Issue #413)

Работающий код не изменяется без доказанной необходимости. Для любого bugfix/
feature changeset действует правило:

```text
ONE DEFECT
-> ONE PROVEN OWNER
-> ONE MINIMAL PHYSICAL PATCH SURFACE
-> TARGETED REGRESSION
-> IMPACTED CONTRACT TESTS
-> DIFF AUDIT
```

### 52.1 Scope lock до первой source mutation

До изменения кода исполнитель обязан письменно зафиксировать:
- exact дефект/FINDING и воспроизводимое доказательство;
- canonical owner capability/transition, где находится дефект;
- минимальный expected changed-file set;
- working surfaces, которые для этой задачи считаются PROTECTED / MUST NOT CHANGE;
- targeted regression, который падает до исправления и проходит после;
- условия, при которых scope действительно обязан расшириться.

Если owner дефекта не установлен либо есть несколько физических трактовок,
mutation = HARD STOP до owner/architecture resolution.

### 52.2 Запрет попутного рефакторинга

В bugfix запрещены без отдельного scope/decision:
- opportunistic refactor «раз уж мы здесь»;
- rename/move/split соседних классов, функций, modules или DB objects;
- изменение working interfaces ради красоты;
- замена соседнего алгоритма, который не участвует в defect path;
- cleanup historical/legacy code, не необходимый для fix;
- глобальный formatter/auto-fix, создающий unrelated diff.

Второй найденный дефект фиксируется как отдельный FINDING/Issue/patch-set. Он
не добавляется в текущий changeset, если без него исходный defect contract
может быть исправлен.

### 52.3 Protected Stable Core

Stable Control Core из ARCH §53 после его реализации является protected
architecture surface. Adapter/UI/Strategy/provider/readiness bugfix не имеет
права менять Core. Если доказан defect именно Core contract, это отдельная
архитектурная задача: OWNER DECISION -> CANON UPDATE -> CORE_CONTRACT_VERSION
-> exhaustive transition/invariant tests -> cross-contour release.

### 52.4 Formatting, Ruff и toolchain не расширяют функциональный scope

Lint/format/type ошибки, вызванные текущим patch, исправляются минимально в
затронутой поверхности. Existing unrelated warning/error не разрешает менять
соседний working code в том же functional changeset. Глобальный auto-fix
запрещён, если он изменяет файлы/строки вне утверждённого scope.

Toolchain failure (`Ruff`, formatting, import, mypy, test harness) остаётся
`PREPARATION_BUILD_FAILURE`, а не основанием переписать production logic.

### 52.5 Mandatory diff audit

Перед commit/PR обязательно сравнить фактический diff с scope lock:

```text
EXPECTED_CHANGED_FILES
ACTUAL_CHANGED_FILES
UNEXPECTED_FILES
UNEXPECTED_RENAMES/MOVES
UNEXPECTED_FORMAT_ONLY_DIFF
CORE_TOUCHED
```

Любой unexpected production file = STOP до объяснения и явного расширения
scope. Нельзя скрывать широкий diff тем, что CI зелёный.

### 52.6 Regression-first и preservation tests

Для воспроизводимого defect сначала добавляется минимальный regression test
или executable evidence, который фиксирует broken transition. После fix
обязательно доказать одновременно:

```text
DEFECT_PATH = PASS
UNCHANGED_NEIGHBOR_CONTRACTS = PASS
PROTECTED_SURFACES_DIFF = 0
```

Если полноценный pre-fix automated regression технически невозможен, причина
фиксируется в Issue/PR, а replacement evidence должен быть воспроизводимым.

### 52.7 Один changeset — один проверяемый эффект

Размер changeset определяется не числом строк, а ownership boundary. Большой
файл не является разрешением переписать его целиком: меняется конкретная
функция/adapter/contract, владеющая defect. Расширение patch-set на соседние
owners требует отдельного объяснения dependency до mutation.

Это правило не запрещает planned architecture migration Stable Core: такая
миграция выполняется фазами, каждая с отдельным bounded scope и preservation
tests, без big-bang rewrite.

### 52.8 Single-task causal repair invariant — OWNER DECISION 2026-11-17 (#829)

Для одного исполнителя/ChatGPT в CORE mutation одновременно ведётся **одна
активная repair/development задача**. Это локальный mutex одной CORE causal
repair-chain, а не repository-wide mutex, не блокировка GitHub `main` и не
запрет параллельных веток. Он не запрещает независимые `docs/*`, `research/*`,
`maintenance/*` и непересекающиеся workstreams других task owners/executors по §47/§50.1;
текущий исполнитель не переключается на второй CORE repair без явной
reprioritization владельца. До первой source/DB/service mutation обязательна
task map:

~~~text
ACTIVE TASK / PRIMARY DEFECT
ACCEPTANCE CRITERIA

CAUSAL CHAIN
EVENT
-> PROCESS / OWNER
-> INPUT / IPC / TABLE
-> LOCK / GATE
-> MUTATION
-> OUTPUT / EVIDENCE
-> NEXT OWNER

EXPECTED CHANGED FILES / OBJECTS
PROTECTED SURFACES = MUST NOT CHANGE
RUNTIME PROOF REQUIRED
STABILITY GATE
~~~

Исполнитель сначала доказывает, **почему** сломан именно этот переход, и только
затем меняет owner этого перехода. Тест, PREARM, service active или отдельный
зелёный слой не разрешают говорить «всё работает», если requested end-to-end
causal chain ещё не доказана.

Расширение текущего patch допустимо только когда новый факт доказывает
непосредственную root cause / обязательную prerequisite **той же causal chain**,
без которой исходные acceptance criteria физически не могут быть выполнены.
Причина расширения и новый protected-surface diff фиксируются **до** mutation.
Architecture/Strategy/financial contract expansion по-прежнему требует обычный
CANON_CONFLICT / OWNER DECISION gate и не считается продолжением bugfix.

### 52.9 Запрет попутных исправлений и Fix list / tech debt

Любой второй defect, cleanup, warning, stale service, UI defect, refactor,
permission smell или иной finding, который **не является доказанной root cause
текущей causal chain**, в текущей задаче не исправляется.

Максимально допустимое действие:

~~~text
FIX LIST / TECH DEBT
- finding
- evidence
- impact / risk
- component / owner
- suggested next task
- status: NOT IMPLEMENTED
~~~

До закрытия текущей задачи для такого finding запрещены:
- source/SQL/config/systemd edit;
- отдельный repair commit;
- новая implementation branch/PR;
- migration/backfill;
- restart/release/deploy ради этого finding;
- «раз уж мы здесь» cleanup.

После COMPLETE текущей задачи owner может выбрать следующий пункт Fix list как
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

Этот запрет относится к следующей CORE mutation того же executor/task chain.
Он не останавливает независимую DOCS/RESEARCH/MAINTENANCE работу или
непересекающийся CORE workstream другого task owner/executor. Если документационный changeset меняет
контракт, от которого зависит незавершённая CORE-задача, это конкретное
пересечение интегрируется явно; само наличие CORE-задачи блокером не является.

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

Каждый существенный checkpoint и финал сохраняет минимум:
ПОЧИНЕНО / НЕ ПОЧИНЕНО / ТЕКУЩИЙ BLOCKER / СЛЕДУЮЩЕЕ РАЗРЕШЁННОЕ ДЕЙСТВИЕ.
Owner-facing формат и частота записей — META §17.7; не дублировать неизменные
technical evidence. Промежуточный tool log не заменяет законченный статус.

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
   lack of OWNER ARM blocks. Linux CI, static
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


## 60. Постоянная DEV/TEST-среда на robot — OWNER DECISION 2026-12-17 (DEV-ENV-001)

### 60.1 Назначение и границы

На robot допускается одна постоянная предварительная среда для проверки
CORE до push/merge. Среда использует только существующего Unix-актёра
`cripta` (UID 107, GID 109); новых пользователей/групп, DynamicUser,
дополнительных production grants, изменений UID/GID/home/group membership
создавать нельзя. CODEX-002 и его production Release Controller, claim,
ledger, candidate archive, receipts, logs и directed subject остаются
отдельным контуром и не получают mutation от DEV/TEST.

Физический backing root среды на data-диске:

```text
/data/cripta/devtest-001/
  devtest/dev-env-001/
    staging/       immutable verified snapshots
    runs/          per-run manifests, logs, receipts and temporary files
    wheelhouse/    reviewed dependency wheels, read-only during tests
  testenvs/
    p90_causal_pg16/            disposable PGDATA/socket/logs/runs
    p90_causal_candidate_865/  disposable copies of historical test inputs
```

В transient systemd namespace этот backing root виден только под
контрактными путями:

```text
/data/cripta/research/devtest/dev-env-001/
  staging/       immutable verified snapshots
  runs/          per-run manifests, logs, receipts and temporary files
  wheelhouse/    reviewed dependency wheels, read-only during tests
/data/cripta/research/testenvs/
  p90_causal_pg16/            disposable PGDATA/socket/logs/runs
  p90_causal_candidate_865/  disposable copies of historical test inputs only
```

`/data/cripta` должен быть проверен через `findmnt` и `df` перед тяжёлым
запуском. Свободное место, CPU, RAM, I/O pressure, run id и actor
фиксируются в manifest. При нехватке места или ресурса запуск блокируется;
общая очистка сервера запрещена. Очищаются только собственные завершённые
DEV/TEST runs после проверки их identity.

### 60.2 Trusted launcher и process isolation

Единый launcher устанавливается root-owned по пути
`/usr/local/libexec/cripta-devtest-launcher`. Он принимает только
allowlisted profiles и exact SHA-идентифицированные staging directories;
параметры sandbox нельзя получить из snapshot или передать как произвольную
привилегированную команду. Snapshot считается данными до полной проверки
package SHA, tree SHA, file inventory, blob hashes, отсутствия symlink,
special file и path traversal.

Launcher запускает проверяемый код только как `cripta` в transient systemd
unit с проверяемыми ограничениями: `NoNewPrivileges`, `PrivateNetwork`,
`RestrictAddressFamilies=AF_UNIX`, `ProtectSystem=strict`, `ProtectHome`,
`InaccessiblePaths` для production/runtime/SSH/systemd/worktree paths,
`ReadOnlyPaths` для snapshot, отдельные bind paths для disposable PG16 и
fixture, `MemoryMax`, `CPUQuota`, `TasksMax`, `TimeoutStartSec`, `UMask` и
пустой capability set. Тестовый процесс не получает production PGDATA,
credentials, Exchange sockets, SSH-agent/keys, systemd control или доступ к
изменению source mirror/release evidence. При недоказанной границе запуск
непроверенного кода запрещён.

Проверка изоляции обязана фактически подтвердить UID/GID, блокировку
AF_INET, невозможность записи snapshot, недоступность production runtime и
чистое окружение. Это доказательство sandbox, а не production acceptance.

### 60.3 Snapshot delivery и runner contract

Основной путь: локальный Git → `scripts/devtest_snapshot.ps1` → SSH с
проверкой host key → staging на robot → exact inventory/hash verification →
DEV/TEST run. Пакет содержит только tracked declared paths; локальные
untracked files, `.git`, venv, caches, credentials и SSH data исключаются.
До распаковки проверяются canonical relative paths, regular-file type и
SHA-256 каждого файла. Несовпадение блокирует запуск.

Runner поддерживает фиксированные profiles, один writer на общий resource,
exclusive run lock, отдельные run/PGDATA/socket paths, durable manifest и
reconciliation по `run_id` после разрыва SSH. Каждый receipt имеет
`kind=DEV_TEST_RECEIPT`, exact source/tree SHA, tooling identity, actor,
hostname, UTC, safe argv, cwd, import paths, Python/PG versions, limits,
resource samples, exit code, reason, log SHA-256, isolation result и
`release_evidence=false`. DEV/TEST receipt никогда не принимается как
официальное release evidence или directed attestation.

Минимальные профили CODEX-002: исходный `main` negative control и локальный
неопубликованный `ef1ba4b1` positive-progress control. Исторический candidate
остаётся `9a4ab718ef4e94ca3df5cb3554744085d88c2122`; runner и candidate
identity разделяются. Первый контроль обязан воспроизводить
`CANDIDATE_PRIOR_RECEIPT_IDENTITY` на receipt/log mode `0640`; исправленный
профиль обязан пройти эту точку и сохранить следующий фактический отказ,
если он есть. Профиль `codex002-c2` запускает исторический candidate из
отдельной fixture с lock-installed `.venv`, disposable PG16 и реальным
subprocess/log/receipt. Ручные PASS/log/receipt запрещены.

Пример безопасного управления:

```text
powershell -File scripts/devtest_snapshot.ps1 -Commit <full-sha>
ssh robot-admin "sudo -n /usr/local/libexec/cripta-devtest-launcher stage ..."
ssh robot-admin "sudo -n /usr/local/libexec/cripta-devtest-launcher run --profile codex002-fix --snapshot <full-sha>"
ssh robot-admin "sudo -n /usr/local/libexec/cripta-devtest-launcher status --run-id <run-id>"
```

Фактические пути archive/receipt/subject в командах подставляются только
из owner-approved fixture manifest; реквизиты подключения не публикуются.

### 60.4 Disposable PostgreSQL 16 и тестовые данные

DEV/TEST использует только собственные PGDATA, private Unix socket, lock,
disposable database и предусмотренные тестовые роли. TCP запрещён.
Перед `CREATE/DROP DATABASE` проверяются exact PGDATA, socket, port,
`listen_addresses=''`, PostgreSQL 16, actor и database identity. После
успеха, ошибки, timeout и разрыва SSH проверяются `pg_ctl status`, отсутствие
`postmaster.pid` и stale socket. Production PostgreSQL, roles, grants,
connection strings и sockets не читаются для подключения и не изменяются.

Fixtures минимальны, обезличены и помечены как fixtures; сохраняются только
реальные форматы, modes, event sequence и несовместимости. Full production
dataset и живые credentials запрещены.

### 60.5 Gates и доступность

До merge проверяются snapshot identity, archive/predecessor formats,
0640/0600 controls, reviewed tooling/import resolution, venv recovery,
subprocess/cwd, protected subject delivery, C0/C1/C2, directed endpoint
probes, фактические runner log/receipt, production verifier/consumer в
изолированном режиме, negative evidence, rollback/recovery и остановка
тестового PG16. GitHub CI, reviewed server rehearsal, installation и
production acceptance фиксируются раздельно; Windows результаты не заменяют
Linux/robot proof. CI workflows в DEV-ENV-001 не ослабляются.

Результат DEV/TEST может подтвердить работоспособность среды и обнаружение
дефекта, но не закрывает CODEX-002 и не разрешает release/activation/ARM.
