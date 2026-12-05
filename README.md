# CRIPTA

CRIPTA — production-платформа для причинного наблюдения рынка, торговых
Strategy, исполнения, сопровождения позиций и воспроизводимой аналитики.

## Документация

При начале нового чата/задачи действуют META §17.1–17.6 и обязательная
`CANON_READ_RECEIPT`: чтение канона должно быть реальным, а не по памяти.
`DEPLOYED` не означает `RUNTIME BEHAVIOR VERIFIED` (WORK §13, DEV §52).

Вся текущая содержательная документация проекта хранится в `docs/`.
Единственный authority по составу, ролям и pre-read:

- [docs/DOCUMENTATION_INDEX_RU.md](docs/DOCUMENTATION_INDEX_RU.md)


Current Project Source manifest — **11 current files**, authority for mandatory pre-read is INDEX §5:

- [`docs/CHATGPT_INTERACTION_RULES_RU.md`](docs/CHATGPT_INTERACTION_RULES_RU.md)
- [`docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md`](docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md)
- [`docs/CRIPTA_ARCHITECTURE_RULES_RU_V1.md`](docs/CRIPTA_ARCHITECTURE_RULES_RU_V1.md)
- [`docs/DOCUMENTATION_INDEX_RU.md`](docs/DOCUMENTATION_INDEX_RU.md)
- [`docs/CRIPTA_GLOSSARY_RU.md`](docs/CRIPTA_GLOSSARY_RU.md)
- [`docs/CURRENT_PROJECT_MAP_RU.md`](docs/CURRENT_PROJECT_MAP_RU.md)
- [`docs/TRADING_CONTOUR_RU.md`](docs/TRADING_CONTOUR_RU.md)
- [`docs/OBSERVATION_ANALYTICS_RU.md`](docs/OBSERVATION_ANALYTICS_RU.md)
- [`docs/DEVELOPMENT_RELEASE_RULES_RU.md`](docs/DEVELOPMENT_RELEASE_RULES_RU.md)
- [`docs/RESEARCH_COMPUTE_RULES_RU.md`](docs/RESEARCH_COMPUTE_RULES_RU.md)
- [`docs/SECURITY.md`](docs/SECURITY.md)

Новый чат: целиком META (CHATGPT_INTERACTION), WORK, SECURITY; INDEX §1–9 для выбора current authority и route, INDEX §17 перед документационными изменениями. Project Source matching main — рабочая копия current docs; память/чаты — owner decisions/continuity, не доказательство live ACL/runtime. ARCH/GLOSSARY/MAP и routed docs читать по затронутым главам. DOCS/CORE/RESEARCH/MAINTENANCE — четыре workstreams по DEV §50, не новые уровни ARCH.

Каждый содержательный запрос: GitHub main SHA + актуальный route; перечитывать изменённые релевантные разделы, а не все 11 файлов. До отказа/спора о разрешённой операции — сначала штатный actor по типу операции (DEV §13.1), затем META §17.3, DEV §19.5–19.6, MAP §1.4 и фактические tool/actor/DB/owner gates. Test grants ≠ SQL grants ≠ production ACL; transaction race ≠ дефект прав. Owner one-off process exception — META §4.1; long research job — RESEARCH §8.1 (не долгий SentinelX exec).

Lean owner-operated repair/release определён DEV §50.7: одна причинная задача,
один cohesive PR, один постоянный generic component rail, reuse неизменившегося
evidence и platform-relevant CI. Incident-specific controllers и status-only
ping-pong не являются нормальным путём. Это не отменяет финансовые/Exchange/
identity/backup/rollback/ARM gates.

Component compatibility follows ARCH §50.1.1 / DEV §50.6.1: only a consumer
verifies its declared upstream contract; providers do not validate downstream
versions. Release Controller is the sole registry writer. Legacy cohort digest,
hard-coded commit allowlists and static compatibility JSON are transitional and
must not be extended.

Default CI target — Ubuntu/Linux, Python 3.12. Windows runner/matrix не является
merge/release requirement; Windows desktop packaging проверяется отдельно и
вручную только при изменении соответствующего product surface (DEV §50.7).

Все 11 current docs должны быть доступны в Project Source; mandatory reading
определяется base pre-read + task route.

Current ChatGPT UI constraints (owner-checked 2026-09-28):
Project Instructions <= 8000 символов; Project Source <= 12 files.
Текущий bundle = 11. Документы не дробятся так, чтобы расходовать/превышать
этот лимит; 12-й current file требует owner decision.

Routed documents:

- [docs/TRADING_CONTOUR_RU.md](docs/TRADING_CONTOUR_RU.md) — Strategy / Entry / Exit / Execution;
- [docs/OBSERVATION_ANALYTICS_RU.md](docs/OBSERVATION_ANALYTICS_RU.md) — MAYAK / Dispatcher / Monitoring / Supervisor / Analyst;
- [docs/DEVELOPMENT_RELEASE_RULES_RU.md](docs/DEVELOPMENT_RELEASE_RULES_RU.md) — patch / Git / PostgreSQL / release / deploy;
- [docs/RESEARCH_COMPUTE_RULES_RU.md](docs/RESEARCH_COMPUTE_RULES_RU.md) — research / replay / OOS / data forensic / compute;

Любой server-side writer/effective-actor change дополнительно маршрутизируется
через DEVELOPMENT_RELEASE §5.1 + §19.1–19.4 и MAP §1.4 независимо от primary route.
Exact UI Project Instructions template хранится вне Project Source:
`operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt`.

## Repository root topology

Target repository layout: system `.github/` плюс project roots `docs/`,
`engine/`, `research/`, `archive/`. Current `src/`, `operations/`,
`scripts/`, `tests/`, `config/` — transitional CORE paths
до отдельной tested migration в `engine/`; это не разрешение создавать новые
произвольные root directories. Historical/retained legacy artifacts принадлежат
`archive/`. Отдельный `production/` source root retired: Dispatcher source консолидирован под `src/bybit_workbench/**`.
Active root files: `.gitattributes`, `.gitignore`, `.python-version`, `README.md`, `AGENTS.md`, `pyproject.toml`, `uv.lock`, `bybit_workbench.spec`; другие project root files не допускаются. Legacy root files сохранены в `archive/legacy_root_files_pre_2026-09-15/`. Exact owner: `DEVELOPMENT_RELEASE §50.0`; current migration state:
`CURRENT_PROJECT_MAP §19.1`.

## Source of truth

```text
AUTHORITATIVE: GitHub PH1119057/cripta:main
OPERATIONAL MIRROR: /srv/cripta/source_checkout
```

Installed runtime, PostgreSQL и Exchange truth проверяются отдельно.

Owner-controlled real execution smoke-test is an explicit operator diagnostic,
not Strategy behavior. Exact contract: `TRADING_CONTOUR §4.8`, architecture
boundary: `ARCH §7.1`. P90 R06 remains SOURCE_ONLY/NO-ORDER; financial
`EntryDecision/EntryExecutionRequest` owner is account-scoped Universal Entry,
future-only after the disarmed baseline (ARCH §60.5.3 / TC §4.19.2).

Current R1 Entry-time exchange protection contract: catastrophic SL `-10%` +
price-based TP at the causal opposite current L5-3 inner boundary; subsequent TP
replacement belongs to Universal Exit. Exact owner document:
`docs/TRADING_CONTOUR_RU.md` Protection and activation boundary.

PAPER/REAL is one Strategy/Entry/Exit lifecycle with mutually exclusive
execution environments, not two trading implementations. Current contract:
`ARCH §7.2`, `TRADING_CONTOUR §4.9`, `GLOSSARY §11`; real arm additionally
requires `PAPER_REAL_DECISION_PARITY=PASS`.

Dashboard presentation/read-model имеет отдельный verified release identity
`DASHBOARD_UI_COMMIT` и не требует остановки trading runtime. Static assets и
строго read-only projections/aggregations могут обновляться независимо; backend
read-model change перезапускает только Dashboard. Auth/control/mutation или
trading-decision changes в этот scope не входят. Exact rule:
`DEVELOPMENT_RELEASE §8.1`.



## Filesystem contours

Target physical separation is canonical:

```text
SOURCE   /srv/cripta/source_checkout
RUNTIME  /srv/cripta/runtime
RESEARCH /data/cripta/research
ARCHIVE  /data/cripta/script_archive
```

Research writes live on the data disk. Runtime must not import/execute directly
from research. Exact contract: `DEVELOPMENT_RELEASE §42`,
`RESEARCH_COMPUTE §17`; current migration state: `CURRENT_PROJECT_MAP §1.5`.


Для OpenAI/SentinelX/Unix refusals обязательно: `docs/DEVELOPMENT_RELEASE_RULES_RU.md §19.6`; исследовательский checkpoint: `docs/RESEARCH_COMPUTE_RULES_RU.md`; owner communication: `docs/CHATGPT_INTERACTION_RULES_RU.md §11.1`. Не принимать upstream tool-security отказ за Unix EACCES и не повторять заблокированные вызовы циклом. Повторный denial прекращает exact tool path, но не независимые безопасные этапы; machine tokens и human/attestor receipt — DEV §19.6.3. SentinelX управляет host operations, но не является обязательным редактором source: обычный local worktree/GitHub changeset продолжается без маскировки rejected payload.

Для серверной диагностики сначала применять `docs/DEVELOPMENT_RELEASE_RULES_RU.md §19.5`: отдельно SentinelX allowlist (точный префикс: `git` ≠ `sudo -u cripta git`), Unix/DB effective actor и проектное разрешение на операцию. Проверенные read-only маршруты/actor snapshot — `docs/CURRENT_PROJECT_MAP_RU.md §1.4`. Отказ `command_not_allowed` не является Unix `EACCES`; «полный доступ» UI не доказывает разрешения конкретного вызова. Явное owner «повтори» → §19.6.1 (одна допустимая ручная попытка, не обход policy).

## Root bootstrap invariant

`README.md` и `AGENTS.md` — единственные текущие Markdown-entrypoints в
корне repository. Они не являются отдельным каноном.

Если меняются состав current docs, их пути, mandatory pre-read или routed
reading, этот README и `AGENTS.md` обязаны обновляться в том же changeset, что
и `docs/DOCUMENTATION_INDEX_RU.md`.

Постоянные правила ведения документации (нумерация/ссылки, dated MAP
checkpoints, release/runtime identity, mirrored canonical lists, current server
operational profile и open architecture decisions) находятся в
`docs/DOCUMENTATION_INDEX_RU.md §17`.

Для server-side work текущие non-secret actors/write-roots/prohibitions
зафиксированы в `docs/CURRENT_PROJECT_MAP_RU.md §1.4`; постоянный permission
contract — в `docs/DEVELOPMENT_RELEASE_RULES_RU.md §5.1 и §19.1–19.4`.
## Architecture capability guardrail

При architecture-sensitive change запрещено молча удалять существующую
capability вместе с неправильным owner. Если replacement owner/contract/
implementation не доказаны, действует ARCHITECTURE_CAPABILITY_GAP=YES +
HARD_STOP=YES. Exact contract: META §15, WORK §4.3, ARCH §13.

## Production PostgreSQL retention invariant

Production PostgreSQL хранит только минимальный объём, доказанно нужный
текущим non-retired Strategy/Version/Activation и их текущим
safety/financial/recovery obligations. Любое более долгое, глубокое или
широкое хранение требует отдельного owner decision с exact scope,
horizon/cutoff, storage budget и purge/compaction rule. Канон: ARCH §61;
маршрут: INDEX §80.

Owner-approved Exchange-current reconciliation contract (2026-11-17, Issue #511): a complete signed Bybit Private account snapshot owns **currently open exposure**; PostgreSQL retains Strategy ID attribution and immutable execution history. Manual positions never auto-adopt Strategy ownership; unresolved sent-unknown operations remain fail-closed. Route: ARCH §59.1 / TRADING_CONTOUR §4.17.1 / INDEX §17.1.6. Canon approval is not deployed recovery.

## Routine restart recovery

The canonical recovery requirements are defined in ARCH, TRADING_CONTOUR, GLOSSARY, DEVELOPMENT_RELEASE and DOCUMENTATION_INDEX. Exchange snapshots are authoritative for current positions, while durable local history must be preserved. A canonical decision is not deployed implementation.
## Разделение параллельной разработки

Один GitHub authority `PH1119057/cripta:main`; независимые scoped workstreams:
`research/*` (эксперименты), `docs/*` (канон и документация),
`core/*` (shared/application code), `maintenance/*` (isolated non-trading
operational utilities). `cross/*` допускается только с явным owner approval.
GitHub PR scope checker проверяет изменённые пути, а защита `main` должна
делать его required check. Полный контракт — `DEVELOPMENT_RELEASE §50`,
для исследований дополнительно `RESEARCH_COMPUTE §24`. Изолированная
ветка не равна publication, deployment или торговому LIVE.

Открытая ветка/PR другого scope не означает, что `main` занят. Независимые
workstreams выполняются параллельно; продвижение `main` требует обновить базу,
разрешить только фактические конфликты и повторить affected checks. Ждать
чужую задачу нужно только при реальном пересечении файлов/контрактов или общем
production deploy lock.

MAINTENANCE — task branch, не постоянная ветка. Target paths и staged
enablement определены DEV §50.1. Source merge не равен установке или запуску
cleanup; scope enforcement и generic maintenance rail пока NOT IMPLEMENTED и
требуют следующего CORE changeset.

## Новый чат и незавершённая задача

Перед созданием новой ветки по прежней задаче исполнитель проверяет
связанные Issue/PR, существующие ветки, серверные dirty worktrees и jobs.
При точном безопасном совпадении продолжает старую работу; при неоднозначности
останавливает mutation и запрашивает решение владельца. Источник правил:
`docs/DEVELOPMENT_RELEASE_RULES_RU.md §50.4`.
## Single-task causal repair

Для CORE mutation действует DEVELOPMENT_RELEASE §52.8–52.11: одна активная
задача до stable/closed checkpoint; до mutation фиксируется causal chain
EVENT -> OWNER -> INPUT/IPC/TABLE -> LOCK/GATE -> MUTATION -> EVIDENCE ->
NEXT OWNER. Попутные findings только в Fix list / tech debt, без кода/PR/
restart/deploy. Следующая независимая mutation начинается только после exact
deploy, runtime behavior/stability и закрытия текущей задачи.
Это mutex одной CORE repair-chain одного исполнителя, а не всего repository:
он не блокирует отдельные DOCS/RESEARCH/MAINTENANCE и непересекающиеся workstreams других
task owners/executors.

## Git cleanup: CHECKED HERE 2026-10-22

147 исторических GitHub refs удалены и проверены; старые серверные worktrees сохранены и **не блокируют** новые Research/Core/Docs задачи. Новая работа по-прежнему требует task discovery DEVELOPMENT_RELEASE §50.4. Датированный статус: [MAP §38](docs/CURRENT_PROJECT_MAP_RU.md), [INDEX §52](docs/DOCUMENTATION_INDEX_RU.md), [Issue #153](https://github.com/PH1119057/cripta/issues/153). Это не утверждение о текущем runtime.

## Project Instructions: длительные jobs и новый чат
Актуальный [bootstrap](operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt) включает §13 (статус job и проверка доставки) и §14 (DEV §50.4, продолжение задач). Канон и правило UI-синхронизации: INDEX §17.10–17.10.1. Владелец вставляет exact template вручную; GitHub не подтверждает состояние UI-копии.

## Owner-approved 30d indicators — 2026-10-26
Точный research-only контракт №10/13/16/23/24/25 принадлежит `docs/RESEARCH_COMPUTE_RULES_RU.md §21.8`; навигация — `docs/DOCUMENTATION_INDEX_RU.md §57`. Только описательное историческое исследование, не LIVE и не автоматический RESEARCH-READY.

## REAL readiness preparation — OWNER DECISION 2026-11-02
Обычная остановленная служба будущего REAL-контура должна восстанавливаться через generic bounded preparation, а не ручное администрирование владельцем. `REAL Readiness Coordinator` и узкий `Service Start Broker` не заменяют OWNER ARM и не получают торговые права. Канон: ARCH §52, DEVELOPMENT_RELEASE §51, GLOSSARY §40; status: MAP / Issue #343.

## R11 BTC/ETH observational source decision — 2026-11-14

Для MAYAK разрешены BTCUSDT/ETHUSDT только как reference-аналитика внутри единого Native MarketSource/MarketPublication; пять P90 trading symbols, LIVE и старые MAYAK WS до parity не меняются. Канон: ARCH §60.5.1.1, OBS §7.10.5.8, DEV §59.6, INDEX §82 / Issue #470.

R11 causal replay — OWNER DECISION 2026-11-15: provider-time monotonicity
проверяется внутри exact physical stream; независимые streams сливаются
детерминированно по durable receiver order, а MarketPublication/snapshot clock
остаётся глобально монотонным. Same-stream regression fail-closed; arbitrary
holdback запрещён. Canon: OBS §4.12, INDEX §84 / Issue #470.


## P90 development-delegated OWNER ARM — OWNER DECISION 2026-11-16
Только для текущего exact P90 REAL v3 stabilization scope ChatGPT может
использовать reviewed static SentinelX/systemd ARM/DISARM rail вместо повторного
browser click; это не generic LIVE permission. Exact scope/expiry: TC §4.15.1;
auth/architecture: ARCH §54.4; actor/release + private→observer startup barrier: DEV §51.4.1; INDEX §86.
