# CRIPTA — активный комплект документации

**Версия:** 3.89
**Дата:** 2026-12-18
**Статус:** канонический индекс документации

**OWNER DECISION 2026-12-18 — new target interaction route (SM-01–SM-07):** ARCH §62 owns the five-component PostgreSQL-only physical architecture; TC owns trading policies/immutable plan and financial gates; OBS owns market integrity, not mandatory legacy processes; GLOSSARY defines target terms; DEV owns release/transition/actor gates; MAP separates actual from target. Existing topology-specific clauses apply to installed legacy runtime/rollback until actual cutover; no old direct IPC/status-file dependency in target. No change to 11-file Project Source set, root paths, base pre-read or existing route matrix.

# 1. Цель

В проекте существует один небольшой активный комплект документов.
Физическое наличие старого файла в repository/history не даёт ему authority.

Вся текущая содержательная документация проекта хранится только в `docs/`.
Корневые `README.md` и `AGENTS.md` являются техническими entrypoints/bootstrap,
а не самостоятельным каноном. Расположение файла не задаёт authority: роли и
приоритет определяет только этот INDEX.

# 2. Роли и приоритет

```text
META — docs/CHATGPT_INTERACTION_RULES_RU*.md

LEVEL 0 — confirmed current owner decision.

LEVEL 1 — docs/CRIPTA_ASSISTANT_WORK_RULES_RU_*.md
          docs/CRIPTA_ARCHITECTURE_RULES_RU_*.md
          docs/CRIPTA_GLOSSARY_RU*.md

LEVEL 2 — docs/TRADING_CONTOUR_RU*.md
          docs/OBSERVATION_ANALYTICS_RU*.md

ROUTED PROCESS CANON —
          docs/DEVELOPMENT_RELEASE_RULES_RU*.md
          docs/RESEARCH_COMPUTE_RULES_RU*.md

TECHNICAL SECURITY BASELINE — docs/SECURITY.md
          применяется ко всей работе, но не задаёт trading policy.

LEVEL 3 — docs/CURRENT_PROJECT_MAP_RU*.md

LEVEL H — Git history, archive, patch payload docs,
          old research/evidence/runbook/handoff/Pxx/EO/SE/PASS.
```

Все 11 current docs входят в ChatGPT Project Source. Это не означает, что все
11 читаются перед каждым ответом: SECURITY входит в base pre-read, а routed
documents читаются только по соответствующему task route.

If owner decision conflicts with canon:

```text
CANON_CONFLICT=YES
HARD_STOP=YES
CANON_UPDATE_REQUIRED=YES
OWNER_DECISION_REQUIRED=YES
```

# 3. 11 файлов ChatGPT Project Source

Все current документы из `docs/` должны быть доступны в Project Source:

1. `docs/CHATGPT_INTERACTION_RULES_RU*.md`
2. `docs/CRIPTA_ASSISTANT_WORK_RULES_RU_*.md`
3. `docs/CRIPTA_ARCHITECTURE_RULES_RU_*.md`
4. `docs/DOCUMENTATION_INDEX_RU*.md`
5. `docs/CRIPTA_GLOSSARY_RU*.md`
6. `docs/CURRENT_PROJECT_MAP_RU*.md`
7. `docs/SECURITY.md`
8. `docs/TRADING_CONTOUR_RU*.md`
9. `docs/OBSERVATION_ANALYTICS_RU*.md`
10. `docs/DEVELOPMENT_RELEASE_RULES_RU*.md`
11. `docs/RESEARCH_COMPUTE_RULES_RU*.md`

Project Source availability и mandatory reading — разные понятия.
Используется семейство имени, а не номер версии/UI suffix.
`CHATGPT_INTERACTION_RULES_RU*.md` читается первым.

OWNER CHECKED HERE 2026-09-28: ChatGPT Project Source hard limit = 12 files.
Current bundle = 11 files. Нельзя дробить current canonical document так, чтобы
bundle превысил limit. Добавление 12-го current file требует owner decision;
перед любым потенциальным 13-м file сначала консолидировать existing docs и
обновить этот INDEX.

# 4. Корневые entrypoints

`README.md` и `AGENTS.md` — единственные текущие Markdown-документы, которые
остаются в корне repository.

- `README.md` — короткий человекочитаемый вход в проект и ссылки на current docs;
- `AGENTS.md` — GitHub-only bootstrap для Codex/разработчика/робота.

Они не создают самостоятельный архитектурный или торговый контракт. Если
меняются состав current docs, их пути, mandatory pre-read или routed reading,
`README.md` и `AGENTS.md` обязаны быть обновлены в том же changeset, что и
этот INDEX. Устаревшая ссылка в root bootstrap является documentation defect.

# 5. Mandatory pre-read and routed pre-read

Квитанция фактического чтения `CANON_READ_RECEIPT` и запрет подменять
`DEPLOYED` доказательством реального поведения — META §17.6, WORK §13.
Это контроль исполнения существующего маршрута, не 12-й файл Project Source.

Base new-chat reading contract — OWNER DIRECTION 2026-11-14:
- FULL: META (docs/CHATGPT_INTERACTION_RULES_RU*.md), WORK (docs/CRIPTA_ASSISTANT_WORK_RULES_RU_*.md), SECURITY (docs/SECURITY.md).
- INDEX §1–9 mandatory to choose the exact current owner / task route; INDEX §17 additionally before any documentation change.
- ROUTED TARGET: ARCH (ownership/architecture), GLOSSARY (exact terms/tokens), MAP (actual current actor/path/release/status), TC / OBS (Core subject), DEV (Git/PostgreSQL/server mutation/deploy), RESEARCH_COMPUTE (Research). Read all affected routes for cross-contour work, but do not reread unchanged full documents on every reply.
- Every substantive turn: check GitHub main SHA; reread modified relevant docs if SHA moved, reuse already-checked sections for unchanged SHA/task. Before refusal / rights objection: **select operation owner first (DEV §13.1)**, then META §17.3 + DEV §19.5–19.6 + MAP §1.4 and live tool/actor/DB/authorization evidence. Test fixture grants, canonical SQL grants, production ACL and transaction-concurrency behavior remain separate facts.
- Four process workstreams DOCS / CORE / RESEARCH / MAINTENANCE (DEV §50) are not the five product architecture layers (ARCH §1). MAINTENANCE is isolated operational utility source, not authorization to execute cleanup/DB/service mutation. SECURITY remains one global canon without copying full text.
- Single-task CORE repair is an executor/task-chain mutex, not a repository or
  `main` mutex. Independent DOCS/RESEARCH/MAINTENANCE and non-overlapping workstreams may
  proceed concurrently; remote `main` movement requires branch reconciliation,
  not waiting for an unrelated task (DEV §47, §50, §52.8–52.10).
- Project Source matching main: working current copy to read/apply, not a conflicting second canon. Memory/old chats retain owner decisions and task continuity, not live runtime/ACL evidence.
- Owner one-off internal workflow exception: META §4.1; follow execution by the one question whether permanent canon update is required. Actual security, LIVE and architecture gates stay in force.
- Long research jobs independent of SentinelX tool invocation: RESEARCH_COMPUTE §8.1 / DEV §19.5.1; approved durable server runner/job only.

Then route:
- Strategy / Entry / Exit / Execution -> docs/TRADING_CONTOUR_RU*.md
- MAYAK / Dispatcher / Monitoring / Lifecycle Supervisor / Position Supervisor /
  Analyst -> docs/OBSERVATION_ANALYTICS_RU*.md
- patch / Git / PostgreSQL / packaging / release / deploy / rollback ->
  docs/DEVELOPMENT_RELEASE_RULES_RU*.md
- research / replay / OOS / holdout / large data / long compute / data forensic ->
  docs/RESEARCH_COMPUTE_RULES_RU*.md
- operational maintenance utility / retention / compaction / backup verification /
  disk-WAL-log-cache housekeeping -> docs/DEVELOPMENT_RELEASE_RULES_RU*.md;
  additionally ARCH/OBS/TC when the utility touches their owned data/contracts;
- любой server-side script/service/job, который пишет на filesystem или меняет
  effective actor -> дополнительно docs/DEVELOPMENT_RELEASE_RULES_RU*.md
  (§5.1 и §19.1–19.4) + current server profile из
  docs/CURRENT_PROJECT_MAP_RU*.md §1.4, независимо от primary route.

Cross-route task -> read all relevant routed docs.

# 6. Историческая изоляция

В активном каталоге `docs/` находится только текущая содержательная документация и technical baseline; historical docs туда не возвращаются.

Исторические материалы могут физически сохраняться в `archive/**`, Git
history и внутри старых неизменяемых patch/research artifacts.

По умолчанию исполнитель не читает и не использует:
- `archive/**`;
- `patch_backups/**`;
- `*/payload/docs/**`;
- старые Pxx / EO / SE / PASS / handoff / runbook.

Открывать их можно только по явной исторической задаче.

# 7. Исследования и evidence

Исследование любой давности остаётся evidence.

```text
RESEARCH RESULT
-> OWNER DECISION
-> CANON / STRATEGY UPDATE
-> TEST / SHADOW
-> LIVE EQUIVALENCE
-> MICRO_LIVE
-> LIVE
```

# 8. Project Instructions

Project Instructions должны быть тонким bootstrap и ссылаться на семейства
имён с `*`, а не дублировать полный содержательный канон.

Они обязаны найти source of truth, загрузить правильный pre-read, применить
Hard Stop, не использовать память/history как канон и различать статусы.

# 9. Обновление Project Source

1. обновляется GitHub `main`;
2. существующим механизмом синхронизируется `/srv/cripta/source_checkout`;
   локальное зеркало владельца также получает GitHub `main` своим штатным sync-механизмом;
3. формируется набор всех 11 current Project Source файлов из `docs/`;
4. root `README.md` и `AGENTS.md` сверяются с current paths/pre-read/routing;
5. проверить exact Git blob SHA каждого из 11 файлов (при необходимости
   нормализовать CRLF → LF) относительно одного verified main commit;
   совпадение только Версия/Дата не является proof;
6. владелец полностью заменяет старые Project Source;
7. дополнительные материалы не получают authority автоматически.

Все current routed docs находятся в Project Source, но читаются только по
соответствующему route. Наличие в Project Source не расширяет их authority и
не делает их частью mandatory every-chat pre-read.

# 10. Strategy settings revision registry — 2026-09-19

Current owners: ARCH, WORK, GLOSSARY and TRADING_CONTOUR.

# 11. Lifecycle / one-way / release revision registry — 2026-09-19

Current owners: ARCH, GLOSSARY, TRADING_CONTOUR and DEVELOPMENT_RELEASE.

# 12. Slot admission / runtime evidence revision registry — 2026-09-19

Current owners: ARCH, GLOSSARY, TRADING_CONTOUR and DEVELOPMENT_RELEASE.

# 13. Implementation / runtime sync registry — 2026-09-21

Current status owner: CURRENT_PROJECT_MAP; current trading gates belong to
TRADING_CONTOUR.

# 14. Geometry / sync / SentinelX revision registry — 2026-09-25

Current owners: ARCH, TRADING_CONTOUR, RESEARCH_COMPUTE and DEVELOPMENT_RELEASE.

# 15. Documentation topology / bootstrap revision registry — 2026-09-26

Current contract: INDEX §§1–9 and §17.

# 16. Documentation consistency revision registry — 2026-09-28..2026-10-19

R1 Entry/Exit geometry separation is owned by TRADING_CONTOUR §1.10 and
GLOSSARY §7. Detailed dated checkpoints remain in Git history.

Registry entries do not prove implementation, deployment, runtime behavior or
LIVE authorization.

# 17. Documentation maintenance invariant — 2026-09-28

Это постоянное правило для всех следующих документационных ревизий.

## 17.1 Topology / bootstrap

- current substantive docs живут только в `docs/`;
- canonical repository root target задаёт DEVELOPMENT_RELEASE §50.0:
  system `.github/` + project roots `docs/`, `engine/`, `research/`, `archive/`;
  current `src/operations/scripts/tests/config` являются transitional CORE
  layout до отдельной tested migration, а не дополнительной постоянной topology;

- root Markdown entrypoints — только `README.md` и `AGENTS.md`;
- все 11 current docs доступны в Project Source;
- ChatGPT Project Source hard limit = 12 files; current bundle = 11;
- current docs не дробятся ради удобства, если это расходует/превышает UI capacity;
- base pre-read и routed reading определяются только этим INDEX;
- изменение active document set, пути, base pre-read или routing в том же
  changeset обновляет INDEX + README + AGENTS + Project Instructions/bootstrap,
  если их фактический текст затронут.

## 17.1.1 Canonical tool-failure routing (2026-10-18)

Current ownership is defined once in §17.17. Historical retry/security-denial
decisions below remain valid, but do not duplicate the current
operation/actor/capability matrix or owner-facing receipt.

**Уточнение OWNER DECISION 2026-10-24:** `DEVELOPMENT_RELEASE §19.5–19.6.1` владеет точной проверкой SentinelX command-prefix allowlist и отдельной однократной попыткой после явного распоряжения владельца при сохранении platform/tool gates. Датированное evidence агента — `CURRENT_PROJECT_MAP §1.4`; owner-facing формулировки — `CHATGPT_INTERACTION_RULES §11.1`. `git` и `sudo -u cripta git` — разные разрешения; success GitHub connector не устраняет локальный Git actor gate. Правка в действующем `docs/owner-directed-tool-retry-20261024` / PR #186 не изменяет source paths, active Source set, mandatory pre-read или trade/runtime/LIVE. README, AGENTS и derived Project Instructions синхронизируются в том же documentation changeset; фактическая ChatGPT UI-копия должна быть отдельно обновлена владельцем.

**Уточнение OWNER DECISION 2026-12-02:** `DEVELOPMENT_RELEASE §19.6.3`
вводит machine-readable failure tokens, operation-scoped meaning повторного
OpenAI security denial и проверяемое human/attestor evidence. Denial exact tool
path не является общим запретом продолжать независимые read-only/code/test
этапы. Actor/tool/transport/payload нельзя менять ради обхода. META §11.1,
README, AGENTS и derived Project Instructions синхронизированы; active set,
routing, permissions, architecture, Strategy, LIVE и Project Source size не
изменяются.

## 17.1.2 Controlled offline R10 transition — OWNER DECISION 2026-10-27

Release owner remains `DEVELOPMENT_RELEASE §48.2–48.2.1`; account
ownership/provenance remains `CRIPTA_ARCHITECTURE_RULES §49.2–49.7`.
The one-time staged cutover retires legacy one-account physical constraints
while preserving old R1 history and keeping REAL disarmed. It is not a
historical data rekey, permission to discard private records, automatic
Strategy fan-out completion or release without backup/restore. The eight
ordinary §48.2 gates remain required before REAL on the exact loaded release.
This decision changes no active document set, paths, pre-read routing,
Project Source size or Project Instructions bootstrap.

## 17.1.3 Reversible R1 service disable and multi-account supervision gaps — 2026-10-27

- Source of R1 legacy runtime disable/retention decision: `TRADING_CONTOUR §1.10`.
- Canonical capability/ownership requirements and missing per-account
  Lifecycle, Safety and Position Supervisor implementation:
  `CRIPTA_ARCHITECTURE_RULES §9.1.1–§9.2.1`; legacy observer must not be
  disabled until equivalent consumer/restart/audit parity is proven.
- Execution/deploy/tool-actor gates: `DEVELOPMENT_RELEASE §8, §19, §50`.
- Execution checkpoint and explicit BEFORE/AFTER matrix: GitHub Issue #235.
- No changes to the current 11-file Project Source set, bootstrap/pre-read
  routing, document paths or Project Instructions.

## 17.1.4 P90 portal-only MICRO_LIVE waiver — OWNER DECISION 2026-10-30

- Canonical owner: `TRADING_CONTOUR §4.7`.
- Exact evidence token and meaning: `CRIPTA_GLOSSARY`
  `OWNER_WAIVED_FOR_P90_PORTAL_MICRO_LIVE`.
- Current implementation/readiness mirror: `CURRENT_PROJECT_MAP`.
- Scope is only exact current P90 REAL v3 two-Strategy/five-symbol MICRO_LIVE
  at 10 USDT Entry, isolated 1x, MAIN cap 20 / SUB cap 30.
- External `OWNER_WEBHOOK` is deferred by explicit owner decision while the
  owner operates through authenticated Dashboard; the waiver is valid only
  with Dashboard active and no current scoped ENTRY_BLOCKER under
  TRADING_CONTOUR §4.13 (2026-11-04 clarification). Historical fault/delivery
  backlog is not an independent admission gate; durable delivery remains required.
- The status is not `PASS`, does not disable durable faults/delivery records,
  and does not transfer to another Strategy/version/cohort or wider risk scope.
- This change does not modify the active 11-file Project Source set, paths,
  mandatory pre-read, routing, README/AGENTS entrypoints or Project Instructions.

## 17.1.5 Deterministic full-contour REAL diagnostic v2 — OWNER DECISION 2026-11-01

- Canonical trading contract: `TRADING_CONTOUR §4.8.2`.
- Cross-layer ownership boundary: `CRIPTA_ARCHITECTURE_RULES §7.1`.
- Exact trigger terms: `CRIPTA_GLOSSARY`
  `OWNER_FULL_CONTOUR_TRIGGER` / `OWNER_FULL_CONTOUR_EXIT_TRIGGER`.
- Current implementation/deploy evidence mirror: `CURRENT_PROJECT_MAP`.
- Issue #308 is the durable implementation checkpoint.
- V2 is a deterministic real end-to-end diagnostic: it injects only the first
  Entry fact and, after confirmed OPEN + initial protection, one diagnostic
  ExitObservation. Universal Entry/Execution/Universal Exit retain their normal
  owners; direct control-plane StrategySignal/EntryDecision/ExitDecision/close
  shortcuts remain forbidden.
- The active 11-file Project Source set, document paths, mandatory pre-read,
  routed reading, README/AGENTS entrypoints and Project Instructions bootstrap
  are unchanged by this revision.

## 17.1.6 Current Bybit inventory / manual trading / pre-send recovery — OWNER DECISION 2026-11-17 (#511)

Routing: ARCH §59.1 owns Exchange-current inventory, Strategy attribution and capability conservation; TRADING_CONTOUR §4.17.1 owns manual Bybit open/close and pre-send versus sent-unknown recovery semantics; DEV §13/§19/§50 owns SQL migration, protected release and runtime safety. Issue #511 is the existing durable task tracker. Current `main` documentation adopts the owner decision only after merge; code, DB recovery, account latch clearing, LIVE/ARM and exchange actions are separate gated work, not implied by docs.

No new active Source, path, mandatory reading route, actor, DB grant or architecture layer; existing README/AGENTS/bootstrap references remain thin pointers. Preserve old historical records and audit; no fake current `OPEN` from stale DB.


## 17.1.7 P90 full source→consumer chain and candidate pre-release tests — OWNER DECISION 2026-11-19 (#865)

- Канонический owner **полной причинной карты** A–U, producer/writer,
  consumer, IPC/DB, lock/gate, Exchange proof и release-test stages:
  `docs/DEVELOPMENT_RELEASE_RULES_RU.md §59.7`. Не дублировать всю
  таблицу отдельно в ARCH/TC/Issue; после изменения producer/consumer
  обновить эту матрицу и её тесты в одном change-set.
- Текущий риск/защита/TRAIL035 — TC §7.6.5, account-specific LIVE ARM — TC
  §4.15.1/§4.15.2, bounded MAIN/SUB 10 USDT diagnostics — TC §4.8.2–4.8.4,
  architecture/diagnostic identity — ARCH §7.1/§60; source authority —
  OBS §7.10. Вмешательство в P90 Entry/Exit economics нельзя скрывать
  как изменение тестовой инфраструктуры.
- Исполняемые исходники preflight:
  `operations/infrastructure/p90_causal_release_preflight.py`,
  `operations/infrastructure/p90_causal_pg16_testenv.py`,
  `operations/infrastructure/p90_causal_candidate_archive_865.py`
  (Data-SSD exact Git/archive/hashed runtime-deps rehearsal; NOT deployment),
  `operations/infrastructure/p90_causal_fullschema_865.py`
  (isolated reproduction of the actual lifecycle CI 66-migration suite,
  OPTIONAL until host evidence is confirmed; DEV §59.7.6),
  `tests/test_p90_causal_release_preflight_865.py`,
  `tests/test_p90_causal_pg16_865.py`; штатный запуск на verified
  candidate runtime из `install_verified_release.sh` **до** остановки
  служб/production DB migration. C0/C1 изолированы, C2 = собственный
  PostgreSQL16, transaction/lock/source и **синтетический** AF_UNIX
  private peer, C3 = отдельно подтверждённый настоящий Bybit.
  CHECKED HERE 2026-11-19: серверный C2 stage checkout SHA `072d1742...`
  12/12 PASS, manifest `20261119T170230Z_175b508fca.json`; это НЕ
  installed/live runtime, НЕ подписанный Bybit GET и НЕ проверка каждого
  A–U перехода. Не выдавать mock/CI PASS за Exchange TRAIL035.
- Реальные тесты по указанию владельца — существующие Bybit MAIN/SUB,
  10 USDT/позиция, isolated 1x, только актуальные пять связанного
  P90 scope; это не означает ни запуск ордера без authenticated
  diagnostic/ARM, ни расширение на будущие реальные аккаунты.
- Текущий #865 является одной CORE causal repair task. Документированный
  map, подготовленный runner, прошедший CI, установленный server test
  rail, реальный candidate run и LIVE proof — **разные** статусы.
  README/AGENTS продолжают маршрутизировать через этот INDEX, набор
  11 Project Source файлов не меняется.

## 17.1.8 Lean owner-operated repair/release — OWNER DECISION 2026-12-03

Canonical process owner: `DEVELOPMENT_RELEASE §19.6.3` и `§50.7`.
META §11.1/§17.4 владеет owner-facing коммуникацией, WORK §13 — кратким
обязательным принципом, bootstrap/README/AGENTS — только указателями.

Решение устанавливает один cohesive PR на причинную задачу, один постоянный
generic component release rail, reuse неизменившегося evidence,
platform-relevant CI и operation-scoped смысл security denial. Оно запрещает
размножать incident-specific controllers и промежуточные status-only циклы,
но не ослабляет Exchange/financial/identity/backup/rollback/ARM safety.
Обычная local/GitHub source development не зависит от SentinelX host-write
surface и не является обходом exact denied operation.

Current source содержит component release mechanisms и tests, но active INDEX
не выводит из этого deployment/runtime proof. Stage-separated status:
`SOURCE_PRESENT`; GitHub enforcement, production install, loaded identity и
terminal runtime acceptance — `NOT_CHECKED_HERE`. Точный status vocabulary и
acceptance boundary принадлежат `DEVELOPMENT_RELEASE §50.7`.

## 17.1.9 Linux-only default CI — OWNER DECISION 2026-12-03

Canonical owner: `DEVELOPMENT_RELEASE §50.7`. Default GitHub
`push`/`pull_request` CI использует Ubuntu/Linux и production Python 3.12.
Windows runner/matrix/full pytest удаляются из `quality`, lifecycle protection
и R07 workflows и не являются merge/release requirement. Windows desktop
packaging остаётся отдельной ручной проверкой только при изменении Windows
product surface. Ruleset `protect-main-workstreams` требует check `scope`;
Release Controller требует успешный итог Linux workflow `quality`, а не
исторические Windows job names.

Изменение касается CI/process contract. Оно не меняет trading runtime,
Strategy, Exchange, PostgreSQL, production services, active Project Source set
или финансовые gates.


## 17.1.10 Component release acceptance without false trading coupling — OWNER DECISION 2026-12-05 (#849 / #865)

Canonical owner: DEVELOPMENT_RELEASE §50.7.1, with existing §§44–46,
50.5–50.7, 52 and 59.7; ARCH §50.1/§50.1.1 owns component/contract direction.
Separate installation, component behavior and trading readiness; use exact
scoped dependency proof, typed failure disposition, reusable evidence,
bounded observation and durable resume in the one permanent release rail.
Finish the current Private Runtime acceptance, then repair the controller
before installing the prepared Observer. Preserve financial/Exchange
safety, existing-position Exit, exact owner boundaries and mandatory tests.
No new timeout values, shorter stability gate, ARM or production changes
are authorized by this documentation alone. No new active Source, path,
routing, role or bootstrap text; 11 documents remain. Implementation and
runtime status are independent of this owner decision.

## 17.1.11 Безусловная независимость технических операций от торгового инвентаря — OWNER CLARIFICATION 2026-12-05 (#849 / #865)

Canonical owner: DEVELOPMENT_RELEASE §44.1, уточняет §§44–46, 50.6,
50.7.1; WORK §13 содержит обязательную ссылку для исполнителя.
Не ждать FLAT, отсутствия ордеров/команд, одинакового inventory snapshot
или C3 ради technical release/restart/backup/rollback. Начальная
биржевая SL/TP и последующее сопровождение — TC §7.6.3 и действующий
ExitPlan; Exchange-authoritative recovery — ARCH §§46–47, DEV §45.
Доказательство технической установки, runtime behavior и финансовой
готовности разделены. Реальный OPEN не требуется для регрессионного
теста. Не ослаблять actual financial mutation/ARM gates, identity,
backup, rollback и scoped component behavior. Это уточнение не вводит
новых торговых чисел, допусков, процессов, Source или ролей.
Implementation remains separately verified through existing CORE #849/#865.

## 17.1.12 Component-local rollback checkpoint — OWNER DECISION 2026-12-05 (#849)

Canonical owner: DEVELOPMENT_RELEASE §14.1.2; §§14.1, 14.2, 50.6, 50.7.1
retain independent component rollback and system disaster recovery.
Ordinary independent releases back up only the actual mutation scope;
no fresh full-system dump or repeated full-archive hashing as release gate.
Prior protected immutable artifacts are reused by exact verified reference.
Release-owned DB changes require adequate scoped recovery evidence; no
rewind of current trading/market rows during code rollback. Existing system
backup schedule and retention, security, role, financial and architecture
contracts remain unchanged. No new active Source, path, routing or bootstrap.
Implementation remains separately verified in the single active CORE #849 task.

## 17.2 Нумерация и ссылки

Перед renumber section обязателен search по current tree на все ссылки на
старые номера. Renumber разрешён только если все найденные references либо
обновляются атомарно, либо доказано, что они исторические/non-authoritative.

После changeset:
- top-level numbering каждого routed document непрерывна;
- каждый numeric section ID уникален внутри своего документа;
- internal/cross-doc references разрешаются ровно в один существующий section;
- governance test фиксирует это там, где проверка детерминирована.

## 17.3 Один owner для повторяемых списков

Для token sets, lifecycle chain, LIVE-arm gate list и других duplicated mirrors
обязательно указан canonical owner document. Остальные документы либо
ссылаются на owner, либо зеркалят список только при наличии exact consistency
test. Нельзя независимо редактировать две «канонические» копии. README, AGENTS и
Project Instructions содержат указатели на owner, а не исторические торговые
параметры или изменяемые operational status/counts. Датированные evidence и
текущая policy не смешиваются.

## 17.4 MAP time semantics

Любой section/table, названный `current`, `текущий`, `runtime checkpoint`
или `readiness`, обязан иметь явную дату `CHECKED HERE`.

Старый runtime evidence не удаляется только ради свежести, но помечается
`historical checkpoint <date>` и не смешивается с current state.

Если current state проверен частично, указываются exact проверенные dimensions,
а непроверенное остаётся `NOT CHECKED HERE`; старые значения не переносятся
молча как текущие.

## 17.5 Release/runtime identity

Каждый current production checkpoint, где обсуждается deploy/runtime, различает:

```text
REMOTE_HEAD
SOURCE_HEAD
INSTALLED_COMMIT
LOADED_COMMIT
OPERATIONAL_DELTA_COMMIT(S) [если есть]
```

Для operational delta обязательно указываются affected paths и evidence.
Decision/execution-affecting operational delta запрещает `SOURCE_LIVE_IDENTITY=PASS`
для real-arm, пока production state не сведён к одному exact verified release
composition. Independently verified/deployed presentation/read-model Dashboard
bundle с отдельной `DASHBOARD_UI_COMMIT` identity не является trading runtime
delta; его допустимость и отсутствие последующего undeployed Dashboard drift
классифицируются только по DEVELOPMENT_RELEASE §8.1 и §26.2.

Сам documentation commit неизбежно меняет `REMOTE_HEAD/SOURCE_HEAD` после
публикации. Поэтому exact SHA внутри MAP разрешён только как явно подписанный
`pre-publication snapshot` / dated CHECKED HERE evidence; его нельзя
представлять как самоссылочный SHA содержащего его commit. После публикации
current GitHub/source identity проверяется внешним runtime/Git evidence.

## 17.5.1 OWNER DECISION 2026-10-19 — documentary HEAD independence

R1 pre-arm игнорирует документальные изменения вне торгового runtime в пределах явно классифицированных путей. Authority и fail-closed граница путей — DEVELOPMENT_RELEASE §26.2; полные `REMOTE_HEAD`, `SOURCE_HEAD`, `INSTALLED_COMMIT`, `LOADED_COMMIT` продолжают отдельно фиксироваться. Это не разрешение source code drift в торговом контуре и не расширение LIVE-arm.

## 17.6 Open architecture decisions не закрываются редакционной правкой

Известная открытая ownership/architecture boundary (например physical owner
Geometry timeline) остаётся открытой, пока владелец отдельно не принял решение.
Documentation cleanup не имеет права молча превращать её в CANON.

## 17.7 Обязательный documentation gate

Перед публикацией документационной ревизии проверяются минимум:

```text
CURRENT_GITHUB_MAIN_VERIFIED
FOUR_WORKSTREAM_READING_AND_REFRESH_GATE
NO_UNVERIFIED_REFUSAL_GATE
PRE_OWNER_BLOCKER_GATE
ROOT_BOOTSTRAP_LINKS
PROJECT_SOURCE_SET
BASE_PRE_READ
ROUTING
SECTION_NUMBERING
CROSS_REFERENCES
CANONICAL_TOKEN/LIST CONSISTENCY
MAP_CURRENT_VS_HISTORICAL_LABELS
RELEASE/RUNTIME IDENTITY WORDING
OPEN_DECISIONS_NOT_SILENTLY_CLOSED
CAPABILITY_OWNERSHIP_CONSERVATION
CHATGPT_UI_CAPACITY
PROJECT_INSTRUCTIONS_LENGTH
PROJECT_SOURCE_FILE_COUNT
PROJECT_INSTRUCTIONS_TEMPLATE_SYNC
SERVER_SIDE_CROSS_ROUTE
FILESYSTEM_CONTOUR_SEPARATION
GOVERNANCE_TESTS
FULL_PYTEST when repository tests are affected/available
```

Содержательное изменение current документа требует обновить его Версия/Дата
в том же changeset. Версия/Дата — навигационные метаданные, не замена blob SHA.

Documentation-only commit не считается безопасным только потому, что он не
меняет Python/code: неверный routing, stale MAP или ошибочная identity
формулировка являются реальными project defects.

## 17.8 Current server operational profile

Если production host используется для разработки, research, deploy или runtime
forensic, MAP содержит датированный non-secret server execution profile:

```text
ACTORS / RESPONSIBILITIES
SOURCE CHECKOUT OWNERSHIP / GIT READ RULES
CURRENT WRITE ROOTS
SYSTEMD WRITE SEMANTICS
SERVER-SIDE PROHIBITED PATTERNS
```

Profile является operational snapshot, не новой архитектурой. Изменение actor,
write-root, source-sync semantics или обязательного permission path требует:

```text
CHECK CURRENT HOST
-> UPDATE IMPLEMENTATION/OS STATE IF APPROVED
-> VERIFY EFFECTIVE ACTOR
-> UPDATE MAP §1.4 IN SAME CHANGESET
-> GOVERNANCE TEST
```

Sensitive credentials, private keys, SSH aliases/paths и secret-store details в
MAP не публикуются.


### Operational access routing — 2026-10-15

При server access / DB forensic сначала применять `DEVELOPMENT_RELEASE §19.5` (SentinelX tool policy ≠ Unix effective actor ≠ project authorization). Датированные подтверждённые команды и текущие identities находятся в `CURRENT_PROJECT_MAP §1.4`. Read-only smoke не доказывает права на write, deploy или LIVE. Эта документационная синхронизация не меняет active document set, pre-read и Project Source bundle.

## 17.9 ChatGPT UI capacity limits

OWNER CHECKED HERE 2026-09-28:

```text
PROJECT_INSTRUCTIONS_MAX_CHARS = 8000
PROJECT_SOURCE_MAX_FILES       = 12
CURRENT_PROJECT_SOURCE_FILES   = 11
```

Эти значения являются current ChatGPT product/UI constraints, а не вечной
архитектурой. При изменении UI limits владелец повторно подтверждает факт, после
чего META/INDEX/bootstrap обновляются одним documentation changeset.

Правила:
- Project Instructions всегда должны помещаться в 8000 символов;
- Instructions остаются thin bootstrap и не дублируют большие canonical blocks;
- current Project Source bundle не превышает 12 files;
- split current document только ради размера/удобства запрещён, если он
  увеличивает bundle и расходует лимит;
- добавление 12-го current file требует отдельного OWNER DECISION;
- потенциальный 13-й current file = HARD STOP до консолидации existing docs;
- при необходимости расширить тему сначала добавить раздел в существующий
  owner-document либо объединить близкие contracts без потери authority/routing;
- после изменения состава Project Source обновляются INDEX + README + AGENTS +
  Project Instructions/bootstrap в одном documentation cycle.

## 17.10 Version-controlled Project Instructions template

Exact UI text поддерживается в:

`operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt`

Статус файла: derived UI bootstrap artifact, не canonical document, не
Project Source и не дополнительный authority. Он не расходует
`PROJECT_SOURCE_MAX_FILES`.

Правило изменения:

```text
UPDATE CANON / INDEX FIRST
-> UPDATE TEMPLATE IN SAME CHANGESET
-> GOVERNANCE TEST <= 8000 CHARS
-> OWNER PASTES EXACT TEMPLATE INTO CHATGPT UI
-> UI COPY = CHECKED HERE only after owner confirms/save succeeds
```

Template не имеет права вводить независимую архитектуру, routing, token или
runtime fact. Каждое его содержательное правило должно ссылаться на current
canon либо быть явно owner-checked UI/product constraint, уже записанным в
META/INDEX.

Автоматический repository test проверяет:
- template существует;
- LF и CRLF representations обе помещаются в 8000 characters;
- current Project Source count остаётся <= 12;
- обязательные pre-read/routing/server-side safety markers присутствуют.

Саму сохранённую UI-копию GitHub test проверить не может. Пока владелец не
подтвердил вставку exact template, состояние UI copy = `NOT CHECKED HERE`.



### 17.10.1 Project Instructions: long-job delivery and cross-chat continuity — 2026-10-22
Owner-provided UI instruction text is synchronized into the version-controlled bootstrap without adding an independent authority. Sections 13–14 refer to existing canonical contracts: DEVELOPMENT_RELEASE §19 / §50.4, RESEARCH_COMPUTE long-compute/checkpoint rules, CHATGPT_INTERACTION_RULES §11.1, CURRENT_PROJECT_MAP §38 and INDEX §52. A long-running job is not complete merely because a chat reply failed or was delivered; require actual job result and QC and separately verify notification delivery. Server completion push requires configured integration; one-shot ChatGPT follow-up can be used only when actually created. The verified template is the sole exact text for manual ChatGPT UI synchronization; GitHub tests cannot claim the UI copy is already updated. No trading, architecture, actor permission, runtime or Project Source change.

## 17.11 Filesystem contour separation

OWNER DECISION 2026-09-29:

```text
SOURCE_ROOT        = /srv/cripta/source_checkout
RUNTIME_CODE_ROOT  = /srv/cripta/runtime
RESEARCH_ROOT      = /data/cripta/research
ARCHIVE_ROOT       = /data/cripta/script_archive
```

Canonical ownership:
- terminology -> GLOSSARY §17;
- permanent release/migration boundary -> DEVELOPMENT_RELEASE §42;
- research storage/source-snapshot discipline -> RESEARCH_COMPUTE §17;
- current host/migration state -> CURRENT_PROJECT_MAP §1.5.

Изменение любого из этих roots или dependency direction требует одного
documentation cycle минимум для INDEX + MAP + соответствующего routed contract
+ governance tests. Если изменение затрагивает bootstrap-visible path/rule,
README + AGENTS + Project Instructions template обновляются в том же cycle.

Target rule не делает migration `IMPLEMENTED`: MAP обязан отдельно показывать
legacy/current paths до завершённого deploy/runtime verification.
## 17.12 Single-task causal repair discipline — OWNER DECISION 2026-11-17 (#829)

Canonical owner: DEVELOPMENT_RELEASE §52.8–52.11. Для CORE mutation
обязательны одна active task, causal chain до mutation, Fix list / tech debt
вместо попутных repairs, и serialized completion через exact deploy,
runtime-behavior verification и stability gate до следующей независимой
mutation-задачи. Audit обязан отделять proven от not-proven paths; owner-facing
long-task checkpoints сохраняют доказательства и конечный status; краткий
owner-facing формат и частота — META §17.7 (уточнение 2026-12-11).

Это serialization одной CORE repair-chain конкретного executor/task owner, а
не repository-wide lock. Открытая CORE-ветка, PR или незавершённый runtime gate
не делают `main` «занятым» для независимого DOCS/RESEARCH/MAINTENANCE либо иного
непересекающегося workstream. Такие ветки синхронизируются с новым `main` перед
merge и останавливаются только на фактическом конфликте/общем deploy lock.

META §17.5 и WORK §13 только маршрутизируют правило; README / AGENTS /
Project Instructions bootstrap синхронизированы в этом documentation cycle.
Active 11-file Project Source set, routing, architecture, Strategy, LIVE, DB
roles и runtime не изменяются.

## 17.13 Independent MAINTENANCE workstream — OWNER DECISION 2026-12-05

Canonical owner: DEVELOPMENT_RELEASE §50.1. MAINTENANCE is the fourth process
workstream for isolated non-trading operational utilities under exact target
paths; it is not a sixth product architecture layer, permanent branch, separate
repository authority or permission to execute destructive work. Existing
maintenance-like CORE files remain CORE until a separately tested migration.

Source merge, tool installation, job authorization and verified execution are
four different states. Retention/compaction/cleanup still obey exact actor,
permissions, backup/rollback, locks, ARCH §61 and server/DB mutation gates.
Shared runtime/dependencies/migrations/Release Controller changes remain
CORE/cross-contour.

Current source содержит fail-closed branch classifier, positive/negative scope
tests, maintenance CI definitions и generic maintenance component rail. Source
presence не доказывает GitHub required-check enforcement, production install,
loaded identity или runtime behavior; эти состояния учитываются отдельно:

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

Current Project Source remains 11 files; no new root directory, service,
permission, production job, data deletion, deploy or LIVE change is created.

## 17.14 Pre-owner blocker reporting gate — OWNER DECISION 2026-12-05 / 2026-12-06

`PRE_OWNER_BLOCKER_GATE=REQUIRED`. META §11.1 owns the exact
`PRE_OWNER_BLOCKER_RECEIPT`; DEV §13.1/§19.5–19.6.4 owns technical
classification, recovery and transitions; GLOSSARY §15 owns terms. WORK and
root/UI bootstrap are pointers only. No denial creates broader actor/target/
operation authority. `SENTINEL_POLICY_GAP` remains only an already authorized
narrow repair, not denial-based policy widening. Governance tests verify
canonical ownership and bootstrap consistency, not model behavior.
`STOP_OPERATION`, `STOP_RELEASE` and `TERMINAL_HARD_STOP` remain distinct.

## 17.15 CORE component independence roadmap — OWNER DECISION 2026-12-10 (#849 / #865)

Canonical process owner: DEVELOPMENT_RELEASE §50.7.2. OWNER DECISION
2026-12-11: краткие delta reports, полный scope/acceptance audit один раз,
verified durable checkpoint при существенном изменении/приёмке/передаче,
контроль застоя вместо обязательной самооценки каждого ответа — META §17.7,
DEV §50.4/§50.7. Без ослабления required CI, E2E или safety gates.
Existing tracker Issue #865;
PR A #968 and subsequent PR B only after PR A acceptance per DEV §50.6.1.
OWNER DECISION 2026-12-14: DEV §50.7.2 prioritizes actual safe trading restoration after 2.3/2.4, current required dependencies, #511 and PREARM, separate authenticated OWNER ARM and actual trading evidence. Nonblocking architecture work remains deferred/open; no financial/safety/identity/acceptance gate is removed. This is a process priority, not a new architecture or authorization. The existing roadmap is not the historical #470 R00–R14
roadmap, not architecture/financial authorization. MAINTENANCE/disk and
RESEARCH are explicitly outside its scope. ARCH §50.1–50.1.1, DEV §50.6.1,
§50.7.1, §59.7 and existing safety gates remain unchanged. No new active
Source file, route, bootstrap requirement or runtime implementation.
Current META mandatory full-read discovers the roadmap in every new chat;
11 Source files remain. Checkpoint comments are evidence, not a competing
canonical file.

## 17.16 Native PostgreSQL storage lifecycle — OWNER DECISION 2026-12-11 (#642)

Canonical owner for physical/data lifecycle: ARCH §§48,61.7; execution
and trigger/capacity/automatic/manual FULL: DEV §48.3.1; Entry pause,
protected OPEN/manual and recovery: TC §4.19.4; producer/consumer
required-data contract: OBS §7.10.6. MAP is target/status mirror only.
Current accumulated bloat is a separate one-time repair; owner accepts
necessary notified temporary service interruption for this operation.
Existing verified recovery proof is reused when applicable; no repeated
full restore without demonstrated scope need. Routine retention and
ordinary VACUUM independent of trading inventory, no unconditional
scheduled FULL. Protected facts, exact actor/recovery, financial gates,
Exchange protection and no silent ARM remain mandatory. Issue #642 and
existing maintenance PR #1086 retain continuity. Future schema/consumer
migration uses CORE/cross-contour under DEV §50.1, not docs-only
or MAINTENANCE permission. No new active Source, routing, root path,
bootstrap rule or implementation; existing 11 files remain.

## 17.17 Operation / actor / capability / denial ownership — OWNER DECISION 2026-12-12

| Subject | Single canonical owner | Does not own |
|---|---|---|
| Capability family shape, typed arguments, wildcard/injection restrictions and policy-mutation boundary | SECURITY v1.6 | operation routing or current installed inventory |
| Operation → canonical actor → capability matrix, live preflight, recovery and denial transitions | DEVELOPMENT_RELEASE §13.1/§19.5–19.6.4 | owner-facing prose or dated host facts |
| Owner-facing blocker gate and `PRE_OWNER_BLOCKER_RECEIPT` | CHATGPT_INTERACTION_RULES §11.1/§17.3 | tool/Unix/DB permissions |
| Exact capability/denial/status terms | CRIPTA_GLOSSARY §15 | authorization or implementation |
| Dated physical actors, roots and installed capability snapshot | CURRENT_PROJECT_MAP §1.4 | permanent policy or reusable command catalogue |
| Short execution reminder | WORK; README/AGENTS bootstrap | independent canon |

The target model is typed capability families, not one allowlist entry per SHA,
release number or incidental argument. Current SentinelX exact-prefix policy
remains physical enforcement until a separate reviewed implementation and
migration. Stage 1 changes documentation only: no runtime, DB, production, LIVE,
SentinelX configuration, Unix ACL, PostgreSQL grant or service mutation.

The 11-file Project Source set, mandatory pre-read and routed-reading paths do
not change. Therefore the exact ChatGPT UI Project Instructions template is not
modified in Stage 1; it is redesigned only after documentation and governance
stages are complete. README/AGENTS receive only concise current pointers.

## 17.18 Release Controller artifact/job separation — OWNER DECISION 2026-12-13 (#849 / #865)

Single architecture owner: ARCH §50.1.2. Single process and roadmap owner:
DEVELOPMENT_RELEASE §50.7.3 (CORE_RELEASE_CONTROLLER_REDESIGN_20261213,
RC0–RC6). Existing §50.7.2 roadmap pauses further selector-only operations
at 2.3 for the causal management repair and resumes at 2.4 only after actual
28/28. META §17.7 owns concise progress reports, DEV §50.4 continuity,
SECURITY and DEV §13.1/§19.5–19.6 actual capability/actor gates.
GitHub remains sole reviewed source authority, explicit authenticated
controller job separates artifact admission from operations. No new
source PR/CI for a command using unchanged verified artifacts; required CI,
protected no-argument entrypoint, financial and runtime safeguards remain.
One tracker #865, one cohesive implementation, no additional document,
role, permission, production service or LIVE action created by docs.
Existing 11 Source files, paths and reading routes unchanged. Canon after
reviewed merge; implementation/installed/runtime acceptance separately
proved. This integration also retains owner-approved 2026-12-11 reporting
changes from existing PR #1093 without overwriting the later 2026-12-12 canon.

# 18. Observation contour / capability-conservation registry

Current owners: ARCH, OBSERVATION_ANALYTICS and RESEARCH_COMPUTE. MAP §22 stores
only the historical implementation pointer; capability retirement requires the
current BEFORE/AFTER gate.
# 19. Dashboard UI release separation registry

Current owner: DEVELOPMENT_RELEASE §8.1, with ARCH/OBS presentation boundary.
Dated UI release receipts remain in Git history.
# 20. Operator money / Dashboard read-model registry

Current semantic owners: ARCH, GLOSSARY and OBSERVATION_ANALYTICS. A read-model
has no trading mutation rights.
# 21. Owner-controlled execution smoke-test registry

Current exact contract: TRADING_CONTOUR §4.8 and ARCH §7.1. A diagnostic is not
StrategySignal/EntryDecision semantics and never grants persistent LIVE rights.
# 22. Real Entry account-state generation registry

Current owners: ARCH §59.1 and TRADING_CONTOUR §4.17.1. Current unresolved
account/reconciliation gates are in MAP §21.
# 23. PAPER / REAL execution-mode parity registry

Current contract: ARCH §7.2, TRADING_CONTOUR §4.9 and GLOSSARY §11. One attempt
selects exactly one execution environment without semantic fork.
# 24. Durable Universal Entry observer fault registry

Current fault/delivery owners: GLOSSARY, OBSERVATION_ANALYTICS and ARCH. Dated
implementation receipts remain in Git history.
# 25. Stage 7 parity closure — historical registry

R1/Stage 7 evidence is historical after R1 retirement; see TRADING_CONTOUR
§1.10, INDEX §56 and Git history.
# 26. Stage 7D stabilization — historical registry

The former runtime checkpoint is retained in Git history and cannot establish
current installed/loaded/runtime state.
# 27. R1 Entry-time protection — historical registry

Historical trading contract owner: TRADING_CONTOUR §1.10; R1 is retired.
# 28. R1 causal cancellation audit — historical registry

Detailed incident and runtime evidence remains in Git history; it is not current
Exchange or release proof.
# 29. Project Source synchronization — historical registry

Current Project Source set and synchronization contract belong to §§3, 9 and
17.7–17.10; the dated checkpoint was removed.
# 30. Bybit time-calibration / alarm — historical registry

Dated repair and alert receipts remain in Git history; current time/readiness and
notification contracts belong to their routed owners.
# 31. Time-calibration deployment / safety-observer repair — historical registry

Exact deploy hashes and service evidence remain in Git history only.
# 32. R1 terminal cancellation lifecycle — historical registry

Current generic lifecycle semantics belong to ARCH, TRADING_CONTOUR and
GLOSSARY; R1 receipts remain in Git history.
# 33. R1 pending Entry / release-bound safety — historical registry

Timestamp, structural lifetime, restart recovery, release-bound arm and dynamic
Exit checkpoints remain in Git history. R1 is retired; no current arm or runtime
claim follows from this registry.
# 34. Owner/operator break-even semantics — 2026-10-11

OWNER DECISION 2026-10-11:
- Dashboard owner command `break_even` is named «Безубыток»;
- purpose is fee-aware near-Entry zero-net protection, not locking current PnL;
- current R1 manual calculation uses actual remaining Entry fee + expected taker
  Exit fee + base technical reserve `max(tick, entry*0.0002)`;
- `minimum_net_profit=0`; current unrealized profit, separate `+0.01 USDT` floor
  and observed worst historical slippage are excluded from this manual command;
- automatic Strategy break-even/trailing remain Strategy-owned and are not
  silently changed by this owner control-plane contract.

Canonical ownership: TRADING_CONTOUR §4.8.1 owns the exact operator command
contract; GLOSSARY owns the term distinction. This revision does not alter the
active document set, mandatory pre-read, routing or Project Source count, so
README / AGENTS / Project Instructions topology update is not required.

# 35. Per-symbol CoinMarketContext self-normalization revision — OWNER DECISION 2026-10-15 / integrated 2026-10-16

OWNER DECISION:
- `CoinMarketContext` normalization is symbol-local: a coin is compared only
  against its own causal history;
- MAYAK/Dispatcher remain strategy-agnostic and receive no ALLOW/BLOCK/Exit
  trading rights;
- exact self-baseline windows/quantiles/weights and any scalar
  `CoinMarketRating` remain research/owner-decision items;
- Strategy interpretation remains owned by versioned Strategy Context Policy.

Canonical ownership:
- OBSERVATION_ANALYTICS §2.8 owns the observation/normalization contract;
- GLOSSARY owns `CoinSelfBaselineEvidence`;
- CURRENT_PROJECT_MAP records staged implementation/research status;
- existing ARCH/TRADING context-ownership boundaries are unchanged.

Documentation maintenance gate:
- active document set: unchanged;
- paths / mandatory pre-read / routing: unchanged;
- Project Source remains exactly 11 current docs;
- no renumber of existing sections;
- no canonical token/list owner moved;
- README / AGENTS / Project Instructions topology update is not required;
- release/runtime identity is recorded as a dated pre-publication checkpoint
  in CURRENT_PROJECT_MAP;
- no open Strategy/Exit/LIVE decision is closed by this documentation cycle.

This integrated revision authorizes and implements only the
**strategy-agnostic observation/replay enrichment** described above. Exact
self-baseline windows/quantiles/weights remain research items and the scalar
`CoinMarketRating` remains unapproved. No Entry gate, Position action, Exit
rule, LIVE arm, deployment or Exchange mutation is authorized by this revision.


# 36. Storage / recoverability / retention — OWNER DECISION 2026-10-16

OWNER DECISION:
- production storage is classified by recoverability, audit value and
  provenance rather than by a simplistic “internal/external” split;
- the five storage classes are CRIPTA_IRREPLACEABLE_DATA,
  EXTERNAL_RECONSTRUCTIBLE_DATA, EXTERNAL_NON_RECONSTRUCTIBLE_DATA,
  DERIVED_RECOMPUTABLE_DATA and HOT_OPERATIONAL_DATA;
- full high-frequency HOT market telemetry has a default maximum production
  retention of 24 hours;
- long-horizon analytics uses one compact causal representation preserving
  venue/source + symbol lineage instead of multi-month duplicate full
  MAYAK/Dispatcher JSONB;
- PostgreSQL is an operational/audit database, not a permanent market-data lake;
- old irreplaceable project history may move to verified cold storage instead
  of remaining forever in hot PostgreSQL;
- reconstructible heavy external input is normally bounded cache:
  acquire -> verify -> derive/research -> preserve reproducibility evidence ->
  expire raw cache;
- new venues/observers must declare storage class and budget so the architecture
  scales to the configured multi-venue target;
- current historical cleanup is a separate migration and requires consumer/FK
  inventory, replacement analytics verification, backup/rollback and
  post-cutover runtime/disk evidence;
- first cutover is observed for at least 7 days before storage behavior is
  declared operationally stable.

Canonical ownership:
- ARCH §48 owns storage/recoverability/retention architecture;
- GLOSSARY §32 owns storage-class terminology;
- DEVELOPMENT_RELEASE owns PostgreSQL/filesystem migration, backup, rollback and
  actor/path safety;
- RESEARCH_COMPUTE owns research dataset provenance/reproducibility and bounded
  heavy-input processing.

Documentation maintenance gate:
- active document set: unchanged;
- paths / mandatory pre-read / routing: unchanged;
- Project Source remains exactly 11 current docs;
- no existing section renumbered;
- README / AGENTS / Project Instructions topology update is not required;
- no Entry/Exit/Strategy/LIVE rule is changed;
- this documentation commit performs no DB purge, schema migration, service
  restart, deploy, LIVE arm or Exchange mutation.

# 37. Multi-account / multi-venue identity revision — OWNER DECISION 2026-10-16

OWNER DECISION:
- market identity, private account identity and Strategy identity are separate
  axes;
- Venue / MarketSource / InstrumentIdentity own public market lineage;
- TradingAccount is the stable opaque identity of a concrete private
  main/subaccount/wallet and is not BYBIT:UNIFIED or another account type label;
- StrategyCard remains independent of physical accounts;
- REAL StrategyActivation resolves through StrategyExecutionBinding and one or
  more named ExecutionLegs to exact TradingAccounts;
- DEDICATED_STRATEGY is the default REAL isolation: one TradingAccount is not
  concurrently shared by independent REAL StrategyActivations;
- one Strategy may use multiple TradingAccounts for explicit multi-leg
  execution; this does not itself authorize arbitrage/hedge behavior;
- public market data is stored once per MarketSource/Instrument/time, not once
  per TradingAccount;
- different Venues remain distinct market facts; cross-venue aggregates preserve
  contributor lineage;
- CEX and DEX use the same upper identity model while adapters/provenance remain
  venue-specific;
- order/fill/position uniqueness must be scoped by exact provider/account
  semantics rather than assumed globally;
- current BYBIT:UNIFIED single-account implementation is a migration finding,
  not the target identity model.

Canonical ownership:
- ARCH §49 owns upper identity/cardinality and account-isolation invariants;
- GLOSSARY §33 owns terminology;
- TRADING_CONTOUR §7 owns Strategy/Entry/Exit/Execution consumption of bindings;
- OBSERVATION_ANALYTICS §7 owns market-source vs account-data observation grain;
- DEVELOPMENT_RELEASE §48 owns additive/cutover/destructive migration ordering;
- RESEARCH_COMPUTE §20 owns research dataset identity/provenance rules;
- SECURITY owns credential separation;
- CURRENT_PROJECT_MAP §37 records implementation gaps/status only.

Documentation maintenance gate:
- active document set remains unchanged;
- no file path, mandatory pre-read or routed-reading rule changes;
- Project Source remains exactly 11 current documents;
- existing section numbers are not renumbered;
- README / AGENTS / Project Instructions topology update is not required;
- this documentation revision contains no Python/SQL/runtime mutation;
- DB migration, data deletion, deploy, LIVE arm and Exchange mutation remain
  separate future implementation steps.

## 2026-10-18 PostgreSQL storage emergency amendment

ARCH §50.0 owns one-time bounded physical PostgreSQL storage exception; DEVELOPMENT_RELEASE §49 owns actor/preflight, quiesce, rollback, restore and runtime gates; CURRENT_PROJECT_MAP records the time-bounded observed host state. This does not amend ARCH §48–49 retention/identity or close R10b/R11/R12. Current 11-document set, routing, root README/AGENTS and Project Instructions topology unchanged. LIVE is not authorized.


# 38. Per-instrument research measurement and analytical cube — OWNER DECISION 2026-10-18

Owner approves one research-wide measurement contract and a multidimensional cube, preserving separately every exact coin/instrument and its favorable/adverse event evidence. Research features are not silently averaged or normalized across symbols; the minimum axes are Instrument × Time × Indicator, with version, window, quality, direction and provenance as additional dimensions. Research of the five Bybit coins remains first; other venues/external signals/cross-venue are deferred until after the current Bybit research.

Canonical ownership:
- `RESEARCH_COMPUTE §21` owns physical units, denominators, coin-specific capacity and OI, VWAP vs quote-weighted estimators, temporal semantics, layer separation, aggregation and the per-(instrument, indicator, version, scope) RESEARCH-READY gate.
- `CRIPTA_GLOSSARY §34` owns stable terms, not duplicate formulas.
- `ARCH §48–49` continues to own storage/market-source/instrument architecture. This research-only measurement contract does not migrate data or alter runtime schema.
- This INDEX records decision and document membership; RESEARCH journal records executed evidence rather than policy.

Documentation maintenance gate:
- Existing 11 current Project Source docs; no twelfth file, no splitting, no path/routing/base pre-read change.
- `README.md`, `AGENTS.md` and `operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt` not altered: bootstrap/topology content unchanged.
- No existing section renumbered; new `RESEARCH_COMPUTE §21`, `GLOSSARY §34` and INDEX §38 are additive.
- Historical 15/30 READY is not retroactively converted to 75/150; re-QC per pair before promotion.
- No new trading threshold/Strategy behavior, market data acquisition, server filesystem/DB write, release/deploy or LIVE authorization.

# 39. Independent Strategy configurations, multi-account fan-out and manual readiness — OWNER DECISION 2026-10-20

Canonical owners: ARCH §49.6 for independent Strategy IDs, DEDICATED_STRATEGY
TradingAccount isolation and fan-out; TRADING_CONTOUR §7.3.1 for Strategy
capacity, one-way/hedge and account-scoped physical slot/Exit guarantees;
GLOSSARY §33 for exact terms; DEVELOPMENT_RELEASE §46.1 for automatic
post-deploy technical readiness and separate explicit OWNER ARM.

This is target canonical architecture, not evidence of completed schema,
Entry/Exit/Execution consumers, connectors, tests, Dashboard, deployment or
LIVE authorization. No current Project Source documents, paths, mandatory
pre-read or routing are changed; 11-member Project Source remains intact.
The root README / AGENTS bootstrap are unchanged because routing and document
membership are unchanged. Documentary commits do not authorize new REAL Entry.


# 40. Release-bound historical Entry authorization independent of Exit — OWNER DECISION 2026-10-21

The owner reconfirmed the 2026-10-08/09 invariant: routine deploy never waits
for Exchange account to become flat; after release switching, the new runtime
continues protection/reconciliation/Exit for existing positions. The 2026-10-15
proven-flat prerequisite for retiring old LIVE-arm Entry authorization was a
contradictory later amendment and is superseded, not an exception to the owner
intent. DEVELOPMENT_RELEASE §44–46.1 owns release/retirement procedure;
TRADING_CONTOUR §4.10–4.10.1 owns independent Entry/Exit behavior;
ARCH §46 owns recovery. Explicit OWNER ARM remains required for NEW REAL Entry.

Same-cycle changes: DEVELOPMENT_RELEASE 2.1, TRADING_CONTOUR 2.9,
CURRENT_PROJECT_MAP 12.24 and source/test corrective proposal. No current
file count/path, mandatory pre-read, routing or Project Instructions content
changed; eleven Project Source documents remain. Root README/AGENTS/bootstrap
requires no topology update. No canonical new-entry authorization, Exchange
mutation or production deployment is performed by this documentation update.


# 41. R1 Strategy identity / EntryPlan monitoring — historical registry

The owner decision and correction evidence remain in Git history. R1 is retired;
current identity/activation contracts belong to ARCH and TRADING_CONTOUR.
# 42. R1 single-Strategy migration — historical registry

R1 migration/runtime receipts remain in Git history; R1 is retired.
# 43. Observer bounded REST recovery — historical registry

Dated production checkpoint remains in Git history. Current recovery owner is the
active ARCH/TRADING/DEVELOPMENT_RELEASE contract.
# 44. Historical Observer fault resolution registry

The resolution receipt remains in Git history and does not suppress current
faults or establish current health.
# 45. R1 unified MICRO_LIVE envelope — historical registry

The former exact financial envelope and arm checkpoint are historical after R1
retirement. They grant no current Strategy, account or LIVE authority.
# 46. История исследований в карточке монеты — OWNER DECISION 2026-10-21

Владелец утвердил обязательную долговечную, **поинструментную** регистрацию каждого research result и его показ в справочнике монет: (a) краткая сводка с результатами и статусом, (b) история отдельных исследований по дате/времени. Запись должна содержать exact UTC period, идентичность инструмента, versioned Entry/Exit/protection и параметры стратегии (включая медиану/допуск и RAW TP при применимости), counts, положительные/отрицательные денежные итоги **после комиссий**, TP+/TP−, protected stops+/−, catastrophic hard stops и realized net P&L, nominals/fee model, QC/OOS/provenance. Хранение compact result обязательно **независимо от удаления больших исходных файлов**; при утрате источников воспроизводимость отмечается ограниченной.

Canonical ownership: ARCH §48, §51 — storage/data owner и read-only consumer boundary; RESEARCH_COMPUTE §23 — mandatory recording, identity, financial fields, corrections and QC; CRIPTA_GLOSSARY §35 — terms. CURRENT_PROJECT_MAP фиксирует, что actual UI/API/database пока NOT IMPLEMENTED / NOT VERIFIED. Запись исследования не является immutable StrategyCard, разрешением торговли или переносом исторических thresholds в текущую стратегию.

Documentation gate: нынешние 11 current Source docs, файлы/пути, pre-read и routed reading, root README/AGENTS и Project Instructions/bootstrap **не меняются**; разделы только добавлены, старые номера не сдвигаются. Эта ревизия не содержит Python/SQL/runtime mutation, не создаёт PostgreSQL schema и не является deploy или LIVE-arm. Physical writer/storage/API/UI implementation и backfill older history — последующий отдельный разрешённый цикл.

# 47. Unified R1 capital admission — historical registry

Dated capital/runtime evidence remains in Git history; R1 is retired and this
checkpoint grants no current financial authority.
# 48. Single Git-versioned JSON owner of coin research history — OWNER DECISION 2026-10-21

Following INDEX §46 and review PR #145, owner explicitly approved **Git-versioned JSON** as the one durable source of compact per-coin research records. Exact canonical store: `operations/dashboard/instrument_research_catalog.json` committed to GitHub `PH1119057/cripta:main`. Dashboard API/UI consumes its installed release snapshot read-only; no PostgreSQL mirror/second writer. Branch-only candidate records are not registered. Per-record exact MarketSource/InstrumentIdentity, separate scenarios/periods, gross+net after fees, hard-stops, OOS/leakage flag, provenance, hashes, identity and correction history must be preserved. Replace prior ARCH §51 undecided-storage wording with this OWNER DECISION; detailed record and registration gate are RESEARCH_COMPUTE §23. This does not turn historic research into Strategy/LIVE policy.

A normal source commit/branch CI is not deploy. Each implementation requires Git review/CI, exact commit release, backup/rollback and read-only runtime test. Compact JSON must have independent verified backup/restore before heavy archive purge; otherwise IRREPLACEABLE_DATA retention gate remains open. State of physical system/API and deployment is tracked in MAP. No current-doc file-set, path for mandatory pre-read, Source count, README/AGENTS/Instruction routing changed.

# 49. Git coin research catalogue — historical source registry

Current catalogue ownership belongs to RESEARCH_COMPUTE; the dated source hash
and validation receipt remain in Git history.
# 50. Isolation of research / docs / core Git workstreams — OWNER DECISION 2026-10-22

Owner approved three scoped parallel workstreams **inside the existing single repository**, without changing the sole GitHub `PH1119057/cripta:main` authority: `research/*`, `docs/*`, `core/*`. Coordinated `cross/*` changes require an independent explicit owner decision and protected GitHub review. Owner of branch/path/merge scope is DEVELOPMENT_RELEASE §50; research writer/run/ledger-specific requirements belong only to RESEARCH_COMPUTE §17/§23/§24. Same-file docs changes must be serialized by an editorial integrator; branches alone do not eliminate textual conflicts.

This decision changes **Git process and CI only**: current 11-document Project Source set, paths, mandatory base pre-read, routed pre-read, glossary terms, source-sync, production release composition, Dashboard consumer, registered research JSON store, PostgreSQL and LIVE contract remain unchanged. Existing 183 branches / 110 worktrees are not modified or retired by the decision. New guard is effective only after reviewed merge; required status check + protected `main` need separate GitHub settings verification. Do not report `MERGE_ENFORCEMENT=PASS` until actually verified. No deploy/restart/LIVE-arm is authorized.

# 51. Cross-chat continuation and unfinished task branch reuse — OWNER DECISION 2026-10-22

Owner approved a mandatory new-chat continuity gate: before creating a new branch/worktree or restarting a task job, discover and verify the unfinished Issue/PR, GitHub/local branches, exact server dirty worktree, job and active writer. Resume only an exact matching, safely idle task; ambiguity requires HARD STOP + OWNER_DECISION_REQUIRED for mutations. **Single canonical process owner:** DEVELOPMENT_RELEASE §50.4. Interaction reminder META §16; core-worker reminder WORK §14; bootstrap pointers in README/AGENTS/Project Instructions. Older unmerged branches are not automatically current tasks or canon, nor are archived assets discarded. Current 11-doc set, filename/routing/pre-read list, runtime/DB/Exchange, LIVE and deploy unchanged. This documentation-only changeset does not install a cross-chat task lock or certify current server worktree state.
# 52. Git housekeeping status / continuation after cleanup — 2026-10-22

Документальная синхронизация операционного результата, **без изменения trading/architecture canon**. Источник датированного checkpoint — CURRENT_PROJECT_MAP §38; подробный список веток, SHA, GitHub Actions и backup QC хранится в Issue #153 как evidence, не второй authority. Единственный владелец Git-workstream и нового чата — DEVELOPMENT_RELEASE §50 / §50.4.

На проверенный pre-publication момент: 147 удалённых исторических refs двумя owner-approved waves; 41 remote refs остаются, в том числе две merged helper branches для ручного удаления. На сервере 109 non-main worktrees сохранены, 49 содержат WIP; физическая уборка отложена из-за неполной проверки ignored artifacts и job/consumer dependencies. Проверенный backup Git/WIP находится на **том же** data-disk, а не во внешнем аварийном хранилище.

**Работа Research/Core/Docs разблокирована:** начинать новую scoped задачу от актуального защищённого `main`, но всегда выполнять DEVELOPMENT_RELEASE §50.4 discovery для совпадающей незавершённой задачи; старые Research/Entry/Exit данные не становятся Strategy policy. `REMOTE_HEAD` в MAP §38 — датированный снимок до публикации, а не SHA будущего документационного commit. Никаких server worktree removals, deploy, PostgreSQL, Exchange и LIVE действий эта редакция не выполняет. Состав 11 current docs, root entrypoints, pre-read, routing, filesystem roots и UI Project Source count не меняются.


# 53. P90L90 isolated historical research contract — OWNER DECISION 2026-10-24

Owner confirmed `VARIANT_A`: independent Bybit P90L90 `[2026-05-18T00Z, 2026-08-16T00Z)` for LTC/DOT/ARB/APT/INJ, equality of the relevant RAW side of 9-hour 5m/15m geometries, depth 0..15% normalized by **RAW H9 Union Span**, separate `FIXED90` full-window hindsight vs `PREV7D` causal previous-seven-complete-UTC-days L5-3 working-width filters (±0.5 percentage points), and independent `LOCK050`, `BE013`, `TRAIL035` Exit variants. Entry events are ordered public-trade crossing candidates, not actual fills. All financial comparisons require realized P&L net of stated fees and the common 82 full days alongside any separately reported extended FIXED90 sample.

Canonical research-policy owner: `RESEARCH_COMPUTE §22.1`; terminology: `CRIPTA_GLOSSARY §36`; per-instrument versioned report/registration: `RESEARCH_COMPUTE §23`. Historical 2026-09-21..2026-10-20 methodology at `RESEARCH_COMPUTE §22`, including its **working H9** denominator and original implementation gate, is preserved without silent retrospective changes. The §23.2 example is explicitly labeled as historical. Cross-version dataset reuse does not entail strategy-policy reuse.

This is **docs-only research scope**, not an implementation of research replays, not an installation or runtime verification, not production Entry/Exit/Strategy/DB/Exchange changes and not LIVE activation. The eleven existing Project Source documents, mandatory pre-read/routing, root README/AGENTS and Project Instructions/bootstrap remain unchanged. Before merged canonical publication, complete INDEX §17.7 documentation gate and protected GitHub PR/CI review; branch-only text is proposed, not `CANON`. Source/replay/QC/ledger publication use their own subsequent gates.

# 54. P90L90 full 90-day warmup and ten-day analytical intervals — OWNER DECISION 2026-10-24

По последующему явному решению владельца новый `P90L90_90D_WARMUP_V2` заменяет в **новой версии исследования** основную сравнительную выборку `COMMON82` и частичный первый день `EXTENDED_FIXED90`: для пяти Bybit LINEAR инструментов требуется равная проверенная полнота **90 UTC суток** `[2026-05-18T00:00:00Z,2026-08-16T00:00:00Z)`, отдельная история public trades **как минимум 8–17 мая** для Wilder ATR200 (L5-3, H9-5m, H9-15m) и семь полных предшествующих суток L5-3 width (11–17 мая) для причинной `PREV7D`. Если полнота отсутствует — `NOT_READY`, а не пересчёт 82d как 90d. `FIXED90` сохраняет `LOOKAHEAD=YES`.

**Один owner контракта**: `RESEARCH_COMPUTE §22.2`; терминология — `CRIPTA_GLOSSARY §37`. Основной анализ: 9 непересекающихся интервалов по 10 UTC суток, дополнительный скользящий PnL 10d; каждая закрытая позиция относится к UTC дате закрытия. PnL строго net после модельных комиссий, крупные hard stops разложены по монетам, направлениям и сценариям; все итоговые суммы проверяются по immutable per-trade ledger. Новая L5-3 CLEAN v2 хранится отдельно от v1, с явной проверкой перекрытия/разницы ATR seed. Исходный `§22.1`, GitHub research catalog records и результаты v1.2 остаются архивной историей, не переписываются и не участвуют в новой основной таблице. Новые готовые результаты регистрируются в `RESEARCH_COMPUTE §23` как новые версии, а не как исправленные старые факты.

Это новая research methodology, **не** StrategyCard, trading Entry/Exit/Execution, Dashboard/DB или LIVE. Current Project Source set остаётся 11 файлов; mandatory pre-read, routed pre-read, root README/AGENTS и Project Instructions/bootstrap не меняются. До внедрения §22.2 требуется protected docs PR/CI; до объявления результатов — acquisition provenance, полный preflight actual writer, reproducible new research source, input/ATR coverage and independent QC. Source sync ≠ deploy.

# 55. Внутренний пользователь CRIPTA — владелец TradingAccount, а не биржевой MAIN — OWNER DECISION 2026-10-25

Владелец утвердил отдельную product identity `CRIPTAUser`, которому принадлежит множество `TradingAccount` на любых разрешённых Venues (как MAIN, так и SUB либо other execution account). Каждый TradingAccount имеет ровно одного текущего CRIPTAUser-owner. Создатель регистрации и владелец могут не совпадать. Provider `isMaster`, `parentUid`, `parent_trading_account_id` и внешний MAIN являются только provenance и **не** пользовательским ownership. Подключение SUB не требует регистрации parent MAIN в CRIPTA. Потребительский доступ, торговое размещение, приватные записи и статистика должны быть owner-scoped; future UI/Telegram self-service отдельная capability с защищённым secret enrollment, не передачей raw keys обычными сообщениями.

Единственный canonical owner архитектурного решения — ARCH §49.7; GLOSSARY §33 определяет `CRIPTAUser` / `TradingAccountOwnership`, SECURITY владеет secret storage, доступами и privacy-boundary. TRADING_CONTOUR и DEV сохраняют действующие LIVE, Exchange admission, staged implementation и release gates. Historical implementation finding 2026-10-25: прежний Bybit SUB UID checker требовал зарегистрированного parent MAIN. **Resolved in source+installed release:** PR #204, commit `978654f3e1e0a994a204dc2efd198088d7e00554`, сохраняет exact provider-UID/credential attestation и допускает SUB без внутреннего родителя. Подписанная SUB identity, DB-регистрация и баланс Bybit проверены, но отдельный SUB runtime **NOT READY** из-за legacy singleton/global primary keys приватных таблиц (Issue #205). Реализация multi-user/tenant ownership, защищённого UI и разграничения доступа пока отсутствует и потребует отдельной работы.

**Status:** OWNER DECISION / TARGET CONCEPT. **IMPLEMENTED / DEPLOYED / RUNTIME VERIFIED = NO / NOT CHECKED HERE** для multi-user и secure bot. Данное docs-only изменение не делает DB write, schema/backfill, connector provisioning, real order, service restart или LIVE re-arm. Active Project Source set остаётся 11, пути, mandatory/routed pre-read, README, AGENTS и Project Instructions/bootstrap не меняются; section numbering текущих разделов сохранён. Before canonical merge: INDEX §17.7, GitHub scope/CI/PR verification.

# 56. R1 retired; MAIN/SUB identity and Universal Entry verification — OWNER DECISION 2026-10-26

Current owner supersedes historical R1 as an active implementation/test Strategy: `r1_five_symbols` is **RETIRED**, not a template for multi-account Universal Entry, and its historical Entry/Exit rules, MICRO_LIVE envelope and one-account owner-arm are not automatically inherited by future Strategies. Canonical trading meaning and historical retention: TRADING_CONTOUR §1.10; canonical terminology: GLOSSARY R1. Future MAIN/SUB Strategy/ExecutionBindings and live test require separate exact owner-approved policy, PAPER parity, fault/protection/evidence gates and explicit release-scoped owner arm. No real orders authorized here.

Current operational checkpoint recorded in CURRENT_PROJECT_MAP (dated 2026-10-26): old R1 activation deactivated via standard CAS; mainnet gate 0 and no active exposure; SUB independently registered/credential/Bybit verified but its instance startup exposed legacy globally keyed wallet/hot-state DB blocker (Issue #205); MAIN exact provider UID registration still missing. ARCH §49 maintains private data scoped by TradingAccount; DEVELOPMENT_RELEASE §48 governs safe all-reader/writer index/key cutover. This documentation update is not a SUB runtime repair, migration, release or re-arm.

Project Source set still 11; current doc paths, base/routed pre-read, README/AGENTS and derived Instructions/bootstrap unchanged. Canon updates confined to historical R1 status and dated MAP evidence; test/document scope per INDEX §17.7.

# 57. First-month research exact indicator decisions №10/13/16/23/24/25 — OWNER DECISION 2026-10-26

**Authority:** владелец утвердил точные физические направления через анкету Issue #158 (durable record [comment 6417846185](https://github.com/PH1119057/cripta/issues/158#issuecomment-6417846185)). Единственный canonical owner — **`docs/RESEARCH_COMPUTE_RULES_RU.md §21.8`**; единицы/causal/passport gates — §§21.3–21.7, GLOSSARY §34, Git/writer — DEVELOPMENT_RELEASE §§19,50. Не дублировать формулы в INDEX/MAP/README/AGENTS.

**Scope:** APTUSDT, INJUSDT, DOTUSDT, LTCUSDT, ARBUSDT за 30 UTC суток с 18 мая по 16 июня 2026, один источник Bybit (+ Spot для №25), описательные research версии, №26 остаётся последним. Утверждены №10 exact-price Top5 union signed USDT; №13 все 200 уровней с отдельными Top5/6–200, H15/H60/H300 и `C` на UTC cutoff только для незавершённых; №16 отдельные наблюдаемые trade/book/price-компоненты; №23 только оригинальные изменения OI; №24 provider-published liquidation + file-hour coverage/UNKNOWN; №25 real Spot/Perp 1m executed base-volume VWAP divergence. Оригинальные данные могут быть исследованы описательно без доказанного local receiver clock, но не получают причинный READY; публичные оригиналы — только через обычный actor/path/Git security gate, платные — отдельное разрешение.

**Status:** OWNER DECISION → CANON (только после публикации этого docs PR в GitHub main); IMPLEMENTED/DEPLOYED/RUNTIME VERIFIED — NO/NOT CHECKED HERE. Исторические 23/30 physical QC и 0/30 formal READY не изменены. Неподтверждённые точные timestamp ties, continuity/gap, provider origin, availability, полнота первичных OI/Spot/LIQ и independent full-period QC остаются OPEN. Existing PR #166 — отдельно исследовательский код, не владелец канона. Никаких Strategy/LIVE/deploy прав.


# 58. Two independent passive LEGACY StrategyCards — OWNER DECISION 2026-10-27

**Authority:** the two new P90L90 LEGACY immutable Strategy identities and exact RAW H9 / PREV7D / TRAIL035 / dynamic opposite RAW L5-3 TP / SECOND48 trading policy are owned exclusively by TRADING_CONTOUR §7.6; historic research provenance and model limitations remain RESEARCH_COMPUTE §§22.1–22.2. Multiaaccount account-binding identities and independent strategy ownership remain ARCH §49 and GLOSSARY §33, implementation and PostgreSQL actor/writer authorization DEVELOPMENT_RELEASE §§19,48,50.

**Intent:** two separately saved, passive, immutable StrategyCards and own plans/disabled activations, with MAIN LTCUSDT+INJUSDT and SUB DOTUSDT+ARBUSDT+APTUSDT linked only via their own correct financial-account bindings. Strategy authoring and DB persistence are not LIVE trading or owner arm. Old recorded Strategy artifacts must not be rewritten or reused.

**Gates:** exact new policy consumer/authoring support and independent tests, lawful DB producer/actor and INACTIVE binding behavior, signed account identity and non-overlapping effective binding, explicit new real capital/order/SECOND48 cross-account semantics before REAL. Missing gates fail closed; do not mislabel historical research logic as deployed Entry/Exit. User has not authorized LIVE. This docs-only change creates no DB records and does not alter Source file set, routing, Project Source count, bootstrap or active release.


# 59. P90L90 causal provenance versus executable release — OWNER DECISION 2026-10-28 (Issue #243)

Owner explicitly approved **separating immutable P90 market-data lineage from the installed/loaded code release** while retaining all existing original 5m/15m candles and five transport/Entry checkpoints without rewriting or deleting their original source identities.

**Canonical owners:** ARCH §48.3.1 — lineage identity, append-only attestations, compatibility, immutable storage/producer provenance and release-transition gates; GLOSSARY §38 — exact terms; TRADING_CONTOUR §7.6.1 — PAPER activation/Strategy constraint. DEVELOPMENT_RELEASE §§8,19,44,50 still exclusively own Git/actor/installer/rollback. Research lineage and historical evidence stay RESEARCH_COMPUTE §§22.1–22.2. MAP is dated implementation evidence, not a second authority.

**Before implementation:** verify the original existing five-symbol corpus and checkpoint digest/counts, exact current installed/loaded SHA, cross-release consumer equivalence, writer/DDL permissions and actor, no LIVE/REAL, no active writer conflict. Preserve all historical `source_commit` fields; new producer releases must remain individually identifiable. This docs publication does not create the compatibility record, authorize destructive PostgreSQL mutation, deploy, or activate PAPER. Status until separately tested and installed: `OWNER DECISION=YES`, `CANON=published only after this docs merge`, `IMPLEMENTED=NO`, `DEPLOYED=NO`, `P90_LINEAGE_COMPATIBILITY=NOT_VERIFIED`.

No change to Project Source set (11 documents), base pre-read, routed document paths, ownership topology, or root bootstrap references; INDEX §17 topology-maintenance propagation therefore does not apply.

## 59.1 Permanent bounded Release Controller — OWNER DECISION 2026-10-30

Canonical release controller approval/actor/path/recovery contract: DEVELOPMENT_RELEASE §50.5; architecture boundary: CRIPTA_ARCHITECTURE_RULES §50; vocabulary: CRIPTA_GLOSSARY. Tracking: GitHub Issue #288. No change to current 11-file Project Source set, mandatory pre-read, routing, paths or bootstrap. This documentation change neither installs a controller nor modifies SentinelX permissions, runtime or LIVE status.

# 60. №13 Depth Recovery endpoint/tie/gap contract — OWNER DECISION 2026-10-31

Owner closes the remaining physical ambiguities of the first-month #13
Depth Recovery contract in `RESEARCH_COMPUTE §21.8`:

- recovery uses the same exact `side+price` and original pre-decrease target;
  it must be observed at a strictly later native timestamp than the depletion;
- the horizon endpoint is inclusive: recovery observed exactly at
  `t0+15s`, `t0+60s` or `t0+300s` is `R`;
- a same-native-timestamp ordering ambiguity that can affect the episode result
  is fail-closed `C / SAME_TIMESTAMP_ORDER_AMBIGUOUS`, never inferred from file
  order;
- `N` is allowed only with proven source/book continuity through the complete
  horizon and a trusted observation at or after the endpoint; wall-clock expiry
  alone does not create `N`;
- source gap, sequence discontinuity or snapshot reset censors only unresolved
  horizons; already established `R`/`N` is retained;
- an exact price outside the provably visible OB200 boundary censors unresolved
  horizons; absence inside the provably visible region is observed zero;
- 15/60/300s outcomes are independent, so `N@15s` may coexist with later
  `R@60s/R@300s`; unresolved day-end outcomes are right-censored and never
  carried across UTC days.

This decision supersedes only the previously OPEN #13 endpoint/tie/gap/edge
items in §21.8. Historical `exact_price_recovery_v1/v2` artifacts remain
evidence and are not silently promoted or reinterpreted. Implementation requires
a new formula version, full first-month materialization, independent QC and
explicit `DESCRIPTIVE_ONLY` timing limitation where local historical
`available_after` is unavailable.

Documentation maintenance gate: current 11-file Project Source set, paths,
mandatory pre-read and routing are unchanged; no README/AGENTS/bootstrap update
is required. This is research measurement canon only and does not change
Strategy/Entry/Exit/Execution, DB, services, deployment or LIVE.

# 61. Generic REAL readiness recovery and friendly owner gate — OWNER DECISION 2026-11-02

Owner requires reusable technical preparation for REAL scopes: authenticated owner intent -> durable readiness operation -> bounded start of recoverably inactive required CRIPTA services -> behavior/account/reconciliation validation -> READY_FOR_OWNER_ARM or visible BLOCKED. Architecture owner/boundary: ARCH §52. Actor/path, broker protocol, state machine, tests and release: DEVELOPMENT_RELEASE §51. Terms: GLOSSARY §40. Dated implementation/runtime status: MAP 2026-11-02 checkpoint. Tracking: Issue #343 / draft PR #344.

This change does not add a Project Source file or change mandatory pre-read/routing paths; current set remains 11. Root README/AGENTS and Project Instructions bootstrap are synchronized because the new server-side privileged control-plane rule is bootstrap-relevant. No documentation statement alone installs the broker, starts a service or authorizes LIVE.

# 62. Stable Control Core и Surgical Change Rule — OWNER DECISION 2026-11-04 (Issue #413)

Владелец закрепил архитектурное правило сохранения работающего движка:

```text
ONE DEFECT -> ONE PROVEN OWNER -> ONE MINIMAL PATCH SURFACE
```

и целевой protected `Stable Control Core`, который владеет только
детерминированными runtime-state/transition/authorization invariants и не
содержит Strategy-specific policy, UI, Bybit/provider I/O, systemd или прямой
SQL.

Canonical ownership:
- `ARCH §53` — Stable Control Core, Strategy plug-in boundary, protected Core
  contract и single-transition-owner target;
- `DEVELOPMENT_RELEASE §52` — Surgical Change Rule, scope lock, запрет
  opportunistic refactor/global unrelated formatting, diff audit и
  regression/preservation tests;
- `GLOSSARY §41` — Stable Control Core, Core Event/Evidence, Protected Surface,
  Surgical Change Rule и `CORE_CONTRACT_VERSION`;
- `CURRENT_PROJECT_MAP` — implementation status/checkpoint.

Эта запись не меняет active document set, Project Source bundle, mandatory
pre-read, routing или bootstrap links. Поэтому README/AGENTS/Project
Instructions не изменяются в этом changeset.

Статус на publication candidate:

```text
OWNER_DECISION=YES
CANON_UPDATE_REQUIRED=YES
IMPLEMENTED=NO
DEPLOYED=NO
LIVE_CHANGE=NO
```

# 63. OWNER authorization / technical readiness split and bounded self-recovery — OWNER DECISION 2026-11-04 (Issue #415)

Current writer/recovery inventory exposed one overloaded physical mainnet gate
used by OWNER authorization, runtime health, diagnostic and safety writers.
Canonical target:

- ARCH §54 — OWNER_AUTHORIZED vs TECHNICAL_READY vs derived EFFECTIVE_NEW_ENTRY;
- TRADING_CONTOUR §4.12 — same-scope automatic technical resume semantics and
  hard negative conditions;
- DEVELOPMENT_RELEASE §53 — Recovery Supervisor/Broker, RECOVERY_CLASS, bounded
  restart/reconcile and required tests;
- GLOSSARY §42 — stable terminology;
- CURRENT_PROJECT_MAP — implementation status/evidence.

Existing §51 Service Start Broker remains START-only; Recovery Broker is a
separate future capability and does not silently expand existing privilege.
Deploy/release change still never auto-arms LIVE. Existing position/Exit
ownership remains independent from NEW Entry technical readiness.

Active document set, pre-read routing and Project Source bundle are unchanged;
README/AGENTS/Project Instructions therefore do not change in this changeset.

Status: CANON update only; IMPLEMENTED=NO; DEPLOYED=NO; LIVE_CHANGE=NO.

# 64. Scoped Entry admission / independent incident repair — OWNER DECISION 2026-11-04

- TRADING_CONTOUR §4.13 — exact required Entry dependencies, Strategy decision
  vs execution admission vs incident history, minimal block scope, historical
  close vs current exposure, expiry/no late replay and visible verdict contract.
- ARCH §55 — BEFORE/AFTER capability matrix and single classifier/transition
  owner boundary, no lost protection/Exit/notification capabilities.
- GLOSSARY §43 — ENTRY_BLOCKER, ENTRY_PREPARATION_WAIT, NON_BLOCKING_INCIDENT,
  affected scope.
- OBSERVATION_ANALYTICS §7.6 — persistent visibility/delivery without raw-count
  global financial blockade; calm preparation and one progress display owner.
- DEVELOPMENT_RELEASE §54 — shadow/consumer migration, required negative/race/
  PostgreSQL tests, no manual gate/ACK/history bypass.
- CURRENT_PROJECT_MAP dated 2026-11-04 scoped-admission checkpoint — current
  aggregate blocker finding and IMPLEMENTED/DEPLOYED=NO distinction.

Current P90 notification waiver limits (10 USDT, isolated1x, MAIN20/SUB30)
and explicit OWNER ARM remain unchanged. This decision does not assert safe
current exposure from an old close row and does not fabricate historical facts.
Active 11-document bundle, paths/pre-read/routing unchanged; bootstrap files
and Project Instructions therefore remain unchanged.

## 65. Single-modal ARM registry

Current owners: TRADING_CONTOUR §4.15, ARCH §57, OBS §7.8 and DEV §55.
Dated forensic detail remains in Git history.
## 66. Gateway-ready release — OWNER DECISION 2026-11-05

ARCH §58 owns preserved-source correction/finality/retry capability matrix;
TC §4.16 owns five-step acceptance and separate financial ARM; OBS §7.9 owns
preparation outcomes; GLOSSARY §43.1 defines ClosedCandleCorrection; DEV §56 owns
migration/testing/release; MAP records dated independent production evidence.
Current bundle remains11; routing/mandatory pre-read unchanged. No bootstrap
change or new Project Source file. Approval is not deployed readiness.

## 67. Resolved REAL mutation latch recovery registry

Current owners: TRADING_CONTOUR §4.17, ARCH §59 and DEV §57. Recovery never
implies automatic ARM or invented Exchange history.
## 68. P90L90 maker Entry/Exit research registry

Exact results, hashes, limitations and follow-up gates belong to
RESEARCH_COMPUTE §22.3. They remain research-only and grant no Strategy,
runtime, DB, Exchange or LIVE authority.
## 69. PostgreSQL-first Observer / scoped Entry-Exit recovery — OWNER DECISION 2026-11-07 (Issue #470)

- **ARCH §60 — canonical owner** структуры потребителей, физической
  ответственности MarketSource, PostgreSQL-first источников, отдельной
  existing-position-first reconciliation, scoped recovery и сохранения
  финансовых gates. §48.4 (общие закрытые свечи) и §54–56
  (current permissions/scoped admission) читаются совместно с §60;
  старое требование монолитной `Observer READY` для OWNER ARM
  заменяется доказательствами реально требуемых зависимостей.
- **TC §4.18** — точное Entry/Exit/Execution поведение:
  действующий EntryPlan/ExitPlan, actual market facts, подписанный
  Bybit account proof, physical capital/slot/initial protection,
  historical analysis/backfill без позднего исполнения сигнала,
  account-specific negative admission и отдельный financial ARM.
  §4.13–§4.17 не удаляются; гарантия current safety сохраняется.
- **OBS §7.10** — operational MarketSource duty: сначала
  canonical PostgreSQL, затем bounded approved Bybit Public REST
  gaps; native `publicTrade` с durable exact journal при
  подтверждённой необходимости, per-source/symbol/consumer status
  и отказ только по affected dependency, сохранение Exit.
- **GLOSSARY §44** — точные Provider и Required Data Manifest,
  durable native journal, bounded source gap, position-first
  reconciliation и scoped Observer readiness без «живого
  источника» неопределённого происхождения.
- **DEVELOPMENT_RELEASE §58** — проверенная migration/actor/backup,
  RED/GREEN native/PG16/WS/Bybit reconciliation, shadow parity,
  scope/consumer change, GitHub/source/loaded exact release,
  staged runtime proof и отдельный OWNER ARM.
- **CURRENT_PROJECT_MAP** dated 2026-11-07 — до implementation
  отличает owner-approved canonical target от installed/loaded
  прежнего Observer. GitHub Issue #470 — durable task checkpoint;
  PR #484 — только typed IPC diagnosis, **не** вся замена.
- `SECOND48` = точные HARD_STOP 2/48/48 применимой StrategyVersion;
  `PREV7D` = required closed candle geometry, **не** 7-дневная
  гарантия every raw `publicTrade` `execId/seq`.
  История необходима локально до принятия решения и
  при восстановлении для анализа, но не становится
  запоздалым real order.

Документы не переименовываются и не дробятся; current Project Source
остаётся из **11 файлов**, обязательный base/routed pre-read, пути,
README/AGENTS и текст ChatGPT Project Instructions не меняются,
поэтому bootstrap/Source UI не требуют новой версии. Approval
разрешает CANON change, но **не** автоматически включает LIVE,
обходит PostgreSQL actor gates, объявляет код внедрённым или снимает
текущие SUB source/Execution safety blockers.

`OWNER_DECISION=YES`; `CANON=AFTER MERGE`;
`IMPLEMENTED=NO`; `DEPLOYED=NO`; `RUNTIME_VERIFIED=NO`.

## 70. Exact P90 SUB native TakeProfit closed recovery — OWNER DECISION 2026-11-08

Owner approved the narrow extension of the **existing** resolved-mutation
recovery for independently verified Exchange-resident initial TakeProfit.
Current APT P90 SHORT closed with a proven filled TP order/execution, but its
Bybit-native `orderLinkId` is empty and there is no bot-issued close command.
Do not invent or alter a command; TC §4.17 is the canonical acceptance owner,
ARCH §59 preserves owner/consumer/account authority, DEV §57 owns docs-first
SQL/tests/release, and Issue #470 tracks dated runtime blockers. No StopLoss,
manual or unknown close is admitted; no change of Strategy policy, financial
authorization, source routing, Project Source or bootstrap.
`OWNER_DECISION=YES`; `CANON=AFTER MERGE`;
`IMPLEMENTED=NO`; `DEPLOYED=NO`; `OWNER_ARM=OFF`.


## 71. 2026-11-09 — release deployment authorization separated from financial ARM

OWNER DECISION: remove the second per-commit Issue #291 approval for an authenticated maintenance Release Controller invocation. DEV §50.5/§50.5.1 owns the changed process: exact protected GitHub main/CI/scope, verified baseline and actor, backup/rollback, durable audit, no automatic source-sync deploy, native writer one-writer/GAP/cutover guarantees. Financial OWNER ARM/LIVE and Exchange mutation gates remain separately owner-controlled. `CANON=AFTER_MERGE`; `IMPLEMENTED=NO`; `DEPLOYED=NO`; `RUNTIME_BEHAVIOR_VERIFIED=NO`. No documentation topology or Project Source change.

## 72. Единый MarketSource и согласованная PostgreSQL-витрина для всех торговых потребителей — OWNER DECISION 2026-11-10 (Issue #470)

Владелец **уточнил уже утверждённый вариант Б**: не достаточно хранить raw trade и closed candles в PG, пока Entry/Exit/Execution/Position/MAYAK независимо получают текущие рыночные факты другими public Bybit соединениями. Один общий физический MarketSource producer собирает approved union of required public market facts, persist-once, публикует один transaction-consistent `publication_id`/as-of slice с точными per-feed epochs/watermarks/quality/coverage; все внутренние trading-decision consumers читают его и immutable referenced факты из production PostgreSQL. Цель ~1 секунда на обновление витрины, но **не прореживание** отдельных publicTrade и не принудительное каждосекундное обновление закрытых candles/OI/funding. Approved REST gap repair принадлежит producer. Signed Bybit Private account/position/fill/protection truth остаётся отдельным независимым источником Exchange safety.

**Authority/routing:** ARCH §60.5 — единственная архитектурная owner/consumer и snapshot identity; TC §4.19 — Entry/Exit/Execution market-decision semantics; OBS §7.10.5 — acquisition/journal/publication/freshness; GLOSSARY §45 — термины; DEV §59 — phased migration, verification and release; CURRENT_PROJECT_MAP 2026-11-10 — service-by-service BEFORE→AFTER plan and current observed status. Existing ARCH §48.4/§60.1–60.4, TC §4.13/§4.18, OBS §7.10 и DEV §50.4/§58 продолжают действовать.

Existing Issue #470 remains the task, its owner-stated 7-item priority and already started native PG delivery are preserved. This documentation revision does not supersede unfinished original OPEN-position Exit/MFE recovery or allow competing deployment, Strategy version changes, auto-arm, removal of safety owners, or blind disable of old public capture before equivalent PG consumer path is proven.

**Source topology:** no new docs, no path changes, same 11-file Project Source bundle, same base/routed pre-read, same root README/AGENTS entrypoints and Project Instructions bootstrap. `OWNER_DECISION=YES`, `CANON=AFTER_MERGE`, `IMPLEMENTED=NO`, `DEPLOYED=NO`, `LIVE_CHANGE=NO`.

**Постоянный readiness roadmap (2026-11-10):** `CURRENT_PROJECT_MAP` содержит стабильные ID **R00–R14**, поимённые market/trading service BEFORE→AFTER, PASS blockers, milestones MS0–MS6 и начальные доказанные статусы. DEV §59.1 владеет шестиколоночным `C/M/I/T/D/R` отчётом в каждом последующем owner status update; проверенная смена статуса должна иметь fresh evidence, а не память. Это **не** новый документ/Project Source файл, не отдельный Issue и не утверждение, что future deployment состоялся.


## 73. Текущий пятисимвольный MarketSource scope — OWNER DECISION 2026-11-10 (Issue #470)

Владелец исправил прежнее ошибочное расширение до 20: **сейчас только пять торгуемых symbols** `APTUSDT, ARBUSDT, DOTUSDT, INJUSDT, LTCUSDT` должны включаться в *новый* общий публичный capture/ingest/publication и R01–R05 source-only работы. Будущие инструменты — исключительно после нового прямого owner instruction. Архитектурная масштабируемость не является разрешением заранее запрашивать, хранить или расширять raw/compact data. ARCH §60.5 владеет целевым owner/consumer contract и scope correction; OBS §7.10.5 — capture/quality; DEV §59 — staged migration/verification; MAP — dated identity, R01–R14 operational delta. TC §4.19 trading semantics без изменений.

Существующий MAYAK в прежней R01 инвентаризации физически обслуживал 20-symbol observational context. Эта историческая capability **не объявляется удалённой** и не отключается данным пятисимвольным scope clarification: прежде полного R11/R14 нужна доказанная BEFORE→AFTER замена либо отдельное owner-approved сокращение с сохранением нужных потребителей. Five-symbol source code/CI ≠ full-universe runtime migration. Mainnet, Exchange, signed private state, OPEN Exit/SL/TP, original native journal, source-gap/recovery и release/ARM gates не изменяются.

**Documentation maintenance:** current document set/paths, base/routed pre-read, root README/AGENTS, Project Instructions и Source file count (11) не меняются; новый отдельный canonical file не создаётся. Исторические MAP/Issue R01 checkpoints сохраняются как датированные evidence, приоритет нового intent отслеживается здесь и в Issue #470. `OWNER_DECISION=YES`; `CANON=AFTER_PROTECTED_MERGE`; `NEW_PRODUCER_FIVE_SCOPE_ONLY=YES`; `MAYAK_BROAD_REPLACEMENT_VERIFIED=NO`; `DEPLOYED=NO`; `LIVE_CHANGE=NO`.


## 74. R01 exact MarketSource feed quality contract и порядок roadmap — OWNER DECISION 2026-11-11 (Issue #470)

Владелец разрешил инженерно определить для **действующих пяти symbols**
точные `freshness_seconds`, `required`/optional, обновление и
bounded lookback из проверенных действующих consumer/readers; не переносить
старые R1/P90/Strategy торговые TTL или параметры в новую policy.
Канонический owner quality/retention/capture — OBS §7.10.5.1,
машинный source-controlled contract —
`operations/monitoring/required_public_feeds.json`; DEV §59.2
владеет строгим этапным R00–R14 execution gate и отличием
GitHub source artifact от установленного operator readback.
Историческое evidence/current runtime — MAP/Issue #470. Это
изменение **не** расширяет approved five-symbol capture scope,
не замещает existing MAYAK 20 symbols, не устанавливает config
автоматически, не запускает WS/REST/PG writes и не разрешает
финансовый ARM/Exchange mutation. Readiness требует отдельной
physical filesystem и release/rollback приёмки. Current docs
set, active source bundle (11), mandatory pre-read, root README/AGENTS
routes и Project Instructions не меняются.

## 75. R04 scoped optional public-feed failure isolation — OWNER DECISION 2026-11-11 (Issue #470)

Владелец разрешил продолжение roadmap после R03: один native MarketSource producer/writer сохраняется, но optional SPOT/topic/REST failures изолируются с durable scoped GAP/NO_DATA/STALE/NOT_LISTED и epoch/recovery evidence; исправная обязательная LINEAR original trade и R03 candle/Observer continuity не останавливаются глобальным отказом необязательного источника. **Source/quality owner:** OBS §7.10.5.2. ARCH §60.5 остаётся owner единой producer/consumer границы, OBS §7.10.5.1 задаёт per-consumer required/TTL, DEV §50.5.1/§59 — negative tests, PG/WAL/backup, release and rollback. GLOSSARY §45 определяет общую MarketSource identity; dated facts — MAP и Issue #470.

Нельзя включать R04 source union, R05 publication, новые монеты, второй writer, automatic LIVE/Exchange mutation или отключать существующий MAYAK 20 symbols по одной редакционной правке. До физической активации обязательны негативные SPOT/topic/REST cases, disposable PG16 scoped quality evidence, measured disk/WAL/backup pressure и runtime parity LINEAR/Observer. Документный состав 11 файлов, пути, pre-read, README/AGENTS и Project Instructions не меняются. OWNER_DECISION=YES; CANON_AFTER_MERGE=YES; R04_IMPLEMENTED=NOT_VERIFIED; R04_DEPLOYED=NO; LIVE_CHANGE=NO.

## 76. MAYAK 20→7 observation-panel reduction — OWNER DECISION 2026-11-11 (Issue #470)

Новое прямое решение владельца **заменяет прежний запрет урезать существующий 20-symbol MAYAK без отдельного owner decision**. Future installed MAYAK observation panel: `APTUSDT,ARBUSDT,DOTUSDT,INJUSDT,LTCUSDT,BTCUSDT,ETHUSDT` (7). Исторический BEFORE=20 сохраняется как lineage; 13 неприоритетных inputs не требуются для нового MAYAK AFTER. Exact owner/consumer, quality, breadth/anchors и исключения — OBS §7.10.5.3, архитектурная граница — ARCH §60.5.1, release/storage/actor — DEV §59.3, факты/статусы — MAP и Issue #470.

Это не добавляет BTC/ETH в **пятисимвольный native MarketSource R01–R05**, не отменяет обязательства независимых trading/Exit/Position/Safety consumers, не даёт права удалять исторические записи, архивы, WAL или audit по одному owner scope решению. Разрешение терпеть свободные 19 ГБ не заменяет проверку PostgreSQL+WAL+backup+rollback перед физической активацией R04. R05 и LIVE без изменений; source code/CI не равны DEPLOY/RUNTIME VERIFIED.

No new current docs, changes to Project Source set (11), paths, pre-read, root README/AGENTS or Project Instructions bootstrap. `CANON=AFTER_PROTECTED_MERGE`; `MAYAK7_SOURCE_IMPLEMENTED=NO`; `MAYAK7_RUNTIME=NO`.

## 77. R04 owner-approved bounded storage proof for physical source cutover — 2026-11-11 (#470)

Прямое решение владельца разрешает R04 five-symbol full public union с bounded **пост-cutover** измерением нового PG/WAL/backup growth вместо неопределённого ожидания предрелизного суточного роста, при наличии текущего rollback, signed MAIN/SUB flat/protection, 10 GiB minimum data-disk safety reserve after backup и exact one-native-writer GAP/Observer gates. Единственный owner этого R04 исключения — OBS §7.10.5.4; storage/release actor gates по-прежнему ARCH §48 / DEV §50.5.1, §59. Если post-cutover rate/headroom или source/Observer parity не доказаны, R04 нельзя закрывать. OWNER DECISION не включает R05, LIVE, data purge или второй writer. Состав current docs/Project Source, pre-read/routing/bootstrap не меняются.

## 78. R04 owner storage acceptance scope and move to R05 — OWNER DECISION 2026-11-11 (#470)

Позднее прямое распоряжение владельца уточняет INDEX §77 / OBS §7.10.5.4: для уже работающего R04 оценённый риск хранения принят владельцем и не должен повторно превращаться в самостоятельный root-disk STOP или задание ChatGPT на volume expansion/PG relocation/retention cleanup. **Canonical owner** ограниченного исключения — OBS §7.10.5.5; последовательность C/M/I/T/D/R и необходимость отдельного checkpoint перед R05 — DEV §59.2; фактическое evidence — Issue #470 и датированный CURRENT_PROJECT_MAP. Общие правила fail-closed/Exchange/safety, source integrity, rollback, отсутствие фиктивных фактов и отдельная приёмка физических R05 writes не отменяются. Новый R05 publication по-прежнему должен пройти защищённый source/test/deploy/runtime путь; LIVE выключен. Нет изменений 11-file current doc set, путей, pre-read, routes, README/AGENTS/bootstrap.

## 79. R06 future published-boundary bootstrap instead of full old replay — OWNER DECISION 2026-11-12 (#470)

Для R06 владелец явно утвердил single-pass новую `MarketPublication` + полный current 5m/15m/ATR seed + positive/negative source parity + новый no-order decision checkpoint по будущей полностью закрытой 5m границе + controlled cutover/rollback. Full historical entry replay старой native-сессии **не является** mandatory. Architecture остаётся ARCH §60.2.1/§60.5 и TC §4.19, конкретный owner этого уточнения — OBS §7.10.5.6, release/actor — DEV §59.4, текущий source/runtime evidence — Issue #470 и датированный MAP. Ни technical ACK, ни старые Engine/P90 checkpoints не могут подменять новый источник. Сначала потребительская эквивалентность и no-order/signed safety, потом физическое переключение; при недоказанной замене HARD_STOP. Пять native symbols, current 11 canonical docs и Project Source set, обязательные paths/pre-read/routing/README/AGENTS/Instructions без изменений. LIVE/R07 не разрешены.

## 80. Production PostgreSQL minimum: current Strategies only by default — OWNER DECISION 2026-11-14 (#642)

- **Default invariant:** production PostgreSQL contains only the minimum data
  independently proven necessary for the currently canonical, non-retired
  Strategy/Version/Activation set and any still-open/pending Exchange
  obligations owned by it. Retired Strategy/research/debug history,
  redundant views and extra raw horizons have no implicit retention right.
- Any longer/deeper/wider retention requires a **separate explicit owner
  decision** naming exact data class/table(s), consumer/reason,
  horizon/cutoff, maximum storage budget and purge/compaction rule. Without
  such decision, excess data are retirement candidates after ordinary
  FK/consumer/actor/mutation safety checks.
- The current 2026-11-14 instance is P90L90 MAIN/SUB and its exact
  source/Strategy/Entry/Exit/Execution/safety/recovery dependencies; this
  generic rule follows future current Strategies and is not permanently tied
  to P90L90 or five symbols. Owner selected all eight former-system retirement
  groups under that rule.
- **CANON owner:** ARCH §61 (generic current-Strategy-only retention invariant,
  scope, preservation, before/after, 8 retire groups,
  required preflight, physical reclaim); GLOSSARY §46 (terminology).
  No new Entry/Exit economics or LIVE permission; trading-specific original
  dependency remains TC §7.6 and §4.18, OBS §7.10 and ARCH §60.
- **Execution owner:** DEV §§5.1, 14.2–14.2.1, 19, 48.3, 49, 50.4–50.5; DB/source
  consumer retirement, restored backup, signed Bybit open-position scope,
  exact actor/permissions, R11 deletion/R12 physical reclaim/R13 >=7d
  observation. No arbitrary tool-policy/privilege bypass.
- **Current SQL status at owner decision:** source GitHub main
  `7f33f3ae2e06d807115864169af3a3a63a1a66c4`, installed runtime
  `99a1ba4c16edbe5cb32022addf6c52888574716d` (pre-publication
  snapshot); owner approval YES, but production SQL purge NOT STARTED,
  reclaim 0 bytes, backup full restore and independent Bybit protection
  NOT CHECKED/PASS. The legacy P90 diagnostic StrategyActivation enabled
  rows require consumer classification before retirement.
- **2026-11-14 owner follow-up — exact offline context-only R12:**
  ARCH §61.4 permits one guarded `VACUUM FULL` of 450 Dispatcher and 450
  MAYAK linked contexts after the independent isolated PostgreSQL 16
  complete affected-row restore with 718 event links, SHA256/full-row
  fingerprint proof and scratch-restart verification. This is a scoped
  physical-only maintenance exception, not a full production-cluster restore
  waiver for DEV §49, financial/P90 data deletion, DB relocation or LIVE.
  Required execution evidence and before/after physical bytes: Issue #642;
  root-free, exact actor/permissions, no current writer and rollback gates
  remain mandatory. No Source files, pre-read paths or routing changed.
- **2026-11-14 next P90L90-only R12 owner continuation — market_minutes:**
  ARCH §61.5 separately permits only one physical
  `VACUUM (FULL, ANALYZE) analytics.market_minutes` after independent
  scoped PostgreSQL 16 backup/restore of all 483,770 protected minute
  rows, exact seven P90+BTC/ETH cohorts, full-row SHA256 over primary-key
  order, three indexes and verified source continuity. Requires >=2.5 GiB
  root free, WAL/lock gates, Unix+DB postgres exact allowlist, CI-tested
  GitHub-main maintenance code, post-hash plus ext4 physical reclaim QC.
  This does NOT broaden §61.4, permit any protected/native/financial
  data deletion, satisfy full-cluster recovery for other changes or
  authorize Strategy/LIVE/producer restart. Execution facts: Issue #642.
- **2026-11-14 — physical-only MAYAK snapshot R12, continuing owner cleanup:**
  ARCH §61.6 authorizes exactly one independently guarded physical
  `VACUUM FULL` of `mayak_v2.snapshots`, preserving all 7,883 current
  rows (including all 450 FK-pinned snapshot IDs) and every FK/index.
  Nine inbound FK classes; four reference classes each pin 450 IDs.
  Current logical unpinned JSON is tiny, while physical TOAST is bloated:
  no claim that a logical DELETE alone frees ~988MB. Exact isolated
  PostgreSQL16 complete table restore with SHA256/content/PK/links/restart,
  root>=2GiB, WAL check, Unix+DB postgres exact allowlist, bounded lock,
  independent post-SQL/df reclaim QC. No new trading permission or
  authorization for unrelated native/financial data deletion.
- Existing Project Source set remains 11; no current-doc rename/path,
  mandatory pre-read or routing changes. This 2026-11-14 clarification is
  synchronized in README, AGENTS and derived Project Instructions/bootstrap
  under INDEX §17; the owner updates the actual ChatGPT UI copy separately.
  This policy commit alone makes no PostgreSQL, service, Exchange or LIVE
  mutation.

## 81. R07 MarketSource epoch/Consumer atomic handoff — OWNER CONTINUATION 2026-11-14 (#470)

Owner directed completion of the safety gaps identified in R07, with no repeated privilege-role discussions. ARCH §60.5.2 is the sole owner/consumer and separate transaction lock contract; TC §4.19.1 retains actual financial request and independent Exit gates; OBS §7.10.5.7 owns MarketSource writer behavior; DEV §59.5 owns postgres DDL/runtime release sequence, actor/ACL and rollback; GLOSSARY §45 defines Source Epoch Transaction Fence; MAP records dated source/CI/deploy/runtime status; Issue #470 is the single operational checkpoint. The disposable PG16 evidence in PRs #659/#666 does not prove migration has been installed.

No new sixth trading layer, second public writer, Strategy/Exit parameter, source-only→financial bridge, credential, historical rewrite or LIVE-arm. No change to current canonical document set (11), routes, source paths, README/AGENTS or derived Project Instructions/bootstrap. Before any deployed DDL verify effective Unix/DB `postgres` actor separately from application `cripta`, actual rights and permissions; never grant blanket admin privilege to `cripta` to mask an operator error. Source sync != migration != deploy != loaded behavior.



## 82. R11 MAYAK BTC/ETH observational anchors — OWNER DECISION 2026-11-14 (#470)

Exact позднейшее разрешение владельца: `BTCUSDT` и `ETHUSDT` могут входить в **один существующий Native MarketSource и общую MarketPublication** только ради R11 MAYAK reference-market аналитики. Это точечное исключение из прежнего запрета на седьмой/шестой native instrument, а **не** увеличение пяти P90 Strategy/Entry/Exit/Execution symbols, не новый writer и не LIVE. Architecture owner — ARCH §60.5.1.1; stream and consumer ownership — OBS §7.10.5.8; migration/permissions/release — DEV §59.6; current acceptance — MAP/Issue #470. Current Source set 11, path/routing/bootstrap unaffected; root entrypoints/derived Instructions synchronize with this decision. До исходных семисимвольных parity/continuity and source-cutover gates старый MAYAK сохраняется. `OWNER_DECISION=YES`; `CANON_UPDATE=THIS_PROTECTED_CHANGESET`; `IMPLEMENTED/DEPLOYED/RUNTIME_VERIFIED=NOT_CLAIMED`.


## 83. Repository root topology cleanup — OWNER DECISION 2026-11-15 (Issue #153)

Owner установил постоянную цель: repository root не является складом patch/research
artifacts. Нормальная верхнеуровневая структура — system `.github/` и четыре
project roots: `docs/`, target `engine/`, `research/`, `archive/`, плюс
exact root-file allowlist: `.gitattributes`, `.gitignore`, `.python-version`,
`README.md`, `AGENTS.md`, `pyproject.toml`, `uv.lock`,
`bybit_workbench.spec`.

До отдельной миграции `engine/` текущие физические CORE roots
`src/`, `operations/`, `scripts/`, `tests/`, `config/`
сохраняются как migration compatibility и не считаются новой целевой topology. Отдельный `production/` source root retired 2026-11-15: current `dispatcher_v2` консолидирован под `src/bybit_workbench/**`, а retired profile-based `strategy_dispatcher` source сохранён только в `archive/legacy_strategy_dispatcher_source/**`; runtime cutover остаётся отдельным release/deploy действием.
`research_tools/`, `patches/`, `patch_backups/` уже классифицированы как
inactive legacy и архивированы 2026-11-15. Доказанно неактивные legacy
Pxx/EO/SE/ENTRY_BOT/PATCH-like folders уже архивированы; final 2026-11-15 root-file cleanup
переносит old patch/readme/launcher/dashboard files в `archive/legacy_root_files_pre_2026-09-15/**`
с сохранением Git provenance/bytes. После этого tracked repository root содержит только exact allowlist. Unknown root path остаётся
fail-closed и не получает права только потому, что уже физически существует.

Canonical process owner: DEVELOPMENT_RELEASE §50.0–§50.3. Current physical
checkpoint: CURRENT_PROJECT_MAP §19.1. Это решение не меняет торговую Strategy,
runtime/DB/Exchange/LIVE и не утверждает `engine/` migration IMPLEMENTED.


## 84. R11 stream-scoped causal replay ordering — OWNER DECISION 2026-11-15 (#470)

Owner выбрал вариант **A** для физической приёмки R11 MAYAK. Канонический
owner exact replay semantics — `OBSERVATION_ANALYTICS §4.12`: provider
`event_time`/native ordering обязаны быть неубывающими **внутри exact physical
stream**, а независимые SPOT/LINEAR/topic/symbol streams не получают
синтетический global provider-time total order. Их cross-stream replay merge
детерминируется уже durable receiver order (`received_at` / `accepted_at`) и
stable source cursor/identity; exact provider timestamps не переписываются.
`MarketPublication.as_of_second` и replay snapshot time остаются глобально
монотонными; same-stream regression остаётся fail-closed.

Production evidence по R11_REPAIR3/4/5 показало тысячи естественных
cross-stream provider-time interleavings и ноль same-stream regressions;
поэтому это clarification существующей causal owner/consumer boundary, а не
разрешение скрыто выбрать 2–3s holdback. Любой будущий global event-time
buffer/latency threshold требует отдельного owner decision и измеренного
contract. ARCH §60.5 ownership, trading symbols/Strategy/Entry/Exit/Execution,
private safety и LIVE/ARM не меняются.

Cross-contour implementation допускается только после этого canon update,
с тем же `LiveMayakEngine`, backward-compatible durable consumer checkpoint,
tests/CI/protected merge/staged release и новой physical R11 acceptance.
`OWNER_DECISION=YES`; `CANON_UPDATE=THIS_PROTECTED_CHANGESET`;
`IMPLEMENTED/DEPLOYED/RUNTIME_VERIFIED=NOT_CLAIMED_BY_DOCS`.


## 85. R06 -> Universal Entry financial owner handoff — OWNER DECISION 2026-11-16 (Issue #642)

Owner confirmed the next architecture step after the R06 SOURCE_ONLY cutover. ARCH §60.5.3 is the sole intercomponent ownership contract: R06 remains no-order source/candidate owner; account-scoped Universal Entry becomes the producer of real `EntryDecision` and, only after ordinary admission succeeds, `EntryExecutionRequest`; existing R07 remains the source-epoch fence/dispatch consumer of that already-created request.

The handoff is explicitly future-only. MAIN/SUB Consumers maintain a durable financial-promotion baseline while mainnet/permissions/account arms are closed, so pre-arm R06 observations are never replayed into finance. Stale post-arm backlog is skipped fail-closed. The original R06 OFF/no-exposure rule remains a bootstrap/cutover gate, not a permanent prohibition on downstream financial lifecycle after the source checkpoint is established.

Exact routes:
- architecture/ownership: ARCH §60.5.3;
- trading lifecycle: TC §4.19.2;
- R06 observation boundary: OBS §7.10.5.9;
- terms: GLOSSARY §47;
- PostgreSQL/release/migration/actor sequence: DEV;
- current implementation/deploy evidence: MAP §39 and Issue #642.

No current document set/path/routing change: Project Source stays at 11 files. Root README, AGENTS and derived Project Instructions/bootstrap are synchronized in this cycle with the same R06 no-order -> account-scoped Universal Entry pointer. No LIVE/mainnet/execution permission is granted by the documentation changeset.


## 86. Development-delegated P90 OWNER ARM stabilization rail — OWNER DECISION 2026-11-16 (Issue #642)

Owner explicitly directed ChatGPT to run the exact current P90 REAL v3 LIVE
cycle itself during the present stabilization/development work, repair blockers,
re-arm after verified releases and verify a sustained healthy window instead of
requiring a new browser click after every defect. This changes the prior
Dashboard-only authentication-source contract, so it is incorporated through a
protected cross-contour canon+implementation changeset rather than a direct SQL
or maintenance bypass.

Canonical owners: TC §4.15.1 (scope/workflow/expiry), ARCH §54.4
(authorization-source boundary), DEV §51.4.1 (systemd/SentinelX actor/release
rail and disarmed private-runtime -> observer startup barrier), SECURITY
(least-privilege auth boundary), GLOSSARY §40 (term). MAP holds dated
implementation/deploy/runtime evidence. Exact current Strategy symbols,
10 USDT Entry, isolated 1x and 20/30 USDT caps are unchanged. The rail has no
parameter surface for broader risk and expires on owner revocation, completion
of this stabilization cycle or any Strategy/version/account/risk scope change.

Project Source remains 11 files; no paths, mandatory pre-read or routing
change. README, AGENTS and the derived Project Instructions bootstrap are
synchronized only as pointers to this exact exception.


## 87. Directed component compatibility registry — OWNER DECISION 2026-12-04 (#865)

Owner approved replacement of all-to-all release-cohort compatibility with
directed `consumer -> required contract -> provider` verification. This is an
architecture correction required before further implementation of the new
component-compatibility design.

Canonical owners:

- architecture, dependency direction, failure containment and legacy boundary:
  `ARCH §50.1.1`;
- schema/ACL/controller migration, two-PR sequence and acceptance:
  `DEVELOPMENT_RELEASE §50.6.1`;
- stable terms: `GLOSSARY §48`;
- dated physical implementation status: `CURRENT_PROJECT_MAP §42` and Issue
  `#865`.

The provider never validates downstream consumer versions. Code commit/artifact
digest remains release identity, not interface compatibility. Only Release
Controller writes the registry/deployment generation. A mismatch blocks only
the dependent input lane and new dependent financial actions; it does not by
itself terminate unrelated processes. Existing broad cohort digest, historical
commit allowlists and static compatibility JSON are transitional and must not
be extended as new authority.

Implementation uses at most two cohesive PRs: expand+directed migration, then
legacy enforcement cleanup after exact runtime acceptance. Documentation merge
does not create tables, deploy code, restart services, change Exchange/DB/live
state or close #865.

Project Source remains the same 11 files. No file path, mandatory BASE read or
task routing changes. README, AGENTS and derived Project Instructions bootstrap
are synchronized so a new executor reaches this decision before CORE mutation.


## 88. Transitional initial-registry admission — OWNER DECISION 2026-12-15 (#865)

Owner approved a bounded distinction between technical initial-registry
admission and full component compatibility/runtime acceptance. When exact current
artifact identity, actor/ACL/path boundaries and minimal owned function are
proven but old PID/start-time/invocation lineage cannot be reconstructed, the
Release Controller may record `TRANSITIONAL_ACCEPTED` with immutable
`TRANSITIONAL_UNVERIFIED` lineage evidence. `OBSERVED_ONLY`, broken identity,
wrong actor/ACL, forged receipt and unknown mutation remain inadmissible.

Canonical owners:

- stable terms and status meanings: `GLOSSARY §48`;
- admission/architecture boundary and capability matrix:
  `ARCH §50.1.1.1`;
- schema/controller implementation and acceptance: `DEVELOPMENT_RELEASE §50.6.1`;
- A1–A4 activation steps and roadmap relation: `DEVELOPMENT_RELEASE §50.7.1.1`;
- dated runtime evidence and actual production state: `CURRENT_PROJECT_MAP` and
  Issue `#865`.

The 2.3 / RC6 actual 28/28 shadow/parity and 2.4 initial-generation admission
are distinct gates; DEV §50.7.1.1 owns the sequence and evidence boundary.
The transitional status is technical/observational only. It does not widen
contracts, grant readiness/ARM, enable Entry/Execution or Exchange mutation,
replace existing-position protection, or create a second registry writer.
Dependent lanes remain `BLOCKED_INPUT_CONTRACT` until their own directed
contract and behavior gates pass. Full initial-generation and 28/28 acceptance
remain separate terminal evidence; the documentation merge itself changes no
DB, unit, process, Exchange or financial state.
