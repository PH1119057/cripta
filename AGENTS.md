# CRIPTA — bootstrap для исполнителя

Вся текущая содержательная документация CRIPTA хранится в `docs/`.
Этот `AGENTS.md` — только корневой bootstrap и не является отдельным каноном.

При любом tool/actor/permission denial применять единую схему владельцев:
DEV §13.1/§19.5–19.6.4, SECURITY capability section, GLOSSARY §15,
MAP §1.4 и META §11.1/§17.3 `PRE_OWNER_BLOCKER_RECEIPT`. Research checkpoint
дополнительно регулирует RESEARCH_COMPUTE. `PRE_OWNER_BLOCKER_GATE` обязателен;
`SENTINEL_POLICY_GAP` не разрешает расширять policy; этот bootstrap не копирует
матрицу. `STOP_OPERATION` ≠ `STOP_RELEASE` ≠ `TERMINAL_HARD_STOP`.


Current Project Source manifest (11 docs, for navigation only, required reading defined by INDEX §5):

- `docs/CHATGPT_INTERACTION_RULES_RU.md`
- `docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md`
- `docs/CRIPTA_ARCHITECTURE_RULES_RU_V1.md`
- `docs/DOCUMENTATION_INDEX_RU.md`
- `docs/CRIPTA_GLOSSARY_RU.md`
- `docs/CURRENT_PROJECT_MAP_RU.md`
- `docs/TRADING_CONTOUR_RU.md`
- `docs/OBSERVATION_ANALYTICS_RU.md`
- `docs/DEVELOPMENT_RELEASE_RULES_RU.md`
- `docs/RESEARCH_COMPUTE_RULES_RU.md`
- `docs/SECURITY.md`

## Mandatory pre-read

HARD GATE для нового чата/задачи: META §17.6 требует `CANON_READ_RECEIPT`
с actual GitHub SHA, реально прочитанными BASE/ROUTED разделами и открытыми
NOT_CHECKED_HERE; без него не начинать code/DB/service mutation и не объявлять
исправление проверенным. CI/commit/deploy/PID не являются E2E proof (DEV §52).

Для нового чата: целиком `docs/CHATGPT_INTERACTION_RULES_RU*.md`, `docs/CRIPTA_ASSISTANT_WORK_RULES_RU_*.md`, `docs/SECURITY.md`; INDEX §1–9 для authority/route и §17 перед docs mutation. Project Source matching main — рабочая копия current docs; memory/past chats = owner decisions/continuity, не live runtime proof. ARCH/GLOSSARY/MAP/routed docs — точные релевантные разделы по DOCS/CORE/RESEARCH/MAINTENANCE, а не весь набор при каждой реплике.

Перед каждым содержательным ответом: current GitHub SHA, task route, свежесть
релевантного канона. До отказа заполнить META §11.1 receipt, начиная с
operation/canonical actor/capability по DEV §13.1; затем проверить current
tool/effective actor/Unix/DB/project authorization. Test fixture grants ≠
canonical SQL grants ≠ production ACL; race ≠ permission fault. Уже данное
owner approval не спрашивать повторно без отдельного обязательного gate.
Разовое внутреннее process exception — META §4.1. Long research runs —
approved server job по RESEARCH §8.1 / DEV §19.5.1, не SentinelX tool session.

Все 11 current docs должны быть доступны в Project Source. Наличие файла там
не отменяет routed reading и не делает routed doc mandatory every-chat.

Current ChatGPT UI hard limits: Project Instructions <= 8000 chars,
Project Source <= 12 files; current bundle = 11. Не дробить current docs ради
удобства. 12-й current file требует owner decision; 13-й — consolidation first.

При работе с конкретным слоем дополнительно читать его active routed document
из `docs/DOCUMENTATION_INDEX_RU*.md`.

Lean CORE repair/release: DEV §50.7. Одна causal task → один cohesive PR →
один generic component rail → terminal runtime acceptance. Не размножать
incident-specific controllers, не повторять unchanged evidence и не менять
Ubuntu production design ради unrelated Windows behavior. Default CI —
Ubuntu/Python 3.12; Windows runner не является merge/release gate. Safety/
financial/Exchange/identity/backup/rollback/ARM gates остаются обязательными.

### CORE mandatory server acceptance

Для каждого server-runtime изменения заранее определи target server, штатный
component route и acceptance criteria. Для CRIPTA target server — `robot`:
Windows, WSL, локальные тесты и GitHub CI дают только предварительные evidence;
обязательный server-stage закрывается фактическим запуском на `robot` в
каноническом окружении. Для P90 применяй DEV §§59.7.4–59.7.6, для остальных
компонентов — их собственные server checks.

Проверяй exact candidate/tooling, реальную команду, actor/UID, зависимости,
import paths и права. Подменённый runner или вручную сформированные PASS,
log/receipt и test environment не являются доказательством. До server PASS
зависимый cutover остановлен; после установки проверяются физические файлы,
loaded code, behavior, stability соседей и rollback. CI, server rehearsal,
deployment, liveness, behavior и financial gates фиксируются раздельно.
ARM и торговля не следуют из technical acceptance. При отсутствии evidence —
`NOT VERIFIED`; причинно связанный ремонт ведётся в одной ветке/PR. Полный
канонический контракт: `docs/DEVELOPMENT_RELEASE_RULES_RU.md §50.7.4`.

### CORE: обязательная дисциплина одной ветки / PR

Применять DEV §50.4/§50.7/§52.8–52.11 и META §17.7 как рабочий порядок,
а не только как декларацию:

- До первой mutation — одна полная causal/scope/acceptance matrix и проверка
  существующего WIP. Один причинный repair = одна активная scoped branch /
  worktree / PR; все доказанные зависимые fixes до merge вносить коммитами в
  этот же PR. Новый gate refusal сам по себе не является новой задачей.
- Разработка: targeted + impacted regressions, комплексная изолированная
  проверка всего доступного E2E-сценария (включая reboot/resume/rollback,
  когда применимо). Не превращать production в цикл обнаружения по одному
  дефекту. Обязательный автоматический CI не отключать; все required CI и
  acceptance gates должны быть пройдены на exact final candidate.
- Не merge/deploy промежуточный fix лишь ради получения следующего отказа.
  Отдельный changeset/successor допустим только по основаниям DEV §50.7:
  независимый риск, иной owner boundary или доказанная безопасная
  последовательность merge/deploy (включая необходимую production-only
  диагностику). До него записать конкретную причину, scope и predecessor
  evidence в существующий task tracker. Уже merged PR не переписывать.
- Временный CI/tool failure: классифицировать и устранить blocker по
  каноническому rail, не обходить gates, не создавать дублирующий PR и
  не менять unrelated код ради зелёного CI. Unrelated findings — Fix list.
- Доводить текущий milestone до terminal acceptance по DEV §52.10;
  CI PASS / merge / deploy / ACTIVE не равны runtime behavior acceptance.
  При застое пересмотреть causal plan, а не повторять одинаковый цикл.

Это уточнение bootstrap, не новый канон, не repository-wide lock и не
разрешение ослаблять safety/release/financial gates.

Directed component compatibility: ARCH §50.1.1 + DEV §50.6.1 + GLOSSARY §48.
Только consumer проверяет объявленный upstream contract; provider не проверяет
downstream versions. Release Controller — единственный writer registry.
Legacy cohort digest/hard-coded commit allowlists/static compatibility JSON не
расширять и не использовать как новую authority. Mismatch блокирует зависимую
линию, а не обязан убивать процесс или несвязанные компоненты.

Затем по task route:

- Strategy / Entry / Exit / Execution -> `docs/TRADING_CONTOUR_RU*.md`
- MAYAK / Dispatcher / Monitoring / Lifecycle Supervisor / Position Supervisor / Analyst -> `docs/OBSERVATION_ANALYTICS_RU*.md`
- patch / Git / PostgreSQL / package / release / deploy / rollback -> `docs/DEVELOPMENT_RELEASE_RULES_RU*.md`
- research / replay / OOS / holdout / large-data / long-compute / data forensic -> `docs/RESEARCH_COMPUTE_RULES_RU*.md`
- server-side writer/effective-actor change -> дополнительно
  `docs/DEVELOPMENT_RELEASE_RULES_RU*.md §5.1 + §19.1–19.4` и
  `docs/CURRENT_PROJECT_MAP_RU*.md §1.4`


## Source of truth

```text
AUTHORITATIVE: GitHub PH1119057/cripta:main
OPERATIONAL MIRROR: /srv/cripta/source_checkout
```

Owner-controlled real execution smoke-test — explicit operator-only diagnostic,
not StrategySignal/EntryDecision semantics. Exact current contract:
TRADING_CONTOUR §4.8; architecture boundary: ARCH §7.1. P90 R06 stays
SOURCE_ONLY/NO-ORDER; account-scoped Universal Entry owns future-only financial
promotion after its disarmed baseline (ARCH §60.5.3 / TC §4.19.2).

R1 is RETIRED; historical protection semantics and current trading authorization
belong to `docs/TRADING_CONTOUR_RU.md` §1.10 and §4. No historical Strategy
parameters are current defaults.

PAPER/REAL mode must not fork Strategy/Entry/Exit semantics. One attempt selects
exactly one execution environment; read current contract in ARCH §7.2,
TRADING_CONTOUR §4.9 and GLOSSARY §11. Do not infer behavior from historical
`PaperTradeRuntime`; real arm requires `PAPER_REAL_DECISION_PARITY=PASS`.

Dashboard presentation/read-model deploy отделён от trading runtime:
он не требует disarm/Execution OFF/restart торговых сервисов. Static UI и
строго read-only projections/aggregations могут обновляться независимо; backend
read-model change может restart только Dashboard. Auth/control/mutation или
trading-decision code остаётся full runtime change. См. DEVELOPMENT_RELEASE §8.1.

Project Source, память, старые чаты/ZIP, локальные копии, Git history,
`archive/**`, `patch_backups/**` и historical payload docs не являются
current authority.

## Hard Stop

При конфликте с активным каноном:

```text
CANON_CONFLICT=YES
HARD_STOP=YES
CANON_UPDATE_REQUIRED=YES
OWNER_DECISION_REQUIRED=YES
```

Если термин отсутствует в `docs/CRIPTA_GLOSSARY_RU*.md` или физически
неоднозначен — не додумывать, запросить owner decision.

## Architecture capability Hard Stop

Если patch/решение удаляет, ослабляет или переносит ранее требуемую capability,
до implementation обязательна BEFORE/AFTER capability matrix. Capability без
доказанного нового owner/contract/consumer path означает:

~~~text
ARCHITECTURE_CAPABILITY_GAP=YES
HARD_STOP=YES
OWNER_DECISION_REQUIRED=YES
PREPARED=NO
~~~

См. META §15, WORK §4.3, ARCH §13.

## Production PostgreSQL retention invariant

В production PostgreSQL допустим только minimum, доказанно нужный текущим
non-retired Strategy/Version/Activation и их safety/financial/recovery
obligations. Любое более долгое/глубокое/широкое хранение требует отдельного
owner decision с exact scope, horizon/cutoff, storage budget и
purge/compaction rule. Owner: ARCH §61; route: INDEX §80.

## Server-side write scripts

Перед написанием/запуском script, который пишет на сервере или переключает
effective actor, обязательно выполнить permission contract из
`docs/DEVELOPMENT_RELEASE_RULES_RU*.md §19.1–19.4`: exact actor/path matrix +
read-only preflight до mutation. Перед authoring также читать current server
profile в `docs/CURRENT_PROJECT_MAP_RU*.md §1.4`. Не лечить DENIED через
`chmod 777`, recursive chown или запуск всего workflow от root.


## Filesystem contour invariant

Target roots: source `/srv/cripta/source_checkout`, runtime code
`/srv/cripta/runtime`, research `/data/cripta/research`, historical archive
`/data/cripta/script_archive`. Новые research writes/worktrees/runs должны жить
на data-disk; runtime не может импортировать/исполнять research artifacts
напрямую. См. `DEVELOPMENT_RELEASE §42`, `RESEARCH_COMPUTE §17`,
`CURRENT_PROJECT_MAP §1.5`.


## Bootstrap synchronization invariant

Точный current document set и routing определяет
`docs/DOCUMENTATION_INDEX_RU*.md`. Если меняются состав документов, пути,
mandatory pre-read или routed reading, корневые `README.md` и `AGENTS.md`
обязаны изменяться в том же documentation changeset. Устаревшая ссылка в этом
bootstrap является documentation defect.

Exact ChatGPT UI Project Instructions template:
`operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt`.
Это derived bootstrap artifact, не Project Source и не отдельный authority.

**Owner decision 2026-11-17 (#511):** for current positions/orders take complete signed Bybit Private per-account inventory as truth, not stale PostgreSQL `OPEN`; Strategy provenance requires exact matching IDs. Manual external changes are reconciled without invented fills/PnL; `PRE_SEND_PROVEN_DENIED` is distinct from `SENT_OUTCOME_UNKNOWN`. Keep fail-closed protection, audit and no automatic ARM. See ARCH §59.1 / TC §4.17.1 / INDEX §17.1.6; physical implementation remains a separate gate.

## Recovery implementation route

Recovery/reconnect tasks require ARCH + TRADING_CONTOUR + GLOSSARY + DEVELOPMENT_RELEASE pre-read. Must verify idempotent Exchange-to-DB state projection, paginated snapshots, exact historical execution IDs, 60-position restart/recovery tests and no replay of uncertain Exchange mutations. Do not confuse canonical approval with deployed implementation.
## Parallel Git workstream guard

Каждая задача — отдельный актуальный-base worktree и scoped branch:
`research/*` для `research/**` / `tests/research/**` /
`scripts/research/**`; `docs/*` только для canonical docs и bootstrap;
`core/*` для shared/application executable code / tests / CI;
`maintenance/*` — только для exact isolated maintenance target paths после
внедрения scope enforcement по DEV §50.1. Cross-contour `cross/*`
требует явного OWNER DECISION и review marker. Никогда не добавлять
посторонние files, не обходить gate сменой branch name; не выполнять
source-sync или deploy из isolated research worktree. Owner правил:
`docs/DEVELOPMENT_RELEASE_RULES_RU.md §50`; research publication:
`docs/RESEARCH_COMPUTE_RULES_RU.md §24`.

Открытая ветка/PR другого scope не делает `main` занятым. Независимые
workstreams идут параллельно; движение remote `main` требует refresh/reconcile
ветки и affected checks, а не ожидания чужой задачи. Блокируют только
фактическое пересечение файлов/контрактов, та же task/worktree/publisher
identity, required GitHub gate либо общий production deploy lock.

## Repository root topology

Target root: `.github/` system + `docs/`, `engine/`, `research/`,
`archive/`. Existing `src/operations/scripts/tests/config` are
transitional CORE paths until a separately tested migration; `production/` source root retired; Dispatcher source lives under `src/bybit_workbench/**`;
active root-file allowlist = `.gitattributes`, `.gitignore`, `.python-version`, `README.md`, `AGENTS.md`, `pyproject.toml`, `uv.lock`, `bybit_workbench.spec`;
legacy root files -> `archive/legacy_root_files_pre_2026-09-15/`; no other tracked root files; do not create new
unknown top-level project paths. Proven inactive legacy root artifacts go to
`archive/**` with provenance preserved. Owner: DEVELOPMENT_RELEASE §50.0;
physical status: CURRENT_PROJECT_MAP §19.1.

## Continuity: новый чат

НЕ создавать новую ветку по ранее начатой задаче без discovery: Issue/PR,
GitHub branch, registered server worktree и его dirty/untracked state,
running jobs, effective writer и previous checkpoint. Exact safe match ->
resume existing branch/worktree, не reset/overwrite; ambiguity -> HARD_STOP
для mutation и owner decision. Полный контракт: DEVELOPMENT_RELEASE §50.4.
## Single-task causal repair

CORE mutation следует DEVELOPMENT_RELEASE §52.8–52.11: одна active task,
causal map до mutation, unrelated findings только Fix list / tech debt, никаких
попутных repairs. Новый независимый fix запрещён до merge + exact deploy +
runtime behavior/stability + закрытия текущей задачи; safety exception =
bounded containment only. Это mutex одной CORE repair-chain одного executor,
а не repository-wide lock: отдельные DOCS/RESEARCH/MAINTENANCE и непересекающиеся
workstreams других task owners/executors не блокируются. Audit показывает
proven и not-proven paths.

## MAINTENANCE workstream

MAINTENANCE — четвёртый process workstream, не architecture layer и не
долгоживущая ветка. Exact target paths, исключения и staged enablement — DEV
§50.1. Publication/install/job authorization/execution различаются.
Current scope checker/component rail status — DEV §50.1. Docs merge не разрешает
destructive cleanup, DB/service mutation или обход текущего scope gate.

## Git housekeeping checkpoint — 2026-10-22

Старые worktrees сохранены как исторические; их физическая уборка **не блокирует** новые scoped задачи. Но DEVELOPMENT_RELEASE §50.4 task discovery и проверка WIP/actor/job остаются обязательными. Датированный checkpoint: CURRENT_PROJECT_MAP §38, DOCUMENTATION_INDEX §52, supporting Issue #153. Исторический код/Strategy rules не переносить в `main` молча.

## Project Instructions и continuity
При длинном job проверять реальный статус/QC и отдельно доставку уведомления; без подтверждённого push не обещать сообщение. Новый чат следует DEV §50.4; UI bootstrap versioned по INDEX §17.10–17.10.1, точный текст — operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt. Это не отдельный канон.

## Owner-approved 30d indicators — 2026-10-26
Точный research-only контракт №10/13/16/23/24/25 принадлежит `docs/RESEARCH_COMPUTE_RULES_RU.md §21.8`; навигация — `docs/DOCUMENTATION_INDEX_RU.md §57`. Только описательное историческое исследование, не LIVE и не автоматический RESEARCH-READY.

## Generic REAL readiness control
Для owner-initiated REAL preparation не встраивать `sudo/systemctl` в Dashboard/runtime. Использовать ARCH §52 + DEV §51: unprivileged durable coordinator, exact allowlisted Service Start Broker, behavior verification, visible BLOCKED, separate explicit OWNER ARM and always-available DISARM. Перед broker/service mutation обязательны DEV §§5.1,19.1–19.4 + MAP §1.4.

## R11 scoped observation anchors — OWNER APPROVED 2026-11-14

BTCUSDT/ETHUSDT authorized only as MAYAK observational inputs to the ONE native MarketSource/MarketPublication (ARCH §60.5.1.1, OBS §7.10.5.8, DEV §59.6, INDEX §82). P90 five trading symbols, private signed safety, old MAYAK WS pending full parity and LIVE unchanged. Canon merge != installed/loaded/runtime acceptance.

R11 replay ordering — OWNER DECISION 2026-11-15: OBS §4.12 / INDEX §84.
Provider event-time must be monotonic per exact physical stream; independent
streams merge by durable receiver order, with global monotonic
MarketPublication/snapshot time. Same-stream regression remains fail-closed;
do not invent a global provider-time holdback threshold.


## P90 development-delegated OWNER ARM — OWNER DECISION 2026-11-16
Только для текущего exact P90 REAL v3 stabilization scope ChatGPT может
использовать reviewed static SentinelX/systemd ARM/DISARM rail вместо повторного
browser click; это не generic LIVE permission. Exact scope/expiry: TC §4.15.1;
auth/architecture: ARCH §54.4; actor/release + private→observer startup barrier: DEV §51.4.1; INDEX §86.

## Persistent DEV/TEST rail — OWNER APPROVED 2026-12-17 (DEV-ENV-001)

The robot DEV/TEST environment is a separate pre-push/pre-merge CORE rail;
CODEX-002 production release remains PAUSED until a separate owner decision.
Use only existing `cripta` (UID 107/GID 109); do not create users/groups,
DynamicUser, production grants, SSH/sudoers/ACL changes, or new server/WSL.

Use the root-owned allowlisted launcher and profiles documented in
`docs/DEVELOPMENT_RELEASE_RULES_RU.md §60`: local Git snapshot delivery,
exact commit/tree/file hashes, staging, run reconciliation, isolated
systemd sandbox, disposable PG16 and DEV_TEST receipts. The tested snapshot
always runs as `cripta`, never as `alex` or root. Do not pass arbitrary
privileged commands or snapshot-controlled sandbox parameters.

DEV/TEST physical backing is confined to `/data/cripta/devtest-001/`;
inside the transient sandbox it is exposed only at the canonical target
`/data/cripta/research/devtest/dev-env-001/` (and disposable `testenvs/`);
production mirror, runtime, ledger, claim, credentials, Exchange sockets,
candidate archive, official receipts/logs and directed subjects are not
mutable inputs. A DEV_TEST receipt is not release evidence. Before every
heavy run, recheck actor, exact SHA/tree, `/data/cripta` mount/free space,
locks and running jobs; one heavy writer at a time. After disconnect or
timeout reconcile by run_id; never repeat an unknown mutation.

The committed helper `scripts/devtest_snapshot.ps1` is the supported local
packaging route. Do not commit snapshots, venvs, caches, SSH data or
credentials. Do not weaken required GitHub CI; Windows is orchestration only,
and skipped Linux tests remain unproven until robot DEV/TEST or CI executes
them. DEV/TEST success proves only the environment and bounded controls; it
does not authorize release, activation, ARM, trading or orders.
