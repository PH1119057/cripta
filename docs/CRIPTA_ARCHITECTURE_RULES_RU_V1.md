# CRIPTA — верхние архитектурные правила

**Версия:** 3.24
**Дата:** 2026-12-18
**Статус:** верхний канонический архитектурный контракт

**Целевой контракт после OWNER DECISION 2026-12-18:** §62 определяет новую физическую архитектуру взаимодействия пяти торговых компонентов. Прежние описания MAYAK/Dispatcher/Observer/Gateway/IPC и их release topology ниже относятся к действующей legacy-реализации и rollback, а не к обязательным зависимостям целевого контура. Торговая семантика, safety и финансовые gates сохраняются; изменение канона не доказывает миграцию.

Этот документ определяет верхнюю архитектуру и межслойные запреты.
Детали каждого слоя находятся в активных документах из
`docs/DOCUMENTATION_INDEX_RU*.md`.

# 1. Верхняя модель

```text
MAYAK
  ↓
DISPATCHER
  ↓
STRATEGY
 ├─ ENTRY
 └─ EXIT
  ↓
EXECUTION
  ↓
EXCHANGE
```

Верхних уровней пять.

Внутри `STRATEGY` существует компонент материализации планов. Он не образует
шестой верхнеуровневый слой.

Технический поддерживающий контур обеспечивает данные, связь, хранение,
наблюдаемость, lifecycle-контроль, восстановление, UI и аудит, но не является
дополнительным торговым уровнем.

`Risk` не является самостоятельным верхнеуровневым слоем.

# 2. MAYAK

MAYAK независимо и причинно наблюдает внешний рынок.

Он не знает торговый смысл конкретной Strategy, не создаёт `StrategySignal`,
не открывает и не закрывает позиции, не запрещает и не разрешает Entry,
не двигает stop/trailing и не меняет Strategy.

Результат MAYAK — объективные факты/снимки рынка с качеством, свежестью и
происхождением данных.

# 3. DISPATCHER

Dispatcher структурирует объективный strategy-agnostic рыночный контекст и
состояние торговой ёмкости аккаунта.

Он публикует факты `total/equity/used/reserved/free/available`, но сам не
решает, какой Strategy дать капитал, не резервирует его и не создаёт торговую
мутацию.

# 4. STRATEGY

Strategy layer — единственный владелец торгового смысла и lifecycle своих
утверждённых правил.

## 4.1 StrategyCard

`StrategyCard` остаётся пассивной, immutable, утверждённой владельцем и
версионированной карточкой торговых правил.

Она не наблюдает рынок, не является daemon и сама не создаёт рыночный сигнал.

Изменение торгового смысла или числа = новая утверждённая Strategy version.

## 4.2 Strategy Materializer

Внутри Strategy layer существует `Strategy Materializer`.

Он:
- берёт exact immutable StrategyCard/version;
- детерминированно создаёт immutable `EntryPlan` и `ExitPlan`;
- сохраняет exact strategy/version/fingerprint и plan fingerprints;
- публикует планы в устойчивый active-plan registry;
- может выполняться при activation/load/restart/recovery;
- не наблюдает рынок;
- не решает, выполнены ли условия Entry/Exit;
- не имеет права добавлять торговые defaults, отсутствующие в StrategyCard.

Форма реализации Materializer — функция, класс или service — является
implementation detail и не создаёт отдельного торгового слоя.

## 4.3 Ownership Strategy

StrategyCard содержит все торговые параметры конкретного способа торговли,
включая:
- universe/symbols;
- direction;
- Entry/Exit geometry;
- timeframe/depth;
- stabilization/touch/retest/sequence/cooldown/reset;
- MAYAK/Dispatcher context consumption;
- capital amount/allocation;
- leverage;
- execution order policy;
- initial protection;
- hard stop/TP/BE/trailing;
- holding;
- Exit rules;
- hedge policy, если включена.

Ни Materializer, ни Entry, ни Exit, ни Execution не имеют права подменять
отсутствующие Strategy-owned значения скрытыми defaults.

Hedge policy также не отменяет физические ограничения Exchange position mode.
Для одного и того же symbol/account в текущем one-way contract противоположная
real экспозиция не считается независимым hedge: она может неттировать/закрывать
существующую позицию. Такой same-symbol hedge unsupported и обязан fail-closed
до отдельного owner-approved hedge-mode/subaccount/internal-netting contract.

## 4.4 Strategy settings и экспериментальные версии

Decision/execution-affecting настройки конкретной Strategy принадлежат только
её immutable StrategyCard и раскладываются по явным owner-owned policy-блокам:

- entry_policy — условия и параметры Entry;
- touch_policy — касания/retest/cooldown/reset;
- capital_policy — капитал/leverage;
- protection_policy.initial_protection — базовая защитная рамка, известная уже
  при открытии;
- exit_policy — динамические правила сопровождения/Exit;
- lifecycle_policy — hedge и другие сквозные правила;
- MAYAK/Dispatcher context policies — только явно разрешённое конкретной
  Strategy потребление контекста.

Не создаётся отдельный скрытый runtime-мешок strategy_settings, который мог бы
иметь торговый смысл независимо от StrategyCard.

initial_protection и динамический Exit — разные сущности. Strategy может
утвердить базовую защитную рамку для Entry, пока H3/касания/break-even/trailing
или другие правила сопровождения остаются исследовательскими.

Для optional decision/execution setting обязательно:
- явное enabled;
- при enabled=false отсутствуют скрытые торговые числа;
- authoring template не содержит числовых trading defaults;
- при enabled=true должен существовать exact consumer contract;
- unsupported/missing consumer означает fail-closed, а не silent-ignore.

Для lifecycle_policy.hedge дополнительно обязателен совместимый Exchange
position-mode contract. В текущем one-way same-symbol hedge не поддержан:
authoring/materialization/readiness real Strategy обязаны fail-closed, а не
интерпретировать встречный order как hedge.

Неустойчивые параметры сначала принадлежат Strategy Candidate / Strategy Draft.
Для воспроизводимого shadow/MICRO_LIVE эксперимента владелец может утвердить
exact snapshot как новую experimental immutable Strategy version.

Research/example/history не становятся global defaults и не получают торговых
прав без отдельного owner-approved Strategy snapshot.

Legacy immutable StrategyCard не изменяется при появлении новых structural
slots. Compatibility может добавить только инертные enabled=false slots и не
имеет права изобретать числовые значения.

# 5. ENTRY

Entry Engine — универсальный активный исполнитель EntryPlan.

Количество Strategy ему не важно. Он получает активные планы, независимо
проверяет каждый план на причинных данных и при выполнении условий создаёт
strategy-specific StrategySignal, strategy_attempt и EntryDecision.

Entry не арбитрирует торговый смысл независимых Strategy: не выбирает, какая
Strategy «лучше», и не отменяет противоположный StrategySignal только из-за
направления LONG/SHORT. Отдельно, перед real Exchange mutation, physical-slot
admission обязан fail-closed блокировать attempt, который не может получить
exclusive ownership требуемого Exchange position slot.

## 5.1 Real Entry admission: required state, slot claim и capital reservation

EntryDecision=ACCEPTED разрешён только после успешного real Entry admission.

Обязательный порядок:

```text
strategy_attempt
-> required account / position-mode state validation
-> atomic physical Exchange slot claim
-> atomic capital reservation
-> EntryDecision
```

Physical slot claim и capital reservation должны завершаться как единый
all-or-nothing durable admission contract. Implementation lock order должен быть
стабилен и воспроизводим:

```text
1. exact account / instrument / position-mode state validation
2. exact exchange_position_key / slot row
3. capital reservation ledger
4. commit admission outcome
```

Успех:

```text
slot claim success + capital reservation success
-> COMMIT
-> EntryDecision=ACCEPTED
-> EntryExecutionRequest
```

Отказ slot claim:

```text
-> EXCHANGE_POSITION_OWNERSHIP_CONFLICT
-> no capital reservation
-> no EntryExecutionRequest
```

Отказ reservation:

```text
-> slot claim rollback/release in the same admission transaction
-> INSUFFICIENT_AVAILABLE_FUNDS
-> no EntryExecutionRequest
```

Недопустимы durable partial states вида «slot claimed, но admission outcome
неизвестен» или «capital reserved без доказанного slot ownership».

Unknown order/fill state после dispatch не освобождает slot claim или
reservation до reconciliation.

Dispatcher capacity snapshot остаётся advisory fact и не является lock/ledger.

### 5.1.1 AccountStateGeneration для real Entry

OWNER DECISION 2026-10-06: real Entry admission больше не определяется
независимыми wall-clock age gates для reconciliation, wallet и trading capacity.

Private account contour материализует один causal AccountStateGeneration:

COLLECTING -> COMPLETE | FAILED

COMPLETE generation содержит одним поколением минимум:
- exact exchange/account identity;
- wallet/account type и доступный капитал;
- current positions;
- active orders;
- exact position-mode state refs для всех active real Strategy symbols;
- started/completed timestamps и provenance.

Для real Entry используется current latest terminal generation. Новый
COLLECTING не инвалидирует предыдущий COMPLETE: сбор следующего поколения сам
по себе не делает подтверждённое состояние счёта плохим. Новый FAILED делает
account state unusable fail-closed до следующего COMPLETE.

Real admission обязан под account-level lock доказать, что используемый
generation всё ещё current, его capital совпадает с reservation input, а
position-mode ref exact symbol принадлежит этому generation. После этого идут
physical slot claim и capital reservation.

В generation-backed real admission запрещены независимые gates вида
wallet_age=N, reconciliation_age=N и capacity_age=N. Historical /
non-generation compatibility path может сохранять age metadata, но не является
production real-admission authority.

Время остаётся trading/lifecycle semantics только там, где оно физически
значимо: StrategySignal / EntryExecutionRequest validity/expiry, exchange
mutation timeout и иные отдельно канонизированные deadlines.

## 5.2 Physical Exchange position slot и position mode

Логическая независимость Strategy не означает право нескольким Strategy
одновременно владеть одним physical position slot.

Physical slot определяется exact exchange/account/product/instrument/
position-mode identity и имеет один active owner lifecycle.

Для текущего Bybit Unified linear one-way contract допустимо:

```text
position_mode = ONE_WAY
positionIdx = 0
```

Но position mode не считается вечным свойством аккаунта из-за одной исторической
проверки. Fresh Position mode state — обязательная account state для real
activation/re-arm и Entry admission.

Она должна включать, где применимо:

```text
exchange
account identity
product/category
symbol/instrument scope
position mode
positionIdx
observed_at
received_at
freshness
provenance
```

Если mode state unknown/stale:

```text
EntryDecision=STALE_OR_UNKNOWN_REQUIRED_STATE
-> no real mutation
```

Если state свежая, но режим/positionIdx несовместим с утверждённым execution
contract:

```text
EntryDecision=OPERATIONAL_SAFETY_BLOCKED
block_reason=EXCHANGE_POSITION_MODE_MISMATCH
-> no real mutation
```

В текущем one-way contract фактический positionIdx != 0 является lifecycle/
operational fault EXCHANGE_POSITION_MODE_MISMATCH и требует fail-closed +
reconciliation. Execution не переключает position mode автоматически.

Fresh mode verification обязательна минимум при:
- real activation/re-arm;
- добавлении нового symbol в real Strategy universe;
- private-state reconnect/recovery, если continuity не доказана;
- обнаруженном Exchange/account configuration change;
- снятии position-mode-related fail-closed state.

Для каждого production real Entry exact position-mode proof берётся из current
COMPLETE AccountStateGeneration по §5.1.1. Отдельный per-entry
freshness expiry / fresh_until clock не является вторым admission gate.

## 5.3 Decision outcome, request state и lifecycle fault

Каноническая таблица «token -> entity» находится в
docs/CRIPTA_GLOSSARY_RU*.md и является единственным терминологическим
определением этих tokens.

EXCHANGE_POSITION_OWNERSHIP_CONFLICT — штатный fail-closed EntryDecision
outcome при admission conflict. Сам по себе он не является аварией системы.

EXCHANGE_POSITION_OWNERSHIP_INVARIANT_BROKEN — lifecycle fault: уже
существующая durable/runtime/Exchange истина нарушила правило единственного
physical owner.

EntryDecision.EXPIRED/CANCELLED относятся к attempt до принятого request.
После ACCEPTED request использует собственные request-state tokens и не
переиспользует decision-state names.

Blocked Strategy может продолжить жизнь как Analyst counterfactual только по
явно разрешённым причинам и с сохранением exact block reason.

Переход к hedge-mode, internal netting или subaccount isolation является
отдельным owner decision и требует нового canonical/execution contract.

# 6. EXIT

`Exit Engine` — универсальный активный исполнитель `ExitPlan`.

После confirmed open fill создаётся логическая `StrategyPosition`, привязанная
к exact Strategy version, `EntryPlan`, `ExitPlan` и фактическому
exchange/order/fill lifecycle.

Exit Engine получает/claim-ит эту StrategyPosition и сопровождает её только по
exact `ExitPlan`, который был материализован из той же Strategy version.

Entry после confirmed fill сопровождением позиции не владеет.

Exit Engine может сформировать `ExitDecision` для:
- изменения stop;
- изменения TP;
- break-even;
- trailing;
- reduce;
- full close;
- time/geometry/context exit;
- hedge lifecycle,
только если соответствующее действие определено ExitPlan.

Exit Engine не изобретает торговое правило и не заменяет отсутствующее правило
старым default.

Для Strategy, которой разрешена real Exchange mutation, owner-approved
loss-containment contract обязателен. Exact значение принадлежит Strategy и не
является global default.

`protection_policy.initial_protection` должна быть поддержана Execution и
подтверждена на Exchange при открытии/сразу после fill в соответствии с
возможностями адаптера. Real activation/dispatch fail-closed, если обязательная
защита отсутствует, unsupported или её состояние нельзя доказать.

Dynamic Exit может оставаться экспериментальным/disabled, но real position не
может намеренно оставаться без утверждённого loss-containment. Уже открытая
позиция сохраняет exact ExitPlan/protection policy той Strategy version,
которая её открыла, даже если StrategyActivation позже выключена.

Hedge lifecycle исполним только при совместимом Exchange position-mode
contract. В текущем one-way same-symbol hedge unsupported и обязан fail-closed;
встречный order не может молча трактоваться как hedge.

# 7. EXECUTION

Execution — техническая граница биржевой мутации.

Он исполняет уже сформированное решение Entry или Exit и не переоценивает
рынок.

Логически различаются:
- `EntryExecutionRequest` — исполнение принятого EntryDecision;
- `ExitExecutionRequest` — исполнение принятого ExitDecision.

Оба являются видами `ExecutionRequest` и обязаны нести exact Strategy/Plan/
decision/position lineage, достаточную для idempotency, audit и reconciliation.

Execution отвечает за:
- validation identities/fingerprints;
- exchange adapter;
- order preparation/submission;
- idempotency;
- client/exchange IDs;
- fill truth;
- fees/slippage, где измеримы;
- initial protection и разрешённые protection mutations;
- retries без двойной мутации;
- reconciliation;
- durable handoff/recovery;
- technical fail-closed.

Execution не вычисляет H9/H3 как собственную policy и не придумывает
stop/TP/leverage/TTL.

Техническая возможность `EMERGENCY_CLOSE` сама по себе не даёт права её
применять автоматически. Для real Strategy заранее утверждается exact
`lifecycle_policy.emergency_policy` / protection-failure contract:
разрешённое действие, trigger/fault class, timeout/freshness и required
reconciliation. Допустимые действия могут включать повторное подтверждение
initial protection или reduce-only close, но только если они явно разрешены
Strategy policy/owner command.

Lifecycle Supervisor может обнаружить fault и инициировать предусмотренный
operational-safety workflow, но не выбирает emergency action самостоятельно.
`owner kill` останавливает разрешённые новые mutation по своему contract и
не означает автоматическое закрытие уже открытой позиции без отдельного
разрешённого действия.

## 7.1 Owner-controlled execution diagnostics

There are two separate owner-triggered diagnostic capabilities. Neither is a
normal autonomous Strategy and neither may be counted as P90 performance.

**Execution transport smoke** uses the production Execution/private-runtime
adapter directly to prove Exchange order/fill/protection behavior. It does not
create StrategySignal, EntryDecision, EntryExecutionRequest or StrategyPosition
evidence. Exact limits remain owned by TRADING_CONTOUR §4.8.

**Full-contour REAL diagnostic** is different: it deliberately tests the
ordinary production Strategy/Entry/Execution/Exit lifecycle. Its control-plane
click may create only an authenticated diagnostic trigger. A dedicated
diagnostic StrategyCard whose Entry predicate consumes that exact trigger is
the only permitted source of the resulting StrategySignal. Universal Entry,
real admission, Universal Entry consumer, Execution, StrategyPosition and
Universal Exit remain their normal owners.

The full-contour diagnostic MUST:
- use a distinct diagnostic Strategy identity/version and explicit diagnostic
  source marker;
- use ordinary account-scoped binding, capital/slot admission, release-bound
  LIVE-arm, EntryExecutionRequest and reconciliation contracts;
- have owner-fixed bounded risk independent of the production Strategy amount;
- exclude its identity from P90 performance/research semantics;
- deterministically exercise both ordinary Universal Entry and Universal Exit;
- retire its temporary diagnostic Entry permission/LIVE-arm and close the
  global NEW-Entry gate after Entry dispatch or terminal Entry failure;
- fail closed on occupied selected symbol, stale selected-account truth, wrong
  release, missing owner trigger or ambiguous Exchange mutation.

OWNER DECISION 2026-11-01 — the full-contour diagnostic is the single explicit
exception to ordinary dedicated-account exclusivity. It is not a second normal
REAL allocation and does not create a general shared-account mode. Its exact
StrategyExecutionBinding uses allocation mode `SUBORDINATE_DIAGNOSTIC` and may
share only the already dedicated TradingAccount of its exact parent P90 REAL v3
Strategy. The parent `DEDICATED_STRATEGY` binding and StrategyActivation must
remain ACTIVE so account ownership and route identity stay exact.

For deterministic diagnostic v2, the parent P90 execution permission and parent
generic/account OWNER ARM are deliberately NOT prerequisites and remain OFF.
The authenticated diagnostic owner action creates only the exact diagnostic
permission plus release-bound generic/account arm for the selected symbol, then
opens the global mainnet NEW-Entry gate LAST. This prevents unrelated autonomous
P90 Entry while still exercising the real Execution path. Unrelated
account-scoped faults on another TradingAccount do not block the selected
diagnostic account; global faults and faults scoped to the selected account
remain fail-closed.

Once the diagnostic EntryExecutionRequest is dispatched, its temporary Entry
rights are retired and the global NEW-Entry gate is closed. Existing position
ownership and Universal Exit are not disarmed by this transition. After the
exact StrategyPosition is OPEN with confirmed initial protection, the diagnostic
runtime may synthesize only one exact `OWNER_FULL_CONTOUR_EXIT_TRIGGER`
ExitObservation. Universal Exit Engine remains the sole owner of the resulting
ExitDecision; the ordinary Universal Exit consumer remains the sole owner of
ExitExecutionRequest and real close dispatch. Direct Dashboard/control-plane
creation of StrategySignal, EntryDecision, EntryExecutionRequest,
StrategyPosition, ExitDecision, ExitExecutionRequest or trade command is
forbidden.

The diagnostic keeps the same account-scoped capital, physical-slot,
private-state and reconciliation owners; it receives no separate capital pool,
netting right or fallback account. Ordinary Strategies and generic
shared-account execution remain governed by the dedicated isolation rule in
TRADING_CONTOUR §7.3.

Current exact limits and v2 trigger/Exit semantics are owned by
TRADING_CONTOUR §4.8.2.

## 7.2 PAPER / REAL execution-mode invariant — OWNER DECISION 2026-10-06

`StrategyActivation` включает/выключает саму Strategy и её единый
`Strategy -> Entry -> Exit` lifecycle. `PAPER` и `REAL` не являются двумя
Strategy и не имеют права иметь две независимые реализации торговой policy.

Для каждого `strategy_attempt` выбирается ровно одна execution environment:

```text
StrategyActivation=ON
-> same StrategyCard / EntryPlan / ExitPlan
-> same causal market facts/history
-> same StrategySignal / strategy_attempt
-> same mode-neutral EntryExecutionIntent
-> exactly one selected execution environment:
     PAPER  [real execution permission OFF]
     XOR
     REAL   [real execution permission ON + required real gates]
```

Одновременное создание PAPER-position и REAL mutation для одного и того же
attempt запрещено. Переключение execution permission не меняет Strategy
version, Entry formula, Exit formula, geometry, order policy или lifecycle
policy.

REAL имеет дополнительные operational-safety steps, которые не являются
второй торговой логикой:

```text
AccountStateGeneration
-> physical slot claim
-> capital reservation
-> real EntryDecision
-> EntryExecutionRequest
-> Exchange mutation / reconciliation
```

PAPER не имеет права подделывать `EntryDecision=ACCEPTED`, physical slot,
capital reservation или Exchange acknowledgement. Он исполняет тот же
mode-neutral intent через simulation adapter и сохраняет явный PAPER lineage.
Если REAL выбран, но real admission blocked, запрещён silent fallback в PAPER:
фиксируется real block reason, а псевдосделка для этого attempt не открывается.

Exit policy также едина: PAPER и REAL обязаны исполнять один exact ExitPlan
через один Universal Exit decision contract. PAPER adapter симулирует
order/fill/fees, REAL adapter выполняет Exchange mutation/reconciliation.
Отдельный `PaperTradeRuntime` не имеет права владеть альтернативным trading
rule, которого нет в EntryPlan/ExitPlan.

Перед real arm обязателен `PAPER_REAL_DECISION_PARITY=PASS`: на одинаковых
причинных facts должны совпасть Strategy/Plan lineage, direction, Entry
reference/order policy/validity, lifecycle transition и ExitDecision semantics.
Разрешённые различия ограничены real-only account/admission/exchange facts,
exchange/client IDs, фактическим fill/slippage/fees и reconciliation evidence.

# 8. EXCHANGE

Exchange — внешний источник фактической истины об orders/fills/positions,
балансе и ограничениях площадки.

Архитектура выше адаптера не привязана к Bybit.

# 9. Технический поддерживающий контур

Сюда относятся:
- market-data adapters;
- account/private-state sync;
- PostgreSQL;
- active plan/position durable registries;
- atomic capital reservation;
- Lifecycle Supervisor;
- Position Supervisor;
- Monitoring/UI;
- Analyst/Research;
- service/watchdog/recovery;
- operational safety;
- архивирование и аудит.

## 9.0 Presentation UI boundary

OWNER DECISION 2026-10-05: presentation/read-model слой Dashboard физически
и release-wise отделён от trading runtime.

Dashboard presentation/read-model не владеет Strategy/Entry/Exit/Execution,
не меняет решения и не требует остановки trading services при deploy. Он может
иметь отдельную `DASHBOARD_UI_COMMIT` identity и обновляться атомарно при
работающем MICRO_LIVE/LIVE.

В independent Dashboard scope входят static assets и строго read-only
server-side projections/aggregations already-existing runtime/DB facts.
Read-only backend change может перезапустить только Dashboard service.

Authentication, control/mutation handlers, Exchange mutation, gates,
permissions, Strategy/Entry/Exit/Execution semantics и decision-affecting code
остаются частью application/trading runtime и проходят полный release gate.

**OWNER DECISION 2026-11-20 (#871) — permanent Dashboard release independence.**
The static/presentation Dashboard release is a separate versioned component, not a
trading/application release. Exact reviewed UI-only changes and their
**non-executable** tests, documentation and review evidence MUST be eligible for
`DASHBOARD_PRESENTATION_RELEASE` while `mainnet gate=OPEN`, without stopping,
restarting, re-arming, disarming or reloading Entry/Exit, MarketSource,
Dispatcher, MAYAK, Supervisors, Private Runtime or PostgreSQL. The standalone
Dashboard installer preserves independent `DASHBOARD_UI_COMMIT` and immutable
UI hashes; static-only deployment must not restart Dashboard either.

Repository test/documentation changes do not independently grant permission to
deploy an executable component or authorize a FULL cutover. The release planner
must classify the **operational executable diff**, with a strictly reviewed
non-executable path exclusion. Changed trading/control/auth/SQL/systemd/shared
dependencies, unknown paths, or any changed test/data that actually executes
inside a production service are **not** Dashboard-only. A mixed change is
`RELEASE_SCOPE_BLOCKED` until its genuine component owners and compatibility
gates are reviewed; it is never automatic permission for a monolithic trading
restart.

This decision preserves the stronger target in §50.1: independent read-only
Dashboard query process with SELECT-only DB role and separate authenticated
financial control plane. The current combined Dashboard backend remains a
documented transitional implementation; **static release independence does
not yet prove backend process/resource isolation**. DEV §8.1/§50.5/§50.6
own executable release gates, rollback and deployment proof.

## 9.1 Lifecycle Supervisor

Lifecycle Supervisor контролирует сквозную корректность lifecycle, но не
является торговым владельцем.

Единственное каноническое определение обязательной lifecycle-chain хранится
здесь. Другие активные документы обязаны ссылаться на этот раздел, а не
дублировать цепочку.

```text
StrategyActivation
-> EntryPlan + ExitPlan materialized/published
-> Entry Engine consumption acknowledgement
-> StrategySignal
-> strategy_attempt
-> required account / position-mode state validation
-> atomic physical Exchange slot claim
-> atomic capital reservation outcome
-> EntryDecision
-> EntryExecutionRequest                  [only ACCEPTED]
-> Execution acknowledgement / dispatch
-> opening order lifecycle / fill truth / reconciliation
-> StrategyPosition exact binding
-> physical slot ownership binding to StrategyPosition
-> initial protection confirmation / reconciliation
-> ExitPlan exact binding
-> Exit Engine claim / heartbeat
-> ExitDecision(s)
-> ExitExecutionRequest(s)
-> Execution acknowledgement
-> Exchange protection/reduce/close result + reconciliation
-> final flat confirmation
-> physical Exchange slot claim finalization/release
-> capital reservation finalization/release
-> final economics/audit
```

Durable lineage включает, где применимо:
strategy_activation_id, Strategy/EntryPlan/ExitPlan fingerprints, signal_id,
strategy_attempt_id, exchange_position_slot_claim_id, exchange_position_key,
position_mode_state_ref, position_mode_observed_at, positionIdx,
capital_reservation_id, Entry/Exit decision IDs, Entry/Exit request IDs,
client/exchange order IDs, fill/execution IDs, strategy_position_id,
Exit claim/heartbeat и final close/economics refs.

Терминологические определения outcome/request-state/fault tokens находятся
только в docs/CRIPTA_GLOSSARY_RU*.md.

Supervisor обязан выявлять нарушение обязательных handoff/invariants, включая:
- CAPITAL_RESERVATION_STUCK;
- EXCHANGE_POSITION_OWNERSHIP_INVARIANT_BROKEN;
- EXCHANGE_POSITION_MODE_MISMATCH;
- POSITION_WITHOUT_EXIT_OWNER;
- POSITION_WITHOUT_CONFIRMED_INITIAL_PROTECTION;
- потерянный/неподтверждённый required handoff/reconciliation.

EXCHANGE_POSITION_OWNERSHIP_CONFLICT не является lifecycle fault: это штатный
fail-closed EntryDecision outcome до создания real request.

Lifecycle Supervisor:
- не выбирает Strategy;
- не создаёт Entry/Exit decision;
- не двигает stop/TP;
- не закрывает позицию по собственной торговой оценке;
- может зафиксировать lifecycle fault и инициировать только заранее
  предусмотренный operational-safety/fail-closed workflow.

Critical fault обязан иметь durable owner-notification delivery contract:
создание alert/event, повторяемую доставку, acknowledgement владельца либо
явный escalation state. UI alone не считается доставкой. Потеря delivery сама
является operational fault и не разрешает торговую mutation.

### 9.1.1 Multi-account Supervisor coverage — 2026-10-27 remediation boundary

**FINDING (current implementation, not a new trading policy):**
the deployed Lifecycle Supervisor process is MAIN-only: its unit fixes one
`CRIPTA_TRADING_ACCOUNT_ID` and one MAIN credential. The same process
currently performs both account-specific protection/ownership/fault scans and
global cross-account functions (stale-release LIVE-arm retirement and owner
fault-delivery processing). Making two copies of that process is **not** itself
multi-account coverage: a SUB copy must never read MAIN with SUB's
TradingAccount ID, impersonate another account, or independently duplicate
global alert delivery or arm-session retirement.

**Mandatory replacement contract before any multi-account REAL admission:**
- Account-specific lifecycle checks cover **every** independently authorized
  active TradingAccount with the matching AccountConnector, exact authenticated
  Exchange evidence, verified credential provenance and scoped durable faults.
  Freshness, lack of protection, unresolved mutations and Exit owner failures
  cannot be satisfied by the other account's successful snapshot.
- Global delivery/escalation and release-arm invariants have **one explicit
  execution owner**, or proven concurrency-safe exactly-once ownership. A new
  SUB worker must not silently repeat global side effects. Neither a missing
  SUB worker nor its failure may disarm unrelated TradingAccounts by guess.
- **Specific P0 observed in code:** `LifecycleSupervisor._resolve_cleared_faults`
  currently queries every `runtime.lifecycle_faults` row in `state='OPEN'`
  without an account scope. A second account-scoped scan can mark another
  account's fault `RESOLVED` when it is merely absent from that local scan.
  Production multi-account supervision is blocked until fault projection,
  detection, lifecycle IDs, resolution and owner delivery are scoped/combined
  under one proven all-account consistency boundary. Do not solve this by
  duplicating the current systemd unit.
- Entry admission stays blocked for an unproven account. Existing owned Exit
  and recovery remain possible under their current operational-safety contract.
  A Supervisor never creates its own trading/Exit policy or arms LIVE.
- Replacement requires account-local status/audit, restart/reconciliation,
  negative tests for mismatched credentials and account IDs, and
  consumer/reporting parity. Source/code presence and systemd liveness are
  insufficient.
- Old MAIN-only Lifecycle Supervisor must not be retired or declared
  multi-account-ready until the exact consumer/provider tests and deployment
  evidence are PASS. This paragraph specifies a required safety boundary, not
  permission to launch duplicate service instances.

### 9.1.2 Independent read-only safety evidence — account-scope finding

**FINDING:** the installed legacy `cripta-safety-observer.service`
authenticates with a single MAIN credential and cannot be counted as an
independent SUB account evidence source. The per-account private reconciliation
proves account data synchronization, but does **not automatically prove**
the independently owned safety-observer or Lifecycle protection contract.

**Required:** before multi-account REAL enable, identify exact consumer(s)
of the existing safety observer, account-scope its required Exchange facts or
provide a validated equivalent independent per-account reader, preserve
durable alert/restart/audit behavior, and test MAIN/SUB failure isolation.
Do not share MAIN credentials as a substitute for SUB's connector; do not
remove the old producer before its required read consumers have parity.

## 9.2 Position Supervisor

`Position Supervisor` наблюдает фактическое состояние конкретной открытой
StrategyPosition и Exchange state: qty, price, protection, MFE/MAE, geometry,
context, reconciliation.

Он не является владельцем Exit policy.

### 9.2.1 Current legacy observer and retirement gate — 2026-10-27

**FINDING:** the currently installed `cripta-position-supervisor.service`
is bound to MAIN, analyzes historical M3 HOLD profiles and persists
`supervisor.snapshots`, `supervisor.transitions` and related audit context.
This is **not** an implemented two-account Position Supervisor. The canonical
Position Supervisor capability (§9.2) remains required for each relevant
OPEN StrategyPosition and cannot be dropped merely because R1 was retired.

**Before/after ownership:** before = MAIN-only legacy provider of
MFE/MAE, market structure and observation/audit; after = an account-scoped
Position Supervisor or a separately owner-approved equivalent provider with
the same required facts, audited lineage and verified consumers for all
TradingAccounts. Do not disable the legacy provider before proving the
replacement, or invent an Exit rule from former M3 features.

## 9.3 Analyst

`Analyst` выполняет постфактум-аналитику, research и counterfactual
псевдосделки. Он не контролирует оперативную доставку и не торгует.

# 10. Разложение исторического Risk

Отдельного торгового слоя Risk нет.

Исторические обязанности распределены так:

```text
внешний рынок и account-capacity facts -> Dispatcher
Entry conditions и Strategy capital request -> Strategy/EntryPlan + Entry Engine
сопровождение открытой позиции -> ExitPlan + Exit Engine
биржевая мутация и unknown exchange state -> Execution operational safety
сквозная потеря lifecycle/handoff -> Lifecycle Supervisor + operational safety
```

# 11. Исследование не является архитектурой

Любое исследование/backtest/replay/OOS/holdout остаётся evidence до отдельного
решения владельца и новой Strategy/document version.

```text
ИССЛЕДОВАНИЕ / ДОКАЗАТЕЛЬСТВА
-> РЕШЕНИЕ ВЛАДЕЛЬЦА
-> НОВАЯ ВЕРСИЯ STRATEGY / ДОКУМЕНТА
-> ТЕСТ / SHADOW
-> LIVE EQUIVALENCE
-> MICRO_LIVE
-> LIVE
```

# 12. Терминология и изменение архитектуры

Канонические определения находятся в `docs/CRIPTA_GLOSSARY_RU*.md`.

Если термин отсутствует или неоднозначен — Hard Stop.

Изменение архитектуры:

```text
РЕШЕНИЕ ВЛАДЕЛЬЦА
-> ОБНОВЛЕНИЕ КАНОНА
-> АРХИТЕКТУРНАЯ ПРОВЕРКА
-> РЕАЛИЗАЦИЯ
-> ТЕСТЫ
-> GITHUB
-> DEPLOY
-> RUNTIME EVIDENCE
```

Код не является автоматическим источником новой архитектуры.
# 13. Conservation of capability ownership

Разделение ответственности не должно уничтожать системную обязанность.

Если capability удаляется из слоя A из-за правильной ownership boundary, до
decommission обязательно существует одно из двух owner-approved состояний:

~~~text
A. capability больше не нужна проекту -> explicit owner decision + canon removal

B. capability нужна ->
   exact NEW_OWNER
   + canonical contract
   + implemented consumer/provider path
   + migration plan
   + tests/evidence
~~~

Состояние OLD_OWNER=forbidden, NEW_OWNER=conceptually named,
NEW_IMPLEMENTATION=absent не является завершённой архитектурной миграцией.

Для архитектурных ревизий обязательна BEFORE / AFTER CAPABILITY MATRIX.
Потеря owner, consumer path, replay/audit path или operator-visible output для
ранее утверждённой capability означает:

~~~text
ARCHITECTURE_CAPABILITY_GAP=YES
HARD_STOP=YES
CANON_UPDATE_REQUIRED=YES
OWNER_DECISION_REQUIRED=YES
~~~

Особенно это относится к границам MAYAK -> Dispatcher -> Strategy: запрет
Strategy-specific semantics в MAYAK/Dispatcher не отменяет обязанность exact
Strategy владеть своей интерпретацией объективного market context.

# 14. Exchange-time calibration for authenticated Bybit transport

OWNER DECISION 2026-10-07: authenticated Exchange transport must not depend on
raw host wall-clock being numerically close to Bybit at every mutation.

For every mutating Bybit POST:

1. obtain a fresh public Bybit server-time observation;
2. bind that observation to a local monotonic midpoint;
3. derive the signed request timestamp from the Bybit server-time anchor plus
   monotonic elapsed time;
4. keep the existing signed `recvWindow` contract;
5. never retry a mutating POST automatically.

Host NTP remains required operational hygiene and clock-offset telemetry, but a
correctable host-vs-Bybit wall-clock offset is not itself an ambiguous mutation
and must not by itself terminate the private runtime.

The safety boundary applies to uncertainty, not to a correctable offset. If
fresh exchange-time evidence cannot be established, or the probe round-trip is
too wide for the approved uncertainty budget after bounded read-only retries,
the mutation is blocked before send and new Entry is disarmed fail-closed.

OWNER DECISION 2026-11-03 — transient SUB Exchange-time recovery: a failed
read-only Bybit time calibration before any mutation is sent must block that
attempt and retry read-only calibration/reconciliation, but must **not** create
an irreversible account-wide `PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN` latch merely
because of the transient clock uncertainty. Existing durable latches and any
post-send ambiguity remain in force until independently proven resolution.
Every future mutating request still requires its own valid fresh exchange-time
proof; stale or unavailable account snapshots never authorize new Entry. This
change does not open mainnet/OWNER ARM or grant execution permissions.

A pre-mutation safety block and an ambiguous post-send mutation are physically
different states:

```text
PRE_MUTATION_SAFETY_BLOCK
  mutation_sent = NO
  outcome_ambiguous = NO
  new Entry = DISARMED
  runtime restart = NOT REQUIRED

EXCHANGE_MUTATION_BARRIER
  mutation_sent = POSSIBLE / UNKNOWN
  outcome_ambiguous = YES
  reconciliation = REQUIRED
  new Entry = DISARMED
  private runtime restart/recovery = REQUIRED
```

Authenticated GET may retry only under its existing read-safe contract; an
explicit timestamp rejection may use a fresh Bybit-time calibration for that
read retry. WebSocket authentication uses the same exchange-time basis.

This contract changes transport safety only. It does not change Strategy,
Entry geometry, Entry lifetime, Exit, initial protection, stake, leverage or
any trading threshold.

## 46. Exchange-authoritative recovery — OWNER DECISION 2026-10-08

Server restart, deploy, resize and reconnect are normal operational events. Every configured Exchange account connector must obtain a fresh, complete, authenticated and paginated position/order/protection inventory on recovery. Exchange current state supersedes the stale local *current-state projection*, never the durable execution history.

Execution/Lifecycle uses Exchange orderId, orderLinkId and execId to correlate and reconstruct executions, closures, fees and verified P&L. Persist idempotent recovery epochs and before/after deltas. Absence from a complete inventory proves no current position, not no historical fills; missing exit accounting remains UNKNOWN and cannot be invented. New unowned positions are observed without guessed Strategy ownership. An incomplete or unavailable Exchange snapshot must not be treated as an empty account.

Unknown historical outcomes and ordinary closures during downtime must not create permanent global Entry hard stops. Isolate unresolved sent-mutation ambiguity to affected account, symbol, slot, reservation and request; no duplicate Exchange mutation or guessed release of resource ownership. A successful recovery never automatically opens the global LIVE gate. Repeated recovery must be idempotent; distinct connectors are isolated.

## 47. Closed-trade statistics attribution and operator history — OWNER DECISION 2026-10-08

The operator's closed real trades ledger must include all **exchange-evidenced** completed cycles: Strategy-owned lifecycle trades, exact recovered closed cycles, and separate owner/control-smoke trades. Every row carries its actual provenance (`STRATEGY`, `RECOVERED_UNOWNED`, `OWNER_CONTROL` or a separately proven source), exact Exchange execution/order identifiers, verified fee-inclusive result, and explicit unknowns (including unavailable funding). Do not infer Strategy ownership merely from symbol, time overlap, open-order proximity, or the existence of an active Strategy.

**Strategy performance is attribution-gated:** include a trade in the metrics of exactly its proven owning `strategy_id`, `strategy_version` and exact Strategy activation/config identity. An unowned recovery or owner/control-smoke trade is visible in the operator's all-trades history but excluded from every Strategy numerator, denominator, trade count, win rate and P&L (including R1). Each distinct Strategy calculates its own metrics independently. Unknown attribution stays UNKNOWN, never defaulted to R1. Duplicated representations of one Exchange close must be collapsed by stable, exact execution/cycle keys; replay and restart must not double-count.

Closing notifications read from the same durable, deduplicated operator ledger rather than only `position_exit_attribution`. New evidenced closures emit at most one notification per unique cycle, including control and recovered trades, regardless of selected UI tab. Page refresh, restart and reconnect must not replay old closures as new alerts. Notification delivery is separately auditable from verified closure and must not modify Exchange/Lifecycle ownership. No Strategy rules or trading thresholds are changed by this reporting contract.


## 48. Data storage, recoverability and retention — OWNER DECISION 2026-10-16

Production storage must scale to multi-venue observation without turning
PostgreSQL into a market-data lake. Long-term retention is determined by
**recoverability, audit value and exact provenance**, not merely by whether a
fact originated inside or outside CRIPTA.

Every persistent data family must be assigned to exactly one primary storage
class:

1. **CRIPTA_IRREPLACEABLE_DATA** — project-generated or project-bound evidence
   whose exact future reconstruction is impossible or not sufficiently
   guaranteed for audit/recovery. Examples include Strategy/Entry/Exit decisions,
   exact activation/config identity, ownership/lineage, execution attribution,
   operator actions, durable faults/continuity evidence, notification delivery,
   and exact event-linked context needed to explain a real decision. It must be
   preserved durably while required by the project. Old generations may leave
   hot PostgreSQL for verified cold storage, but only with manifest/hash,
   provenance and tested restore.
2. **EXTERNAL_RECONSTRUCTIBLE_DATA** — external market data whose exact required
   range can be re-acquired from an approved source with known semantics and
   provenance. It is cache/input, not permanent production truth by default:
   download/read/derive/research, then expire or delete according to bounded
   cache policy. Research still preserves input provenance, source identity,
   time range and result reproducibility.
3. **EXTERNAL_NON_RECONSTRUCTIBLE_DATA** — externally observed data for which
   exact later reacquisition is unavailable or not sufficiently guaranteed.
   Preserve only the compact exact events/facts that have justified analytical,
   audit or recovery value; do not retain an unlimited raw stream merely because
   it was observed live.
4. **DERIVED_RECOMPUTABLE_DATA** — MAYAK/Dispatcher/analytics views that can be
   deterministically recomputed from retained canonical facts plus exact
   versioned code/config/provenance. The same market fact must not be retained
   indefinitely in multiple full JSON representations. A derived object needed
   as exact evidence for a concrete signal/trade/fault may be promoted into the
   event-linked CRIPTA irreplaceable audit record.
5. **HOT_OPERATIONAL_DATA** — full current market/runtime telemetry required for
   live observation, recent diagnostics, restart/recovery and immediate operator
   work. The default maximum retention of full high-frequency market telemetry
   in hot production storage is **24 hours**. A longer full-fidelity HOT window
   requires a separate explicit owner decision and a capacity justification.

The classification test is intentionally stricter than “our data / external
data”. Exchange facts may still be irreplaceable for CRIPTA when provider
history is limited or exact internal attribution/provenance cannot be recreated.
Conversely, CRIPTA-generated derived telemetry does not become permanent merely
because CRIPTA produced it.

### 48.1 Canonical analytical representation

Long-horizon analytics must use a compact, causal, strategy-agnostic analytical
representation rather than retained full runtime snapshots. For multi-venue
operation its physical grain must preserve at least:

~~~text
observed_minute
venue/source identity
symbol
objective compact market facts/features
quality/freshness
provenance/version/fingerprint
~~~

A CRIPTA cross-venue aggregate may exist as a separate derived object, but must
not erase the venue-level lineage required to reproduce it.

The compact analytical representation keeps the dimensions actually required
for replay/research (for example price path/returns, executed flow, OI/funding,
mark/index/basis where applicable, compact liquidity features, exact liquidation
aggregates/events where available, quality and provenance). It does **not**
require permanent retention of raw public trades, full order-book tapes or
several equivalent MAYAK/Dispatcher JSON payloads.

Higher horizons, MFE/MAE, H3/H9 geometry and Strategy outcomes are recomputed
from canonical facts and exact versioned algorithms when that is sufficient.
Strategy/event-specific geometry or outcome evidence actually used by a real
decision remains in its durable audit lineage.

Exact long-term retention of the compact analytical dataset is a separate
capacity/research decision; this section does not silently establish an
unbounded data lake. Reacquirable heavy external input may follow:

~~~text
DOWNLOAD / STREAM
-> VERIFY SOURCE + PROVENANCE
-> CAUSAL DERIVATION / RESEARCH
-> PRESERVE RESULT + REPRODUCIBILITY EVIDENCE
-> EXPIRE RAW CACHE
~~~

### 48.2 PostgreSQL boundary and duplicate-storage prohibition

PostgreSQL is the operational database, not the permanent repository for
multi-month high-frequency market archives. It owns current state, recent HOT
telemetry and durable queryable project/audit facts that need database
semantics. Older CRIPTA irreplaceable history may be offloaded to verified cold
storage when hot queryability is no longer required.

A single objective fact must have one canonical durable representation.
MAYAK/Dispatcher/runtime may expose multiple live/read views, but this does not
authorize indefinite physical duplication of the same minute/fact in several
large JSONB tables.

Adding a new venue, symbol, observer or context layer must include a storage
budget and class assignment. Capacity planning must assume the configured
multi-venue target, not only the current one-venue load.

### 48.3 Deletion / migration safety

This owner decision defines the target architecture; it does **not** authorize
immediate deletion of existing history.

Before changing or purging current PostgreSQL history:

1. inventory exact readers, foreign keys, append-only triggers and report/replay
   consumers;
2. build/verify the replacement compact analytical path where required;
3. preserve CRIPTA irreplaceable and selected non-reconstructible evidence;
4. prove source/provenance/replay equivalence for data being represented in a
   new form;
5. create and verify the required backup/rollback checkpoint under
   DEVELOPMENT_RELEASE;
6. apply retention/schema migration with the approved DB/filesystem actors;
7. prove reclaimed disk space and runtime/report/research behavior;
8. observe disk growth and retention behavior for at least the first **7 days**
   after cutover before declaring the storage model operationally stable.

No cleanup, PostgreSQL rewrite, service restart, LIVE arm or Exchange mutation is
authorized by this documentation decision alone.


### 48.3.1 P90L90 durable market-data lineage independent of loaded code — OWNER DECISION 2026-10-28 (Issue #243)

This section owns the **storage identity and compatibility invariant** for the P90L90 PAPER causal 5m/15m candle archive and native/Entry restart checkpoints. It does not change Strategy Entry/Exit/SECOND48 economics, ownership or any REAL/LIVE right.

**Separate identities (never alias):** `P90_DATA_LINEAGE_ID` identifies one immutable, content-audited five-symbol causal data lineage (venue/source, instruments, timeframes, original seed provenance, normalized event and geometry/transport schema, exact root digest); `PRODUCER_RELEASE_COMMIT` identifies the Git release that actually committed a new fact or checkpoint generation; `INSTALLED_COMMIT` / `LOADED_COMMIT` identify executable code. The historical SQL `source_commit` fields are **existing per-record release provenance**, not a license to re-label data with the latest `main` commit. Provenance and compatibility identities have distinct persistence and review responsibilities.

**Existing immutable seed:** Preserve all previously committed original P90L90 5m/15m records and five causal/Entry checkpoint identities, timestamps, payloads and their exact original `source_commit` (`ecde51102e4fe624e4b312eca85318540f200229`). Preserve the last committed generation and pending/cursor state. No historical `UPDATE` of bar `source_commit`, candle payload, event timestamp, order, geometry or provenance; no `DELETE`, `TRUNCATE`, reset/reseed or counter rewrite to make a new release appear compatible.

**Compatibility attestation:** A separately versioned, durable, auditable, **append-only** lineage/compatibility record must bind exact `P90_DATA_LINEAGE_ID`, origin release, immutable history digest/counts per symbol/timeframe, checkpoint origin/identity and exact `LOADED_COMMIT` plus schema/consumer compatibility version. Creating the record requires independent exact-history QC and approved actor/migration, reviewed code and targeted disposable-DB regression. It must reject unknown/mixed/partial origins, altered bytes, incompatible effective Entry/Exit/transport schema, cursor gaps and competing registrations; no automatic acceptance merely because the new commit is on GitHub `main` or is a descendant of the seed release. The previously stored version and any superseding attestation must remain traceable. Record the actual producer release of **new** bar events and checkpoint generations without rewriting historical source identities.

**Runtime release transition:** Installed code may consume a prior lineage only after exact versioned compatibility is PASS; the native Observer and activation preflight must independently verify the same compatibility record, all five existing source-backed checkpoints and their reconstructed geometry. Read-only preflight may not lock rows with `FOR UPDATE`; writable event dispatch retains transaction/row-lock atomicity. Release installer must not silently mutate any data provenance as a deployment side effect. Mixed per-event producer versions remain explicitly identified and deterministically verified. Reconnect, partial migration or mismatch fails closed, without PAPER entry or Exchange orders.

**Production gate:** `OWNER DECISION → CANON → reviewed implementation + migration + disposable tests/parity → GitHub main → exact installer/actor/backup/rollback → per-account native causal proof → PAPER activation → runtime behavior evidence`. Until implemented, `P90_LINEAGE_COMPATIBILITY=NOT_VERIFIED` and `PAPER_ACTIVATED=NO`; do not bypass via writable preflight, direct SQL updates, source relabeling, or a reset of historical candles.



### 48.4 Единственный рабочий источник закрытых свечей — OWNER DECISION 2026-10-28 (Issue #243)

**Authority / physical store:** `analytics.closed_candles` в production PostgreSQL — одна общая, ограниченная потребностями активных потребителей каноническая cache-таблица **точных подтверждённых OHLCV closed candles**. Ключ факта: `market_source_id + instrument_id + timeframe + closed_at UTC`, с exact open time, OHLCV, source transport/provenance и версией контракта. Один факт физически записывается один раз и проверяется на конфликт; не допускаются отдельные новые per-Strategy/per-Account физические копии тех же свечей. Эта таблица не заменяет `analytics.market_minutes` (объективные минутные показатели, но не исходный OHLC). Не превращать PostgreSQL в безграничный raw trade/orderbook lake; запрашивать и удерживать только проверенную закрытую историю, необходимую по exact зарегистрированным потребителям, с отдельным контролем ёмкости и retention.

**Owner / consumers:** market-data adapter/наблюдательный контур получает OHLC из утверждённого `MarketSource` (`Venue / InstrumentIdentity`), нормализует UTC, подтверждает closure, coverage и непротиворечивые цены; сохраняет в общий store. MAYAK и Dispatcher могут читать общий store и производные market-context, но Dispatcher не владеет raw candle fetch/physical archive; Strategy/Entry/Exit только запрашивают и читают эту историю и сохраняют **собственные** вычисленные geometry, signal/position и causal processing checkpoints. TradingAccount/connector не создаёт другую копию общих рыночных данных; по настройкам аккаунта разрешается только approved MarketSource с exact Venue/InstrumentIdentity. Нет разрешённого адаптера/проверенного соответствия — `NOT_READY`, не подменять другим источником.

**On-demand warmup/gap recovery:** до первой активации Strategy и после любого pause/restart/connection gap adapter вычисляет точную требуемую историю по immutable StrategyCard/EntryPlan/ExitPlan (все окна, ATR seed и календарные фильтры), читает уже записанный canonical slice и догружает **только недостающее** из approved MarketSource через bounded paginated provider API. Принимаются только fully closed bars, exact последовательность timeframe/UTC и доказанное source lineage; конфликт или incomplete history `HARD_STOP` для соответствующей Strategy. Нет ожидания «проторговки» 9 часов/7 дней после старта, когда исторические closed bars доступны от поставщика. Нельзя искусственно достраивать OHLC из `market_minutes` или неполных ticks и выдавать за exchange-native bars.

**Epoch/cursor boundary:** восстановленные OHLC достаточны только для closed-bar геометрии. Они НЕ доказывают точную последовательность пропущенных `publicTrade` execId/seq. Перезапуск стратегии без открытой PAPER/REAL позиции допускает новый **явно зафиксированный** source/Entry epoch: историческое состояние до границы остаётся audit evidence; до нового доказанного WS/publicTrade cursor не создавать Entry; не симулировать пропущенные кандидаты. Если есть сохранённая позиция, pending trade/command или неполная Exit история, необходим отдельный exact reconciliation/continuity gate без обнуления её состояния. Старые checkpoint нельзя переписывать, backdate или переименовывать для успешного запуска.

**Historical exception / migration:** 17,995 неизменяемых оригинальных свечей `strategy_entry.p90l90_causal_closed_bars` и 5 P90 causal checkpoints из §48.2 — историческое audit/restart evidence с прежним `source_commit`, НЕ второй рабочий writer или source of truth для новых свечей. Перенос потребителей/архива допустим только с сохранением исходных digest, identity и проверенного rollback. Ни одна новая Strategy не должна зависеть от per-Strategy candle store; future closed candles получают одного общего producer-а и не dual-write в P90 archive. Класс исключения и lifecycle старой позиции должны быть доказаны до включения PAPER.

**Release gate:** `OWNER DECISION → CANON → reviewed shared migration + source adapter + startup/restart consumer integration + multi-strategy/no-duplication tests + gap/epoch regression → GitHub main → verified installer/actor → source+DB+runtime evidence → PAPER`. Сама публикация канона не означает, что store создан или Strategy активирована.

## 49. Venue / MarketSource / TradingAccount identity — OWNER DECISION 2026-10-16

CRIPTA separates market identity, private execution identity and Strategy
identity. These axes may be linked, but must not be collapsed into one
identifier.

~~~text
MARKET
Venue -> MarketSource -> InstrumentIdentity -> market facts/context

PRIVATE EXECUTION
Venue -> TradingAccount -> AccountConnector -> private account/execution truth

STRATEGY
StrategyCard -> StrategyActivation -> StrategyExecutionBinding
                                     -> ExecutionLeg -> TradingAccount
~~~

### 49.1 Venue and market-source boundary

Venue is the physical trading venue/protocol on which an instrument exists.
It may be a centralized exchange or a decentralized/on-chain venue.

MarketSource is the exact source of public/objective market facts. One Venue may
have multiple MarketSources (for example direct public feed, approved historical
archive or another provider carrying exact venue-origin data). MarketSource
identity must preserve provider/origin semantics and provenance.

Public market facts are scoped by MarketSource + InstrumentIdentity + event/time
identity, not by CRIPTA TradingAccount. Five Bybit subaccounts therefore consume
the same Bybit public market stream where source semantics are identical; CRIPTA
must not persist five copies merely because five private accounts exist.

Different Venues remain distinct market sources even when prices are highly
correlated. A cross-venue context/aggregate is DERIVED_RECOMPUTABLE_DATA and must
preserve the exact contributing venue/source lineage. This is required for
future divergence, lead/lag, basis and arbitrage research.

### 49.2 TradingAccount and AccountConnector

TradingAccount is CRIPTA's stable opaque identity for one exact private execution
account: CEX main/subaccount or an approved on-chain wallet execution identity.
It is not the venue name, account type, API key, credential name or a composite
such as BYBIT:UNIFIED.

Each TradingAccount carries or resolves, where applicable:

~~~text
trading_account_id
venue_id
external_account_ref
parent_trading_account_id
account_kind
account_type
environment
status
~~~

External/provider account identifiers remain provenance, not CRIPTA's primary
identity. Unknown historical account identity stays UNKNOWN/LEGACY; migration
must not infer a specific subaccount from symbol/time proximity.

AccountConnector is the runtime/config identity that obtains private account
state and/or performs authorized mutations for one TradingAccount. Credential
rotation or connector replacement does not change trading_account_id.
Credentials remain outside durable public/project identity and follow SECURITY.

AccountStateGeneration, wallet/capital state, position mode, reconciliation,
orders, fills, fees, protection, positions and realized account economics are
TradingAccount-scoped facts.

### 49.3 StrategyExecutionBinding and ExecutionLeg

StrategyCard defines trading logic and must not embed the physical account as a
result-affecting Strategy parameter.

A REAL StrategyActivation receives one or more explicit
StrategyExecutionBinding records. A binding maps an ExecutionLeg to an exact
TradingAccount for an effective interval and execution role.

The normal single-venue form is:

~~~text
StrategyActivation -> PRIMARY ExecutionLeg -> one TradingAccount
~~~

A multi-leg Strategy may use multiple TradingAccounts/Venues, for example
arbitrage:

~~~text
StrategyActivation
  -> LEG_A -> TradingAccount on Venue A
  -> LEG_B -> TradingAccount on Venue B
  -> optional LEG_C -> approved DEX/on-chain TradingAccount
~~~

For REAL execution the default isolation contract is DEDICATED_STRATEGY:
one TradingAccount is not concurrently shared by independent REAL
StrategyActivations. Shared-account netting/allocation requires a separate
owner-approved contract. This restriction does not prevent one Strategy from
owning multiple TradingAccounts as distinct ExecutionLegs.

PAPER has no real TradingAccount mutation rights; a simulated account identity
must never be accepted as evidence for REAL admission.

### 49.4 Account-scoped physical keys

Any physical position/order/execution identity that is not proven globally
unique by provider contract must be scoped by Venue and TradingAccount as
required. A physical position slot is conceptually identified by at least:

~~~text
TradingAccount
product/category
InstrumentIdentity
position mode / positionIdx
~~~

exchange_position_slot_claim_id remains the immutable identity of the claim
event/ownership record. A semantic exchange_position_key must not collapse
different TradingAccounts into the same physical slot.

Likewise Exchange orderId/execId uniqueness must not be assumed outside the
exact provider/account scope. Adapter contracts must state the required
uniqueness scope.

### 49.5 Storage consequence

MarketSource data and TradingAccount private data have independent storage and
retention lifecycles.

- public market analytics grain is MarketSource + InstrumentIdentity + time;
- private account state/audit grain includes TradingAccount;
- Strategy trade/audit lineage references both the consumed market evidence and
  the exact TradingAccount/ExecutionLeg used for REAL execution;
- account count must not multiply stored public market telemetry;
- venue count may multiply venue-specific market facts because those differences
  are analytically meaningful.

ARCH §48 storage/recoverability rules remain controlling. This section changes
identity/ownership only and does not authorize DB migration, deletion, deploy,
LIVE arm or Exchange mutation.

**Legacy-to-multi-account rollout — OWNER DECISION 2026-10-27.**
Historical single-account R1 rows can stay in their real historical account
and remain read-only legacy evidence. Adding SUB accounts must not require
retroactively inventing StrategyExecutionBinding, splitting old trades, or
reassigning their physical account. The new private state key includes the
actual TradingAccount, while net performance remains aggregatable by exact
Strategy and account. The temporary offline infrastructure migration is
authorized only under `DEVELOPMENT_RELEASE §48.2.1`; it is neither loss of
historical data nor proof that multi-account execution fan-out is implemented.
A provisional `OWNER_ASSERTED_PENDING` provider UID never itself verifies a
mounted exchange key or confers new REAL permission.

### 49.6 Independent Strategy configurations and multi-account fan-out — OWNER DECISION 2026-10-20

Strategy duplication is a **creation-time UI operation** ("create based on"), not an
inheritance relation between running strategies. Saving a copy creates a new
strategy_id and separately versioned StrategyCard/configuration snapshot even if
all logic parameters match. Origin/version lineage is audit metadata only;
changes to the source Strategy never silently mutate its independently saved
descendants. Strategy display name is operator-friendly, not a primary identity.

One StrategyActivation MAY select many authorized StrategyExecutionBindings,
each identifying an exact TradingAccount and AccountConnector. Its approved
EntryPlan may fan out to eligible accounts, producing separately identifiable
per-account execution requests, orders, protection, position lifecycle and Exit.
It does not imply atomic multi-Venue fills or synchronized hedge/arbitrage.
An AccountConnector is technical transport/adapter identity, NOT a pooled
balance; financial isolation is keyed by TradingAccount. The same TradingAccount
MUST NOT concurrently serve two independent REAL StrategyActivations. One
Strategy may have multiple accounts, including several subaccounts at one Venue.

A Strategy configuration owns permitted instruments, stake sizing, leverage,
capacity/concurrency, direction and separately approved one-way/hedge rules.
There is NO universal "one instrument per Strategy" or "one position per
connector" limit. Effective admission enforces the exact account + instrument +
exchange position-mode/side physical slot and the Strategy-owned policy; existing
physical slot ownership is not discarded. One-way must not create a second
independent overlapping position for the same slot. Opposite LONG/SHORT
execution is allowed only with explicit Strategy hedge policy AND proven
account/venue support. Execution checks margin, leverage, capacity, available
capital and exchange-supported protective orders per account, without altering
Strategy entry decisions. Failure at one permitted account never fabricates
success at another.

Every physical position/order retains exact StrategyActivation, configuration
fingerprint, ExecutionLeg, TradingAccount, AccountConnector, EntryPlan and
ExitPlan lineage. Reports attribute net P&L, fees, funding, losses and capital to
both the independent Strategy ID and exact account. Changing only TP/SL,
leverage, stake, permitted coins or connectors in a newly saved Strategy
does not change other Strategy identities or the shared Universal Entry/Exit
Engines. Opening is not reported protected until exchange protection evidence
is confirmed; Exchange stop orders reduce, but cannot eliminate, liquidation,
gap, outage or execution risk.

No creation, copying, binding or release process automatically enables REAL.
New REAL authorization is exact-release, exact-Strategy and explicit OWNER ARM.
This section defines target semantics, not evidence that existing consumers,
schema, adapters or dashboard implement multi-account fan-out.

### 49.7 Внутренний пользователь CRIPTA и владение TradingAccount — OWNER DECISION 2026-10-25 / TARGET CONCEPT

**CRIPTAUser** (`cripta_user_id`) — внутренняя устойчивая, независимая от бирж и API-ключей identity пользователя системы CRIPTA. Один пользователь может владеть множеством TradingAccounts на одной или разных Venues, включая MAIN, SUB и разрешённые on-chain accounts. Один нынешний оператор — начальный случай, не архитектурный лимит.

У каждого TradingAccount должен быть ровно один текущий **внутренний владелец CRIPTAUser** (`TradingAccountOwnership`). Владелец не обязан совпадать с actor, создавшим запись: `created_by` — audit, а не автоматическое доказательство собственности или полномочий. Предоставивший API-доступ человек должен быть вправе поручить подключение; изменение внутреннего владельца — только по явному разрешённому, аудируемому маршруту с сохранением исторической атрибуции. Физические user/ownership таблицы, права и схема переназначения являются отдельной будущей реализацией, не утверждены этим концептом.

Биржевые `isMaster`, `parentUid`, `parent_trading_account_id` — provider provenance, **не отношение владельца продукта CRIPTA**. Регистрация/доступность внешнего SUB не требует, чтобы родительский MAIN имел регистрацию в CRIPTA или принадлежал тому же пользователю. Provenance допускает nullable parent link и точный provider identifier без выдуманного parent TradingAccount. Для иного Venue, не имеющего MAIN/SUB, Bybit-specific parent checks не применяются.

Для каждого нового TradingAccount независимо проверяются authenticated provider identity (fresh signed exchange API read), права на чтение и требуемые торговые действия, отсутствие прав на withdrawal/transfer, уникальность точного provider account mapping, баланс/available margin, позиции/ордера, position-mode/protection и связь конкретного mounted credential с конкретным TradingAccount/AccountConnector. **Нулевой баланс разрешает регистрацию**, но не означает готовность к REAL Entry. Реальные действия отдельно требуют всех существующих admission/LIVE gates.

Внутренний владелец определяет boundary приватных данных и авторизации: wallet/capital, позиции/ордера/fills, Strategy configurations/bindings, net P&L и fee/funding history, уведомления, API/UI и пользовательские отчёты. По умолчанию CRIPTAUser получает доступ **только** к своим TradingAccounts и относящимся к ним операциям; cross-user admin/delegation требует отдельно определённого, авторизованного и аудируемого права. StrategyExecutionBinding должен проверять принадлежность целевого TradingAccount пользователю/допущенной роли. Общие public MarketSource observations сохраняют независимую от пользователей identity и storage grain.

Self-service UI и возможный Telegram-бот в будущем могут управлять onboarding, профилем, счетами и owner-scoped статистикой. Для ввода API Key + API Secret требуется отдельный проверенный secure enrollment в approved secret store; **обычная Telegram-переписка и логи не являются хранилищем ключей**, доступ бота к данным и командам должен быть tenant-scoped, автоматический LIVE запрещён. Реализация интерфейса и credential protocol — отдельное решение.

**FINDING / implementation gap:** нынешний `src/bybit_workbench/account_uid_registration_gate.py` требует зарегистрированный Bybit parent MAIN для SUB. Это не соответствует настоящему TARGET CONCEPT; поправка возможна только как отдельный `core/*` changeset с сохранением точного signed UID/credential attestation, тестами, GitHub PR, безопасным релизом и runtime evidence. Сам этот раздел **не** создаёт пользователей, не меняет PostgreSQL, не разрешает подключение/торговлю и не включает LIVE.

## 50.0 One-time PostgreSQL physical offload — OWNER DECISION 2026-10-18

Approved bounded infrastructure recovery: after safely quiescing all CRIPTA writers and PostgreSQL, preserve the complete current production cluster as a verified cold rollback on the Data SSD, then establish a separately verified minimal operational PostgreSQL on the System SSD. This may precede unfinished R10b/R11/R12 ONLY as physical storage recovery; it does not constitute R11 historical purge, logical retention, historical account reassignment or R12 retirement. ARCH §48–49 remain binding.

Never discard irreplaceable trading, execution, fee, ownership, operator, safety, strategy or event-linked audit evidence. No trading/analytics/statistics source code, Strategy policy or LIVE state changes are approved by this decision. Independence of exchange position/order checks before stopping Exit owner, complete physical rollback, full writer/service/timer inventory, exact actor/path preflight, enough disk headroom, complete minimal-DB consumer contract, permissions and tested recovery are mandatory. Unknowns are HARD STOP. Historical original PGDATA may leave System SSD only AFTER an independently tested complete physical copy is secured; isolated validation copy may be deleted after positive identification and backup verification. Restart only verified services in safe sequence; no LIVE arm. R10–R13 remain open independently.

## 51. Instrument research evidence ledger and coin-card projection — OWNER DECISION 2026-10-21

Исследовательский результат по инструменту — отдельное versioned evidence, **не поле immutable StrategyCard**, не текущая позиция, не live Exchange-trade ledger и не глобальная Strategy policy. Research/Analyst отвечает за точность individual result/params/provenance и его регистрацию по exact InstrumentIdentity. Карточка монеты / InstrumentResearchCardView — **read-only consumer**, показывающий краткую справку и хронологию результатов; её UI не может подтверждать торговую готовность, менять Strategy, включать LIVE либо исполнять ордера.

В отношении ARCH §48 компактные curated records InstrumentResearchRecord, которые должны пережить удаление первичных raw исследований и несут уникальную project decision/evidence value, требуют устойчивого сохранения в CRIPTA_IRREPLACEABLE_DATA-совместимом storage/retention контуре. Большие market-data files продолжают следовать своему external reconstructible/non-reconstructible class; automatic purge не затрагивает этот per-instrument compact ledger. В записи остаются финальные значения, sampling/QC/fee assumptions, UTC interval, method/source fingerprints, correction lineage и явный status ограниченной воспроизводимости после raw purge.

**OWNER DECISION 2026-10-21 (последующее уточнение): единственный постоянный primary store для компактных InstrumentResearchRecord — Git-versioned JSON в GitHub `PH1119057/cripta:main` по пути `operations/dashboard/instrument_research_catalog.json`.** PostgreSQL и Dashboard не являются вторыми writers/stores этой истории; Dashboard и любые API только читают versioned snapshot, установленный с exact verified release. Records, ещё находящиеся в feature branch, не считаются canonical registered. Любая регистрация/исправление публикуется через проверенный Git commit и сохраняет record_id, hash, lineage; старые записи не перезаписываются молча. Raw market-data archives не являются этим store. Git-hosting и release rollback сами по себе не доказывают независимое восстановление: перед purge raw и объявлением irreversible-retention PASS необходим независимый verified backup/export exact JSON и hashes. Конкретные read API/UI, tests, release/deploy/rollback остаются обязательными implementation gates, а не следствием выбора storage. Research mandatory field/record schema и registration gate — RESEARCH_COMPUTE §23; stable terms — GLOSSARY §35. Additive deployment требует DEVELOPMENT_RELEASE gates; docs-only change не затрагивает production database/runtime/TradingAccount.

## 50. Permanent bounded Release Controller — OWNER DECISION 2026-10-30 / 2026-11-03

Release Controller — control-plane capability, not Strategy, Entry, Exit or Execution owner. Permanent bounded SentinelX command may invoke only a uniquely authorized exact-release request, never an arbitrary privileged shell. The original two release purposes below remain separate; independently versioned components and artifact/job separation are defined in §50.1–50.1.2. One stable no-argument controller preserves these distinct release purposes:

- `EXACT_VERIFIED_SOURCE_RELEASE`: existing full application/trading runtime release through the verified full installer;
- `DASHBOARD_PRESENTATION_RELEASE`: independent presentation/read-model Dashboard release through the canonical Dashboard verifier/deployer.

The Dashboard purpose owns no trading/runtime release identity and cannot change Strategy, Entry, Exit, Execution, gate, permission, LIVE-arm or Exchange state. Its baseline and postcondition are the independent `DASHBOARD_UI_COMMIT` bundle identity. Full runtime and Dashboard release purposes share only the bounded approval/audit/lock control plane; their deploy owners and postconditions remain different. Full approval, actor/path and recovery contract belongs to DEVELOPMENT_RELEASE §50.5. Tracking: Issues #288, #381.


### 50.1 Independently versioned service deployment and bounded Dashboard/DB owners — OWNER DECISION 2026-11-18 (#849)

**Mandatory architecture:** Process isolation without deployment isolation is incomplete. The trading runtime is a collection of independently owned processes. A change to the implementation of exactly one component MUST NOT replace the common executable code tree, restart unaffected services, execute unrelated SQL migrations or rebind another owner's LIVE/OWNER ARM. GitHub `PH1119057/cripta:main` remains the sole repository and review authority; splitting GitHub repositories is optional and does not confer isolation on its own.

Every deployed component requires an immutable, **component-local** executable artifact and immutable dependency closure, an independently persisted installed/loaded identity, a declared API/event/DB compatibility contract and a scoped deployment+rollback owner. Every systemd process must eventually load from its own pinned component release path rather than mutable `/srv/cripta/runtime/current`; the legacy global symlink and `INSTALLED_COMMIT` remain authoritative **only for legacy full releases until each owner is migrated**, not as a license to restart every independently migrated process. Shared dependency upgrades and schema changes use separately versioned compatibility and migrations, with old/new consumer coexistence proved before producer cutover. Unknown path/ABI mapping never silently converts a single-component change into a production-wide restart.

- **Strategy/Entry/Execution:** release-scoped, account-scoped owner. Entry MAIN/SUB maintain exact existing loaded identity, PID, Gateway/ARM, financial gates and permission/binding state during an unrelated Exit release. A genuine protection risk may still invoke the existing emergency containment contract; this owner decision does not force financial gate OPEN.
- **Exit:** own application bundle and independent restart/recovery; reads immutable position/Entry handoff, preserves initial Exchange protection, and continues existing-position-first even if new Entry is disabled. No Exit-only change writes or re-arms Entry.
- **MarketSource, Dispatcher, MAYAK, Supervisors, Research jobs:** each has an explicit producer/consumer contract and independently versioned package. Only proven direct dependencies can be included in an orchestrated multi-service rollout; one-writer epoch/GAP and durable originals are never fabricated.
- **Dashboard:** strictly separate three owners: (1) static/presentation artifact, (2) read-only projection/query service, (3) authenticated financial/control API. The projection service uses dedicated least-privilege **SELECT-only** PostgreSQL role, bounded connection count, statement/lock/idle transaction timeouts, and cgroup memory/CPU/request concurrency budgets; no direct DDL/DML or trading API control. The authenticated control service retains its existing financial/security gates and cannot inherit read-model release scope. PostgreSQL remains an independent DB owner, never part of Dashboard service restart.
- **PostgreSQL:** schema evolution belongs to authorized migration role with versioned, backward-compatible expand/contract phases and explicit compatible readers/writers; an unrelated service release cannot execute the full production migration list or restart PostgreSQL.

**Release invariants:** exact Git tree/CI, immutable content digest, dependency closure, per-component version, validated manifest/signature, no unexpected unit/role/DB/financial mutation, measured unaffected-service PID/NRestarts and fresh post-release behavior, exact rollback with old artifact and contract. Source sync, docs/research commits and Dashboard-presentation commits are not executable release triggers. Real OPEN position protection, signed Exchange inventory and financial ownership are preserved across all releases. **The existence of an OPEN position is not a ban on releasing software**: §44–46 allow deployment with positions/orders present, with the independent current protection and recovery contracts preserved. A flat Exchange inventory is never a prerequisite just to deploy.

**Migration status:** `OWNER_DECISION=APPROVED`; `ARCHITECTURE_TARGET=CANON`; `LEGACY_MONOLITHIC_CORE_INSTALLER=STILL_INSTALLED`; `INDEPENDENT_COMPONENT_DEPLOY=NOT_IMPLEMENTED_YET` until exact tests, CI, per-service unit and artifact migration plus runtime verification. DEV §50.6 owns the release method; TC §4.15.2 protects the current P90 Entry/Gateway checkpoint; INDEX §19 routes Dashboard split. No LIVE changes follow from publishing this decision.

#### 50.1.1 Directed component compatibility registry — OWNER DECISION 2026-12-04 (#865)

**Problem being removed.** Independently deployed processes must not form an
all-to-all release cohort. A digest of broad source trees, a hard-coded list of
historical commits, or the presence of an unrelated registry row is not an API
contract. A component must not terminate merely because another independently
versioned component was released and has different executable bytes.

**Canonical dependency direction:**

```text
CONSUMER -> REQUIRED CONTRACT -> PROVIDER
```

Only the consumer of data or a callable interface declares and verifies the
provider contract it needs. A provider does not inspect or approve versions of
its downstream consumers. A component that only publishes data has no right to
block itself because an unrelated consumer is older/newer. Reverse and
all-to-all checks are prohibited unless a separately named bidirectional
protocol is physically proved; in that case each direction is still recorded
as its own requirement.

Compatibility is expressed by stable `contract_id`, semantic
`contract_version`, canonical schema/behavior digest and bounded compatibility
range. Git commit, artifact SHA256, dependency-closure digest and loaded path
remain mandatory release identities, but **do not by themselves define
interface compatibility**. Changing implementation bytes without changing a
published contract cannot invalidate unrelated consumers. Changing a contract
requires an explicit new contract version and old/new coexistence or a
coordinated migration of its direct consumers.

**Single authority:** the permanent Release Controller is the sole writer of
the active component/deployment/contract compatibility state. It registers an
immutable component release, its provided contracts, its required contracts
and the selected deployment generation atomically with activation/rollback.
Runtime services are read-only registry consumers. No service may append its
own reviewed-commit allowlist, rewrite another component identity or promote a
release to compatible by local guesswork.

The authoritative registry belongs to the PostgreSQL control plane with
normalized release/contract/dependency/deployment records and immutable audit
events. Every installed component also receives a sealed component-local
receipt sufficient to start and verify the exact selected generation when the
database is temporarily unavailable. The registry is a release/readiness
control plane, not a per-frame/per-trade hot-path lookup.

**Failure containment:** an absent, incompatible, ambiguous or stale required
provider contract yields `BLOCKED_INPUT_CONTRACT` only for the dependent
functional lane. The process stays alive when it can safely publish health,
alert and retry; it must not process incompatible input and must not create a
new financial action. Unrelated lanes/components continue. Process exit is
reserved for corruption, impossible self-identity, loss of an exclusive writer
invariant or another separately documented condition where staying alive is
itself unsafe. A compatibility mismatch alone is not such a condition.

**Legacy boundary:**
`strategy_entry.p90l90_real_source_release_compatibility`, broad
`consumer_contract_digest()`, `_REVIEWED_HISTORICAL_CONSUMERS`, static
`gateway_compatibility_865.json` and hard-coded component commits are
transitional evidence for the current runtime. They may be read during a
bounded migration, but must not be extended as the new authority or used to
create additional all-to-all coupling. Current #865 Observer repairs remain
component-local; they must not expand a common dispatcher/global source digest
merely to make one component releasable.

Migration is expand-first: create and backfill the directed registry, run old
and new verification in shadow/parity, switch direct consumers one bounded
component at a time, then remove legacy enforcement in a separate cleanup.
Historical rows remain immutable audit evidence. DEV §50.6.1 owns the physical
schema, permissions, rollout and acceptance. GLOSSARY §48 owns stable terms.
Publishing this decision changes no production database, unit, process,
financial gate, Exchange state or current release identity.

#### 50.1.1.1 Transitional initial-registry admission — OWNER DECISION 2026-12-15 (#865)

Трёхмесячный bootstrap-дефект показал, что требование восстановить всю старую
process lineage до первой технической записи реестра связывает две разные
вещи: (1) identity и минимальную работоспособность текущего компонента и (2)
историческое доказательство того, как был запущен прежний процесс. Для
восстановления работоспособности разрешается разделить эти доказательства, но
не разрешается превращать неполную lineage в полную совместимость.

**Capability matrix.**

| До этого решения | После этого решения |
|---|---|
| Отсутствие старого PID/start time/invocation receipt могло блокировать всю initial generation, даже при exact текущем artifact и работающей роли. | Exact current identity и минимальная роль могут получить `TRANSITIONAL_ACCEPTED`; отсутствие исторической lineage фиксируется как `TRANSITIONAL_UNVERIFIED`. |
| Техническая регистрация и functional readiness фактически проходили одним gate. | Техническая регистрация, directed contract resolution и financial/readiness lanes — отдельные типизированные gates. |
| Невосстановленная lineage не различалась с поломанным компонентом. | `OBSERVED_ONLY`/broken role остаются недопустимыми; переходный статус разрешён только после текущей функциональной проверки и isolation proof. |

**Admission contract.** `TRANSITIONAL_ACCEPTED` может быть записан только
Release Controller в составе атомарной initial generation. Обязательны exact
component id, source commit, artifact/dependency digests, loaded identity,
actor/ACL/filesystem/DB boundary, minimal role-behavior evidence, immutable
причина отсутствия lineage, список выполненных и пропущенных проверок,
разрешённые lanes, owner и closure/expiry event. Runtime-компоненты не могут
создавать этот статус сами, переписывать PID или фабриковать старую receipt.

Разрешённый переходный scope ограничен технической регистрации, health,
alert/retry, read-only observation и теми provider/consumer checks, которые не
создают финансового действия. `BLOCKED_INPUT_CONTRACT` по-прежнему блокирует
только зависимую functional lane. Любая lane с Entry/Execution/новым ордером,
ARM, изменением существующей protection, account/permission или Exchange
mutation остаётся закрытой до полного `ACCEPTED` и её собственных gates.
Existing-position protection, Exit ownership, reconciliation и single-writer
инварианты не ослабляются. Для Universal Exit переходная запись не заменяет
строгую проверку protection/recovery и не даёт права переустановить или
переписать действующую защиту.

`OBSERVED_ONLY` означает только запуск/heartbeat/наблюдение без доказанной
текущей роли и не может попасть в initial generation. Поломанный artifact,
wrong actor/ACL, identity mismatch, corrupted receipt или unknown mutation
остаётся `REJECTED`/BLOCKED, а не маскируется переходным статусом. Один
непричастный компонент не блокирует техническую регистрацию других, но его
зависимые lanes остаются `BLOCKED_INPUT_CONTRACT`.

Переходный статус должен быть закрыт на ближайшем exact component release,
на доказанном полном восстановлении lineage либо на отдельно заданном
acceptance event — что наступит раньше; при истечении generation переводится
в blocked/degraded до новой проверки. Полная initial generation и 28/28
directed acceptance остаются отдельным terminal acceptance этапа 2.4. Это
решение меняет только admission classification и порядок доказательств; оно не
создаёт новый registry/writer, не разрешает production financial action и не
является доказательством установленного или стабильного runtime.

#### 50.1.2 Verified artifacts and bounded release execution — OWNER DECISION 2026-12-13 (#849 / #865)

GitHub PH1119057/cripta:main is the sole reviewed source and policy authority;
an immutable published release artifact with exact CI/provenance is distinct
from an operational install/verify/resume/rollback request. Release Controller
is the single permanent bounded management owner, not a GitHub selector
editor, not another trading layer and not a second registry writer. Its
explicit authenticated management invocation admits an exact bounded job;
the fixed no-argument privileged entrypoint resolves only reviewed artifacts,
typed operation scopes and protected evidence. No arbitrary code, path,
service or financial instruction from the requester; no implicit deploy from
CI, source sync or timer. Internal sequencing and receipt resolution belong
to the controller, not a fresh Git commit per operation.

A component release pins the verified relevant executable/dependency/contract
closure, current physical baseline and policy; unrelated main movement does
not invalidate that exact evidence. Actual affected overlap, changed contract,
revocation or unknown state requires reconciliation before the dependent
mutation. Preserve one writer, directed consumer compatibility, component
isolation, backups, rollback and actual runtime acceptance. No financial
authority, new Strategy/Entry/Exit/Execution owner, or relaxation of
SECURITY, trading gates or existing-position protection. The process owner
and one acceptance roadmap are DEV §50.7.3; transition retains existing
physical enforcement until new controller is installed and accepted.
Publication is architecture target, not deployed runtime evidence.

## 52. Generic REAL readiness recovery control plane — OWNER DECISION 2026-11-02 (Issue #343)

Owner requires one authenticated operator flow to prepare a REAL execution contour without manual Linux administration for ordinary recoverable service downtime. This capability is infrastructure/control-plane, not Strategy, Entry, Exit or Execution policy.

**BEFORE:** Dashboard/P90 pre-arm reads service state and fails at the first inactive required unit; service start is external/manual. **AFTER:** a reusable `REAL Readiness Coordinator` owns durable technical preparation state and a separate least-privilege `Service Start Broker` owns only bounded OS service-start capability. Dashboard is an authenticated initiator/status consumer. Existing Strategy, Entry, Execution, Lifecycle, AccountState and Exit owners retain all trading semantics and safety evidence; no capability is transferred to the broker.

The Service Start Broker:
- may only start an exact CRIPTA service identity admitted by reviewed source allowlist and exact request scope;
- never accepts arbitrary shell, arbitrary systemd unit, stop/restart/daemon-reload, filesystem permission repair, DB mutation, Exchange credentials, Strategy activation, execution permission, OWNER ARM or mainnet gate mutation;
- does not restart an already active service; `failed`, ambiguous, wrong-release, masked or behavior-unhealthy state is BLOCKED rather than auto-repaired;
- verifies exact installed/runtime release identity before each bounded start request and returns machine-readable per-unit evidence.

The REAL Readiness Coordinator:
- runs without OS privilege escalation and records one idempotent request bound to operator, exact release and exact Strategy/TradingAccount/AccountConnector scope;
- derives the required service set from the approved runtime route/profile supplied by the current execution contour; P90 may be the first consumer but is not the architecture owner;
- after any bounded starts, re-checks service behavior/heartbeats plus existing release/account/reconciliation/protection/Exit/admission evidence;
- reports durable `REQUESTED -> CHECKING -> STARTING_SERVICES -> RECONCILING -> VALIDATING -> READY_FOR_OWNER_ARM | BLOCKED`;
- never converts technical readiness into financial authorization. OWNER ARM remains a separate explicit authenticated authorization and fresh atomic final check; DISARM stays available even in degraded state.

Existing exposure is never auto-closed to make preparation pass. New Entry remains fail-closed while preparation is incomplete or BLOCKED; protection, Exit and reconciliation for existing positions continue under their current owners. Implementation/privileged actor/path rules are owned by DEVELOPMENT_RELEASE §51; stable terms by GLOSSARY §40; dated host status by CURRENT_PROJECT_MAP.

## 53. Stable Control Core и защищённая поверхность движка — OWNER DECISION 2026-11-04 (Issue #413)

`Stable Control Core` — внутренний детерминированный control-plane kernel CRIPTA,
который фиксирует допустимые runtime-состояния, переходы, инварианты
авторизации/REAL gate и типизированные причины отказа. Он **не является новым
верхнеуровневым торговым слоем** и не меняет модель §1
`MAYAK -> DISPATCHER -> STRATEGY -> EXECUTION -> EXCHANGE`.

Core получает только типизированные события/evidence и возвращает решение о
переходе и набор разрешённых control actions. В самом Core запрещены:
- HTTP/UI, Bybit/provider API, WebSocket/private IPC и systemd;
- прямой SQL и знание физической PostgreSQL schema;
- filesystem/network I/O, sleep/retry/poll loops;
- Strategy-specific торговые параметры, symbol lists, H3/H9 и иные trading rules;
- скрытые defaults и provider-specific обходы.

Изменчивые реализации принадлежат адаптерам/owners вокруг Core: Dashboard,
REAL Readiness Coordinator, Observer, Lifecycle Supervisor, Entry consumer,
Private Runtime/Exchange adapter, reconciliation/account proof и persistence.
Они преобразуют внешний факт в типизированное evidence/event либо применяют
разрешённый Core action, но не создают альтернативную state machine.

### 53.1 Strategy plug-in boundary

Immutable StrategyCard/EntryPlan/ExitPlan подключаются к универсальному
Entry/Exit/Execution контуру через существующие contracts. Добавление новой
Strategy, новой StrategyVersion или изменение Strategy-owned алгоритма не даёт
права менять Stable Control Core, REAL authorization semantics, release/gate
invariants или lifecycle ownership. Изменение Strategy должно быть локальным
для Strategy/materialization/plan consumers, если отдельно не доказан дефект
общего контракта.

### 53.2 Protected core contract

После реализации `Stable Control Core v1` его state model, transition table,
authorization invariants и typed error semantics считаются protected
architecture surface. Обычный feature/bugfix не может менять Core "заодно".

Изменение Core допускается только по цепочке:

```text
FINDING
-> explicit OWNER DECISION
-> CANON UPDATE
-> new CORE_CONTRACT_VERSION
-> exhaustive transition/invariant tests
-> cross-contour Git/release
-> runtime evidence
```

До отдельного решения владельца изменение адаптера, Dashboard, Strategy,
provider integration, timeout/poll policy или observability не является
основанием для изменения Core.

### 53.3 Single transition owner target

Целевой контракт: runtime-control mutation для REAL gate, execution permission,
generic/account LIVE-arm и связанных transition audit records применяется через
один сериализуемый transition owner/store. Dashboard/Observer/Supervisor/
Consumer не должны независимо придумывать несовместимые переходы или напрямую
соревноваться за итоговое состояние. Конкретная физическая реализация и
миграция существующих writers требуют отдельной implementation phase и не
считаются выполненными этой документационной записью.

### 53.4 Working-surface preservation

Работающая поверхность по умолчанию считается неизменяемой для задачи, которая
ей не принадлежит. Исправление дефекта должно менять только доказанного owner
дефекта и минимально необходимые contract/test surfaces. Подробный процессный
контракт — DEVELOPMENT_RELEASE §52.

Статус этого раздела:

```text
OWNER_DECISION=YES
CANON=YES
IMPLEMENTED=NO
DEPLOYED=NO
RUNTIME_VERIFIED=NO
LIVE_CHANGE=NO
```

## 54. Runtime availability: OWNER authorization отдельно от technical readiness — OWNER DECISION 2026-11-04 (Issue #415)

Stable Control Core §53 обязан разделять финансовое разрешение владельца и
машинную техническую готовность. Один physical boolean не может одновременно
быть OWNER authorization, runtime-health latch, diagnostic window, release
inhibit и private-runtime safety barrier.

Целевой контракт новых REAL Entry:

```text
EFFECTIVE_NEW_ENTRY =
  OWNER_AUTHORIZED
  AND STRATEGY_AUTHORIZED
  AND TECHNICAL_READY
  AND EXACT_RELEASE_SCOPE
  AND NO_HARD_SAFETY_BLOCK
```

`OWNER_AUTHORIZED` — durable exact release/Strategy/account owner authorization,
созданная только явным authenticated OWNER ARM. Технический сбой сам по себе
не создаёт, не продлевает и не уничтожает это разрешение.

`TECHNICAL_READY` — machine-owned состояние готовности runtime. Оно может
автоматически переходить READY -> BLOCKED/RECOVERING -> READY после
доказанного восстановления. Такой переход не является новым OWNER ARM.

Автоматическое техническое resume разрешено только если одновременно:
- exact LOADED_COMMIT не изменился;
- exact Strategy/version/fingerprint и TradingAccount/Connector scope не изменились;
- исходный OWNER authorization всё ещё ACTIVE и не был явно снят;
- required Strategy execution permission остаётся exact/active;
- нет unresolved ambiguous Exchange mutation, unknown exposure или identity drift;
- required reconciliation/protection/Exit ownership доказаны;
- recovery evidence свежее и получено от утверждённых owners/adapters.

Автоматическое resume запрещено после explicit OWNER DISARM, deploy/release
identity change, Strategy/account scope change, unresolved mutation ambiguity,
unproven account identity/exposure/protection/Exit ownership либо другого
canonical hard-safety condition. Эти случаи требуют отдельного recovery и,
когда authorization scope был инвалидирован, нового OWNER ARM.

### 54.1 Runtime Recovery Supervisor

`Runtime Recovery Supervisor` — отдельный infrastructure/control-plane adapter
вокруг Stable Control Core. Он наблюдает behavior heartbeat/evidence, а не
только systemd process state, и инициирует bounded recovery action. Он не
владеет Strategy policy, Entry/Exit decision и не создаёт OWNER authorization.

Recovery выполняется по explicit recovery class. Stateless/read-model service
может иметь bounded restart; stateful Exchange-mutation owner требует
специального reconcile-before-resume contract. Arbitrary unit/shell, infinite
restart loop и privilege expansion запрещены.

### 54.1.1 Временный запас технической живучести и автоматический SUB WS recovery — OWNER DECISION 2026-12-09 (#511)

Обычный обрыв Private WebSocket не является постоянным запретом новых Entry.
Повторно использовать существующий независимый Runtime Recovery Supervisor,
credential-local signed recovery IPC и узкий `control.clear_sub_ws_transient_latch`
с неизменённой account/connector identity, exact latch epoch, сериализацией,
полным signed inventory и защитой OPEN-позиций. После доказанного восстановления
технический latch должен сниматься автоматически, не через ручной DELETE, не
через повторный OWNER ARM. История блокировок и audit сохраняются. Разрешения,
gate, Strategy, Exit и Exchange mutation не меняются. Исторические аккаунты
вне действующей MAIN/SUB пары и nontransient/unknown-mutation latches не затрагиваются.

Временно, с наблюдением реальных задержек: максимум **60 секунд** для
подтверждённого Private WS heartbeat и технических status/heartbeat observations
Recovery Supervisor, включая его входы Lifecycle/Position/Entry/Exit.
Это не увеличение 15-second signed account/position/generation freshness,
15-second position-specific Exit ownership/protection proof, 2-second R10
execution quote, первого окна TRAIL035 либо иных финансовых admission/ARM
предикатов. Не увеличивать polling cadence и не принимать disconnected,
wrong identity, unconfirmed subscriptions, future timestamps или actual faults
как READY. Ввести/проверить границы 60/61s и собирать действующий возраст
наблюдений и typed reasons; окончательные пороги — после evidence review.

Для существующего SECURITY DEFINER recovery owner допустим только SELECT
шести реально используемых столбцов `runtime.exchange_position_slot_claims`;
runtime actor не получает UPDATE/DELETE или дополнительные финансовые права.
Временная SQL concurrency/freshness rejection с доказанным rollback может
повторяться после 60s cooldown, с новым signed proof и exact latch readback;
неизвестный результат сначала reconcile, hard failure остаётся fail-closed.
Не увеличивать бесконтрольно mutation attempt budget. Проверять actual PG16
role ACL и реальные переходы, а не только mocked control. До verified component
release изменения не считаются действующими в production.

### 54.2 Exit continuity

Technical Entry BLOCKED никогда не отключает ownership уже открытой
StrategyPosition. Protection, reconciliation и Universal Exit продолжают
работать независимо. При деградации Exit-critical owner recovery имеет
приоритет; Exchange-resident protection остаётся последней независимой
защитой, но не считается заменой восстановления Universal Exit.

### 54.3 Migration target

До миграции существующий `control.execution_gates.mainnet` остаётся legacy
effective barrier. Целевой Stable Core должен иметь один transition owner и
явно различать OWNER authorization, technical readiness и derived effective
Entry permission. Миграция выполняется surgical phases с shadow parity; big-bang
rewrite запрещён.

Статус §54: `OWNER_DECISION=YES`; `CANON=YES`; `IMPLEMENTED=NO`; `DEPLOYED=NO`;
`RUNTIME_VERIFIED=NO`; `LIVE_CHANGE=NO`.

### 54.4 Development-delegated OWNER authorization — OWNER DECISION 2026-11-16

Для exact P90 REAL v3 scope из TRADING_CONTOUR §4.15.1 на время текущего
stabilization cycle owner authorization может быть создана не только
authenticated Dashboard click, но и **exact owner-delegated management
invocation** SentinelX -> reviewed static systemd ARM unit. Это дополнительный
authentication source для того же financial transition owner, а не второй
transition owner и не автоматическое technical resume.

Архитектурные инварианты:
- readiness/service recovery/release сами по себе OWNER authorization не создают;
- delegated unit не принимает торговые параметры и не может расширить scope;
- process обязан доказать exact installed release + exact systemd execution
  scope до импорта financial workflow;
- ARM переиспользует тот же staged/final transaction path, что Dashboard;
- отдельный exact delegated DISARM остаётся fail-safe action;
- generic Unix user, shell, SQL, broker или arbitrary SentinelX invocation не
  получают OWNER rights;
- любое изменение Strategy/account/risk scope или завершение/отзыв делегации
  возвращает правило: новый explicit OWNER authorization нужен обычным
  authenticated owner rail.

Следовательно OWNER_AUTHORIZED остаётся отдельным durable financial фактом;
меняется только допустимый authenticated source для указанного временного
development scope.

## 55. Scoped Entry admission и независимая история дефектов — OWNER DECISION 2026-11-04

Точный trading contract: TRADING_CONTOUR §4.13. Нельзя выводить финансовый
допуск из общей severity, OPEN fault count, доставки/прочтения уведомлений
или полноты historical отчёта. Требуется доказанная связь с текущей обязательной
зависимостью конкретного Entry и минимальный affected scope.

### 55.1 BEFORE / AFTER capability matrix до implementation

| Capability | BEFORE physical path | AFTER owner / consumer path | Что обязано сохраниться |
|---|---|---|---|
| Соответствие стратегии | Strategy/EntryPlan/Universal Entry | Те же owners; admission не переписывает Strategy decision | Exact policy, signal identity, causality/validity, embargo, sizing |
| Current safety/admission | Private runtime, account admission, readiness и blanket fault/delivery checks | Те же proof producers -> один scope-aware classifier -> ARM/readiness и account Entry/Execution consumers | Identity, signed inventory, no ambiguous replay, slot/capital, protection/Exit, свежесть доказательств |
| Financial authorization | Explicit OWNER ARM, permissions, release-bound scopes | Те же owners, Stable Core target §53–54 | Нет автоматического ARM/deploy rearm; DISARM всегда доступен |
| Historical fault visibility | Immutable fault identity + lifecycle ledger + Dashboard | Те же ledger/notification owners; отдельная non-blocking projection | Не удалять, не auto-resolve/ACK, не подделывать historical close |
| Delivery/ack/escalation | Durable notification owners, в т.ч. OWNER_WEBHOOK/DASHBOARD_INBOX | Те же owners/consumer paths; raw backlog отделён от Entry gate | Реальное подтверждение доставки/прочтения, retries/escalation и аудит сохраняются |
| Current resource projection | Account reconciliation/capacity/physical-slot owners | Те же owners с доказанной актуальной проекцией | Historical расхождения не игнорируются произвольно; current resources и отсутствие конфликта доказываются атомарно |
| Existing position Exit | Exact StrategyPosition/ExitPlan + account Execution | Те же owners, независимо от новых Entry | Initial protection, TP/trailing, recovery, ownership до доказанного закрытия |

Classification — не новый owner Strategy, не writer биржевых команд и не
самостоятельный issuer permissions. Один logical transition owner применяет
factored readiness; Dashboard и остальные consumers показывают одно решение.
Нельзя заменить global boolean несколькими противоречащими gate writers.

### 55.2 Граница блокировки

Технический defect, который не влияет на текущий вход, остаётся видимой задачей
ремонта. Текущий недоказанный обязательный proof блокирует минимальный scope,
который зависит от него. GLOBAL допустим только по TC §4.13.4. Неизвестное
текущее account состояние не объявляется безопасным из-за старости fault;
неизвестная historical attribution не объявляется текущей exposure без причины.

Наличие отдельного уведомления/неработающего отложенного внешнего канала
не является самостоятельной финансовой блокировкой в текущем P90 portal scope;
условия существующего exact notification waiver уточнены TC §4.7/4.13.
Обязательная capability для фактической защиты/аварийного сопровождения новой
позиции по-прежнему должна быть доказана. Stake/leverage/caps и financial
authorization scope этим решением не расширяются.

Статус: canonical target; IMPLEMENTED=NO; DEPLOYED=NO; LIVE_CHANGE=NO.
Ни один physical safety/admission check не считается заменённым до surgical
implementation, shadow parity, полного CI и runtime verification по DEV §54.

Уточнение OWNER DECISION 2026-11-04 (TC §4.13.5): закрытые сделки влияют
на новые Entry исключительно через фактические HARD_STOP события применимого
SECOND48 exact StrategyVersion. Другие причины закрытия, UNKNOWN и неполная
атрибуция/история/доставка не являются admission blockers. Для них не требуется
отдельный proof отсутствия влияния. Текущие exposure/команды/ресурсы проверяются
независимо; исторические ошибки остаются видимыми без подделки фактов.

| Capability | BEFORE | AFTER owner / consumer | Сохранение |
|---|---|---|---|
| SECOND48 | Reader проверяет все закрытия | Тот же reader -> prearm/Entry; только actual HARD_STOP | Exact StrategyVersion, реальные stop IDs/time, правило 2/48/48 и durable restart |
| Historical repair | Неполное закрытие/pending delivery блокирует admission | Те же ledger/notification owners -> видимый repair backlog | История, severity, delivery/ACK не стираются; финансовых прав не создают |
| Current safety | Reconciliation/admission/Exit | Те же owners/consumers | Fresh inventory, command certainty, capacity/slot/protection сохраняются |

## 56. Readiness/ARM UX — capability matrix 2026-11-04
| Capability | BEFORE | AFTER owner/consumer | Сохранение |
|---|---|---|---|
| Technical preparation | ARM click -> existing coordinator | Separate authenticated prepare action -> same coordinator/broker/evidence owners -> readonly status and ARM | finite service start/recovery, exact scope, no financial permission |
| OWNER ARM | combined prepare+ARM on unready click | explicit ARM only after fresh preparation and **scoped proofs фактически обязательных MarketSource, account/Execution/Exit dependencies** (см. §60, TC §4.18), а не по общему ERROR/NOT_READY Observer | fresh final evidence, staged gate-closed transition, exact financial auth |
| DISARM | same ARM endpoint enabled=false | same owner; always available independent of NOT READY | no automatic rearm |
| Public REST audit | 2 network attempts then runtime ERROR | same bounded fetch -> typed network-unavailable -> existing bounded reconnect policy | no accepted missing continuity, new epoch/proof before Entry; repeated failures ERROR |
| UI progress | 1s timer + 750ms poll + live refresh | single operation renderer consumes exact request | actual phase/detail, persistent final outcome, no false READY |
No new Exchange writer or permission issuer. Actual continuity gaps, malformed payload,
clock/anchor/execId violations remain real fail-closed errors. Network exception alone
is bounded RECONNECTING/ready=false, not proven continuity loss. Three transport
failures within 60 seconds require durable runtime fault; no infinite silent retry.

## 57. Trading-contour audit 2026-11-05 — capability matrix BEFORE / AFTER
| Capability | BEFORE | AFTER owner/consumer | Сохраняется |
|---|---|---|---|
| Owner consent | separate prepare/open buttons | one modal OK -> existing coordinator -> existing staged/final ARM owners | exact authenticated same-origin request, finite attempt, no auto-ARM from GET/history/reload |
| Account Entry readiness | private observer-only helper with raw OPEN CRITICAL veto | shared account-state predicate -> prearm and per-candidate admission | current generation/identity/mode, unknown/current fault blocks; CLOSED fault is history |
| Candidate denial | provider false -> runtime exception -> epoch poison | same native candidate/Entry owner -> durable per-account negative decision | no financial reservation/request/PAPER fallback without proven authorization; exact source identity still mandatory |
| Exit continuity | atomic native/5m dispatch | same source checkpoint and Exit owners; Entry denial commits independently as negative outcome | TP/trailing/protection/recovery not suppressed by ordinary Entry refusal |
| Health/gate | runtime safety guard closes unavailable source | same guard for real source/execution failures | no blanket disable; operational denial is not service failure |
| Audio | shared low alarm for gate/CRITICAL and trade notifications | separately named status notice vs confirmed real trade events; no shared trade sound for operational banner | visibility and actual critical incident notice remain; no stale replay |
Proof of current checks and negative paths is required before removing any veto.
No new Exchange mutation owner, financial policy, stake, leverage or Strategy rules.

## 58. Gateway preparation repair — OWNER DECISION 2026-11-05

Owner approved implementation/release of the five-step gateway-readiness plan;
financial OWNER ARM remains a separate subsequent instruction.
This narrowly supplements §48.4; it does not authorize silent history rewriting.

| Capability | BEFORE owner/contract | AFTER owner/consumer | Preservation / evidence |
|---|---|---|---|
| Immutable source facts | shared MarketSource store, original OHLCV | same original append-only table plus reviewed ClosedCandleCorrection -> one effective read view -> every shared-store consumer | original bytes/provenance retained; runtime cannot write corrections or UPDATE/DELETE originals; unknown conflict blocks |
| Erroneous early-close repair | no approved correction path | postgres migration only, exact original/corrected key+values, two independently timed provider readbacks and durable evidence | no exposure/pending mutation during scoped repair; no checkpoint reset, historical signal replay, automatic correction or financial authorization |
| REST finality | local close time alone | same approved adapter; near-boundary provisional values wait; closed tail independently re-read before ingestion | exact UTC end/coverage/OHLCV equality; live WS confirm stays authoritative; no fabricated bar or earlier cutoff |
| Bounded preparation | terminal BLOCKED cannot be retried in-process | same Observer accepts a newer authenticated exact-release readiness operation as one fresh bounded preparation attempt | no infinite self-reset, service restart, ARM, permission or old-consent reuse |
| Entry safety | different raw fault vetoes in candidate/dispatch/private worker | shared scoped fault predicate at all three boundaries and prearm | CLOSED history never vetoes; SECOND48, current ambiguity/exposure/identity/mode/slot/capital/protection guards retain owners |
| Gate control | existing staged/final ARM | unchanged financial owner and guard; modal reports actual request/phase/readback | single confirmation, final current proofs, always-available DISARM; technical preparation alone leaves gate CLOSED |

Corrections are explicit reviewed source-repair evidence, not a second per-Strategy
market dataset. Effective values are identical for all consumers. An unapproved
provider disagreement still fails closed. Correction history is immutable;
original records and old source/Entry checkpoints retain their exact identities.
No architecture capability is removed; no new Exchange writer or trading filter.

## 59. Resolved mutation recovery capability — 2026-11-05

TC §4.17 implements the owner's requested repair and existing normal recovery.

| Capability | BEFORE | AFTER owner / consumer | Preservation |
|---|---|---|---|
| Durable ambiguous-mutation veto | private worker latches account; no general post-close recovery | same worker/latch; dedicated owner Control recovery -> narrow SECURITY DEFINER -> Entry reads normal latch state | runtime cannot DELETE; exact epoch and serialized recheck; unknown remains blocked |
| Exchange/DB truth | independent signed account proof and durable execution lineage | same credential-local read-only producer + same position/execution owners, checked by Control and DB recovery gate | fresh FLAT/UID/generation, exact original fill and confirmed close quantities/IDs; no fabricated terminal state |
| Scope-aware current faults | shared current-vs-CLOSED classifier | same predicate independently enforced by recovery transaction | closed history and incidents retained; current/unknown faults still block |
| Audit/control authorization | explicit owner operation required | same owner, exact operator/request/release; append-only recovery evidence | one exact latch removal, no Exchange/Strategy/gate/permission/ARM capability |

The existing NOLOGIN recovery role owns the narrowly scoped function and audit
writes; the application role receives function EXECUTE and audit SELECT only.
This is recovery of resolved current state, not a fault ACK or trading waiver.

**Owner clarification 2026-11-08:** the same dedicated owner Control and
original signed account/execution proof producers may recognize independently
proven Bybit **initial TakeProfit** closure with no bot `close` command.
Exact TP provenance, original protection/price, filled reduce-only exchange
order, entire account-local execution quantity and fresh FLAT proof are
mandatory; TC §4.17 exclusively owns admissibility. No new Exchange writer,
owner/consumer transfer, StopLoss/unknown waiver, safety bypass or ARM.

### 59.1 Exchange-current inventory and independent attribution — OWNER DECISION 2026-11-17 (#511)

**Authority split (per TradingAccount, including MAIN and SUB):**
- **Current exposure/position/order truth:** a fresh, complete, credential-local signed Bybit Private snapshot, with account/connector/UID, full pages, position sizes/sides, active/conditional orders, pending commands and source evidence. A historical local `OPEN` row can never fabricate a currently open Exchange position. An incomplete/failed/stale snapshot is UNKNOWN, **not** FLAT.
- **Strategy ownership and historical truth:** durable original CRIPTA execution, orderLinkId/orderId/execId, StrategyVersion, account, symbol, side, filled quantity and ExitPlan. Match only exact proven identities; coincident symbol/price/size does not assign strategy ownership. Exchange-sourced unmatched/manual positions remain account-visible, externally owned and **not** attached to a CRIPTA Strategy or auto-managed by Universal Exit.
- **Mutation outcome truth:** separate immutable request/sent/ack/fill/unknown lifecycle; an incomplete or uncertain sent operation cannot be cleared by a later flat snapshot alone. Signed current FLAT does not prove historical order non-delivery.

**Startup/restart/resume:** per-account serialized reconciliation first acquires complete signed Exchange inventory, then matches durable local identities and produces an auditable atomic projection of current exposure + owned/unowned position state + pending/unknown outcomes. Manual closure or long outage is normal external state change, not inherently fatal. When local `OPEN` but fresh complete Bybit says FLAT, reconcile ownership and exact fills/close orders before closing accounting lineage; without those proofs mark history `EXTERNAL_CLOSED_UNATTRIBUTED` / `CLOSE_ACCOUNTING_PENDING` (semantic state, actual schema remains implementation work), never invent close price, commission, PnL, hard-stop or Exit event. The operator sees **no fake open position**, while historical unresolved attribution stays auditable.

Manual/unmatched currently OPEN positions must count in account-wide exposure/capital/slot/conflicting-symbol prevention. They are not subject to Strategy Exit logic without explicit, independently proven strategy ownership; unknown protection/Exit capability blocks only the truly exposed scope. This rule does not authorize cancel/close/adopt operations against external positions.

**Typed safety taxonomy:** proven pre-send denial (`mutation_sent=False`, exact durable attempted command plus producer evidence) is not sent-unknown. It may pause scoped new Entry pending fresh account/connector/position/Exit proof; it must not be classified as permanent ambiguous mutation solely because a preflight check failed. Post-send/ACK-unknown/partial-fill, missing lineage, incomplete paginated snapshot, mismatched identity or unresolved protection remain fail-closed under the existing durable latch. Existing recovery SQL is not widened by this document.

**Owners/capabilities:** signed Bybit private producer = inventory authority; account-scoped reconciliation owner = atomic current projection; Execution = immutable order/fill linkage; Universal Exit = proven strategy-owned open position management; Control = authorized exact recovery and audit; Dashboard = read-only status; Observer/R06 = source only. No second Exchange writer, no automatic OWNER ARM, no change in Strategy thresholds or live rights.

**Migration/verification gate:** current DB schema and stale `OPEN` rows must be inventoried before migration; additive versioned schema / authorized migration actor, strict account lock, historical audit retention, independent signed snapshot, idempotent replay and fail-closed negative tests (manual open/close, restart hours later, partial fill, unknown send, pagination, interleaving and MAIN/SUB isolation). `OWNER_DECISION=YES`; `CANON=YES_AFTER_MERGE`; `IMPLEMENTED=NO`; `DEPLOYED=NO`; `LIVE_CHANGE=NO`.

## 60. PostgreSQL-first Observer и scoped восстановление Entry/Exit — OWNER DECISION 2026-11-07 (Issue #470)

**Решение владельца / приоритет:** Observer является обслуживающим
MarketSource/transport/health-компонентом, **не** владельцем Strategy,
EntryDecision, ExitDecision, финансовых разрешений или глобального veto.
Требуемые для решений факты обязаны быть заранее доступны в CRIPTA production
PostgreSQL в соответствующей точности. Техническая неисправность, не затрагивающая
обязательную зависимость данного решения, сохраняется как incident/repair,
но не может останавливать другие доказанно работоспособные scope.
Действующий authoritative trading admission — TC §4.13, уточнение §4.18;
наблюдательная реализация — OBS §7.10; термины — GLOSSARY §44.

### 60.1 Canonical dataset/producer/consumer ownership

| Capability / факт | BEFORE current physical path | AFTER canonical owner → consumer | Неизменяемая обязанность |
|---|---|---|---|
| Закрытые 5m/15m и другие необходимые свечи | Observer WS + on-demand REST; часть P90 legacy checkpoint | Общий approved MarketSource adapter → одна `analytics.closed_candles`/effective reviewed correction view → Geometry/Entry/Exit | Exact Venue/InstrumentIdentity/UTC, closed-only, coverage, source lineage, immutable original; no per-Strategy duplicate |
| 7-дневная история, ATR seeds и иные окна | Cold preparation внутри Observer | Тот же MarketSource producer → PostgreSQL-first manifest каждого EntryPlan/ExitPlan → Strategy consumers | Полная требуемая история доступна перед оценкой; REST заполняет только доказанные пробелы; 7d относится к утверждённому PREV7D, не ко всем raw trades |
| `SECOND48` | Ledger закрытий/Hard Stop → gate readers | Exact StrategyVersion HARD_STOP ledger owner → shared scoped admission reader | Фактические 2 HARD_STOP / 48h → пауза 48h; неполная посторонняя история не становится global veto |
| Native `publicTrade` | Текущий WS stream, in-memory mirror и несколько causal checkpoints; REST recent-trade до 1000 | Тот же MarketSource/observational producer → **новый общий долговечный журнал точных необходимых native events в PostgreSQL** → native Entry/Exit/MFE и recovery | `market_source_id/instrument_id/seq/execId/event_time`, unique/ordered identity, replay bounds, audit, no synthetic ticks; physical schema/retention/atomic checkpoint требуют implementation |
| Открытая StrategyPosition | Реальная позиция, IPC, source restart в одном Observer epoch | Signed Bybit Private MAIN/SUB adapter + account/Execution/Lifecycle owners → independent Position/Exit reconciliation → Universal Exit | Actual position/size/side, SL/TP, pending orders, filled quantities, saved ExitPlan/MFE/protection ownership; preserve Exchange-resident protection |
| Новый Entry | Engine + broad Observer readiness / shared gate | Strategy Materializer → exact EntryPlan; MarketSource → facts; Entry Engine → signal; scoped admission/Execution owners → permission/order | Strategy policy, signed account inventory, capital/slot, source causality, authorization, initial protection/Exit; no Observer financial authority |
| Health/readiness и Dashboard | General Observer ERROR sometimes poisons whole epoch | Existing monitoring/incident owners → typed per-source/per-symbol/per-account proofs → one §55 classifier → Dashboard, OWNER ARM, Entry/Execution consumers | Exact scope, evidence time/TTL, repair action; no competing boolean/writer, no silent fault resolution |

**Manifest обязателен до физического cutover** для каждого active consumer:
dataset/table/effective view, MarketSource/InstrumentIdentity, symbols, timeframe
или native event type, exact historical horizon (включая ATR seed/сессии),
UTC cutoff, required count/continuity/freshness/TTL, writer/reader, original
lineage и correction view, checkpoint identity, retention requirement, physical
capacity, bounded repair API/attempt/deadline, affected scope. Он не выдаёт
Stage/PAPER/REAL permission и не создаёт новый торговый filter.

### 60.2 Startup, historical repair и native continuity

На startup/restart проверяется **сначала существующая PostgreSQL**:
required `analytics.closed_candles`, compact market facts, exact
`SECOND48` ledger и необходимые native causal records. Нормальный доступный
исторический slice не запрашивается снова с Bybit. MarketSource adapter
дозагружает **только доказанный gap** через соответствующий approved Bybit Public
REST, сверяет provenance и atomic persistence; общий store доступен всем
совпадающим потребителям. Ошибка ожидаемой догрузки даёт scoped
`ENTRY_PREPARATION_WAIT`/PREPARING с прогрессом и конечным deadline, затем
BLOCKED; source integrity conflict — typed ERROR только в затронутом scope.
Market-candle facts не выдаются за native `publicTrade` `seq/execId`.

Если raw native события нужны для уже открытой позиции/Exit или причинной
идентичности нового Entry, producer обязан **до потребления** надёжно
сохранить exact event/identity и checkpoint в атомарном причинном порядке
(journal-before-ack/checkpoint); retention рассчитывается от обязательств
активных source epochs, текущих позиций, Exit и audit, а не от универсальных
24h полных JSON снимков MAYAK/Dispatcher. Не создавать неограниченный
raw trade/orderbook lake. Пропущенные исторические рыночные факты, которые
достоверно доступны, восстанавливаются в PostgreSQL **для анализа и причинной
сверки** с маркировкой происхождения; нельзя подделывать отсутствующие
`seq/execId` или задним числом отправлять истёкший StrategySignal на биржу.

Ограничение Bybit REST recent-trade (последние <=1000) — ограничение одного
конкретного API, **не доказательство потери всего рынка или PostgreSQL**.
При длительном пробеле проверяется available exact native archive/другой
approved retrieval; если native continuity не доказана, affected dependency
остаётся явно BLOCKED, original checkpoint/epoch/audit не переписываются.
Новая свежая публичная WS epoch после verified source boundary **не
восстанавливает** пропущенную историю и сама по себе не доказывает старый
OPEN-position Exit cursor.

### 60.2.1 Минимально достаточные native facts вместо универсального 1000-trade replay — OWNER CLARIFICATION 2026-11-07 (Issue #470)

Требование native seq/execId **условное**: только действительный потребитель EntryPlan/ExitPlan/MFE устанавливает, какие exact события и идентификаторы нужны его причинному решению. Ни один общий Observer, новая сессия WS или unrelated Strategy не обязаны восстановить все publicTrade за весь простой из-за ограничений одного legacy P90 adapter. Восстановление цены, native identity, native continuity и Exit readiness — **разные доказательства**, не взаимозаменяемые.

- **Новый Entry:** после проверки fresh WS subscribe/ACK и original MarketSource/InstrumentIdentity разрешён явно зафиксированный новый source/Entry epoch с новой причинной точкой, если нет OPEN/pending обязательства этого exact scope. Действующие EntryPlan/geometry/warmup/freshness и финансовые gates обязательны; старые сигналы не исполняются задним числом. Старые checkpoints остаются неизменяемым audit evidence.
- **Открытая позиция / Exit/MFE:** сначала независимый signed Bybit Private inventory конкретного аккаунта (actual position, SL/TP, pending orders, fills) плюс immutable ExitPlan и исходный MFE checkpoint. Затем определить минимально необходимый исторический период и типы фактов для восстановления исходов. Проверенные аутентичные price-time/trade-ID события допускаются для вычисления ценового экстремума, если полное покрытие нужного интервала и соответствие Exit/MFE consumer доказаны. Отдельный exact seq обязателен только там, где конкретный causal consumer требует seq; отсутствие такого доказательства оставляет его BLOCKED и не даёт обхода защит.
- **Coverage:** required-data manifest содержит source/instrument/UTC boundaries, event types, required consumer, original durable anchor, unique execIds, time/order/duplicates, provider issuer/URL/file checksum, exact interval coverage, persisted proof и TTL. Bybit daily CSV с trdMatchID/time/price без seq может подтверждать исторические цены, но не восстанавливает native WebSocket seq самостоятельно. Отдельно фиксировать PRICE_HISTORY_VERIFIED, NATIVE_IDENTITY_VERIFIED, NATIVE_CONTINUITY_VERIFIED, EXIT_READY.
- **Recovery:** PostgreSQL-first, затем verified provider archive/approved retrieval для доказанного gap. Bybit recent-trade max 1000 — **один optional fast path**, не постоянное требование для всех пяти P90 монет и не основание объявлять потерю данных. Source gaps с неизвестным покрытием фиксируются явно; никаких fabricated seq, переписывания прежней epoch или позднего Entry.
- **Safety:** если необходимый Exit observation, MFE, signed exposure либо protection не доказан, соответствующий position/Exit остаётся BLOCKED и Exchange protection сохраняется; независимые consumers продолжают работать только со своими проверенными фактами. Consumer cutover не удаляет старую capability до parity.

**BEFORE ошибочный физический критерий:** старый и новый cursor обязаны находиться в одном REST recent-trade окне <=1000 для всех P90 symbols. **AFTER:** выбор минимально достаточного evidence и coverage для каждого фактического Entry/Exit consumer; окно последних 1000 — optional fast path. Уточнение не открывает gate, не меняет Strategy/ExitPlan и не выдаёт LIVE permission.

### 60.3 Existing-position-first и ограничения глобального veto

При рестарте независимо от намерений нового Entry сперва подтверждается
актуальный signed Bybit Private inventory **каждого TradingAccount**:
фактические позиции, conditional/resting SL/TP, частичные исполнения и
pending commands. Сопоставляются с локальными StrategyPosition,
Execution, ExitPlan, MFE, source sequence/ownership и состоянием защитных
ордеров. Priority recovery: текущая position/protection/Exit → необходимые
исторические/source данные → новые Entry. Биржевые SL/TP остаются
самостоятельной защитой, **но не заменяют** доказанную работоспособность
обязательного Universal Exit owner.

**OWNER DECISION 2026-11-19 — persistent native TRAIL035 Exit recovery (Issue #860).** Existing-position-first is a permanent obligation until independently signed CLOSED, not a one-time first-fill temporal privilege. The independent account-scoped signed Bybit private reconciliation owner detects `OPEN + immutable eligible ExitPlan requiring native trailing + signed trailingStop=0`; Universal Exit/Execution separately validates current exact account/protection/no-pending state and a fresh original LTP and submits an Exchange-native one-time protection request through its existing credential-owning owner. An original 15-second first-fill source gap remains durable fault evidence but **must not permanently veto a present-time trailing activation**. This capability does not invent missing past native trade IDs, replay lost MFE, replace dynamic RAW TP/Exit or transfer Exchange mutation ownership to Observer/Dashboard/Position Supervisor. Every check stays account/position-scoped under a durable lock. Signed Bybit nonzero trailing and preserved SL/TP are necessary after mutation; unresolved/unknown mutation remains BLOCKED. Current position exclusion: the existing 2026-11-19 OPEN INJUSDT belongs to a separate owner decision and must not be mutated automatically by this release. Only positions with a persisted per-fill new-contract eligibility marker, or explicit separately authorized per-position opt-in, are included; mere source/release upgrade is not sufficient. Exact calculation, above/below threshold behavior and required negative tests are owned by TRADING_CONTOUR §7.6.5. No automatic new Entry/ARM or service restart is implied by this architecture change.
 При неполном exact native replay
не объявлять Exit VERIFIED, не заменять MFE свечным приближением; сохранить
Exchange protection и открыть отдельный bounded repair для affected
position/source. Открытый unrelated repair не останавливает рабочие
независимые источники/аккаунты.

`Observer state=ERROR`, отложенное сообщение, fault старой закрытой
позиции или отсутствие native cursor *неучаствующего* инструмента **не
является отдельным самостоятельным глобальным financial veto**.
OWNER ARM и каждый dispatch используют один canonical classifier TC §4.13/§4.18
по **действительно обязательным зависимостям** exact
MarketSource/symbol/StrategyVersion/TradingAccount/Execution/Exit. Общий
hard block допустим только при недоказанной действительно общей обязательной
зависимости, явно снятом OWNER authorization либо текущем нелокализуемом
financial risk. Истинная source integrity loss, UNKNOWN exposure,
unresolved Exchange mutation, неверная identity, невозможность поставить
initial protection или недоступный требуемый Exit **не обходятся**.
Финансовый OWNER ARM остаётся отдельным, explicit и release-bound (§54);
это решение не включает LIVE.

**Supersession:** старую строку §56 и прежнее выражение «current Observer
readiness» в TC §4.14 читать как **scoped mandatory source+execution readiness**,
а не монолитный статус процесса. Старые runtime checks разрешено заменить
только после доказанного нового consumer/writer пути, без удаления capability.
Historical fault/notification owners сохраняются; UI отображает конкретные
blocker/owner/evidence и repair без фиктивного READY.

### 60.4 Acceptance / current status

Обязательно: (1) PG-first 7d candle warmup + SECOND48 без лишнего Bybit fetch;
(2) missing tail verified REST fill + original immutable provenance;
(3) long-outage exact native archive/gap audit + no fake continuity;
(4) signed MAIN/SUB actual position/SL/TP after restart + independent Exit/MFE;
(5) rejection of one account/symbol preserves unrelated source, Entry evaluations
и Exit; (6) first REAL fill, WS disconnect, partial fill, 5m boundary, crash/restart,
atomic native journal/checkpoint parity; (7) bounded backoff versus terminal
recovery, source/processor fault taxonomy and P&L/Hard Stop independent history;
(8) scoped OWNER ARM checks versus mandatory negative cases, no late Entry
execution; (9) release/loaded commit, PostgreSQL migration, read/write Unix
actors, backout plan, shadow parity, CI and runtime behavior verified.

`OWNER_DECISION=YES`; `CANON=YES AFTER MERGE`;
`IMPLEMENTED=NO`; `DEPLOYED=NO`; `RUNTIME_BEHAVIOR_VERIFIED=NO`;
`LIVE_CHANGE=NO`. Existing physical global veto may remain until tested
replacement; documentation alone does not repair Observer or clear SUB latch.

### 60.5 Единая общая торговая витрина публичных данных — OWNER DECISION 2026-11-10 (#470)

**Смысл уточнения владельца:** все центры принятия торговых решений получают публичные рыночные факты из **одного опубликованного согласованного среза CRIPTA PostgreSQL**. Недостаточно иметь общий архив при продолжающемся самостоятельном получении Entry, Exit, Execution или Position Supervisor альтернативных цен/свечей/тиков через собственные Bybit Public WebSocket/REST. После доказанного consumer cutover отдельные публичные подключения торговых потребителей запрещены; решение уточняет, а не отменяет §48.4 и §60.1–60.4. Это **одно физическое владение данными**, не одна таблица для всех несовместимых типов фактов и не один сетевой запрос на биржу.

**Единственный producer:** утверждённый общий MarketSource capture service (физическая основа — независимый Native MarketSource №9) владеет всеми обязательными публичными topic/REST acquisition, нормализацией и ingest в production PostgreSQL для данного Venue/MarketSource/InstrumentIdentity. Вынужденные отдельные биржевые WS transports (например, spot/linear и разные topics) остаются *внутренними соединениями этого producer*, а не конкурирующими владельцами рыночной истины. Сбор не запускается отдельно для конкретных EntryPlan, ExitPlan, TradingAccount или аналитической подсистемы. При смене физического writer: одна доказанная BEFORE→AFTER карта и безопасный cutover без дублирующей записи.

**Граница среза:** публикация содержит immutable `market_source_id`, exact `instrument_id`, `publication_id`/версию и UTC as-of boundary, source epoch и per-symbol/native event watermark, ссылки на оригинальные durable publicTrade rows с полным `seq/execId/time/price/qty/side`, ссылки на соответствующие подтверждённые `analytics.closed_candles`/approved effective correction view, а также необходимые другим утверждённым consumers объективные market datasets. Каждое поле/группа имеет own observed_at, freshness, coverage, continuity, missing/stale/recovering status и lineage. Потребитель фиксирует одну publication identity и прочитывает согласованную точку plus exact required lookback/event interval; запрещены независимо собранные в разные моменты «почти одинаковые» текущие данные без provenance. Витрина — общая версия/read-model и ссылки на canonical records, **не второй самостоятельный raw архив**, не независимый per-Strategy writer.

**Время:** capture поступающих `publicTrade` — event-driven немедленно и без 1Hz прореживания; публикация единого текущего среза — целевая периодичность около одной секунды и/или после committed change. Отсутствующие за секунду биржевые сделки не синтезируются. Закрытые свечи меняются только при доказанной closed UTC boundary; OI/funding/стакан/ликвидации приходят в собственных event/cadence и включаются как exact verified inputs только при наличии зарегистрированного consumer manifest. «Один срез в секунду» НЕ означает, что все источники обновляются в одну секунду либо становятся взаимозаменяемыми. Рыночный transaction commit и durable cursor/ACK предшествуют publication. Уведомление для latency может будить consumer, но не служит evidence вместо PostgreSQL.

**Обязательная потребительская граница:**
- Entry Engine: raw trade trigger, closed-bar geometry, ATR seeds, разрешённые context/feature fields — только опубликованные PG market facts с одним `publication_id`.
- Exit Engine: native postfill/MFE, текущая closed-bar geometry, разрешённые context/feature fields — та же publication + исходные immutable intervals; приватный факт fill и защита приходят от независимого account/Execution owner.
- Execution/Entry validity: отсутствие самостоятельного повторного Bybit Public REST/WS пересчёта Strategy geometry или цены сигнала. Pre-mutation проверка freshness/current-price/parameter safety использует тот же approved market publication с exact TTL; подписанное независимое Bybit account/order/position/protection readback и Exchange mutation остаются другим, обязательным authority.
- MAYAK/Dispatcher/Position Supervisor/analytics, если поставляют в торговлю objective facts, должны потреблять общий producer dataset либо производные версии в PG. Собственный parallel market capture нельзя удалить до проверки сохранения его spot, linear, OI, orderbook, liquidation, funding, context и audit capabilities. Новая Strategy не создаёт новый public socket.

**Отказы / restart:** complete required-data manifest указывает exact publication, underlying fact keys, history/seed, freshness, per-field producer and quality/coverage; missing обязательного факта блокирует **только affected decision**, а необязательного — не блокирует unrelated consumers. Новый verified WS epoch не восстанавливает историю старого OPEN Exit; independent signed account/position/protection/MFE и original native gap-repair обязательны. Source corruption не маскируется «свежей последней ценой» или повторным альтернативным REST чтением в Engine. База остаётся долговременной памятью, биржа — external fact origin.

**OWNER SCOPE CORRECTION 2026-11-10, Issue #470 — текущий набор = ровно пять:** ближайшая source-first реализация и новый общий MarketSource capture/MarketPublication охватывают только реально торгуемые `APTUSDT`, `ARBUSDT`, `DOTUSDT`, `INJUSDT`, `LTCUSDT` (нужные SPOT/LINEAR feeds лишь по exact manifest этих пяти). Ранее указанное в операционном roadmap «20 обязательных монет» **не является разрешением** расширять новый сбор: новые symbols включаются только после отдельного прямого распоряжения владельца. Возможность системы принимать больше инструментов сохраняется как архитектурная, а не как запущенный сбор.

Исторически действующий MAYAK имел собственное наблюдение 20 symbols. Пока не определены новый owner/эквивалентная замена или отдельное owner-approved сокращение этой capability, старые источники и потребители MAYAK не отключать, их данные не удалять. Это явно **частичный пятисимвольный rollout**, а не завершённая глобальная консолидация всех публичных feeds. R11/R14, выключение дублирующих сетевых подключений и полное обещание single-source readiness остаются BLOCKED по затронутым broader consumer scopes. Существующие пять original native tapes и Private Exchange evidence сохраняются. `CANON_CONFLICT=RESOLVED_FOR_FIVE_SOURCE_AUTHORING`; `MIGRATION_COMPLETE=NO`; `OLD_CAPABILITY_DECOMMISSION_ALLOWED=NO`; `LIVE_CHANGE=NO`.

**Migration gate:** сначала точная инвентаризация physical current producer→consumer, включая Observer mirror, MAYAK, Exit Shadow REST, R1/P90 Execution market rechecks, Position Supervisor, P90 postfill IPC и private account paths. Затем single-producer capture / PG versioned read-model / all consumer parity / gap+restart+OPEN Exit+MAIN/SUB / latency benchmark / scoped rollout. Старые market feed capabilities удалять или disable только после verified replacement; private Exchange truth, credentials, SL/TP, release/arm gates не переносить в public MarketSource. Реализация, статус и сервисный поэтапный план — DEV §59 и CURRENT_PROJECT_MAP (2026-11-10 checkpoint). Никакого автоматического LIVE.

`OWNER_DECISION=YES`; `CANON_UPDATE_REQUIRED=SATISFIED_AFTER_MERGE`;
`IMPLEMENTED=NO`; `DEPLOYED=NO`; `RUNTIME_BEHAVIOR_VERIFIED=NO`; `LIVE_CHANGE=NO`.

### 60.5.1 MAYAK observation-scope reduction, distinct from five-symbol native capture — OWNER DECISION 2026-11-11 (#470)

Прямое последующее решение владельца разрешает сократить прежний **20-symbol MAYAK collector** до **7-symbol observational panel**: APTUSDT, ARBUSDT, DOTUSDT, INJUSDT, LTCUSDT, BTCUSDT, ETHUSDT, при сохранении существующих аналитических возможностей на выбранных инструментах и истории прежнего 20-symbol BEFORE. Это точное owner-approved исключение из исторического preservation gate §60.5; оно **не** является семисимвольным расширением native MarketSource R01–R05 (там ровно пять), не переносит MarketSource ownership в MAYAK, не разрешает удалить другие producers/consumers и не даёт права автоматически включать LIVE.

Physical MAYAK source/consumer scope, качество BTC/ETH reference anchors, изменения cross-coin breadth и startup WARMUP — OBS §7.10.5.3; actor/retention/release/rollback — DEV §59 и ARCH §48; конкретный BEFORE→AFTER и статус — MAP/Issue #470. Не считать урезанную 7-symbol ширину статистически эквивалентной старой 20-symbol; все остальные требуемые trading/safety feed capabilities сохраняются независимо. `OWNER_DECISION=YES`; `CANON_AFTER_MERGE=YES`; `PHYSICAL_CUTOVER=NOT_VERIFIED`.
### 60.5.1.1 R11-only BTC/ETH observation extension — OWNER DECISION 2026-11-14 (#470)

**Позднейшее точное решение владельца (supersedes лишь запрет расширения семисимвольного MAYAK):** единственный физический Native MarketSource / общий `MarketPublication` МОЖЕТ быть расширен с пяти торговых symbols на `BTCUSDT` и `ETHUSDT` **только для MAYAK observational market-regime/relative reference inputs**. Утверждённое конечное множество market capture = `APTUSDT,ARBUSDT,DOTUSDT,INJUSDT,LTCUSDT,BTCUSDT,ETHUSDT`; trading/Strategy/Entry/Exit/Execution, native P90 LINEAR order trigger/closed-bar/ATR/real position scope остаются строго пять. Для BTC/ETH запрещены новые торговые решения, financial command/signal или отдельный source owner. Новые approved spot/linear event/ticker/book/liquidation + optional REST источники аналитики проходят один физический market owner и canonical PG publication, с field-level source/quality/epoch/TTL и оригинальной последовательностью без фальшивого continuity.

**Порядок:** это новое разрешение архитектуры, а не автоматическая подписка или финансовый release. Existing seven-coin MAYAK WS нельзя отключить до проверенного original-event replay, BTC/ETH reference continuity, REST/account-ratio/instrument-info, Dispatcher/WARMUP/fingerprint/derived-PG-context parity, PostgreSQL storage/backup/grants и безошибочного restart/rollback. Пять P90 native original trade журналов, signed OPEN Exit и private Bybit protection сохраняются неизменными. R11 physically closed только по DEV §59.6/OBS §7.10.5.8 и точному #470; R14 отдельно. `OWNER_APPROVED=YES`; `CANON_CONFLICT=RESOLVED_AFTER_MERGE`; `NEW_SOURCE_UNIVERSE_SEVEN=CANON`; `SOURCE_ENABLED=NO_BY_THIS_DECISION`; `MAYAK_CUTOVER=NOT_AUTHORIZED_BY_THIS_DECISION`; `LIVE_CHANGE=NO`.

### 60.5.1.2 P90_MINIMAL — временная source-область для рабочего торгового релиза — OWNER DECISION 2026-11-18 (#642)

Владелец явно приоритизировал **работающий P90 Entry → initial SL/TP → независимый Exit → подтверждённая биржевая защита** над расширенным постоянным сбором исследовательских данных. На период стабилизации в том же единственном Native MarketSource разрешён **P90_MINIMAL**: только пять текущих торговых LINEAR инструментов `APTUSDT, ARBUSDT, DOTUSDT, INJUSDT, LTCUSDT` и проверенный точный required-data manifest действующих `EntryPlan / ExitPlan / Execution / Position`. Исходные native `publicTrade` `seq/execId` без прореживания, closed 5m/15m с утверждённой глубиной, текущая ценовая/позиционная защита, необходимая forming/closed 1m и подтверждённые market-publication/epoch/quality сохраняются. Обязательность конкретного ORDERBOOK/TICKER проверяется по действующему подписанному потребителю; исключение требуется только после доказанной отсутствующей зависимости. Один producer, transaction source fence R07, independent signed Bybit Private, OPEN Exit и все financial gates неизменны.

**Временное исключение из §60.5.1–60.5.1.1:** семисимвольный MAYAK, BTC/ETH observation anchors, SPOT, R11 optional raw original journal и соответствующие дополнительные REST/WS subscriptions приостанавливаются с явной классификацией `PAUSED_BY_DATA_SCOPE`; их код, схемы, historical native/originals, durable checkpoints и возможность будущего возобновления **не удаляются и не переписываются**. Нельзя продолжать R11 с отсутствующими кадрами, объявлять наблюдение/WARMUP/Dispatcher READY по устаревшей семисимвольной истории либо использовать MAYAK как неявный mandatory gate для P90 без зарегистрированной текущей зависимости. Область capture задаётся проверенным deploy-time/owner-approved consumer manifest; новые темы и монеты включаются только при точной обоснованной потребности, через новую опубликованную конфигурацию и проверенный source epoch. Отсутствующий обязательный P90 input остаётся `BLOCKED`, не синтезируется и не заменяется другой ценой.

Это **не** новая StrategyVersion, не изменение Entry/Exit геометрии, TRAIL035, SL/TP, плеча, размера Entry, обработки открытых позиций, MAIN/SUB или LIVE. До физического переключения: scoped tests исходного пятисимвольного LINEAR контракта и сохранения старого SPOT/R11 режима, review cross-contour, full CI, exact GitHub SHA, no-duplicate-writer/signed exposure/backup/rollback preflight, controlled MarketSource start with new epoch, PG/native/closed/Entry/Exit parity и устойчивость диска. Реальный fill/SL/TP/Exit Bybit требует отдельного текущего OWNER ARM/financial gate и signed readback. `OWNER_DECISION=YES`; `CANON_AFTER_MERGE=YES`; `IMPLEMENTED/DEPLOYED/RUNTIME_VERIFIED=NOT_PROVEN_BY_CANON`; `LIVE_CHANGE=NO`.

### 60.5.2 R07 — transaction-scoped MarketSource epoch fence for command commit — OWNER DECISION 2026-11-14 (#470)

**Scope of owner continuation:** устранить подтверждённую #659 source-epoch time-of-check/time-of-use гонку в действующем R07 account-scoped Universal Entry Consumer. Один общий producer владеет native publicTrade и переводом source session ACTIVE/GAP; Consumer по-прежнему только читает общий MarketPublication/оригиналы и формирует финансовую команду исключительно из уже принятого EntryExecutionRequest. Ни новый источник финансовых запросов из R06, ни LIVE-arm, ни изменение Strategy/Exit policy этим решением **не** утверждаются.

**BEFORE:** Consumer в одной транзакции повторно доказывает подлинность source epoch, но отдельная транзакция MarketSource может зафиксировать GAP сразу после SELECT и до commit новой команды. **AFTER / target:** отдельный от долгоживущего producer-exclusivity lock, versioned advisory *transaction lock* на exact `market_source_id`: при изменении критичных полей source-session epoch или создании/удалении сессии DB-side guard берёт **EXCLUSIVE** и удерживает до producer transaction commit; перед последней R07-проверкой Consumer в **той же** транзакции, что command/dispatch, берёт **SHARED** и удерживает до собственного commit. Смена epoch и регистрация команды сериализованы. Один общий MarketSource lock допускает одновременных MAIN и произвольное конечное число SUB Consumer shared owners; разные MarketSource не блокируют друг друга. Обычная запись оригинального журнала/last_accepted_at не должна ждать epoch lock. Текущий session-long producer lock сохраняется и **никогда** не используется как Consumer lock.

**Source/role invariants:** Перед catalog/trigger ABI proof Consumer берёт `LOCK TABLE analytics.native_public_trade_source_sessions IN ROW EXCLUSIVE MODE NOWAIT` до конца command transaction: PostgreSQL ROW EXCLUSIVE совместим с собственным ROW EXCLUSIVE и ordinary MarketSource DML, но конфликтует с `ALTER TABLE DISABLE TRIGGER` (SHARE ROW EXCLUSIVE) и блокирует admin DDL-race. Эта table lock требует уже существующего у runtime `cripta` права INSERT/UPDATE, однако **сама ничего не записывает**, не создаёт нового source owner и не требует новых GRANT; при недоступности — fail-closed. **Source/role invariants:** DB trigger, созданный уполномоченным **PostgreSQL migration actor `postgres`**, защищает таблицу сессий независимо от конкретного Python producer path. Source writer остаётся физическим owner; runtime `cripta` работает по уже выданным DB grants, Consumer не получает новых прав UPDATE/DDL на оригинальные данные. Эффективная роль SQL-миграции, unix writer и SentinelX rail — разные identities; реальные ACL проверяются перед применением. Existing R06 strategy checkpoint является отдельной *mutable* зависимостью: в том же Consumer dispatch transaction нужна row-level shared защита exact checkpoint до последней проверки, чтобы R06 writer не изменил его до фиксации команды. Immutable original native event/MarketPublication и observation identity сохраняются; не вводится второй writer.

**Fail closed / release:** отсутствующий/выключенный/неверной версии trigger, невозможность DB schema/read lock, отклонённый transaction advisory shared lock, неизвестный или GAP source, конфликт checkpoint, timeout/deadlock/неизвестный commit outcome запрещают новую команду до repair/reconciliation; никакого implicit retry с повторной биржевой мутацией. Trigger installation и rollback — отдельная проверенная DDL-операция `postgres` после baseline/backup/ACL/dependency/lock ordering review, producer compatibility и signed safety. Deploy consumer binary только на exact source/installed/loaded release, без авто-arm. Independent real OPEN Exit/SL/TP и source-gap recovery сохраняются; отсутствие нового Entry не блокирует сопровождение открытой позиции. После update необходимы disposable PostgreSQL16 конкурирующие транзакции в обоих порядках, source restart/GAP, shared MAIN/N SUB, checkpoint mutation, trigger-disabled/DDL, lock timeout, rollback, original-data parity и runtime evidence.

**Status:** technical contract CANON on merged source only; source/SQL implementation, installed migration, runtime behavior и financial Entry readiness получают отдельные доказательства. R06 `SOURCE_ONLY/NO-ORDER` сохраняется; owner финансового EntryDecision/EntryExecutionRequest теперь определён §60.5.3. Независимая signed R09 Exit-приёмка остаётся отдельным gate. No LIVE change.

### 60.5.3 R06 -> account-scoped Universal Entry financial promotion — OWNER DECISION 2026-11-16 (Issue #642)

После физического перехода P90 на R06 наблюдательная capability и финансовая Entry capability разделены намеренно. **R06 остаётся единственным owner причинного SOURCE_ONLY P90 candidate/StrategySignal evidence и не получает права создавать `EntryDecision`, резервировать капитал/slot, создавать `EntryExecutionRequest` или мутировать Exchange.**

Новый владелец финансового шага — **обычный Universal Entry layer в account-scoped Consumer path**. Это не шестой верхнеуровневый слой и не новый торговый смысл. Причинная цепочка:

```text
R06 qualified future candidate + immutable publication/native identity
-> account-scoped Universal Entry financial promotion
-> current StrategyCard / EntryPlan verification
-> current AccountStateGeneration + exact StrategyExecutionBinding
-> atomic physical slot claim + capital reservation
-> EntryDecision
-> [ACCEPTED only] EntryExecutionRequest
-> existing R07 source-epoch fence / command dispatch
-> Execution
```

Переход **future-only**. Пока mainnet gate закрыт и real permissions/LIVE-arm отсутствуют, каждый MAIN/SUB Universal Entry Consumer обязан durable-синхронизировать собственный promotion checkpoint с текущим verified R06 decision checkpoint **без** создания StrategySignal/EntryDecision/request/slot/reservation. После exact account-scoped OWNER ARM разрешены только R06 candidates строго новее этого baseline. SOURCE_ONLY observations, накопленные до ARM, не исполняются; restart/delay не превращает устаревший candidate в поздний order. Candidate, утративший Strategy request freshness, пропускается fail-closed до текущей verified R06 границы.

R06 cutover prerequisite `mainnet=OFF + execution_permissions=0 + no OPEN/RECONCILIATION/pending request` относится к bootstrap/cutover новой причинной точки. После принятого R06 source checkpoint этот prerequisite **не является постоянным запретом** downstream финансовому lifecycle: R06 обязан продолжать source-only наблюдение при появлении штатных Entry requests/slot/reservation/positions, не создавая их сам.

Promotion и R07 dispatch используют exact тот же source session/publication/original native event и immutable Strategy/EntryPlan/ExitPlan identities. Source epoch drift, missing candidate payload, ambiguous same-native-event signal, stale candidate, отсутствующий account arm/safety/generation/binding, slot/capital rejection или unknown transaction outcome — fail-closed. Historical R06 rows без нового immutable candidate payload являются SOURCE_ONLY evidence и никогда не promoted.

Этот owner decision закрывает architecture capability gap из Issue #642, но сам по себе **не включает LIVE**. Required order остаётся CANON -> implementation/tests -> protected GitHub merge -> migration/deploy exact commit -> runtime evidence -> отдельный current owner-controlled re-arm. R07 §60.5.2 остаётся dispatch/fence owner уже созданного `EntryExecutionRequest`, а не producer финансового решения.


### 60.5.4 R10 current-quote proof for P90 pre-send protection — OWNER DECISION 2026-11-19 (Issue #854)

**Scope and cause.** P90 Entry may be rare; accepted account-scoped Entry must not be rejected solely because the last native publicTrade, and hence original ticker `lastPrice` field update, is older than two seconds while the current best-bid and best-ask are independently fresh. Original ticker deltas update field clocks only for fields explicitly changed. This is a defect in equating *last traded-price update time* to *current executable-quote freshness*, not permission to fabricate a new trade or timestamp. On 2026-11-18T23:50:45Z LTCUSDT SHORT failed pre-mutation R10; the historical exact inner reason was not durably preserved and must not be asserted retrospectively.

**Approved R10 proof for NEW P90 Entry** within one immutable native PostgreSQL `MarketPublication`, from the unique ACTIVE source epoch and exact LINEAR symbol/instrument/producer: the physical original `bid1Price` and `ask1Price` values and *their own original field timestamps* must each be fresh **at most 2 seconds** at the pre-send verification clock; reference/source/publication timing, identity, coverage, non-crossed positive prices and physically committed source facts remain verified. The original `lastPrice` remains positive, finite, exactly recorded and stamped with its unchanged original field timestamp, no future-time/source-session mismatch; **the age of that lastPrice field alone is NOT a 2-second veto**. A stale or absent current bid OR ask, stale physical current quote/reference, missing original lastPrice, source-gap/mixed epoch or failed provenance stays `BLOCKED`. A fresh quote never upgrades a stale original last trade into a new trade event.

Before the first Exchange mutation the P90 initial attached `stopLoss/takeProfit` (already produced by immutable Strategy policy) must remain strictly on the safe side of **all three proven observations: last traded price, current best bid and current best ask**, with exact tick/side geometry: LONG `SL < min(last,bid,ask)` and `TP > max(last,bid,ask)`; SHORT `TP < min(last,bid,ask)` and `SL > max(last,bid,ask)`. There is no repricing or silent modification of TP/SL. Missing or crossed/invalid quotes, invalid instrument tick, invalid protection, contradictory identity/time or unknown Exchange/account state remain fail-closed. Independent signed Bybit account/order/position/protection reads and subsequent reconciliation are unchanged.

**Ownership:** common MarketSource produces originals; Execution's R10 reader validates one PG publication and one exact physical compact-second row in READ ONLY REPEATABLE READ; Execution does not open Public REST/WS or synthesize prices. R08 Exit reading and original native publicTrade coverage are not weakened. R06 remains source-only; R07 remains transaction/epoch dispatch fence; no replay of historical Entry after ARM; no increase in capital/leverage, new TradingAccount, service permission, or automatic LIVE. Exact typed pre-send denial code must be persisted without raw credentials; transport/DB errors remain sanitized. Owner-approved canonical implementation path: CANON -> targeted regression + positive/negative synthetic tests -> protected CI/GitHub PR -> reviewed release only with trading-code deploy safety and explicit later owner-controlled ARM -> independent runtime proof and stability gate.

**Status:** `OWNER_DECISION=YES`; `CANON=AFTER_MERGE`; `IMPLEMENTED=NOT_PROVEN_BY_THIS_SECTION`; `DEPLOYED=NO_BY_THIS_DECISION`; `LIVE_CHANGE=NO`.


## 61. Minimum production PostgreSQL: current Strategies only by default — OWNER DECISION 2026-11-14 (Issue #642)

**Base invariant (supersedes narrower P90L90-only wording).** Production
PostgreSQL is operational storage, not a historical archive. By default it
MUST contain only the minimum data independently proven necessary for correct
operation, safety, financial truth, restart/recovery and bounded audit of the
currently canonical, non-retired Strategy/Version/Activation set, plus any
still-open/pending Exchange obligations owned by that current set.

Data from retired Strategy/Version, old research/observation/debug contours,
redundant physical views, extended raw history or "на всякий случай"
retention are not valid retention grounds merely because they may be useful
later.

**No excess retention by default.** Any storage beyond that minimum requires
a separate explicit OWNER DECISION before it is intentionally retained. That
decision must identify the exact data class/table(s), current consumer or
other reason, retention horizon/cutoff, maximum storage budget and
purge/compaction rule. Without such owner decision, data beyond the
current-Strategy minimum are RETIRE/DELETE candidates once exact
FK/consumer/actor/mutation safety is checked. An inactive/retired code path,
dashboard convenience, historical research reproducibility or possible future
use is not a retention owner.

**Current instantiation.** On 2026-11-14 the current Strategy scope is P90L90
MAIN/SUB and its exact current source/Entry/Exit/Execution dependencies. Owner
also approved retirement of all eight obsolete-data packages from production
PostgreSQL (cold MAYAK/Dispatcher copies, Entry V1/M3, old Strategy Dispatcher,
historical parity, old R1 PAPER, full unpinned JSON telemetry, obsolete minute
history and superseded state generations). The invariant follows any future
canonically current Strategy set automatically; it is not permanently tied to
the P90L90 name, five symbols or today's retention horizons. This decision
does not reactivate any Strategy or grant Exchange/LIVE rights.

This section **supersedes any presumption that inactive V1/M3/R1 research,
old MAYAK/Dispatcher full snapshots, or *_cold_20261107 SQL copies must
remain in hot PostgreSQL indefinitely**. It does **not** override §§48.3,
60.2–60.3 or DEV §§48–49 destructive migration gates: no SQL purge is
authorized by this document commit alone. A previous financial fill, real
position, order, original signed account evidence, actual fee, immutable
Strategy/ExitPlan or P90 source/causal lineage is not re-downloadable simply
because the owner will reacquire public market history.

### 61.1 Required minimum and exact consumers

Every retained class must have either a proven dependency on the current
non-retired Strategy set/open obligations or a separate explicit owner
retention exception under §61. No implicit historical-retention owner exists.

| Retained class in production PostgreSQL | Required boundary | Proven owner/consumer |
|---|---|---|
| Current immutable StrategyCard/Version/Activation, binding, EntryPlan/ExitPlan, eligibility/permissions and SECOND48 | Current P90L90 MAIN LTC/INJ; SUB DOT/ARB/APT; exact immutable versions and real-account scopes. Two owner-diagnostic v3 activations are currently enabled and must be classified before retirement | Strategy materializer, Entry/Exit, scoped admission, Execution, operator audit |
| Market-source candles, compact minute objective facts and seeds | Exact closed 5m/15m and all other required timeframes; PREV7D plus independently determined ATR200/warmup, quality, corrections, UTC identity, lineage and continuity | Shared MarketSource → Geometry/Entry/Exit |
| Native event facts and source checkpoints | **Minimum original ordered event/seq/execId/epoch/price-time range** needed by a real pending/open P90 Position, MFE/Exit and recovery; no blanket 7-day raw-trade lake | Native MarketSource → position-scoped Exit/MFE and causal consumers |
| Signed private account state and financial truth | Latest verified MAIN/SUB exposure/SL/TP/pending orders + immutable linked fills, fees, positions, ownership, protection, reconciliation and operator/control decisions | Private adapter → Execution/Lifecycle/Universal Exit + audit |
| Current hot observation and failure evidence | Only exact live consumer windows; unpinned full high-frequency JSON <=24h; older originals retained only for position/event evidence | Monitoring / read-model and incident owner |
| System recovery and reproducibility | **Allowlisted** necessary PostgreSQL/roles/config/secrets, source release and verified relevant audit; no repeated backup of stale ZIP reports, raw market archives or regenerable caches | Deployment/backup owner; separately verified restore |

A seven-day PREV7D trading input does **not** imply deleting needed older
ATR seeds or OPEN-Position native evidence at day 7. Conversely, a market
source that can repopulate seconds quickly is not authorized to accumulate
unbounded days of second-level data or multiple redundant physical views.

### 61.2 Explicit retired packages (not yet physically purged)

| Owner-approved package | Retirement boundary / safety exception |
|---|---|
| Six *_cold_20261107 tables | Cold copies of former MAYAK/Dispatcher; remove from hot SQL after FK/reader/writer and validated recovery proof, with exact authorized PostgreSQL DDL actor |
| Legacy Entry V1/M3 | Old decision events, advisory shadow contexts, geometry and opportunity history; remove retired writers and readers first; preserve any still-linked real exchange fills/fees/owner proof |
| Legacy Strategy Dispatcher | Assessments/runs and old event links; preserve only proven P90/real-position linked evidence |
| Legacy parity tests | Retire Entry V1 parity rows/runs after signed test-result and dependency disposition |
| R1 PAPER | Retire PAPER positions/orders/events **only after** resolving four historical OPEN PAPER rows; do not infer these are actual Exchange exposure |
| MAYAK/Dispatcher full JSON | Child→parent FK-aware <=24h retention; event-pinned records kept until independently safe |
| Historical market_minutes | Retain exact current approved P90 horizons and necessary seeds; older raw/compact facts expire unless explicitly necessary for live causal/recovery |
| Old account/capacity/reconciliation/supervisor generations | Retain latest signed state per account plus complete linked position/order/Exit/fault/financial evidence; retire superseded unpinned generations only after referential and independent audit checks |

**OWNER DECISION 2026-12-09 21:01 Almaty (#642) — Reconciliation historical fence.**
Для `runtime.reconciliation_runs` допускается единый существующий
проверяемый historical-fence contract вместо дублирующего безусловного
временного pin на точную legacy CLOSED-запись с отсутствующим `closed_at`.
Это не новая TTL и не исправление исторической позиции. Только для
независимо аттестованного exact-batch retention path: повторно проверить
защищённый audit терминальной signed MAIN/SUB flat boundary, current proven
account/connector scopes, весь исходный интервал страницы строго после
границы, неизменный полный хеш конкретной legacy-строки и полный inventory
прямых ссылок с сохранением всех связанных доказательств. Исключение относится
только к этой строке из temporal predicate `position_ownership`; все прочие
строки, включая unknown/open, все остальные temporal sources, NULL semantics,
page boundaries, exception/recovery neighbors и latest successful evidence
остаются защищёнными. Не присваивать legacy account или `closed_at`, не удалять
саму строку и связанные записи. Reader и sealed executor используют один
проверяемый контракт; transaction-local proof повторяется под существующим
полным набором pin-owner locks до DELETE и после него до COMMIT, с тем же
exact receipt/digest. Без этого bound gate действует исходный консервативный
screen. Неизвестный результат, drift или отсутствующее evidence блокируют
удаление; archive/restore, signed freshness, financial, consumer, exact KEEP,
actor/authorization и durable reconciliation gates не меняются. Source/CI,
installation и реальные подтверждённые удаления — отдельные состояния.

**Before/after capability.** BEFORE: legacy observation, historical
strategy/report/research tables remain physically queryable. AFTER: their
legacy-only full-history/report capabilities are intentionally retired by
owner; **P90L90 Entry/Exit/Execution, private account reconciliation and
source-gap recovery must not lose any current required fact**. Any legacy
capability with an active non-P90 consumer is a separate explicit retirement
decision/manifest, not an implicit replacement by a five-symbol source.
Retiring 7-symbol MAYAK observation is not equivalent to covering all seven
symbols with the five-symbol P90 MarketSource.

### 61.3 One bounded destructive migration and capacity acceptance

### 61.2.1 Explicit owner waiver for **disposable old advisory rows**

The 2026-11-13 owner re-confirmed that **rows** belonging exclusively
to retired Entry V1/M3/R1/Dispatcher/PAPER/research advisory contours may
be permanently discarded, even if an inactive old service still refers to
their tables. Keep the table schema when that minimizes compatibility
impact. No archive or restore copy of this *retired non-financial,
non-P90* historical payload is required. The owner accepts losing the
ability to retrieve those old advisory rows.

This narrow waiver applies **only** when production SQL and installed-code
evidence prove: (a) no current P90L90 Entry/Exit/Execution/MarketSource
consumer needs the rows, (b) no actual Exchange fill/fee, signed account
state, active/pending order, immutable Strategy configuration, position/Exit
proof or causal native event is lost, (c) there is no required FK/trigger
reference and the DB actor is exactly authorized, and (d) a bounded,
recoverable migration plan exists with independent P90 operational
continuity. A stale mention in an inactive retired code path does not
itself protect the rows. A still-running writer must be retired or proved
not to use that old path. This is an owner-approved **non-retention
classification**, not permission to bypass tool, Unix, database, release
or open-position safety gates.

For qualifying disposable rows, DEV backup/rollback checkpoints protect
the current **required** P90L90 data and code, not the discarded legacy
payload itself. Legacy archives need not be re-created or independently
restored merely to throw them away. An existing system backup can remain
an operational rollback checkpoint without promising that retired data
is required to be reconstructible. This clause is the explicit narrow
exception to §48.3(3)/(4) for the *unneeded old advisory payload* only.
The full independently tested restore gate continues for changes that
could affect irreplaceable/linked current P90 trading data, except for the
separately bounded physical-only maintenance exception in §61.4.

Before any DATA/DDL mutation:

1. Verify GitHub authority, installed/loaded identity, all active writers,
   consumers and FKs, append-only triggers, views/SQL function dependencies,
   jobs/locks and safe maintenance execution actor (DEV §50.4, §§5.1/19).
2. Independently verify signed Bybit MAIN **and** SUB open positions,
   protective orders, pending commands, partial fills and actual Exit owner.
   Incomplete proof => no mutation affecting their data/operational producer;
   mainnet=OFF or local empty hot_positions alone is not enough.
3. Produce a row/table-specific immutable manifest: KEEP / DELETE / MOVE,
   exact reason, scope, cutoff/ATR seed and position pin, dependency owners,
   expected rows/bytes, method and rollback path; no guessed market
   re-download equivalence for native seq.
4. Test required backup/restore for protected data/roles/config with exact
   approved filesystem + PostgreSQL actor; never use a tool-security denial
   as permission to switch to root or change actor. Do not delete original
   protected financial/causal evidence.
5. Retire obsolete *effective* writers/readers in a tested exact Git-first
   release; preserve dashboard/report/analysis behavior where still required.
   Do not silently DROP a table that loaded code still writes.
6. Apply reviewed, FK/trigger-aware bounded R11 purge with operator approval
   and post-count verification. Physical reclaim R12 uses exact current
   heap/index/lock/available-space evidence: avoid blind VACUUM FULL or
   other large rewrites on the 20-GiB full SSD. Report actual
   `pg_total_relation_size`, `pg_database_size`, `PGDATA` and ext4
   `df` before and after separately, never equate DELETE rows with bytes
   returned to filesystem.
7. Accept a measured System-SSD growth/retention budget (OS/runtime + PGDATA
   + WAL + emergency free reserve) below physical 20 GiB; test representative
   market-source ingestion for >=7 days (R13). The implementation may not
   cure repeated disk exhaustion by increasing SSD without an explicit
   separate owner decision.

**Status when adopted:** OWNER DECISION / CANON; execution and SQL purge NOT
DONE by this documentation action. No LIVE-arm, Exchange mutation, service
restart or strategy version change.

### 61.4 Two-table context-only physical R12 — OWNER DECISION 2026-11-14 (#642)

This is an **exact context-only R12 permission** arising from the owner's
direction to continue safe storage cleanup and update canon where necessary.
It applies only to one offline `VACUUM (FULL, ANALYZE)` of
`dispatcher_v2.coin_market_contexts` and `mayak_v2.coin_market_contexts`
after old non-pinned rows were already retired. It is **not** permission to
delete or alter any of the remaining linked rows or their evidence and is
not a generic replacement for DEV §49 full physical cluster rollback.

The narrow maintenance operation may proceed without an independently
tested **whole production-cluster** restore only if all of the following
specific protections pass immediately beforehand:

1. Production Exchange/Entry/Exit/MarketSource writers are stopped and
   PostgreSQL has no active writer or conflicting migration. LIVE arm remains
   OFF. This operation does not touch any original native event, real order,
   financial execution, fee, Position, private account generation, or actual
   P90 Entry/Exit/MFE/SL/TP owner. Unknown signed Bybit status does **not**
   waive the ordinary gate for those unrelated tables or allow LIVE.
2. A fresh backup of the **complete affected physical-row logical contents**
   and their direct event-link evidence has been independently restored in
   a separate isolated PostgreSQL 16 cluster on the Data SSD. The isolation
   proof must cover **all** 450 Dispatcher contexts, 450 MAYAK contexts,
   and 718 linked `research_context.dispatcher_v2_event_links`, with
   full-row hashes, exact original row fingerprints, no orphan references,
   archive SHA256, successful scratch server restart and second comparison,
   then stopped scratch server. It is a **scoped recovery proof**, not
   a claim of complete P90/trading cluster recovery.
3. Original system backup generations, GitHub source and exact loaded
   maintenance script remain available. The scoped recovery archive and
   manifest are on the independent Data volume, not the 20-GiB System SSD.
   The maintenance code must be CI-tested, GitHub-main reviewed, installed
   byte-identically root-owned read-only, and executed by the **actual Unix
   and PostgreSQL `postgres` actor** via one exact allowlisted command.
4. Preflight actual root free space at least **700 MiB** and independently
   check WAL/free disk, source/target relation sizes, 450+450 row counts and
   both context fingerprints, 718 links, and zero missing MAYAK contexts.
   No active producer, speculative CASCADE, table/index DROP, new Strategy,
   ad hoc SQL, or automated restart. One table at a time; bounded lock and
   statement timeouts; checkpoint and full source/linked-row QC after each
   independent physical table rewrite, including ext4 and PG bytes.
5. If any gate or table QC fails, **stop** the second rewrite; report the
   completed first rewrite separately, and preserve the verified Data-volume
   archive. A `VACUUM FULL` cannot be rolled back atomically across the two
   tables. Do not claim PASS solely because SQL returned exit code 0.

This is a risk-bounded **physical representation maintenance** carveout:
the protected logical contents and FK relationship are not being deleted or
changed, and a complete independent restore of exactly those affected rows
was demonstrated. The full cluster + roles/config/WAL tested rollback is
**still mandatory** for DEV §49 move/rebuild, deleting or changing any P90
financial/causal fact, unverified source/Position owners, or a future wider
database rewrite. The existing scoped proof is not transferable to another
table, batch, release, date or actor. No LIVE re-arm is authorized.

### 61.5 Single-table `analytics.market_minutes` R12 — OWNER CONTINUATION #642

This is a separate, narrowly scoped **physical-only** PostgreSQL
`VACUUM (FULL, ANALYZE)` maintenance permission for exactly one relation:
`analytics.market_minutes`. The owner approved removal of historical
non-P90 minute evidence (13 obsolete symbols already deleted through the
separate 847,340-row R11) and instructed continuation to physically reclaim
space. The remaining **483,770** minute rows across exactly seven symbols
(LTCUSDT/INJUSDT/DOTUSDT/ARBUSDT/APTUSDT and BTCUSDT/ETHUSDT; **69,110 per
symbol**, source `ms-bybit-mainnet-public-v1`) are **KEEP, not DELETE**.

Do **not** extrapolate §61.4's prior 450+450 context proof to this table.
A new, complete scoped production SELECT backup and independently restarted,
isolated PostgreSQL 16 restore must pass for **all 483,770 current rows**,
with streaming content SHA-256 over primary-key-ordered full rows, unique
PK integrity, all three ready original indexes, source identity and exact
seven cohort counts. The compressed custom-format dump and verified SHA256
manifest must remain on the independent Data disk. A single missing row,
changed full-row hash, missing index or source drift blocks physical R12.

Execution restrictions:
1. Production Entry/Exit/MarketSource/exchange-mutating writers must remain
   stopped, mainnet ARM must not be enabled as part of maintenance. No active
   conflicting SQL writer, migration, backup restore, or table lock.
2. Before: approved GitHub `main` source, scoped CI PASS, exact byte-matched
   root-owned non-writable maintenance script, Unix **and** PostgreSQL
   `postgres` actor, and **one exact SentinelX allowlisted command**. No
   generic sudo/Python/SQL execution, actor escalation or security workaround.
3. Exactly 483,770 source rows, unique `market_source_id, instrument_id,
   observed_minute` primary key, correct seven symbol groups, three valid
   indexes, no inbound FKs/custom triggers, and SHA256 identical to the
   isolated restored archive. Retained P90/ATR seed/minute continuity may
   not be changed by this R12 operation.
4. At least **2.5 GiB actual root filesystem free** immediately before
   beginning, measured WAL bytes and clean CHECKPOINT; fail closed if
   insufficient headroom, blocked lock or signature drift. Do not disable
   `fsync`, remove `pg_wal`, drop indexes or change DB configuration.
   `VACUUM FULL` is a separate non-transactional physical rewrite;
   set bounded lock/statement timeouts, then recompute source/full-row
   hash, rows, index integrity, PGDATA/WAL and ext4 free bytes independently.
5. Stop and classify failed/unknown work. Never claim physical reclaim
   without independent SQL plus filesystem before/after and no-op
   preservation of all protected rows. The isolated backup scope is
   sufficient **only for this single physical-only relation rewrite**, not
   for deleting any protected P90 minute, native events, source checkpoints,
   signed private/financial evidence or broader PGDATA/cluster relocation.

All other full-system backup, independently tested cluster rollback, actor,
consumer, signed Bybit and LIVE gates remain unchanged. This physical-only
permission does not authorize another trading Strategy, producer restart,
LIVE ARM or general PostgreSQL retention change.

### 61.6 Single-table `mayak_v2.snapshots` physical-only R12 — OWNER CONTINUATION #642

Following §61.4 and §61.5 owner-directed storage maintenance, a new,
independently bounded physical-only `VACUUM (FULL, ANALYZE)` is permitted
for the exact relation `mayak_v2.snapshots` **without any logical DELETE**,
DROP, CASCADE, index removal or change to linked research/real evidence.
Current production evidence: 7,883 rows, approximately 990,740,480 bytes
total (including approximately 987,824,128 TOAST bytes). Of these, 450
snapshot IDs are retained FK references from the four current MAYAK/
Dispatcher coin/global/shared context tables; 7,433 others are not FK-linked
at this checkpoint. The current unpinned JSON payload is small, so the
large physical TOAST size is evidence of bloat, **not** proof that simply
deleting the 7,433 rows will free nearly a gigabyte.

Guard rails for this **new single-relation scope**:

1. Preserve **all 7,883** source rows exactly, including all original
   `id/observed_at/state/confidence/payload/engine_version/
   snapshot_kind/regular_minute` values, the primary key/index definitions,
   and every present outbound/inbound FK. Do not apply an advisory TTL DELETE
   here. Before and after, verify the complete row set via streamed SHA256
   over PK-ordered full rows and exact source row count. Any source drift
   blocks execution.
2. Independently restore a fresh complete scoped custom-format `pg_dump`
   into an isolated PostgreSQL 16 instance on the separate Data SSD;
   validate all 7,883 rows, table constraints, PK and indexes, complete-row
   SHA256, exact referenced IDs in the **four** 450-row context tables,
   and stable identity of all nine inbound snapshot-reference FK classes.
   Stop/restart the scratch cluster, revalidate, then stop it and retain
   SHA256-verified archives plus a root-owned read-only manifest. This is
   scoped restore evidence, not full production cluster recovery.
3. Trading Entry/Exit/MarketSource/Exchange-mutating services must remain
   stopped, with no active competing PostgreSQL producer/DDL/migration or
   conflicting table lock. Independent research jobs are not implicitly
   stopped; verify they do not write this table. No LIVE arm.
4. Execute only byte-identical CI-tested GitHub-main code, installed
   root:root 0644, as **actual Unix+DB `postgres`** using a single
   exact command in the SentinelX allowlist, after root filesystem
   free >= **2.0 GiB**, WAL <=768MiB and independent source/manifest
   preflight PASS. Lock timeout <=3s, statement timeout bounded,
   PostgreSQL CHECKPOINT, no index DROP/other PostgreSQL config change.
   If insufficient space, evidence or host permissions, stop before write.
5. Independently verify post-rewrite exactly the same 7,883 complete rows
   and full SHA256, all original indexes and all inbound FK references,
   original 450 context-linked IDs, actual SQL relation size and ext4
   free-space delta. A lost SentinelX result requires host-state proof
   before retry. Do not re-run a completed physical rewrite.
6. This single physical-only carveout is **not** consent to delete pinned
   snapshots, old financial/private accounts, P90 causal rows or native
   publicTrade source tapes, nor permission for wider PGDATA/cluster changes
   or LIVE/trading-service restart. All ordinary scoped and full-cluster
   gates continue outside this one exact table.

### 61.7 Native PostgreSQL lifecycle and bounded physical maintenance — OWNER DECISION 2026-12-11 (#642)

Разделяет разовое устранение накопленного physical bloat (R12) и постоянное
штатное обслуживание. §§48–48.4 и §61.1 сохраняют классы, provenance, сроки,
обязательства и ownership; §§61.4–61.6 остаются историческими exact
однотабличными разрешениями, не шаблоном ежедневного обслуживания.
Процесс исполнения и пороги принадлежат DEV §48.3.1, торговая пауза/возврат
— TC §4.19.4, consumer lifecycle — OBS §7.10.6.

- PostgreSQL native RANGE partitioning — предпочтительная организация
  больших time-bounded append-only data families, где доказана совместимость
  PK/unique/FK/index, late arrivals, current consumer window и causal pins.
  Не назначать произвольный TTL защищённым данным. Для mutable current state
  использовать bounded generations/current pointer и tuned ordinary AUTOVACUUM;
  не превращать всё подряд в секционированные таблицы.
- Producer пишет один canonical fact; consumer получает те же необходимые
  facts через совместимый contract. Не копировать каждую просроченную строку
  в другую PostgreSQL таблицу лишь ради последующего DELETE. Scheduler,
  а не row trigger, оценивает истечение срока. Будущие секции создаются
  заранее, предусмотрены late arrivals и bounded recovery.
- Owner данных/consumer contract классифицирует целую секцию по exact
  interval, remaining obligations, durable references, pins, recovery
  class и required archive proof. Maintenance исполняет только конкретный
  разрешённый lifecycle; не решает самостоятельно экономику Strategy,
  не удаляет current generation, unresolved commands, open-position/Exit
  evidence, original native causal facts либо irreplaceable audit.
- Для полностью eligible секции применять native DETACH PARTITION
  CONCURRENTLY там, где PostgreSQL 16 и actual FK/default-partition/locking
  contract это допускают; затем DROP именно отсоединённой секции после
  повторной проверки identity и отсутствия obligations. При невозможности
  безопасного detach — bounded alternative or defer, no CASCADE.
  DROP удаляет физические файлы секции; обычный VACUUM переиспользует место,
  VACUUM FULL переписывает конкретную relation и требует exclusive lock.
- Штатные bounded retention/partition maintenance/autovacuum независимы
  от MAIN/SUB inventory и не требуют остановки торговых служб, signed FLAT
  или повторного полного restore для каждого цикла. Proof depends on
  actual data class and affected scope; existing financial/causal retention,
  actor, backup/rollback, lock and preservation gates remain.
- Migration to partitioned storage is a separate tested CORE/cross-contour
  schema/consumer change, not a maintenance utility side effect.
  Preserve original logical identities/row lineage, constraints and
  consumer parity; prove capacity and rollback before cutover.
  Exact relation candidates (not approved schema or TTL): market source
  seconds/minutes/native events, snapshots, publications; review generations
  and mode states separately. No new tables, schema mutation or deletion
  is authorized by publication of this section alone.

Current R12 is one bounded physical-only repair of accumulated bloat under
DEV §48.3.1. Existing independently verified immutable restore evidence is
reused while valid for the affected scope; prove current affected logical
content and recovery coverage, not equality of unrelated continually changing
tables. Do not repeat whole database/server restore by calendar, chat or
advisory refresh. §61.2.1 still protects irreplaceable/current P90 facts:
for a physical-only rewrite the new DEV §48.3.1 scoped recovery rule applies
only with demonstrated affected-scope recoverability and logical preservation.
It does not waive full recovery proof where the actual operation changes
or deletes protected facts, performs a wide cluster rewrite or DEV §49
cold-copy/rebuild. No existing financial/Exchange safety or ARM gate is
relaxed. Seven-day storage stability remains required under §48.3.

## 62. PostgreSQL-only trading component architecture — OWNER DECISION 2026-12-18 (#865)

Источники решения: Issue #865 comments 7842655430 (SM-01 discovery) и
7842721222 (owner clarification). Целевой контур — пять логических runtime
компонентов, не пять новых уровней торговой семантики. §1 является прежней
концептуальной классификацией ответственности и не предписывает физические
процессы в этом целевом контуре. Для target interaction §62 имеет приоритет
над прежними физическими связями §§9, 50–60 и routed docs; старые контракты
сохраняются как legacy migration/rollback evidence, не как target requirements.

### 62.1 Владельцы и транспорт

| Owner | Вход через PostgreSQL | Выход через PostgreSQL |
|---|---|---|
| MarketSource | Требования к market facts, включая незакрытые обязательства | История, текущие market facts, provenance, coverage, source state |
| Strategy Monitor | Активные versioned StrategyCard, Activation, immutable планы, необходимые market facts | Требования к данным, EntryCandidateFact, causal checkpoint, scoped input/output state |
| Entry | EntryCandidateFact, планы, account/position/authorization state | StrategySignal, attempt, admission decision, idempotent execution request |
| Exit | OPEN StrategyPosition, immutable ExitPlan, signed protection/account facts, market facts | ExitDecision, idempotent execution request, удерживаемые OPEN obligations |
| Execution | Разрешённые Entry/Exit requests, authorization и ownership | Signed private account/order/fill/position/protection facts, request outcome, reconciliation state |

MarketSource получает только утверждённые public данные от Bybit; Execution
является единственным authenticated private Exchange owner. Другие
компоненты не обращаются к Bybit. Между компонентами — исключительно
PostgreSQL, включая health/status; ни прямых вызовов, ни IPC, ни обязательных
status.json, ни AppServer/Gateway/Supervisor. Количество физических инстансов
определяется scoped account isolation и deployment, а не количеством Strategy.
PostgreSQL, Release Controller, sysadmin/backup/management infrastructure
не являются дополнительными торговыми decision components. 

### 62.2 Strategy Monitor: универсальное вычисление
StrategyCard остаётся immutable, с owner-approved version/fingerprint;
StrategyActivation — самостоятельное mutable состояние. Materializer
публикует immutable EntryPlan/ExitPlan без скрытых числовых defaults.
Strategy Monitor автоматически читает active bundles; параметры конкретной
Strategy, включая universe, direction, lookback, geometry и freshness
requirements, берутся из карточки/материализованного плана. В исходном коде
только reusable algorithms, не списки P90, MAIN/SUB, монет или параметров
конкретных стратегий. Новый экземпляр поддерживаемого алгоритма не требует
изменения кода; неизвестная/неполная конфигурация блокирует affected scope.

Каждое требование описывает точный тип и identity данных, source/instrument,
timeframe/event grain, coverage/lookback/seed, freshness, causal anchor,
provenance и потребителя. MarketSource объединяет требования по
канонической physical identity, использует сохранённую историю, догружает
доказанные пробелы, поддерживает обновление и прекращает сбор только после
отсутствия всех active и outstanding obligations. Retention и immutable
audit остаются отдельными контрактами; деактивация не означает DELETE.

EntryCandidateFact — нормализованный, causal, versioned факт точки входа
с точной identity Strategy/Activation/EntryPlan, market publication/event
identity, временем события и validity; атомарно связан с durable checkpoint,
одно событие не публикуется повторно как новый кандидат. Не является
StrategySignal/EntryDecision/order/ARM. Entry сохраняет ownership финального
StrategySignal и admission; независимые стратегии не арбитрируются.
Истёкший кандидат допускается только в audit/replay, не в новый request.

INPUT_OK и OUTPUT_OK — независимые scope-specific state contracts.
Отсутствие нового кандидата при доказанно завершённом вычислении не является
output failure. Неизвестность, gap, stale input и invalid config
suppress affected candidates без остановки процесса; при восстановлении
продолжение с exact cursor автоматически. Ошибка одной Strategy не
откатывает независимо подтверждённую другую. Unknown commit/outcome требует
reconciliation до повторной записи; повреждённые/непроверенные данные не
выдаются за READY, no silent fallback.

### 62.3 Сохранение обязательных capabilities при удалении legacy owners

| Legacy obligation | Target owner / contract |
|---|---|
| Observer computation, causal cursor, original event identity | Strategy Monitor / DB candidate + checkpoint, no duplicate identity |
| Market history, native identity/continuity, R09/R10/R11 source facts | MarketSource / original persisted facts & coverage; no fabricated seq |
| Private Runtime signed proof, account generation and private order/fill/recovery | Execution / credential-bound signed DB fact with freshness, exact account/connector/fill identity |
| Gateway readiness / OWNER authorization preservation | Entry and Execution separately validate scoped persisted readiness + existing authenticated owner authorization; no self-ARM |
| Position/Lifecycle Supervisor recovery and OPEN protection | Exit owns position decision/recovery, Execution verifies actual exchange protection/reconciles mutation; DB state and durable incidents |
| AppServer/UI/read-model | Not required for target trading runtime; optional future presentation only, cannot own trading decisions |
| Observer/Lifecycle health/status | Each owner publishes its own independent DB state, scoped typed failures and durable incident delivery |

This is an obligation assignment, NOT evidence of implementation or of
permission to decommission. Signed OPEN positions retain original immutable
ExitPlan and protection until confirmed final close, even if activation or
MarketSource/Monitor has failed. Required Exchange protection, account
isolation, exactly-once logical request, unknown outcome reconciliation,
OWNER ARM/DISARM and mandatory incident delivery must be tested before
affected legacy owner ceases. Operator authorization remains an independent
authenticated control action, never inferred from DB health or restart.

### 62.4 Transition, acceptance and boundaries

SM-01–SM-07 is one causal CORE roadmap. SM-01: actual current source/card
and obligation inventory, this architecture and exact DB contract map.
SM-02: reusable strategy/data-demand catalogue + migrations. SM-03:
independent Monitor. SM-04: MarketSource contract union and history/coverage.
SM-05: migrate the two current strategies with identical-market-data parity.
SM-06: independent compute/recovery, shared data, deactivation, signal
freshness/identity/admission, OPEN obligation and no-order end-to-end proof.
SM-07: verified target cutover and controlled decommission, historical
source preserved, exact rollback. Do not build a legacy IPC/status adapter
into the target. If old downstream must change to consume a DB contract,
that is a causally required scope change, not a rewrite of its algorithms.
Prove each actual current capability before retirement; no dual production
writer or duplicate executable request.

Acceptance remains the 15 owner checklist items of the approved roadmap:
both actual strategies; algorithm parity; versioned changes without Python
modification; new strategy demands; automatic history; demand withdrawal;
dedup market data; no stop on shortage; auto-resume; strategy isolation;
MarketSource restart resilience; fresh compatible Entry facts; no double
execution; OPEN obligation preservation; old Observer out of runtime.
Additional target invariant: only the five trading component roles communicate
through PostgreSQL, no mandatory extra business daemon. Existing source
algorithms, financial gates, exact release/rollback and robot acceptance are
not waived. Source change alone is not deployed behavior.
