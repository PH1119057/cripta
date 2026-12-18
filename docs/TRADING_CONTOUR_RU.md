# CRIPTA — торговый контур: STRATEGY / ENTRY / EXIT / EXECUTION

**Версия:** 3.14
**Дата:** 2026-12-18
**Статус:** активный канонический контракт торгового контура

**Целевой interaction contract (OWNER DECISION 2026-12-18):** ARCH §62 владеет новым PostgreSQL-only контуром. Strategy Monitor вычисляет и публикует EntryCandidateFact; Entry сохраняет StrategySignal/attempt/admission/execution-request. Exit сохраняет exact immutable ExitPlan и OPEN obligations, Execution — единственный private Exchange owner. Legacy описания физических Gateway/Observer/Private Runtime/Supervisor/IPC здесь применяются только к существующему runtime и rollback до проверенной миграции. Торговая семантика, действующие карточки, safety и financial gates не отменяются.

Этот документ объединяет правила четырёх связанных частей торгового контура:
Strategy, Entry, Exit и Execution. Верхняя архитектура определяется
`docs/CRIPTA_ARCHITECTURE_RULES_RU_*.md`, терминология — `docs/CRIPTA_GLOSSARY_RU*.md`.

# 1. STRATEGY — владелец торгового смысла и планов

Strategy layer владеет торговым смыслом и lifecycle утверждённой Strategy.

Пассивным immutable справочником является `StrategyCard`. Сам торговый смысл
не живёт внутри Entry/Exit Engines.

Внутри Strategy layer существует `Strategy Materializer`, который
детерминированно создаёт `EntryPlan` и `ExitPlan` exact Strategy version и
публикует их в устойчивый active-plan registry. Materializer не наблюдает рынок
и не создаёт `StrategySignal`/ExitDecision.

## 1.1 StrategyCard

`StrategyCard`:
- утверждается владельцем;
- неизменяема после утверждения;
- имеет version/fingerprint;
- не меняется автоматически от статистики;
- содержит все параметры, влияющие на решение и исполнение конкретной Strategy.

Изменение любого торгового параметра означает новую версию Strategy.

## 1.2 Что принадлежит Strategy

Strategy может определять минимум:
- symbols/universe;
- direction;
- Entry geometry;
- timeframe;
- временную глубину геометрии;
- ширину/формулу зон;
- правила совмещения нескольких геометрий;
- stabilization minutes;
- touch/retest/count/sequence;
- cooldown/reset/embargo;
- MAYAK/Dispatcher context consumption;
- capital allocation;
- amount/size;
- leverage;
- execution order policy;
- protection;
- hard stop/TP/BE/trailing;
- holding;
- Exit geometry/context rules;
- hedge, если он включён.

Любой real hedge additionally requires a compatible Exchange position-mode
contract. В current one-way same-symbol hedge unsupported и fail-closed.

Если параметр отсутствует, Entry/Exit/Execution не имеют права подставить
историческое торговое значение по умолчанию.

## 1.3 H9/H3 как параметры Strategy

H9 и H3 — названия геометрий по временной глубине, а не глобальные константы
системы.

Текущая исследуемая первая Strategy использует H9:
- 5m на глубине 9 часов;
- 15m на глубине 9 часов;
- их совмещение по правилам Strategy.

Это не означает, что любая будущая Strategy обязана иметь H9.

H3:
- 5m на глубине 3 часа;
- 15m на глубине 3 часа;
- их совмещение.

H3 сейчас не является Entry condition текущей первой Strategy.

Owner-confirmed baseline 2026-09-25: H9=540m (108x5m+36x15m), H3=180m (36x5m+12x15m); одинаковая формула extrema/zones; Wilder ATR200 отдельно на каждом timeframe; zone half-width=ATR*0.5. `gap/confluence` Strategy-owned, baseline gap=0. Legacy shock/reset/cooldown не входит в baseline. Сначала проверяется exact baseline equivalence, затем отдельно исследуются ATR period/multiplier и иные варианты.

Strategy владеет GeometrySpec. Один exact `symbol + GeometrySpec fingerprint` может причинно рассчитываться/храниться наблюдательным контуром как versioned Geometry timeline и переиспользоваться Entry/Exit/Position Supervisor/Analyst. Изменение result-affecting параметра создаёт другой fingerprint. Наблюдательный контур не выбирает торговые параметры и не получает trading policy.

## 1.4 Стабилизация

Время стабилизации задаётся в Strategy в минутах отдельно там, где оно нужно.

Никакое найденное исследованием значение не становится значением по умолчанию
универсального Entry Engine.

## 1.5 Несколько Strategy

Несколько Strategy могут одновременно создать независимые и даже
противоположные StrategySignal. Entry Engine не выбирает между ними по качеству
или направлению.

Для real mutation действует отдельный physical-slot admission contract.
Текущий Bybit Unified linear one-way contract допускает один active owner
lifecycle на account + symbol + positionIdx=0.

Если exclusive slot claim получить нельзя, attempt получает
EXCHANGE_POSITION_OWNERSHIP_CONFLICT и real EntryExecutionRequest не создаётся.

Встречный StrategySignal не закрывает и не неттирует чужую StrategyPosition.
Analyst может сохранить его только как counterfactual с exact block reason.

Same-symbol hedge в one-way режиме unsupported и fail-closed. Hedge-mode,
subaccount isolation или внутренний netting требуют отдельного owner-approved
contract.

## 1.6 Материализация

Из exact StrategyCard/version `Strategy Materializer` создаёт immutable
`EntryPlan` и `ExitPlan`.

Материализация выполняется при activation/load/restart/recovery в тех местах,
где это требуется реализации. Materializer может быть функцией, классом или
service; это implementation detail внутри Strategy layer, а не новый
верхнеуровневый слой.

Каждый план обязан нести exact:
- strategy_id;
- strategy_version;
- strategy_fingerprint;
- собственный plan fingerprint.

Любое поле, влияющее на решение или исполнение, должно иметь доказанный
сквозной consumer path. Неподдержанный параметр означает fail-closed для
активации, а не silent ignore.

## 1.6.1 Деактивация Strategy и открытая позиция

Выключение StrategyActivation запрещает новые Entry по этой activation, но не
переписывает и не осиротевляет уже открытую StrategyPosition.

Открытая позиция до final close продолжает использовать exact Strategy version,
ExitPlan, protection/emergency policy и lineage, которые были привязаны при её
открытии. Новая версия Strategy не может подменить ExitPlan существующей
позиции.

## 1.7 Исследование

Исследование никогда не меняет Strategy автоматически.

Результат становится торговой policy только после отдельного решения владельца
и создания новой Strategy version.

## 1.8 Strategy settings и экспериментальные версии

Настройки конкретной Strategy не хранятся в глобальных defaults и не
дублируются в отдельном непрозрачном `strategy_settings`-мешке. Они
раскладываются по owner-owned policy-блокам StrategyCard:

- `entry_policy` — условия и параметры Entry;
- `touch_policy` — касания/retest/cooldown;
- `capital_policy` — капитал/leverage;
- `protection_policy.initial_protection` — базовая биржевая защитная рамка,
  известная уже при Entry;
- `exit_policy` — динамические правила сопровождения/Exit;
- `lifecycle_policy` — lifecycle/hedge и другие сквозные правила;
- MAYAK/Dispatcher policies — только явно разрешённый Strategy-specific
  consumption context.

Значения, которые ещё исследуются, сначала живут в Strategy Candidate/Draft.
Если нужно провести воспроизводимый shadow/MICRO_LIVE эксперимент, владелец
утверждает точный снимок как новую immutable StrategyCard/version. Это
утверждает только конкретный экспериментальный снимок и не превращает его
числа в глобальные defaults или обязательный Exit для будущих Strategy.

Базовая защитная рамка и динамический Exit — разные сущности. Например,
временный hard stop/верхняя защитная граница могут быть переданы в
`EntryExecutionRequest` как initial protection, даже если H3/касания/BE/
trailing ещё исследуются и не утверждены как динамический ExitPlan.

Даже если защитные границы известны в момент Entry, их owner остаётся Strategy
через `protection_policy`, а не Entry Engine.

Если lifecycle_policy.hedge включён, authoring/materialization/readiness обязаны
проверить совместимый Exchange position mode. В current one-way same-symbol
hedge не может быть сохранён как silently executable.

Для нового Strategy authoring:
- каждый поддерживаемый setting имеет явный `enabled`;
- disabled setting не несёт скрытого торгового числа;
- authoring template не содержит числовых trading defaults;
- неподдержанный decision/execution-affecting setting нельзя silently сохранить
  как исполняемый: authoring/materialization/readiness обязаны fail-closed.

## 1.9 Strategy-owned market context interpretation

Торговый смысл объективного MAYAK/Dispatcher context принадлежит только exact
Strategy version.

Каждая StrategyCard, которая может читать market context, обязана явно
декларировать usage отдельно для фаз ENTRY, OPEN_POSITION/POSITION и EXIT.

Для каждой фазы declaration различает минимум:

~~~text
NONE
OBSERVE_ONLY
POLICY
~~~

Пустой/отсутствующий список context requirements не считается доказательством
осознанного NONE.

Если фаза имеет POLICY, exact Strategy version хранит versioned Strategy
Context Policy с feature/context id, required scope, causal freshness/quality
requirement, comparator/condition, missing/stale behavior, resulting Strategy
decision/action и exact version/fingerprint.

Один и тот же MarketRegime разные Strategy вправе трактовать противоположно.
MAYAK/Dispatcher не могут сами добавлять эту интерпретацию.

Research result также не меняет её автоматически:

~~~text
MARKET FACT / CONTEXT
-> RESEARCH / OOS
-> OWNER DECISION
-> NEW STRATEGY VERSION
-> TEST / SHADOW
-> LIVE EQUIVALENCE
-> MICRO_LIVE
-> LIVE
~~~

Materializer/readiness обязаны fail-closed, если Strategy заявляет POLICY, но
поддержка/consumer path required context не доказаны.

## 1.10 R1 — historical implementation candidate (RETIRED 2026-10-26)

**CURRENT OWNER DECISION 2026-10-26:** R1 и конкретная `r1_five_symbols` StrategyActivation более не действуют как текущая торговая Strategy. Владелец явно снял R1 с дальнейшей проверки Universal Entry; нельзя включать или копировать её Entry/Exit policy, параметры, one-account owner-arm или старые MICRO_LIVE исключения в новую Strategy без нового исследования, отдельного решения и версионирования. Ранее опубликованные ниже R1 параметры сохраняются **исключительно как исторический контракт и evidence**, не как активные defaults или разрешение на LIVE. Производственный R1 был деактивирован штатным CAS-контролем: `enabled=false`, `disabled_at IS NOT NULL`, наблюдатель перешёл в IDLE. Дальнейшая цель — отдельно проверить MAIN/SUB на будущей явно утверждённой Strategy и universal Entry/Exit, сохранив все safety gates. 

**OWNER DECISION 2026-10-27 — reversible R1 service retirement:**
while the R1 Strategy remains retired, its old `cripta-exit-runtime.service`
(V36.1, legacy MAIN BE/trailing) is to be **stopped and disabled from autostart**,
not deleted from source or database. Current production check found no
open legacy Exchange positions or queued/running old Exit commands, and
the systemd stop/disable was verified. Retain its code, unit definition and
historical observations for 1–2 release cycles / approximately a week of
stability; physical cleanup requires a later separate owner decision and
release. The already-disabled `cripta-r1-reverse-worker.service` remains
inactive. New Universal ExitPlan execution must never fall back to historical
R1 Exit rules. This does not authorize disabling canonical Position Supervisor,
Lifecycle Supervisor or account-safety coverage: those are still required by
ARCH §9 and its account-scope replacement checks.

HISTORICAL OWNER DECISION 2026-10-04: `R1` была label исследованной L5-3 Strategy Candidate, но ниже зафиксирован exact implementation target, разрешённый для реализации и SHADOW/test validation. Это всё ещё не production Strategy ID и не разрешение MICRO_LIVE/LIVE.

```text
GEOMETRY
  L5-3 = rolling 36 fully closed 5m candles
  ATR = Wilder ATR200
  half_width = 0.5 * ATR200
  strict STAY = all 6 finalized states have equal opposite structural boundary

ENTRY SIGNAL
  LONG  = touch current lower_inner
  SHORT = touch current upper_inner
  entry-side structural boundary stable >= 6 finalized 5m states
  current working_width_pct_lower >= 1%

ENTRY EXECUTION
  signal first; no pre-confirmation order
  ordinary FLAT Entry = PostOnly LIMIT_OFFSET 0.10% favorable from confirmed calculated R1 Entry price:
    LONG  = Entry * (1 - 0.0010)
    SHORT = Entry * (1 + 0.0010)
  PostOnly must fail/cancel rather than cross as taker
  no time-based taker fallback
  pending Entry is cancelled/skipped when its six-state L5-3 structural extrema change, R1 structural rule becomes invalid, the opposite target is reached before fill, or an opposite qualified signal supersedes it; ATR200-only inner-boundary drift does not cancel the resting order

OCCUPANCY / PING-PONG
  same-symbol ONE_WAY ownership remains mandatory
  while occupied, same-side qualified Entry is ignored
  first qualified opposite Entry keeps baseline hard-flip semantics:
    immediate taker close of current position
    immediate taker open of the opposite position
  this hard-flip path does not receive maker-delay optimization

EXIT
  dynamic target = opposite RAW structural L5-3 extremum (LONG max(high36), SHORT min(low36)); ATR-free Exit price
  when price reaches an already-resting target -> reduce-only LIMIT maker TP
  when a newly recalculated target is already marketable -> immediate taker close
  any owner-approved hard/forced close remains immediate taker
  no trailing/chase/maker-wait delay is allowed for hard exits

TERMINAL REPLAY
  unresolved final position is not force-closed
```

Research evidence checkpoint 2026-10-04:
- strict all-six STAY produced the same event/economics result as the earlier endpoint-STAY replay on the tested OLD90 + RECENT14 raw datasets;
- hard stops at -1.0%, -1.5% and -2.0% worsened aggregate R1 economics and are not part of this implementation target;
- confirmed-entry PostOnly offsets 0.05%, 0.10% and 0.20% were replayed with causal occupancy; 0.10% was the strongest aggregate candidate across both the current first-five cohort and all 15 screened symbols;
- pre-confirmation fifth-state maker placement is rejected: it changed Entry semantics and produced premature invalid fills;
- delayed maker conversion of hard exits is rejected by OWNER DECISION 2026-10-04 because future adverse movement is unbounded relative to the small fee saving; hard exits remain immediate taker.

The current first-five R1 cohort remains: `APTUSDT / INJUSDT / DOTUSDT / LTCUSDT / ARBUSDT`.

R1 implementation does not satisfy real-arm readiness by itself. Before any real Exchange mutation, an owner-approved initial loss-containment contract, exact immutable StrategyCard/version, implementation/replay equivalence, SHADOW evidence, LIVE EQUIVALENCE, MICRO_LIVE and all gates from §4.7 remain mandatory. Until that chain is complete, mainnet stays disarmed.

## 1.10.1 R1 — documentation-to-implementation mapping

DOCUMENTATION RESEARCH 2026-10-04: exact R1 contract из §1.10 сопоставлен с
текущими StrategyCard / EntryPlan / ExitPlan / Execution contracts и с
research lineage из `RESEARCH_COMPUTE §19`.

### Что сохраняется без изменения торговой семантики

R1 реализуется как **новая immutable StrategyCard**. Существующие
`entry_v1_monitor_*` и `experimental_h9_h3_*` не редактируются и не
переиспользуются как R1.

OWNER DECISION 2026-10-04: R1 разворачивается как **пять отдельных
immutable StrategyCard — по одной на каждый symbol**, при этом каждая карточка
владеет обоими направлениями LONG+SHORT и полным ping-pong lifecycle:

```text
r1_aptusdt  -> symbols=[APTUSDT] -> direction_policy=[LONG, SHORT]
r1_injusdt  -> symbols=[INJUSDT] -> direction_policy=[LONG, SHORT]
r1_dotusdt  -> symbols=[DOTUSDT] -> direction_policy=[LONG, SHORT]
r1_ltcusdt  -> symbols=[LTCUSDT] -> direction_policy=[LONG, SHORT]
r1_arbusdt  -> symbols=[ARBUSDT] -> direction_policy=[LONG, SHORT]

capital_policy per Strategy:
  requested_amount = 10 USDT
  leverage = 1x

one-way physical slot:
  account/product/symbol/positionIdx=0
  one active R1 position per symbol
```

Это сохраняет исследованную семантику: LONG и SHORT **не разделяются на две
независимые Strategy одного symbol**. Opposite Entry остаётся transition одной
StrategyPosition внутри той же per-symbol StrategyCard. Разделение на отдельные
LONG-card и SHORT-card запрещено для R1 v1, потому что создало бы конкуренцию за
один physical slot и изменило бы исследованный ping-pong lifecycle.

Сумма 10 USDT и leverage=1x принадлежат StrategyCard, а не общей online-trading
настройке. Их последующее изменение требует новой immutable Strategy version,
если меняется торговая/капитальная policy.

R1 EntryPlan должен материализовать:

```text
watch geometry:
  timeframe = 5m
  rolling fully closed candles = 36
  ATR = Wilder ATR200
  zone_half_width_atr = 0.5
  strict STAY states = 6
  working_width_pct >= 1%

LONG  touch = lower_inner
SHORT touch = upper_inner

flow/OI/hourly-swing/cooldown/legacy confluence filters = OFF
pre-confirmation placement = FORBIDDEN
```

R1 Entry execution policy:

```text
confirmed signal
-> LIMIT_OFFSET 0.10% favorable
-> PostOnly
-> maker fill or no Entry

LONG  limit = confirmed Entry * 0.999
SHORT limit = confirmed Entry * 1.001
```

Для R1 **numeric time TTL не является исследованным торговым правилом**.
Pending Entry живёт только пока структурный R1 signal остаётся действительным и
должен быть отменён при любом из условий из §1.10: six-state L5-3 structural extrema changed,
R1 structural rule invalidated, opposite target reached before fill, opposite qualified signal
superseded. ATR200 влияет на ширину зоны, но не является самостоятельным сигналом отмены.
Сдвиг внутренней вычисленной границы из-за ATR200 не переставляет уже отправленный
PostOnly LIMIT: сохраняются начальная цена и структурные экстремумы сигнала. Existing generic implementation requirement
`entry_limit_ttl_seconds > 0` therefore cannot be silently reused for R1;
implementation must support signal-validity lifetime without inventing an
untested timeout. No timeout-to-taker fallback is allowed.

Cancellation audit must preserve the actual Strategy-owned cause. In particular,
an R1 `SIGNAL_VALIDITY` cancellation such as `R1_EXACT_ENTRY_LEVEL_CHANGED`,
`R1_SIGNAL_RULE_INVALIDATED` or `R1_OPPOSITE_TARGET_REACHED_BEFORE_FILL` must
not be recorded as a TTL expiration. Once Exchange reconciliation proves
`Cancelled + zero fill`, reservation/slot/request release evidence uses the
generic zero-fill cancellation class plus the exact causal reason.

OWNER DECISION 2026-10-19 (separation of geometry ownership): Entry/H9 uses ATR200-inclusive inner-zone geometry for admission, overlap and depth; Exit TP uses the opposite raw structural extreme of the same 36 fully closed 5m candles without ATR200. Changes in ATR alone never move an open TP and never increment the structural TP-move counter. For LONG this Exit target is max(high36), for SHORT min(low36). This decision supersedes older R1 descriptions linking Exit TP to ATR-shifted inner boundary, but does not modify Entry geometry, Entry price, H9 alignment, slot ownership, or hard-stop protections. The 20/30/40/50 structural-shift closures remain experimental replay scenarios, not LIVE policy.

R1 ExitPlan:

```text
normal target:
  opposite RAW structural L5-3 extremum (LONG max(high36), SHORT min(low36)), without ATR200

already-resting target price hit:
  reduce-only LIMIT maker TP

new causal geometry makes recalculated target already marketable:
  immediate MARKET / taker close

opposite qualified Entry while occupied:
  immediate MARKET / taker close current
  immediate taker open opposite
  same Strategy / same symbol / one-way transition

hard-stop / break-even / trailing / liquidation exit / time exit:
  not part of current R1 implementation target
```

Waiting for a maker price on a hard exit is explicitly forbidden for current R1.
Historical event-study improvement is not promoted because the adverse tail
during waiting is not bounded by the small fee saving.

### Required implementation deltas before an exact R1 card can run

Current code is not yet equivalent to the contract above. The implementation
pass must close these exact gaps rather than changing R1 semantics:

1. **Strategy authoring:** current new-card validator allows exactly one
   direction. It must allow combined `LONG + SHORT` for the explicit
   bidirectional R1 contract without relaxing unrelated Strategy validation.
2. **Entry geometry:** current generic market watch does not yet have the exact
   strict-six L5-3 operator required by R1.
3. **PostOnly Entry:** current `LIMIT_OFFSET` runtime path sends `GTC`.
   R1 needs explicit PostOnly propagation through StrategyCard -> EntryPlan ->
   EntryExecutionRequest -> Execution.
4. **Pending Entry invalidation:** current numeric TTL mechanism is insufficient.
   R1 needs cancellation by exact Strategy signal validity, with no invented
   numeric timeout and no taker fallback.
5. **Dynamic maker TP:** `local_zone_exit` exists in authoring/PAPER surfaces
   but current readiness marks it not wired for LIVE. R1 needs exact
   opposite-inner target ownership, resting reduce-only maker order and causal
   replacement.
6. **Close-and-reverse:** opposite R1 Entry while a same-symbol position is
   owned must be an atomic/auditable one-way lifecycle transition. A normal
   competing Entry admission must not race the still-owned slot.
7. **Hard exit:** marketable target reprice / forced close remains immediate
   taker. No trailing/chase/PostOnly wait is added.

### Protection and activation boundary

Research did not select a trading hard-stop at `-1.0/-1.5/-2.0%`;
those variants worsened R1 economics and remain rejected as normal Exit policy.

OWNER DECISION 2026-10-04 introduces a separate **catastrophic initial
loss-containment guard** for real-money R1:

```text
initial catastrophic stop = -10.0% from actual filled Entry
execution = immediate MARKET / taker
scope = every R1 StrategyPosition
purpose = terminal safety only; not normal R1 Exit optimization
```

This `-10%` guard is not research evidence of optimal Exit. It is the
owner-approved terminal loss-containment path required for MICRO_LIVE and must
not alter dynamic opposite-inner TP, PostOnly Entry, or ping-pong semantics.

OWNER DECISION 2026-10-07 clarifies mandatory **Entry-time exchange
protection** for R1. At every real R1 Entry, Execution must submit protection
with the opening order itself:

```text
initial SL = catastrophic stop at -10.0% from the Entry execution anchor
initial TP = exact RAW opposite L5-3 structural extremum, independent of ATR200

LONG  initial TP = max(high36) of fully closed 5m bars
SHORT initial TP = min(low36) of fully closed 5m bars
source fact      = fact.r1_opposite_inner_target
```

The initial TP is **not** a fixed `+N%` target. It is the causal
opposite structural extremum of the same causal 36 fully closed 5m bars;
ATR200 remains available for Entry alignment/overlap/depth but does not enter the Exit TP price. Its purpose at Entry is exchange-resident
autonomous protection: if CRIPTA loses server/network/runtime immediately
after fill, Bybit must already hold both the catastrophic SL and the
opposite-zone TP.

After fill/reconciliation:
- the catastrophic SL is re-anchored to the actual average fill when required;
- the Entry-time TP keeps the exact causal opposite-inner target price until an
  Exit decision replaces it;
- Universal Exit remains the owner of subsequent dynamic TP updates and may
  replace the resting TP only when the opposite RAW structural L5-3 extremum changes;
  ATR200-only inner-boundary drift must not change the existing TP;
- if the opposite target is reached before a pending PostOnly Entry fills, the
  pending Entry is invalidated by the existing exact signal-validity contract.

This clarification does not create a fixed percentage TP, does not make the
catastrophic stop a normal Exit rule, and does not transfer dynamic Exit
ownership to Entry/Execution.

Current corrected immutable R1 Strategy version for this contract =
`1.1-micro-live`; historical `1.0-micro-live` cards remain immutable evidence.

OWNER DECISION 2026-10-04 replaces the previous DEMO prerequisite. Current R1
rollout is:

```text
IMPLEMENT
-> TEST
-> IMPLEMENTATION / LIVE EQUIVALENCE
-> MICRO_LIVE on mainnet
-> runtime behavior evidence
-> owner review before any larger limits
```

MICRO_LIVE limits for R1 v1:

```text
strategies = exactly 5:
  r1_aptusdt / r1_injusdt / r1_dotusdt / r1_ltcusdt / r1_arbusdt
requested_amount per Strategy = 10 USDT
leverage = 1x
maximum simultaneous requested capital = 50 USDT
position mode = ONE_WAY
positionIdx = 0
other Strategy activations = disabled
```

The five immutable R1 cards may be armed on mainnet only after all §4.7 gates
are proved against the exact published/deployed release. Owner approval in this
section satisfies the **policy decision** to proceed to MICRO_LIVE, but it does
not waive any technical fail-closed gate, identity check, reconciliation check,
or release-evidence requirement.

No existing legacy stop, TP, BE or trailing setting may be inherited as an R1
default. Any change to `10 USDT`, `1x`, the five-symbol cohort or the `-10%`
catastrophic guard requires a new immutable Strategy version / owner decision
as applicable.

# 2. ENTRY — универсальный Entry Engine

## 2.1 Назначение

Entry Engine — универсальный активный исполнитель EntryPlan.

Каноническая схема:

```text
НОРМАЛИЗОВАННЫЕ ПРИЧИННЫЕ ФАКТЫ РЫНКА
        +
АКТИВНЫЕ ENTRY PLAN
        ↓
ENTRY ENGINE / CAUSAL MARKET WATCH
        ↓
СОВПАДЕНИЕ УСЛОВИЙ КОНКРЕТНОГО ПЛАНА
        ↓
STRATEGY SIGNAL
        ↓
ATTEMPT / ENTRY DECISION
        ↓
optional EXECUTION REQUEST
```

## 2.2 Strategy не создаёт signal как процесс

StrategyCard является пассивной policy.

Entry Engine сам фиксирует `StrategySignal`, когда причинные рыночные факты и
разрешённый/обязательный context удовлетворяют конкретному активному EntryPlan.

## 2.3 Независимость планов

Для каждого market fact Entry Engine рассматривает все активные EntryPlan,
относящиеся к symbol.

Разные Strategy имеют отдельные состояния, могут иметь разные Entry и
противоположные направления и создают разные `signal_id`.

Entry не вводит winner/priority/arbitration между Strategy.

## 2.4 Entry не владеет торговыми числами

В коде Entry допустимы только универсальные операции и техническая механика.

Торговые значения приходят через EntryPlan:
- lookback/depth;
- geometry formula;
- stabilization;
- touch;
- gap/confluence;
- cooldown/reset;
- sensors/context;
- amount/leverage/execution policy;
- lifetime/TTL;
- другие Strategy-owned поля.

Запрещены скрытые глобальные H9/H3/130 bars/30m/60m или иные исторические
торговые значения по умолчанию.

## 2.5 Entry zone / Entry point

`Entry zone` и `Entry point` — общие понятия, а не одна универсальная формула.

Текущая первая исследуемая Strategy может формировать вход через совмещение
H9 5m + H9 15m. Другая Strategy может использовать иной способ.

Поэтому Entry Engine не должен предполагать:
`Entry == H9`.

Если Strategy использует зональную геометрию, физические объекты называются
нейтрально:
- нижняя граничная зона;
- верхняя граничная зона;
- рабочий диапазон;
- внутренняя граница;
- внешняя граница.

LONG/SHORT задаёт роль этих объектов только на уровне Strategy.

## 2.6 EntryDecision и границы сущностей

Канонический перечень token -> entity определяется только
docs/CRIPTA_GLOSSARY_RU*.md.

Минимальные EntryDecision outcomes:
- ACCEPTED;
- STRATEGY_CONDITION_REJECTED;
- INSUFFICIENT_AVAILABLE_FUNDS;
- EXCHANGE_POSITION_OWNERSHIP_CONFLICT;
- OPERATIONAL_SAFETY_BLOCKED;
- STALE_OR_UNKNOWN_REQUIRED_STATE;
- EXPIRED;
- CANCELLED.

ACCEPTED разрешён только после successful real Entry admission.

EXCHANGE_POSITION_OWNERSHIP_CONFLICT — штатный admission outcome, а не
lifecycle fault.

EntryDecision.EXPIRED/CANCELLED относятся к strategy_attempt до принятого request.
После ACCEPTED EntryExecutionRequest использует собственные request-state
tokens, например REQUEST_PENDING / REQUEST_DISPATCHED /
REQUEST_ACKNOWLEDGED / REQUEST_EXPIRED / REQUEST_CANCELLED /
REQUEST_RECONCILIATION_REQUIRED / REQUEST_TERMINAL.

## 2.7 Real Entry admission: slot claim + capital reservation

Обязательный порядок и атомарность определены ARCH §5.1.

Смысл:

```text
required account / position-mode validation
-> atomic physical slot claim
-> atomic capital reservation
-> EntryDecision
```

Успешные slot claim и reservation должны быть зафиксированы all-or-nothing.
Если reservation не получена, slot claim откатывается/освобождается в том же
admission transaction. Unknown post-dispatch state не освобождает claim или
reservation до reconciliation.

OWNER DECISION 2026-10-11: Acknowledgement and cancellation may race for the exact same Exchange order. Terminal RELEASED is valid only with durable exchange evidence: matching orderId, Cancelled with cumulative fill zero, no actual executions, and exact cancellation lineage. Unknown/partial outcomes remain RECONCILIATION_REQUIRED and fail-closed. This does not authorize repeating a mutation or changing the Entry policy.


OWNER DECISION 2026-10-06: required account/capital state real Entry берётся
только из current AccountStateGeneration=COMPLETE. Generation объединяет
wallet/account type, positions, active orders, available capital и exact
position-mode refs active real symbols. Новый COLLECTING не портит предыдущий
COMPLETE; новый terminal FAILED блокирует admission до следующего COMPLETE.

Для generation-backed real Entry не применяются независимые секунды
wallet_age, reconciliation_age или capacity_age. Поле
capacity_max_age_seconds, присутствующее в historical/current StrategyCard
для совместимости, не является real-admission gate при наличии
AccountStateGeneration. StrategySignal / EntryExecutionRequest expiry остаётся
отдельным Strategy-owned временным контрактом.


Physical claim обязан иметь durable identity минимум:
exchange_position_slot_claim_id, exchange_position_key, strategy_attempt_id,
strategy_id/version, direction, claim_state, claimed_at, released_at,
release_reason.

Для replay фактический winner определяется только durable claim/reservation
ordering. Если exact ordering отсутствует, результат помечается UNKNOWN, а не
восстанавливается по ближайшим timestamps.

Position-mode state является required account state. Fresh verification
обязательна при real activation/re-arm, добавлении symbol, recovery/reconnect
без доказанной continuity и после обнаруженного Exchange configuration change.
Для каждого production real Entry exact mode proof берётся из current COMPLETE
AccountStateGeneration.

Текущий утверждённый contract:
ONE_WAY + positionIdx=0. Unknown/stale -> STALE_OR_UNKNOWN_REQUIRED_STATE.
Свежий, но несовместимый mode/positionIdx -> OPERATIONAL_SAFETY_BLOCKED с
block_reason=EXCHANGE_POSITION_MODE_MISMATCH.

Для production generation-backed admission fresh означает exact
position-mode ref current COMPLETE AccountStateGeneration для данного symbol,
а не отдельное истечение секундного fresh_until. fresh_until может сохраняться
как provenance/compatibility для activation/recovery и historical контуров, но
не является параллельным per-entry clock gate.

## 2.8 После fill

После confirmed open fill создаётся logical StrategyPosition с exact
Strategy/EntryPlan/ExitPlan lineage и фактическими exchange/order/fill refs.

Durable physical slot claim переходит от strategy_attempt к exact
StrategyPosition и остаётся активным до final flat/reconciliation.

Entry больше не сопровождает позицию. Entry price и causal snapshot сохраняются
как исторические факты.

# 3. EXIT — универсальный Exit Engine

## 3.1 Назначение и ownership

`Exit Engine` — универсальный активный исполнитель `ExitPlan`.

Количество Strategy ему не важно. Он получает StrategyPosition + exact
ExitPlan, наблюдает только разрешённые этим планом причинные facts/context и
создаёт `ExitDecision` при выполнении конкретного правила.

После confirmed fill сопровождение принадлежит ExitPlan той же exact Strategy
version, которая открыла позицию.

Exit Engine обязан claim/acknowledge StrategyPosition. Entry больше не владеет
позицией.

## 3.2 Неизменяемая точка входа

Фактическая `Entry price` — исторический факт состоявшегося входа.
Она не двигается вслед за рынком.

Снимок геометрии/фактов момента Entry хранится для аудита и причинности.

## 3.3 Текущая геометрия после Entry

Текущая геометрия Strategy продолжает причинно пересчитываться после входа.

Для H9 это означает, что она может:
- двигаться вверх;
- двигаться вниз;
- оставаться стабильной;
- менять граничные зоны/рабочий диапазон;
- изменяться многократно в течение одной позиции.

Движение может возникать как от 5m-, так и от 15m-компоненты.

Сопровождение анализирует актуальную геометрию относительно:
- фиксированной Entry price;
- предыдущего состояния;
- текущей цены;
- состояния позиции.

Исторический Entry snapshot и текущая геометрия — разные объекты.

Для owner-approved L5-3 Strategy текущая L5-3 после confirmed fill является
Exit-side геометрией. Entry один раз передаёт initial protection, рассчитанную
из Entry snapshot; последующие изменения L5-3 не дают Entry права менять TP/SL.
Если exact ExitPlan разрешает dynamic L5-3 target, Exit Engine может заменять TP
по противоположному сырому структурному экстремуму L5-3 (LONG — max(high36), SHORT — min(low36)),
без ATR200 в цене TP и в условии его перестановки,
сохраняя Entry/Exit ownership boundary.

Если одну и ту же Strategy geometry потребляют Entry, Exit, Position Supervisor
и Analyst/replay, они обязаны использовать один versioned geometry contract:
одинаковую formula/inputs/time semantics и fingerprint либо доказанно
эквивалентную реализацию. Независимые «похожие» расчёты разных компонентов не
считаются одной геометрией.

Не требуется искусственно считать актуальную геометрию «той же неизменной
исходной зоной».

## 3.4 H3

H3 сейчас является геометрией сопровождения/research:
- 5m на 3 часах;
- 15m на 3 часах;
- совмещение двух компонентов.

H3 не является Entry condition текущей первой Strategy.

Наблюдение H3 не создаёт торгового эффекта само по себе. Чтобы H3 двигала stop,
trailing или закрывала позицию, правило должно быть явно утверждено в новой
Strategy version.

## 3.5 Initial protection и возможные Exit actions

Для SHADOW Strategy initial protection может быть disabled как inert authoring
slot. Для Strategy, которой разрешена real Exchange mutation, owner-approved
loss-containment обязателен.

`protection_policy.initial_protection` принадлежит Strategy и передаётся в
Execution при открытии. Execution обязана подтвердить фактическое состояние
защиты на Exchange (в составе opening contract либо сразу после fill — согласно
возможностям адаптера). Missing/unsupported/unconfirmed protection блокирует
real activation/dispatch или поднимает
`POSITION_WITHOUT_CONFIRMED_INITIAL_PROTECTION`; система не подставляет global
stop.

Dynamic Exit может быть disabled/экспериментальным, но это не разрешает
намеренно держать real position без loss-containment.

Readiness real Strategy требует как минимум одного доказуемого terminal
loss-containment/close path и exact protection-failure/emergency contract.
Отсутствие такого пути блокирует real activation/dispatch; SHADOW authoring от
этого требования не получает Exchange rights автоматически.

ExitPlan может разрешать:
- SET/REPLACE stop;
- SET/REPLACE TP;
- fee-aware break-even;
- trailing;
- REDUCE;
- CLOSE;
- time exit;
- zone/geometry exit;
- MAYAK/Dispatcher context-based exit;
- protection/holding;
- hedge lifecycle.

Hedge lifecycle исполним только при совместимом Exchange position-mode contract.
В текущем one-way same-symbol hedge unsupported и fail-closed.

Exit Engine не может выполнить action, отсутствующий в ExitPlan.

Никакое старое исследовательское число не является default.

## 3.6 ExitDecision и Execution

Когда условие ExitPlan выполнено, Exit Engine создаёт exact `ExitDecision`.

Принятое ExitDecision создаёт `ExitExecutionRequest` с exact
StrategyPosition/Strategy/ExitPlan lineage.

Exit Engine не мутирует Exchange напрямую.

## 3.7 Position observation

Карточка позиции должна позволять сохранять:
- fixed Entry price;
- exact Strategy binding;
- current geometry snapshots;
- geometry changes over time;
- MFE/MAE;
- protection changes;
- exact Exit decisions/execution;
- context links.

Наблюдение не равно торговому решению.

# 4. EXECUTION — техническое исполнение

## 4.1 Назначение

Execution — техническая граница между уже принятым торговым решением и внешней
торговой площадкой.

## 4.2 Вход Execution

Execution получает typed `ExecutionRequest`.

Логически различаются:
- `EntryExecutionRequest` — от принятого EntryDecision;
- `ExitExecutionRequest` — от принятого ExitDecision.

Entry request несёт signal/attempt/EntryDecision/EntryPlan lineage.

Exit request несёт StrategyPosition/ExitDecision/ExitPlan lineage.

Оба несут exact strategy_id/version/fingerprint, symbol/direction и необходимые
Strategy-owned execution/protection параметры.

## 4.3 Запрет собственной торговой логики

Execution:
- не выбирает Strategy;
- не меняет Entry formula;
- не вычисляет H9/H3 как собственную policy;
- не подставляет 130 bars/9h/3h/stop/leverage/TTL как глобальный trading default;
- не переоценивает MAYAK/Dispatcher;
- не решает, что LONG лучше SHORT.

Если нужная Strategy-owned policy отсутствует или unsupported — fail-closed.

## 4.4 Обязанности Execution

Execution отвечает за:
- validation exact identities/fingerprints;
- exchange adapter;
- order preparation/submission;
- idempotency;
- client/exchange IDs;
- fill truth;
- fees/slippage, где они измеримы;
- initial protection;
- retries без двойной мутации;
- reconciliation;
- durable handoff;
- recovery after restart;
- technical fail-closed.



## 4.4.1 Read-only SIGNAL_VALIDITY unavailability for outstanding Entry — OWNER DECISION 2026-10-12

An outstanding Exchange-acknowledged PostOnly Entry remains an Exchange order. A temporary failed public ticker/kline read during periodic Strategy SIGNAL_VALIDITY revalidation is **not** an unknown Exchange mutation outcome. The verifier must report UNKNOWN/deferred, make **no cancellation or new mutation** from missing evidence, and retry only after bounded backoff. It must never infer SIGNAL_VALIDITY=true or false from absent/stale data. Report durable actionable degraded data-read evidence without manufacturing an ExchangeMutationBarrier or global mainnet disarm solely for this pre-cancel read failure.

The outstanding order must continue to be monitored by Exchange reconciliation and its Strategy lifetime contract; an unavailable read does not grant indefinite silent safety clearance. A failed/ambiguous mutation, uncertain fill, unsafe Exchange reconciliation, genuine protection/position invariant violation, or any independent global gate reason retains the existing fail-closed emergency contract. Recovery and LIVE re-arm are not implicit side effects of this change. This section does not change Strategy signals, target geometry, cancel-on-verified-invalid rules or Exchange mutation ownership.

## 4.5 Exchange-agnostic

Bybit является текущим подключённым провайдером.

Архитектура Execution должна позволять другие биржевые адаптеры без изменения
Strategy/Entry semantics.

## 4.6 Operational safety

Неизвестная позиция, stale private state, потеря reconciliation, неизвестный
fill/qty/protection или owner kill имеют право технически остановить mutation.

`EMERGENCY_CLOSE` является execution capability, а не самостоятельной policy.
Автоматическое emergency action допустимо только по exact owner-approved
`lifecycle_policy.emergency_policy`/protection-failure contract. Он задаёт
разрешённый action, fault/trigger, time/freshness condition и reconciliation.
Без такого contract Lifecycle Supervisor только поднимает fault/fail-closed и
не изобретает close.

`owner kill` не равен автоматическому close: он действует только в объёме
своего owner-approved control contract.

Это operational safety, а не новая оценка рынка.

## 4.7 LIVE-arm readiness

Переход SHADOW -> LIVE EQUIVALENCE -> MICRO_LIVE -> LIVE не происходит
автоматически после deploy.

До owner-approved real arm должны быть доказаны минимум:

```text
CANON_CURRENT=PASS
REMOTE_COMMIT_VERIFIED=PASS
SOURCE_LIVE_IDENTITY=PASS
TESTS=PASS
LIVE_EQUIVALENCE=PASS
PAPER_REAL_DECISION_PARITY=PASS

EXCHANGE_ACCOUNT_IDENTITY=PASS
POSITION_MODE_FRESH=PASS
POSITION_IDX_EXPECTED=PASS
PHYSICAL_SLOT_CLAIM_CONTRACT=PASS
CAPITAL_RESERVATION_CONTRACT=PASS

EXACT_STRATEGY_ACTIVATION=PASS
ENTRY_PLAN_EXECUTABLE=PASS
EXIT_PLAN_EXECUTABLE=PASS
INITIAL_PROTECTION_EXECUTABLE=PASS
TERMINAL_LOSS_CONTAINMENT_PATH=PASS
EMERGENCY_POLICY_SUPPORTED=PASS

LIFECYCLE_SUPERVISOR_BEHAVIOR=PASS
CRITICAL_FAULT_DELIVERY=PASS
RECONCILIATION_PATH=PASS

MAINNET_GATE_EXPLICIT_OWNER_APPROVAL=PASS
MICRO_LIVE_LIMITS=PASS
ROLLBACK_OR_KILL_PATH=PASS
```

UNKNOWN/STALE/NOT CHECKED HERE по обязательному пункту означает NOT_READY_FOR_LIVE.
SOURCE_LIVE_IDENTITY для R1 проверяется по установленному exact торговому релизу и изменению исполняемого торгового контура, а не по простому равенству GitHub/source HEAD установленному commit. Canonical path classification: DEVELOPMENT_RELEASE §26.2. Independently verified/deployed presentation-only Dashboard delta с exact current `DASHBOARD_UI_COMMIT` не является изменением trading release identity; undeployed/unknown Dashboard delta и любой trading/control/auth/runtime delta остаются fail-closed. Все остальные LIVE-arm gates неизменны.


MICRO_LIVE имеет отдельный лимит риска/капитала/символов и не является
синонимом полного LIVE.

OWNER DECISION 2026-10-04 — scoped exception только для текущего R1 MICRO_LIVE:
для exact cohort `r1_aptusdt / r1_injusdt / r1_dotusdt / r1_ltcusdt / r1_arbusdt`,
`requested_amount=10 USDT` на Strategy, `leverage=1x`, owner явно разрешил
real arm при `critical_delivery.configured=false`. Поэтому именно для этого
MICRO_LIVE `CRITICAL_FAULT_DELIVERY` не является blocking pre-arm check и
фиксируется как `OWNER_WAIVED_FOR_R1_MICRO_LIVE`, а не как ложный `PASS`.
Durable fault/delivery/retry/ack/escalation contract остаётся обязательным и
не отключается. Исключение не распространяется на другую Strategy, иной cohort,
увеличение лимитов или полный LIVE; для них применяется обычный checklist выше.

OWNER DECISION 2026-10-30 — scoped exception только для exact текущего
P90 REAL v3 MICRO_LIVE, которым владелец управляет и который наблюдает через
аутентифицированный Dashboard portal:

```text
strategy_version = 2.0-p90l90-real-main-sub-20261028
MAIN strategy     = p90l90_legacy_main_ltc_inj
MAIN symbols      = LTCUSDT, INJUSDT
SUB strategy      = p90l90_legacy_sub_dot_arb_apt
SUB symbols       = DOTUSDT, ARBUSDT, APTUSDT
requested_amount  = 10 USDT per Entry
leverage          = 1x isolated
MAIN cap          = 20 USDT committed
SUB cap           = 30 USDT committed
```

Владелец явно откладывает внешний `OWNER_WEBHOOK` до момента, когда текущий
real trading contour заработает. Для **только этого exact MICRO_LIVE scope**
`critical_delivery.configured=false` не блокирует arm, если одновременно:

- `cripta-dashboard.service` active;
- отсутствует текущий `ENTRY_BLOCKER` для допускаемого scope по §4.13;
- historical fault/delivery backlog классифицирован отдельно от текущей
  безопасности исполнения; raw `pending_or_unacknowledged` не является gate;
- все остальные gates §4.7 проходят без waiver.

В таком случае `CRITICAL_FAULT_DELIVERY` фиксируется отдельным durable status
`OWNER_WAIVED_FOR_P90_PORTAL_MICRO_LIVE`, **не** как `PASS`.
Durable fault/delivery/retry/ack/escalation records не отключаются и не
переписываются; открытые CRITICAL lifecycle faults остаются видимыми в Dashboard.
Исключение немедленно недействительно при inactive Dashboard, текущем
`ENTRY_BLOCKER` по §4.13, другой Strategy/version/symbol cohort, увеличении stake/leverage/
caps или любом расширении за пределы exact scope выше. Тогда снова требуется
обычный `CRITICAL_FAULT_DELIVERY=PASS` либо новое explicit OWNER DECISION.

Это решение разрешает canonical implementation и подготовку exact MICRO_LIVE
arm, но не подменяет технические evidence gates и не открывает mainnet gate
молча: фактический arm остаётся отдельным authenticated Dashboard owner action
после PASS/waiver всех остальных §4.7 checks.

## 4.8 Owner-controlled real execution smoke-test

OWNER DECISION 2026-10-06: для проверки самого production execution transport
разрешён отдельный **owner-controlled real smoke-test**, который не является
StrategySignal / EntryDecision / EntryExecutionRequest и не подменяет R1.

Exact current contract:

```text
trigger = only explicit owner click in authenticated Dashboard
scope = symbol from current ACTIVE R1 MICRO_LIVE cohort
direction = LONG or SHORT selected by owner
stake = 10 USDT
leverage = 1x
entry = immediate MARKET
initial stop = -0.5% from actual fill
take profit = +0.5% from actual fill
position mode = ONE_WAY / positionIdx=0
transport = production private runtime -> Bybit
```

The smoke-test is an operator control-plane command. It MUST NOT:
- be generated autonomously;
- forge StrategySignal/EntryDecision/ExecutionRequest lineage;
- enter R1 performance/research statistics as a Strategy trade;
- bypass a closed global mainnet gate, current active MICRO_LIVE symbol scope,
  occupied Exchange position/order, or stale runtime readiness.

Its purpose is only to prove the downstream Exchange mutation/fill/protection
path under explicit owner control. Any later use as Strategy behavior requires
normal Strategy canon/versioning.

### 4.8.1 Owner/operator `break_even` = «Безубыток» — OWNER DECISION 2026-10-11

Authenticated Dashboard command `break_even` для уже открытой REAL-позиции —
явная owner/operator control-plane protection action. Она не является новым
Strategy Exit rule и не меняет R1 Entry/ExitPlan автоматически.

Operator-facing label = **«Безубыток»**. Семантика команды:

```text
purpose = сохранить позицию открытой, но перенести stop на прибыльную сторону
          максимально близко к Entry так, чтобы покрыть ordinary close costs
NOT = защита текущего unrealized PnL
NOT = trailing / фиксация процента от текущей прибыли
```

Current R1 MICRO_LIVE calculation uses exact actual remaining Entry fee, expected
taker Exit fee and only base technical slippage reserve:

```text
base_slippage_price = max(tick_size, entry_price * 0.0002)
slippage_reserve    = base_slippage_price * remaining_qty
minimum_net_profit  = 0 USDT
stop                = fee-aware zero-net boundary, rounded by tick
                      toward the profitable side
activation          = one tick further into profit than stop
```

The owner `break_even` calculation MUST NOT include:
- current unrealized profit / current mark-to-entry profit;
- a separate `+0.01 USDT` protected-profit floor;
- recent/worst observed trigger-to-fill slippage history;
- trailing distance or any percentage of current PnL.

Therefore `+0.12…+0.13% from Entry` may be a normal current result for a
~10 USDT R1 position under the present fee/tick conditions, but this range is
**not** a hard-coded Strategy/global percentage. The exact stop is recalculated
from actual fee/qty/tick economics for each position. Exchange gap/slippage can
still produce a worse actual fill; this operator command is ordinary fee-aware
break-even, not a worst-case profit guarantee.

A resulting manual protection mutation is attributed as `OWNER_MODIFIED_STOP`.

### 4.8.2 Owner-controlled full-contour REAL diagnostic — OWNER DECISION 2026-11-01

Владелец утвердил второй, отдельный diagnostic capability для проверки **всего
production Strategy -> Entry -> Execution -> Position -> Exit lifecycle** после
того, как оператор вручную имитирует только самый первый причинный факт
«Entry condition сработал».

Этот capability **не заменяет** §4.8 execution smoke-test. Оба существуют
одновременно и имеют разные цели:

```text
§4.8 execution smoke
  owner click -> production private runtime -> Bybit
  НЕ создаёт StrategySignal / EntryDecision / StrategyPosition

§4.8.2 full-contour diagnostic
  authenticated owner trigger
  -> dedicated diagnostic Strategy fact
  -> Universal Entry Engine
  -> StrategySignal
  -> strategy_attempt
  -> ordinary real admission
  -> EntryDecision
  -> EntryExecutionRequest
  -> Universal Entry consumer
  -> production private runtime / Bybit
  -> StrategyPosition
  -> exact diagnostic ExitPlan
  -> Universal Exit / Execution
  -> terminal close / reconciliation
```

Разрешён **отдельный diagnostic Strategy identity/version**, а не P90 Strategy ID
и не подделка P90 signal. Его единственная Entry predicate — exact explicit
owner fact `OWNER_FULL_CONTOUR_TRIGGER`. Dashboard только создаёт authenticated
control request; Dashboard не имеет права самостоятельно INSERT-ить
`StrategySignal`, `EntryDecision`, `EntryExecutionRequest` или
`StrategyPosition`. Эти entities создаются обычными Universal Entry/Execution
owners.

Exact v2 contract — OWNER DECISION 2026-11-01:

```text
owner trigger         = explicit authenticated owner click only
Entry trigger         = OWNER_FULL_CONTOUR_TRIGGER
Exit trigger          = OWNER_FULL_CONTOUR_EXIT_TRIGGER
source marker         = owner_full_contour_real_diagnostic
scope                 = one symbol from current exact P90 REAL v3 five-symbol scope
direction             = LONG or SHORT explicitly confirmed by owner
stake                 = exactly 10 USDT
leverage              = exactly 1x
entry                 = MARKET through ordinary Universal Entry / Execution
position mode         = ONE_WAY / positionIdx=0
initial stop          = -0.5% from actual executed average Entry, Exchange-resident
forced diagnostic Exit= MARKET CLOSE through ordinary Universal Exit / Execution
fallback TP           = +0.5% from actual executed average Entry
dynamic trailing/BE   = disabled
geometry Exit         = disabled
statistics            = excluded from P90 Strategy/research performance
concurrency           = at most one active full-contour diagnostic run
binding allocation    = SUBORDINATE_DIAGNOSTIC
parent account        = exact current P90 REAL v3 TradingAccount for the symbol
```

The diagnostic is a deterministic end-to-end production smoke, not a Strategy
that waits for a natural market Entry or for price eventually to reach an Exit
threshold. The owner trigger synthesizes only the first causal Entry fact. From
that point the ordinary production owners MUST create StrategySignal,
strategy_attempt, EntryDecision, EntryExecutionRequest, Exchange mutation,
StrategyPosition and initial protection.

After the exact diagnostic StrategyPosition is `OPEN` and its initial
Exchange-resident protection is confirmed, the diagnostic runtime emits exactly
one `OWNER_FULL_CONTOUR_EXIT_TRIGGER` as an ExitObservation for that exact
StrategyPosition. The ordinary Universal Exit Engine MUST evaluate the exact
ExitPlan and create the CLOSE ExitDecision. The ordinary Universal Exit
consumer then materializes ExitExecutionRequest and dispatches the real MARKET
close. Direct control-plane INSERT of ExitDecision, ExitExecutionRequest,
trade command or position-close mutation is forbidden.

Mandatory gates and control semantics:
- immediately before a new diagnostic run the global mainnet NEW-Entry gate MUST
  be CLOSED and there MUST be no unrelated enabled execution permission or
  active LIVE-arm session;
- the exact parent P90 StrategyActivation and parent `DEDICATED_STRATEGY`
  binding for the selected TradingAccount MUST remain ACTIVE, but the parent
  P90 execution permission and parent generic/account OWNER ARM are NOT required
  and MUST remain OFF for diagnostic v2;
- unrelated faults on another TradingAccount do not block the selected
  diagnostic account. Global faults and faults scoped to the selected account
  remain fail-closed;
- exact selected account route/binding, fresh `AccountStateGeneration`,
  position mode, account safety, capital reservation, physical slot, consumer
  readiness and release/runtime guards all pass through the ordinary REAL path;
- selected symbol has no open position, active non-reduce-only order, pending
  Entry mutation, unresolved ownership/reconciliation state or unresolved
  diagnostic run;
- diagnostic Strategy has its own exact StrategyCard / EntryPlan / ExitPlan /
  activation / `SUBORDINATE_DIAGNOSTIC` binding / permission / release-bound
  generic/account LIVE-arm lineage;
- the authenticated diagnostic control transaction creates only the selected
  diagnostic permission/arms and opens the global NEW-Entry gate LAST. Ordinary
  P90 execution permissions remain OFF during this window;
- after successful diagnostic Entry dispatch or terminal Entry failure, the
  diagnostic Entry permission/arms are retired and the global NEW-Entry gate is
  CLOSED immediately. Existing StrategyPosition/Exit ownership is unaffected;
  Universal Exit remains authorized to complete lifecycle while the Entry gate
  is closed;
- diagnostic success requires durable evidence of the normal Universal Exit
  path through completed real close and terminal reconciliation. Exchange
  protection closing the position before the forced Universal Exit completes is
  a diagnostic failure, not a PASS;
- any ambiguous Exchange mutation remains reconciliation-required and
  fail-closed.

The `-0.5%` Exchange-resident initial stop remains the safety containment while
the forced Exit path is being proven. The `+0.5%` rule remains a fallback
ExitPlan rule, but the deterministic diagnostic does not wait for either
threshold before injecting `OWNER_FULL_CONTOUR_EXIT_TRIGGER`.

The run is diagnostic evidence, not P90 performance. P90 hard-stop counters,
PnL/win-rate, research datasets, SECOND48 and Strategy-specific analytics MUST
exclude this diagnostic identity. Exchange fees and actual fill/close evidence
remain durable operational evidence.
### 4.8.3 Owner full-contour diagnostic v3 — OWNER DECISION 2026-11-01

Владелец утвердил v3 как current contract для **новых** full-contour REAL
diagnostic runs. V1/v2 остаются immutable historical Strategy versions и не
переписываются.

V3 сохраняет exact owner trigger, 10 USDT, 1x, MARKET, ONE_WAY/positionIdx=0,
`SUBORDINATE_DIAGNOSTIC`, exact parent P90 TradingAccount и исключение из P90
performance/research, но меняет bounded diagnostic protection/Exit contract:

```text
strategy version       = 3.0-owner-full-contour-e2e-20261101
initial Exchange stop  = -0.2% from actual executed average Entry
ordinary diagnostic TP = +0.2% from actual executed average Entry
ordinary diagnostic SL = -0.2% from actual executed average Entry
automatic post-OPEN OWNER_FULL_CONTOUR_EXIT_TRIGGER = disabled
owner forced close     = explicit emergency/operator action only
```

Цель v3 — не закрывать позицию немедленно после fill, а дать реальной позиции
пройти обычный production Position/Universal Exit lifecycle. После подтверждения
initial Exchange-resident protection diagnostic остаётся `POSITION_OPEN` и ждёт
обычного ExitPlan threshold. `+0.2%` должен закрываться через ordinary Universal
Exit -> ExitExecutionRequest -> Execution -> MARKET close. При достижении
Exchange-resident `-0.2%` защита может закрыть позицию раньше Universal Exit;
такой исход является доказательством protection/reconciliation path, но не
доказательством ordinary Universal Exit success.

До открытия global NEW-Entry gate v3 ОБЯЗАН иметь свежий signed account-mode
proof из exact COMPLETE `AccountStateGeneration` того же TradingAccount /
AccountConnector:
- signed `/v5/account/info` read status = PASS;
- proof age <= 15 seconds;
- `marginMode = ISOLATED_MARGIN`;
- `unifiedMarginStatus` входит в `{3,4,5,6}`.

Если proof отсутствует/stale/rejected либо account mode не соответствует
contract, authenticated owner request завершается stable fail-closed reason
**до** создания diagnostic run/permission/arm и до открытия mainnet gate.

Предыдущий diagnostic pre-mutation failure может оставить account-scoped
`PRIVATE_ACCOUNT_MUTATION_SAFETY_BLOCKED`. V3 разрешает его снятие только
внутри exact authenticated owner-control transaction через отдельный
SECURITY DEFINER contract и только если одновременно доказаны:
- exact approved diagnostic TradingAccount/AccountConnector;
- mainnet gate CLOSED, enabled execution permissions = 0, active generic/account
  arms = 0, active diagnostic runs = 0;
- latest COMPLETE account generation fresh <= 15 seconds, signed account-mode
  proof PASS и соответствует `ISOLATED_MARGIN`;
- account flat: positions_count=0, active_orders_count=0;
- нет OPEN CRITICAL lifecycle fault для exact account;
- latest diagnostic failure этого account был
  `PRE_MUTATION_SAFETY_BLOCK:*`, имел no `StrategyPosition`, а его Entry command
  terminal FAILED без ambiguous/reconciliation outcome.

Runtime actor `cripta` не получает table-wide DELETE на
`runtime.account_entry_safety_blocks`; generic или unrelated safety latch
автоматически не очищается.

Новый v3 run по-прежнему начинается только explicit authenticated owner click.
Assistant/server maintenance action не подменяет owner trigger.


### 4.8.4 Diagnostic account scope and the P90 TRAIL035 proof boundary — OWNER CLARIFICATION 2026-11-19 (#865)

Владелец уточнил: два существующих dedicated Bybit TradingAccount **MAIN**
и **SUB** — те самые специальные торговые аккаунты для REAL diagnostic.
Разрешены ограниченные тестовые входы по **10 USDT на позицию**,
**isolated 1x**, на инструменте из уже разрешённого соответствующему
аккаунту набора: MAIN LTCUSDT/INJUSDT; SUB DOTUSDT/ARBUSDT/APTUSDT.
Для будущих отдельных реальных торговых аккаунтов владелец сообщит
об изменении scope; это уточнение не переносит permission на них, не
расширяет current instrument list, не снимает капитал/слот/identity
и не разрешает неограниченную серию автоматических Exchange orders.

**Авторизация и метод:** 10 USDT — разрешённая граница риска, а не
способ подменить контрольный вход. Для §4.8.3 применяются существующие
`OWNER_FULL_CONTOUR_TRIGGER`, authenticated owner action, отдельная
StrategyVersion v3 и все её MAIN/SUB private, admission, current
source, mode, slot, protection, signed readback и lifetime gates. В
частности, v3 имеет **свой** SL/TP ±0.2%, а не P90 stop -10% и
TRAIL035. §4.8 execution smoke (без StrategySignal/Exit lineage) —
только transport smoke, не полный контур. Нельзя запустить оба
через произвольный root/SQL/sentinel_exec/pytest или выдать
диагностическое approval за general owner ARM. Изолированная
серверная test-среда не содержит настоящих Bybit credentials и
не вправе отправлять реальные ордера.

**Для проверки P90 TRAIL035** требуется отдельная, неизменённая
production P90 StrategyVersion с разрешённым current MAIN/SUB
scope и *обычным* ENTRY/EXIT/financial gate по §4.15.1,
либо будущий explicit reviewed diagnostic contract, использующий
именно исходный P90 ExitPlan без подделки P90 stats. Тест
`OWNER_FULL_CONTOUR_TRIGGER` v3 с ExitPlan ±0.2% **никогда**
не считается тестом TRAIL035. Решение только после реального
eligible fill, подтверждённого SL/TP, оригинальных market
facts, signed private account, native trailing-stop POST и
**независимого** signed GET trailingStop с сохранённым SL/TP;
невозможность получить безопасный eligible fill фиксируется
`NOT EXERCISED`, а не подменяется принудительной сделкой.

Это согласие не даёт разрешения менять уже OPEN позицию,
отменять текущую защиту, переармливать закрытый owner gate или
обходить `UNKNOWN`/failed protection. Изменение конкретного
Entry/Exit/Strategy risk contract потребует отдельной immutable
версии и §4.15/ARCH review. Разрешение пользователя от
2026-11-19 фиксирует тестовый account scope, но не утверждает,
что diagnostic v3 уже установлен/работает, и не является
доказательством LIVE E2E.


## 4.9 PAPER / REAL execution mode — OWNER DECISION 2026-10-06

Execution mode — это выбор среды исполнения одной активной Strategy, а не
выбор другой торговой реализации.

```text
StrategyActivation OFF
  -> Strategy не формирует новые attempts

StrategyActivation ON + real execution permission OFF
  -> PAPER
  -> общий Entry/Exit lifecycle остаётся активным
  -> Exchange open/close mutation запрещена
  -> execution/fill/position lifecycle симулируется

StrategyActivation ON + real execution permission ON
  -> REAL candidate
  -> тот же StrategySignal / attempt / mode-neutral EntryExecutionIntent
  -> mandatory real admission / gates
  -> real EntryExecutionRequest только после ACCEPTED
  -> Exchange mutation/reconciliation
```

`mainnet gate` остаётся дополнительным global safety barrier и не превращает
PAPER в отдельную Strategy.

Для одного `strategy_attempt` PAPER и REAL execution взаимоисключающие. При
REAL mode admission failure не разрешается открывать PAPER-position как
fallback. Operator/read-model обязан показывать exact real block reason.

`EntryExecutionIntent` — mode-neutral представление уже рассчитанных
Strategy-owned Entry execution semantics до выбора adapter. Оно несёт exact
Strategy/Plan lineage, direction, reference/limit policy, validity и
protection/lifecycle inputs. REAL `EntryExecutionRequest` создаётся из этого же
intent только после real admission; PAPER simulation adapter потребляет этот же
intent без подделки real admission entities.

Для Exit обе среды обязаны использовать один exact ExitPlan и Universal Exit
decision semantics. PAPER отличается только simulated execution/fill truth;
REAL — Exchange execution/reconciliation truth. Любое result-affecting
расхождение Entry/Exit policy между PAPER и REAL является defect.

Перед включением real execution exact Strategy version должна иметь
`PAPER_REAL_DECISION_PARITY=PASS`. Этот gate не заменяет account/slot/capital/
position-mode/mainnet safety checks.

# 5. Сквозной handoff

Единственное каноническое определение обязательной lifecycle-chain находится в
docs/CRIPTA_ARCHITECTURE_RULES_RU_*.md §9.1. Этот документ её не дублирует.

Trading contour обязан сохранять exact durable lineage, включая, где применимо:
strategy_activation_id, Strategy/EntryPlan/ExitPlan fingerprints, signal_id,
strategy_attempt_id, position_mode_state_ref, exchange_position_slot_claim_id,
exchange_position_key, capital_reservation_id, decision/request IDs,
client/exchange order IDs, fill/execution IDs, strategy_position_id,
Exit claim/heartbeat и final close/economics refs.

Entry/Exit/Execution не должны молча подменять потерянный handoff новой
торговой логикой.

## 1.10.2 R1 resting Entry — восстановление структурной семантики (OWNER DECISION 2026-10-08)

R1 Entry определяется квалифицированной структурой L5-3. При создании PostOnly
LIMIT фиксируются `range_low`, `range_high` текущей подтверждённой зоны,
исходная limit-цена и шесть стабильных состояний. В течение ожидания Entry
перепроверяет current stable zone из достаточного причинного окна, сравнивает
её структурные экстремумы с исходными и проверяет остальные исходные условия.
Чистый пересчёт ATR200 без изменения структурных экстремумов не создаёт
`R1_EXACT_ENTRY_LEVEL_CHANGED`, не отменяет и не переставляет лимит.
ATR200 используется в расчёте ширины зоны; отдельного ATR-сигнала отмены нет.
Изменение structural extrema, потеря стабильности/правила диапазона,
противоположная цель до fill и superseding opposite signal сохраняют свои
исходные cancellation semantics. Никаких tolerance thresholds не вводится.
Это восстановление первоначального operator intent, не автоматическое разрешение
нового LIVE-arm; старые immutable event/evidence записи не переписываются.

## 6. Normal restart recovery — OWNER DECISION 2026-10-08

Execution/Lifecycle reconciles fresh complete Exchange snapshots with durable Entry/Exit lineage, orders, execution IDs and capital reservations. Preserve local trade history; restore exact results after fees where exchange evidence suffices. If current exposure is absent but exit evidence incomplete, mark historical outcome UNKNOWN rather than inventing P&L or holding all independent Strategies hostage. Restrict unresolved mutation only within its exact affected scope. No queue replay or automatic LIVE-arm from restart alone.

## 4.10 Owner decision 2026-10-09 — R1 re-arm without flat Exchange inventory

For the current exact R1 MICRO_LIVE cohort, re-arm authorizes **future NEW Entry** only.
Existing Exchange positions, protective orders and lifecycle commands are not
an independent veto on new-entry re-arm, and must never be closed/cancelled
to satisfy a flat-account precondition. The PREARM check `exchange is not flat`
is removed. Existing position and order state is still retrieved authoritatively,
with fresh successful Exchange reconciliation, authenticated Bybit connection,
account identity/capital, exact release and strategy activation, position mode,
Entry/Exit plan loading and live infrastructure checks retained.
Individual new Entry requests still enforce physical slot ownership, exposure,
capital reservation, idempotence and initial protection. Existing Exit/position
supervision remains independent; unresolved safety faults are not waived by
this policy. No LIVE re-arm is a side effect of deploy.

## 4.10.1 Owner decision 2026-10-21 — historical LIVE-arm retirement correction

The 2026-10-15 requirement to wait for a flat Exchange account before closing
a prior-release LIVE-arm row is **SUPERSEDED**. It conflicted with §4.10, §6,
ARCH §46 and DEVELOPMENT_RELEASE §44–46: existing exposure never prevents
deploy, restart or release supersession. A prior-release arm is authorization
for **new Entry**, not ownership of the position or its Exit.

After verified LOADED_COMMIT changes, former-release sessions cannot authorize
new Entry. With global mainnet new-Entry gate OFF, independent Lifecycle/control
retires their ACTIVE rows with durable exact-release audit, whether Exchange
positions/orders, local commands/reservations/claims or historical incomplete
bindings exist or not. This retirement does not inspect, modify, close or
reassign those resources and never implies that Exchange inventory is flat.
Existing positions remain protected by already placed Exchange safeguards
subject to Exchange risks, and the new Execution/Lifecycle/Universal Exit
runtime must reconcile and resume their exact authorized ExitPlan, including
when Exit implementation changed without retroactively changing Strategy
policy. Recovery and fault checks continue independently from installer.
No automatic mainnet enablement, execution permission or OWNER ARM follows;
new Entry still requires fresh exact-account/Strategy/release checks and
explicit owner approval. DEVELOPMENT_RELEASE §46 owns detailed procedure.

## 4.11 Owner decision 2026-10-09 — R1 dynamic L5-3 Exit TP structural changes and Exchange price steps

Only a structural change of the **opposite working-range extremum** qualifies a
new R1 dynamic SET_TP Exit decision: `range_high` for LONG and `range_low`
for SHORT. A standalone ATR200 change with unchanged applicable extremum
does not trigger a new TP decision. The unchanged rolling 36 CLOSED 5m candles
remain authoritative; when an old candle leaves the rolling window and
changes the relevant extremum, that is a genuine structural change and must
be processed. No hysteresis threshold, time cooldown or candle-outfall
exclusion is introduced. Neither Entry policy nor L5-3 geometry is changed.

When a genuine structural change occurs, the TP objective continues to use
the original opposite zone **INNER** boundary: LONG `range_high - 0.5 * ATR200`;
SHORT `range_low + 0.5 * ATR200`. The ATR value is the one current at that
structural event, not an independently actionable trigger.

The precise Strategy geometry remains unrounded. Exchange Execution must
fetch the exact instrument's current `priceFilter.tickSize` and
`lotSizeFilter.qtyStep` from Bybit instrument metadata, fail closed if
invalid/missing, and normalize only the executable TP price. For a LONG
position's sell TP the floor tick is used; for a SHORT position's buy TP the
ceiling tick is used (toward the market, never further than the objective).
The calculated objective, normalized price and Exchange-acknowledged order
state must remain distinguishable in lineage; an unchanged confirmed
effective price/quantity must not cause a redundant Bybit amendment/order.

This decision concerns existing R1 dynamic SET_TP only. Stop Loss rounding,
other Strategies, changes to Entry rules, new trailing/threshold policy,
and proactive LIVE re-arm are not authorized by this section.

# 7. Multi-account / multi-venue execution identity — OWNER DECISION 2026-10-16

ARCH §49 owns the upper identity/cardinality model. This section defines how the
trading contour consumes it.

## 7.1 Strategy is account-independent policy

StrategyCard / EntryPlan / ExitPlan do not hard-code a physical TradingAccount.
StrategyActivation selects execution environment separately from the immutable
trading policy.

For REAL execution, every accepted strategy_attempt must resolve through an
active StrategyExecutionBinding to one exact ExecutionLeg and TradingAccount
before capital reservation / physical-slot admission. Missing, stale,
overlapping or ambiguous binding is fail-closed and cannot fall back to a
default account.

## 7.2 REAL admission is TradingAccount-scoped

AccountStateGeneration, available capital, position-mode evidence, physical
slot, hot/private inventory, protection and reconciliation must all belong to
the same exact trading_account_id as the ExecutionLeg.

A successful check against another account on the same Venue does not satisfy
admission. Likewise public Bybit market context is not private account evidence.

The current one-way physical slot remains account-scoped. Multiple
TradingAccounts may legitimately hold the same InstrumentIdentity and
positionIdx concurrently without ownership conflict.

## 7.3 Dedicated Strategy account isolation

Normal REAL deployment uses DEDICATED_STRATEGY isolation: one TradingAccount
serves at most one independent REAL StrategyActivation at a time. This gives
separate capital, loss, profit, positions and recovery evidence.

One StrategyActivation may use more than one TradingAccount only through
explicitly named ExecutionLegs. Multi-leg atomicity/hedge/arbitrage semantics
are Strategy-owned and require their own approved Strategy contract; the mere
existence of multiple bindings does not create an arbitrage policy.

Sharing one TradingAccount across independent REAL Strategies, internal netting
or cross-Strategy capital pooling remains forbidden.  The only current explicit
exception is the owner-controlled full-contour diagnostic from §4.8.2: it is a
subordinate diagnostic capability, not an independent normal REAL allocation.

For that exact exception, allocation mode `SUBORDINATE_DIAGNOSTIC` may coexist
with exactly one ACTIVE parent `DEDICATED_STRATEGY` binding on the same
TradingAccount.  It is valid only for
`owner_full_contour_diag_main|sub / 1.0-owner-full-contour-20261101`, only on
the exact corresponding P90 REAL v3 account, and only while the parent owner
scope described in §4.8.2 is valid.  Generic account sharing remains forbidden;
ordinary binding readiness/fan-out MUST NOT treat
`SUBORDINATE_DIAGNOSTIC` as a generally eligible allocation mode.

### 7.3.1 Strategy fan-out, capacity and protected opening — OWNER DECISION 2026-10-20

A saved copy of StrategyCard is an independent Strategy ID and configuration,
not a runtime child of its source. Strategy-owned configuration sets the coin
universe, number of concurrent instruments/positions, stake, leverage and
one-way/hedge permission; merely changing any one setting never changes
the common Universal Entry/Exit Engine.

For each accepted Strategy signal, the approved EntryPlan may yield one
independent account-scoped ExecutionRequest for each eligible authorized
StrategyExecutionBinding. Each account must pass its own capital, exposure,
slot ownership, account position mode, instrument support, and LIVE-arm checks.
There is no implicit cross-account atomicity. Per-account partial acceptance,
rejection, recovery and Exit must remain attributable and auditable. One
TradingAccount cannot be concurrently bound to two independent REAL Strategy
activations; one Strategy may use any number of separately proven accounts.

Capacity is Strategy policy, not a hard-coded one-position-per-Strategy or
one-position-per-connection rule. In one-way, independently opening the same
occupied physical account/instrument slot is prohibited unless a separately
approved plan explicitly manages the existing position. In hedge mode, opposite
sides are possible only if Strategy policy and exchange/account mode both
support them. An illustrative ten-instrument policy may allow ten one-way
positions, or up to twenty directional legs if both sides of all ten are
explicitly authorized and sufficient capital exists; this is not an implicit
global default.

Entry decision ownership stays with Strategy/EntryPlan. Execution implements
technical venue placement and confirms exchange-resident protective orders
according to ExitPlan; it may not declare a newly opened position safely
protected before confirmation. Fail-closed/recovery paths preserve real Exit,
reconciliation and exact physical/account ownership.

## 7.4 Execution and recovery lineage

EntryExecutionRequest / ExitExecutionRequest and durable lifecycle lineage must
carry or resolve the exact TradingAccount and ExecutionLeg used for the
mutation. Exchange recovery is performed per TradingAccount/AccountConnector and
must never reconcile one account's open orders/positions into another account.

Strategy statistics remain attribution-gated by ARCH §47. A dedicated account
makes accounting clearer but does not replace exact Strategy ownership lineage.

This revision changes no Entry threshold, Exit rule, stake, leverage, protection
or LIVE-arm policy.


## 7.5 R1 one-Strategy/five-symbol configuration — OWNER DECISION 2026-10-21

The owner clarified R1's intended identity: **one independently versioned R1
StrategyCard**, permitted symbols APTUSDT, ARBUSDT, DOTUSDT, INJUSDT, LTCUSDT;
both LONG and SHORT, one StrategyActivation and one dedicated TradingAccount
through one proven StrategyExecutionBinding. The number of instruments does not
multiply Strategy identity, StrategyActivation, account assignments or OWNER ARM.

The Materializer persists one whole-Strategy EntryPlan and the matching ExitPlan
per exact activation. The EntryPlan monitor is a read-only projection:
`EntryPlan × InstrumentIdentity × direction`; five symbols and two directions
produce ten monitored rows with common plan fingerprint, not ten autonomous
Strategies nor ten persisted EntryPlans. The Dashboard must distinguish the
Strategy, whole-plan identity, and per-direction readiness.

The five historical per-symbol R1 Strategy identities created before this owner
clarification are not rewritten, reused or silently merged. Exact historical
StrategyCard, StrategyActivation, EntryPlan, ExitPlan, fills, PAPER positions,
P&L and protective Exit ownership remain attributable to original identities.
A future transactional activation transition must first prove pending PAPER
orders and active PAPER/REAL position/Exit continuity. It must stop **new**
signals/orders on legacy activations without orphaning existing Exit. Existing
real execution permissions cannot be copied to a new Strategy or a new release.
An inert new StrategyCard alone does not prove LIVE admission readiness.

This is an architecture alignment, **not a change to R1 trading numbers**.
The source-only unified R1 constructor changes neither DB activations,
TradingAccount bindings nor mainnet gate, and does not perform OWNER ARM.
Implementation, tests, verified deploy and runtime behavior have separate
statuses in CURRENT_PROJECT_MAP.

### 7.5.1 One-Strategy R1 MICRO_LIVE loss/capital limit — OWNER DECISION 2026-10-21

The owner explicitly confirms the financial envelope for the **one**
`r1_five_symbols` Strategy / one dedicated MAINNET TradingAccount:
- exact permitted symbols: APTUSDT, ARBUSDT, DOTUSDT, INJUSDT, LTCUSDT;
  directions LONG/SHORT for monitoring and signals, ONE_WAY position mode,
  positionIdx=0; one physical open position slot per coin at a time;
- requested amount **10 USDT per position** per coin, leverage **1x**;
- total concurrent Strategy requested exposure/capital (open positions,
  reservations, pending Entry commitments as applicable) **at most 50 USDT**.
  The limit is across this one Strategy's five coin slots, NOT five separate
  StrategyActivations or five independent account authorizations;
- exchange-resident catastrophic initial SL **-10%** per executed
  position, submitted and exchange-confirmed under the existing R1
  initial-protection/lifecycle contract. This is not an ordinary Exit
  target and does not replace dynamic ExitPlan ownership.

Real Entry admission must enforce both each 10 USDT request and the
account/Strategy aggregate 50 USDT ceiling transactionally; simultaneous
pending/reserved and open capital cannot silently exceed the envelope.
This decision does not authorize an additional position in an already
occupied one-way physical slot, a second TradingAccount, higher leverage,
an altered Entry/Exit algorithm or a new default from historical research.

The historical five-Strategy R1 MICRO_LIVE cohort and its exceptional
`CRITICAL_FAULT_DELIVERY` waiver in §4.7 do **not** authorize the new
unified Strategy. Its pre-arm evidence must use one exact
StrategyCard/StrategyActivation/EntryPlan/ExitPlan, one exact PRIMARY
StrategyExecutionBinding, five instrument-scoped mode/slot proofs,
one independent aggregate capital constraint and exact release identity.
The ordinary non-waived critical delivery requirement remains in force
until a separate explicit owner decision. New Strategy policy fields
affecting results require immutable versioning and explicit activation
transition; no historical R1 rows are retroactively edited.

This is an **OWNER DECISION approving risk parameters only**. It is NOT
`MAINNET_GATE_EXPLICIT_OWNER_APPROVAL`, an OWNER ARM, a deploy instruction,
or permission to send an Exchange order. Canonical order remains:
CANON UPDATE -> IMPLEMENTATION -> TEST/SHADOW -> LIVE EQUIVALENCE ->
explicit owner-authorized MICRO_LIVE admission. Until all exact new-Strategy
gates are proved, `mainnet=0`, execution permissions OFF, no new ACTIVE
LIVE-arm session, and existing Exit/reconciliation continue independently.


## 7.6 Two independent passive P90L90 LEGACY Strategies — OWNER DECISION 2026-10-27 (Issue #243)

Owner explicitly authorizes authoring and durable registration of TWO NEW independent immutable StrategyCards based on the historically tested P90L90 PREV7D + TRAIL035 + opposite RAW L5-3 TP + SECOND48, WITHOUT any trading activation, Exchange orders or LIVE-arm. Historical five-coin results remain research evidence (RESEARCH_COMPUTE §§22.1–22.2), never prior R1 policy or live proof.

- New independent Strategy ID p90l90_legacy_main_ltc_inj, symbols LTCUSDT, INJUSDT, directions LONG and SHORT; one proposed PRIMARY dedicated binding to the proven MAIN TradingAccount.
- New independent Strategy ID p90l90_legacy_sub_dot_arb_apt, symbols DOTUSDT, ARBUSDT, APTUSDT, directions LONG and SHORT; one proposed PRIMARY dedicated binding to the proven SUB TradingAccount.
- Both have separately versioned StrategyCard, own EntryPlan and ExitPlan with exact fingerprint and independent disabled StrategyActivation. All trading policy is identical except distinct universe and identity; no runtime inheritance. TradingAccount and AccountConnector identities live solely in StrategyExecutionBinding, not StrategyCard (ARCH §49). Public Bybit MarketSource can be shared.

Exact Entry reference: from only fully closed 5m/15m states L5-3 36×5m, H9-5m 108×5m, H9-15m 36×15m; ATR Wilder 200 and 0.5×ATR inner range for working-width only, with causal warmup. LONG requires exact H9-5m low_raw == H9-15m low_raw; SHORT requires exact H9-5m high_raw == H9-15m high_raw, zero tolerance. Denominator is positive RAW_H9_UNION_SPAN = max(H9-5m high,H9-15m high) - min(H9-5m low,H9-15m low); LONG numerator L5-3 low_raw - H9 low_raw, SHORT numerator H9 high_raw - L5-3 high_raw; admissible 100×numerator/denominator inclusive [0%,15%]. Each symbol PREV7D width median from 7 prior fully complete UTC days, daily UTC refresh, ±0.5 percentage points inclusive, no partial-day/future fallback. First adjacent ordered public-trade crossing of the L5-3 RAW boundary per symbol/5m-state/side: LONG previous > low_raw >= current; SHORT previous < high_raw <= current. One independent one-way occupied slot per instrument; no STAY6, H3, OI or invented cooldown.

Exact Exit reference: catastrophe SL at −10% gross from Entry; after first favorable move >=+0.5% gross activate monotone continuous high-watermark trailing distance 0.35 percentage points (first protection +0.15% gross), never loosen, no retroactive activation-tick fill. Dynamic opposite RAW 36-closed-5m L5-3 target LONG max(high36), SHORT min(low36), only armed/replaced if prospective gross favorable >=+0.5% from Entry, recalculated on newly closed 5m state. Causal event ordering: pre-existing stop, pre-existing resting TP, marketable/updated TP, finally tighten protection effective on later native trade. No arbitrary duration cap or retroactive completion.

SECOND48 baseline: second actual Hard Stop in rolling 48h pauses new Entry for 48h, without closing open positions. Historical baseline was ONE five-symbol portfolio.

**OWNER DECISION 2026-10-28 — Strategy-scoped configurable SECOND48 (Issue #243).** SECOND48 is a **Strategy lifecycle policy**, not a global exchange/account timeout. Each immutable StrategyCard/StrategyVersion explicitly defines `second_hardstop_embargo` with `enabled`, `hardstop_count`, `rolling_hours`, `new_entry_pause_hours`, `close_existing_positions=false`, and `domain=STRATEGY_VERSION`. For current proposed LEGACY profiles the values are enabled, 2, 48, 48 and no forced closure; their per-strategy event/pause state must be independent, shared by LONG and SHORT and all coins *within the same exact Strategy version*. Therefore MAIN LTC/INJ and SUB DOT/ARB/APT NEVER increment or reset each other's counters. Count only realized catastrophic `HARD_STOP` Exit events, not protected/trailing stops, cancellations or modeled adverse price alone. After threshold in the rolling UTC window, forbid only subsequent new Entry for configured duration; existing positions remain under Exit supervision. The window and pause duration are separately configurable positive parameters, and disabling the rule must be explicit. Restart must recover the exact Strategy ID/version/fingerprint, hard-stop source event identities and pause deadline durably; no account-inferred or process-global state. Configuration changes require a **new immutable Strategy version with a new fingerprint** and approved StrategyActivation/plan lifecycle; no in-place rewrite of two already registered passive 2026-10-27 cards or retrospective reinterpretation of historical ledgers. Existing stored `cross_strategy_domain=UNRESOLVED_OWNER_CONTRACT` is historical authoring state and shall remain NOT_READY until superseded by fully validated versions. No global five-coin historical P90L90 SECOND48 result is automatically transferable to two independently configured portfolios. Independent replay/after-fee evidence must demonstrate revised per-Strategy economics before enabling SHADOW; REAL continues to require all other gates.

**PAPER-only continuation 2026-10-28 — no-order P90L90 native-trade proxy (Issue #243).** Before any separately approved REAL capital/order/fill contract, the exact owner-approved two P90L90 StrategyVersion v2 may simulate a strictly **non-Exchange** PAPER position at the causally verified first adjacent Bybit `PUBLIC_TRADE` RAW-crossing price. The *research-model* notional is fixed at 10 USDT per simulated position to preserve the historical P90L90 fee/economics comparison; `schema_leverage=1` is a required database-bookkeeping denomination, **not** an approval for any leverage or Bybit stake. No `paper_orders`, `EntryExecutionRequest` for REAL, exchange order, wallet capacity reservation, Exchange fill/ack, LIVE-arm, physical slot mutation or credentials may arise from this rail. PAPER must preserve exact immutable Strategy ID/version/fingerprint, EntryPlan/ExitPlan, source publicTrade identity/sequence, dedicated TradingAccount binding, one-way position slot, after-fee modeled ledger, durable Exit checkpoint and per-Strategy SECOND48 at transaction boundaries; lifecycle fail-closed on stale/missing causal transport/geometry, ambiguity or incomplete model. The original `execution_policy.order_type=NOT_APPROVED` remains immutable in v2 and **always** disqualifies real `execution_ready`; a positive `paper_ready` and `monitor_ready` prove only the separate zero-order simulation adapter under independently checked observer continuity. Passive database registration `enabled=false` does not itself enable SHADOW. Before owner-enabled SHADOW, require matching independent two-domain research/QC, complete Entry→PAPER→Exit integration tests, exact installed release and runtime evidence. Prior v1 `UNRESOLVED_OWNER_CONTRACT` snapshots remain untouched and NOT_READY.

**Historical research evidence (NOT CANON/TRADE APPROVAL; CHECKED HERE 2026-10-28)**: full 2026-05-18 to 2026-08-16 UTC native-feed replay for two separately scoped strategies completed on actor `cripta`, job `job_260cb2bbf0dd`, 81,130,072 source trades, trade-by-trade baseline parity + ledger/source SHA-256 QC. At modeled 10 USDT per position, AFTER historical fee proxies: MAIN LTC/INJ `SECOND_48H=+5.831220832855 USDT`, SUB DOT/ARB/APT `+7.811427933175 USDT`; independent total `+13.642648766030 USDT`, versus former historical single five-coin SECOND48 `+14.087200729269 USDT`. The two numbers are different portfolio semantics. Bid/ask spread, slippage, funding and latency remain unmodeled; this validates research economics **only**, not exact new source consumer runtime parity or future profitability. Full provenance and immutable result paths/hashes: GitHub Issue #243 checkpoint 6456291425.

Execution constraints: the source research assumed immediate 10-USDT-notional public-trade-price entry only as historical proxy; it did NOT approve actual Bybit order placement, leverage, real position stake/capacity or exchange fill semantics for these two new StrategyCards. Missing exact capital/order/embargo consumer policy must remain NOT_READY, not be filled by historical R1 defaults. Authoring a passive StrategyCard is distinct from enabling real trading; however no executable EntryPlan/ExitPlan equivalence claim may be made until exact new RAW-H9, PREV7D, TRAIL035, RAW L5-3 TP and SECOND48 consumers and tests exist.

Allowed safe target: immutable cards and plan snapshots after exact materialization; disabled activations; audited INACTIVE/non-effective account assignment using an approved writer/actor and verified identity; zero new enabled execution permissions, mainnet off, zero live arms, no Exchange mutation. A pre-existing historical binding is not erased or silently reassigned. Signed MAIN provenance, account-specific writers, lifecycle/Exit proof and eventual separately authorized owner-armed MICRO_LIVE remain independent future gates.

Status of this section: owner intention accepted; Canon publication requires ordinary GitHub review. This document alone is NOT implementation, DB-registration evidence, deployment or runtime verification.


### 7.6.1 P90L90 PAPER lineage across code-only releases — OWNER DECISION 2026-10-28 (Issue #243)

The owner approves retaining the five-symbol original P90L90 5m/15m candle archive and causal Entry/transport restart checkpoints across a verified code-only bugfix/release, **without copying, rewriting or reseeding historical facts**. Market-data lineage must not be equated to `INSTALLED_COMMIT` / `LOADED_COMMIT`. The storage/compatibility owner is ARCH §48.3.1 and glossary §38; this clause owns only the PAPER Strategy gate.

P90L90 activation and the live Observer must prove a versioned compatibility attestation for the exact original causal dataset, all five symbols, their immutable StrategyCard/EntryPlan/ExitPlan fingerprints and independent MAIN/SUB SECOND48 state, plus exact loaded executable release. Only then can the existing 10-USDT-model, zero-order PAPER adapter be activated; historical records retain actual origin/source identity, and newly committed facts record their own producer release. No `source_commit=LOADED_COMMIT` equality shortcut, fabricated native `publicTrade` cursor, legacy R1 inheritance, forced PAPER position, REAL order, execution grant or LIVE-arm. A missing/inconsistent attestation blocks activation, not a reason to reset the durable seed.




### 7.6.2 Общие closed candles и P90L90 restart — OWNER DECISION 2026-10-28

Физический владелец и единое местоположение OHLC — `ARCH §48.4`,
`analytics.closed_candles`; не добавлять новые per-Strategy/per-TradingAccount
closed-candle writers. При startup/restart без ожидания живой проторговки
запрашивать исторические закрытые 5m/15m по точному утверждённому источнику
и полному `StrategyCard / EntryPlan / ExitPlan`. H9 требует 108 закрытых 5m
и 36 закрытых 15m свечей (9h), L5-3 — 36 закрытых 5m (3h).
Но неизменяемый P90L90 v2 дополнительно требует ATR200 и семи **полностью
завершённых предыдущих UTC суток** для PREV7D. Только 9h для v2 недостаточно;
короче менять можно лишь новой StrategyVersion после исследований, а не
подменой source window.

Исторические OHLC заполняют геометрию и gap в свечах, не создают пропущенных
TradeCursor или Entry. Old P90 seed `source_commit=ecde511...` и
пять checkpoint из §7.6.1 остаются неизменяемой доказательной историей.
Только после независимого контроля отсутствующих позиций/pending и доказанного
начала нового native publicTrade epoch можно разрешать PAPER-сигналы на
**новых** сделках. Нельзя просто перезаписать старый generation=0 checkpoint
или обходить модель source continuity. Сохранённая открытая позиция
обязательно проходит собственный Exit/lifecycle reconciliation.


### 7.6.3 Два P90L90 REAL MICRO_LIVE профиля — OWNER DECISION 2026-10-28 (Issue #243)

**Owner exact instruction:** «Подтверждаю, запускай уже быстрее» в ответ на отдельное предложение следующих параметров для **двух современных P90L90**, MAIN LTC/INJ и SUB DOT/ARB/APT: **10 USDT на одну позицию, isolated 1×, MARKET вход, exchange-resident catastrophic SL −10%, не более одной позиции на монету, одновременный лимит 20 USDT MAIN / 30 USDT SUB**. Это approval immutable **REAL execution contract** для новой StrategyVersion, НЕ право ретроспективно переписать PAPER-v2, закрыть preexisting позиции, изменить Exchange gate или создать приказ без independent readiness+owner-arm. Новая версия materialized StrategyCard→EntryPlan/ExitPlan обязательна.

**Entry/Exit/lifecycle scope:** обе новые реальные StrategyVersion сохраняют P90L90 H9/L5-3 exact RAW, ATR200, PREV7D, first ordered native trade crossing, continuous after-fill trailing at +0.5% with distance 0.35 pp, opposite RAW L5-3 target и SECOND48 per immutable StrategyVersion. Отдельное уточнение владельца ниже меняет **только момент первоначального TP для новых REAL версий**: прежнее условие §7.6 о +0.5% как условии **первичной** установки TP к ним не применяется; для исторической PAPER-v2 оно остаётся прежним. Никаких новых H3/OI/cooldown/Entry gap. В расчетах после комиссий фактические Exchange execution/fill/fee/funding, а не publicTrade research-proxy. Состояние позиций и эмбарго каждой версии отдельно, MAIN не изменяет SUB.

**OWNER CORRECTION 2026-10-28 — INITIAL TP ON REAL ENTRY (Issue #243):** «Take profit ставится сразу при открытии сделки на противоположную сторону L5-3 от точки входа». Для обеих новых REAL StrategyVersion начальная биржевая защита после фактического MARKET-fill включает **и catastrophic SL −10%, и TP на противоположной RAW-границе L5-3** из точного causal snapshot закрытых 36×5m свечей: LONG `max(high36)`, SHORT `min(low36)`. TP нельзя откладывать до движения +0.5%: этот уровень является активацией trailing 0.35 pp, а не требованием для **первичного** TP. **OWNER CLARIFICATION 2026-10-29 — ENTRY-ATTACHED FIRST-SECOND PROTECTION (Issue #243):** владелец подтвердил, что первоначальные SL и TP передаются **в том же запросе Bybit V5 `POST /v5/order/create`**, что и `MARKET` Entry. Это уже существующая возможность Execution, а не новая торговая эвристика. Для USDT perpetual по утверждённому one-way contract используются `tpslMode=Full`, `takeProfit` и `stopLoss` как **цены триггеров**, `tpOrderType=Market` и `slOrderType=Market`. Первичная защита не ждёт отдельного запроса `/v5/position/trading-stop` после fill. `takeProfit` при отправке Entry — точная противоположная **RAW L5-3** граница из causal snapshot (LONG `max(high36)`, SHORT `min(low36)`), нормализованная по Bybit tick/trigger rules. Ширина рабочего диапазона допускается как способ вычислить эту же исходную цену, но не создаёт нового процентного TP от фактической fill-цены. API принимает trigger **price**, даже если пользовательский UI отображает проценты.

**Первоначальный и точный SL:** средняя MARKET-fill заранее неизвестна, поэтому при `order/create` предварительный catastrophic SL −10% вычисляется от свежей проверенной Entry reference price в безопасном направлении и округляется по tick. Это только **временный opening-order protective envelope**, а не финальное доказательство точного уровня. После подтверждённого execution/fill средняя реальная цена `actual_avg_fill` задаёт точный SL (LONG ×0.90; SHORT ×1.10), который сравнивается с биржевым состоянием и при необходимости безопасно уточняется. Коррекция не вправе отменить действующий биржевой SL, расширить уже улучшенный Exit stop или поставить под риск открытую позицию без защиты; каждая mutation требует account-scoped сериализации и независимого signed Exchange readback.

**Немедленный Exit handoff:** после первого подтверждённого реального fill/partial fill торговая позиция, её подтверждённый объём, StrategyPosition и ExitPlan **без промедления** переходят Universal Exit. Не ждать следующей 5m свечи, достижения +0.5% или окончания вспомогательной подстройки TP/SL для начала Exit ownership. Exit сразу получает causal native publicTrade/MFE и authenticated private evidence, а затем владеет динамической противоположной RAW L5-3 TP и trailing по уже утверждённому правилу (+0.5% / 0.35 pp). Opening TP/SL — биржевая страховка на первую секунду, **не замена Exit**; начальное уточнение и решения Exit координируются единым account-scoped command owner во избежание гонок и потери защиты.

**Быстрый TP — штатное закрытие:** если цена достигает прикреплённого TP до первого действия Exit и биржа подтверждает реальный fill закрытия, фиксируется нормальный Exchange Exit с фактическим количеством, ценой, комиссиями и PnL. **Запрещено** автоматически отправлять новый произвольный `MARKET reduce-only`, повторять Entry или считать отсутствие уже закрывшейся позиции ошибкой само по себе. Partial fill/partial close и асинхронные order/execution/position события требуют количественной idempotent reconciliation по executionId и точному TradingAccount.

**Exchange evidence и исключения:** ACK `order/create` не доказывает fill или установленную защиту. Нужны независимые signed Exchange readback, подписанная account identity, causal native continuity, корректный Exit owner и реальные protection outcomes. Если **до отправки** целевой RAW TP уже недопустим относительно актуальной цены/venue restrictions, отклонить Entry до mutation — не подставлять иной TP. Если **после fill** реальная позиция остаётся открытой, но SL или TP не подтверждены, это fail-closed `INITIAL_PROTECTION_UNVERIFIED`, запрет новых Entry и обязательный существующий fault/reconciliation safety workflow, без ложного PASS. Владелец **не утверждал** произвольное аварийное закрытие при быстром движении или уже сработавшем TP. Реакция на подтверждённую незащищённую *открытую* позицию за пределами существующего safety contract остаётся отдельным owner decision, а не новым торговым default. Исторические immutable v1/v2 карточки и старые research ledgers не переопределяются.

**Real capital + order contract by exact StrategyVersion**:
- MAIN: symbols LTCUSDT, INJUSDT; independent MAIN TradingAccount binding; maximum **2 concurrent per-symbol slots**, total reserved+pending+open requested capital **20 USDT**.
- SUB: symbols DOTUSDT, ARBUSDT, APTUSDT; independent SUB TradingAccount binding; maximum **3 concurrent per-symbol slots**, total reserved+pending+open requested capital **30 USDT**.
- Per new entry `requested_amount=10 USDT` **at 1× isolated**, interpreted as 10 USDT targeted position notional/initial-margin budget before fees (at 1× these are nominally equivalent). Account capacity must include actual fees, rounding and existing/pending reservations; cannot exceed approved ceilings, cannot borrow other-account capacity, and cannot silently increase position to meet an exchange minimum. If symbol's Bybit minimum lot/tick/notional prevents compliant 10 USDT, reject Entry fail-closed rather than upsize. Exact normalized quantity depends on current Bybit instrument filters; never derive from paper proxy.
- `entry.order_type=MARKET` only for a **new** causally verified signal after current live publicTrade epoch, under exchange-one-way `positionIdx=0`, `marginMode=ISOLATED`, `leverage=1x`. No hedge, duplicate reservation, on-behalf account substitution or order sent from old PAPER path. Use actual Exchange orderAck/executionId/partial-fill and idempotent command ledger; every attempt and reservation belongs to exact StrategyVersion+TradingAccount/AccountConnector.
- `initial_protection` = Exchange-resident SL at **10% gross adverse price from actual position average executed Entry price**; LONG `entry_fill_avg × 0.90`, SHORT `entry_fill_avg × 1.10`, rounded in safe direction by current exchange tick contract, with native conditional trigger method only after exact venue support validated. Ack of entry order ≠ filled position; ack of stop request ≠ confirmed active stop. All newly filled exposure must be protected or immediately subject to fail-closed emergency reconciliation; partial fill/protection race, reduce-only close, position quantity and after-fill TP/Exit updates require explicit tests. Do not use simulation trade price to calculate real SL.
- Initial REAL protection must prove both Exchange-resident SL and the opposite RAW L5-3 TP immediately after actual fill; existing ExitPlan owns subsequent trailing/TP updates. Exchange stop stays protected without momentary unprotected exposure, no replacement that widens stop. First real trade only when native-mode, signed private order/fill state, fresh publicTrade cursor, account-scoped Position Supervisor/Lifecycle worker, protection status and emergency fault delivery are independently observed and attested. The installed service is not proof of behavior.
- Capital ceilings are **per Strategy + exact dedicated TradingAccount**, not an aggregate across both accounts; slots account for queued, in-flight, reserved and confirmed physical exposure. On restart recover pending orders, exchange and local position state, current Exchange SL, and SECOND48 before any new Entry. Missing/reconnecting private WS => mainnet/account gate OFF; no speculative orders or fresh Entry after disconnection.

**Release / live-arm distinction:** `OWNER_REAL_CAPITAL_CONTRACT=APPROVED`, `CANON_UPDATE_REQUIRED=YES` and `IMPLEMENTATION_AND_TEST_REQUIRED=YES`. The owner's request to proceed is not evidence of `READY_FOR_OWNER_ARM`. Exact approved release, loaded process identity, signed MAIN+SUB account safety snapshots, position/protection reconciliation, private WS continuity, deterministic order/exit tests and explicit target release/account scope arm checks remain separate mandatory gates under TC §4.7/§4.9, ARCH §7.2 and DEV §46. Until all pass `REAL_READY=NO`, `LIVE_ARM=OFF`; no startup/registration may automatically set `StrategyActivation.enabled`, permissions or Exchange gate. No real diagnostic smoke unless independently owner-triggered under TC §4.8.

### 7.6.4 P90L90 REAL Exit request freshness — OWNER DECISION 2026-10-29 (Issue #243)

For the TWO new P90L90 REAL MAIN/SUB StrategyVersions in §7.6.3, the owner
explicitly approves `exit_policy.execution_policy.max_request_age_seconds=5`
(integer seconds). This is an **ExitDecision-to-ExecutionRequest dispatch
freshness bound**, measured from the exact UTC `ExitDecision.decided_at`;
expired commands are rejected fail-closed as `REQUEST_EXPIRED`, never
silently reissued using stale Exit geometry or an assumed position state.
Recompute and re-attest current Exchange position/protection/source state
before any new decision. The value is Strategy-owned per immutable REAL
StrategyVersion/ExitPlan, not a runtime/global default and not an Entry age.

This **does not delay or expire Exchange-resident TP, catastrophic SL or
exchange-side trailing** already installed on Bybit; those remain effective
until independently confirmed filled, cancelled or replaced. Exit Engine
produces decisions to update dynamic opposite RAW L5-3 TP, tighten trailing /
stop, or perform an explicitly allowed close action; Bybit itself triggers
existing protective orders. The current 5-second value is a bounded
operational freshness rule, not a minimum wait or a latency guarantee.
A future adjustment requires a new approved immutable StrategyVersion and
revalidation, not a hot runtime setting or retroactive rewrite of v1/v2.
No mainnet permission, account arm, Strategy activation or deployment follows
from this value; all §4.7/§7.6.3 gates remain mandatory.

### 7.6.5 P90L90 REAL TRAIL035 — OWNER CORRECTION 2026-10-29 (Issue #243)

**Owner exact correction:** «Надо именно через API подключать Bybit трейлинг. Именно это было в испытании. Именно так и должно быть. Иначе это уже другая стратегия». Для обеих новых REAL MAIN/SUB StrategyVersion §7.6.3 непрерывный TRAIL035 исполняется **автономным биржевым trailing stop Bybit**, а не серией программных `SET_STOP` по native-tick/closed-5m или локальному high-watermark. Историческая PAPER-v2, результаты research и утверждённые числа входа/выхода не переписываются.

- После фактического MARKET fill/partial fill и подтверждения `StrategyPosition`, количества и первоначальных Exchange TP+catastrophic SL Universal Exit организует постановку **единственного account-scoped Bybit** `POST /v5/position/trading-stop` с `category=linear`, `tpslMode=Full`, `positionIdx=0`, `trailingStop` и `activePrice`; это Exchange-native conditional protection, не сервисный цикл перетаскивания стопа.
- `activePrice` = уровень благоприятного движения на **+0.5% gross от подтверждённого `actual_avg_fill`** (LONG `fill × 1.005`, SHORT `fill × 0.995`). `trailingStop` по API — **абсолютное ценовое расстояние**, не строка «0.35%»: оно рассчитывается как `actual_avg_fill × 0.0035`, нормализуется в допустимое для инструмента расстояние по свежему tick/venue contract без увеличения разрешённого риска. При невозможности точного безопасного представления — fail-closed, без самовольного изменения 0.35 pp.
- Постановка с Exchange `activePrice` выполняется **как можно раньше после подтверждённого fill**, пока порог ещё не достигнут, чтобы движение между событиями/закрытием очередной свечи не влияло на сопровождение. Сам trailing активируется Bybit при достижении `activePrice`. Отсутствие ещё одного publicTrade или закрытой 5m свечи не должно откладывать начальную передачу трейлинга. Если порог был достигнут до допустимой безопасной постановки, нельзя объявлять пропущенную активацию успешно восстановленной: требуется account-scoped reconciliation и фактический signed Exchange readback.
- По подписанному `/v5/position/list` необходимо независимо подтвердить **ненулевой ожидаемый `trailingStop`** с правильным TradingAccount, positionIdx, qty, TP/SL, source/protection generation и отсутствием противоречащей pending mutation. ACK `trading-stop` сам по себе не является Exchange evidence. Повторный REST `SET_TRAILING` без проверенной необходимости запрещён; локальная подмена `SET_STOP` как «эквивалент» TRAIL035 запрещена.
- Закрытые 5m свечи остаются источником динамической противоположной RAW L5-3 **TP**, не источником обновления Exchange trailing. Действующие начальный TP и аварийный SL нельзя молча отменить/ослабить во время постановки или обновления TP; отдельные Exchange mutation/fill races, partial fill, very-fast TP и restart должны пройти отрицательные и end-to-end проверки. При потере private WS/источника/подтверждения защиты — fail-closed и существующий fault/reconciliation процесс, без придуманного market close.

Настоящее решение не даёт автоматического LIVE-arm, permission, регистрации активной стратегии или права обойти Observer/Execution hardstop. До live-equivalence обязательны реальные MAIN/SUB account-local proof, post-fill handoff, native/candle continuity, Bybit-side TRAIL035 readback, recovery и §4.7 gates.

**OWNER DECISION 2026-11-19 — persistent TRAIL035 reconciliation after restart/outage (Issue #860; supersedes only the terminal late-arm prohibition above).** The first-fill quick arm remains preferred, but expiration of its 15-second proof window is a *diagnostic incident*, **not** permanent loss of a protected OPEN position's TRAIL035 obligation. The recovery owner rechecks every exact eligible OPEN StrategyPosition on each bounded reconciliation cycle and after private-runtime / Exit restart, regardless of elapsed time (minutes/hours). When the exact StrategyPosition+immutable ExitPlan require TRAIL035 but signed Bybit `/v5/position/list` reports `trailingStop=0`, an authorized account-scoped Universal Exit / Execution path must attempt the missing native trailing after independent current proofs. It does not replay a historical first-fill observation and does not use stale MFE/high-watermark to fabricate an already-running stop. No 15-second terminal suppression for **new-policy eligible** positions.

- **Fresh position/protection identity:** authenticated current MAIN/SUB TradingAccount/connector/UID, matching immutable StrategyVersion/ExitPlan, Exchange positionIdx, symbol, side, avgFill, qty, OPEN ownership/slot, signed initial SL+TP and current effective protective orders, no pending or unknown order/fill/mutation, and one durable account/position lock. A stale private projection or Exchange ACK alone is insufficient. Current original MarketSource Last Traded Price must have a fresh, provenance-bound snapshot, tick size and valid trading state; historical full native replay is separately required only for consumers that genuinely depend on it. A new trail activation is a present-time protection action, not a claim that missed historical profits were preserved.
- **Price/activation:** leave immutable Entry-relative `activation_profit_pct=0.5` and `distance_pct=0.35` unchanged. Native Bybit `trailingStop` is an **absolute price distance** from `actual_avg_fill * 0.0035`, normalized safely to current instrument tick, not `0.35` in Bybit price units. If fresh original LTP is at/above the LONG threshold (at/below SHORT), submit `POST /v5/position/trading-stop` with `trailingStop` and **no `activePrice`**: Bybit starts tracking at its *current* LTP when it accepts the command. If the current LTP is not yet favorable enough, submit the original Entry-relative threshold as `activePrice` for **future** activation. A formerly reached but now lost favorable high is never reconstructed as today's activation price; prior maximum alone cannot force immediate execution. Unknown LTP/qty/protection/tick/source -> per-position BLOCKED, with retry only after a new valid evidence set, not a silent drop of the obligation.
- **Exactly once and protection:** present signed `trailingStop>0` with the expected distance means **no further POST**, irrespective of prior local audit. A known pending/unknown prior Exchange mutation must be reconciled, not blindly retried. Requests are account-scoped `category=linear`, `tpslMode=Full`, `positionIdx=0`; do not send stopLoss/takeProfit cancellation/reset fields. Existing SL and TP must remain effective and must be reverified after every accepted trail; ACK is not proof. Any Exchange incompatibility that would weaken protection, conflict with a pending TP execution, exceed current account permission or inadvertently close/increase exposure remains a hard block. Only the normal Exchange-native TRAIL035 owner may submit, and no LIVE-arm/new Entry is inferred.
- **Owner scope / rollout:** OWNER explicitly reserves handling of the already OPEN **INJUSDT** position from 2026-11-19 to himself. This code/canon task authorizes **no modification** to that existing position. Automatic persistent recovery applies only to futures positions carrying a **durable opt-in eligibility marker written at their original fill under the new deployed contract** (or a separately explicit later owner-approved position-specific opt-in). Absent marker = no mutation; never infer consent from a deploy or from historic MFE. Marker persists across restart so positions filled under the new contract are still eligible hours later.
- **E2E proof:** tests for protection just after fill, 30-minute and 1-hour restart, current price above/below threshold, signed Bybit `trailingStop` readback, activePrice omitted/present as appropriate, unknown/stale/pending/partial-fill/no-permission/TP-race, duplicate runs, exact original OPEN INJ exclusion, and Main/Sub isolation. New entry remains DISARMED unless owner separately authorizes it. Documentation merge, CI and runtime installation are not live Exchange behavior evidence.

The preceding older text requiring immediate first-fill remains a performance/quality objective; its unconditional prohibition of all subsequent native arm attempts and any generic `P90_REAL_NATIVE_TRAILING_LATE_ARM_UNVERIFIED` terminal veto are superseded **only for these strictly eligible protected positions**. Unverified future-protection or other market/position safety gates remain fail-closed.


## 4.12 OWNER authorization и automatic technical recovery — OWNER DECISION 2026-11-04 (Issue #415)

Для REAL новые Entry должны зависеть не от одного перегруженного global boolean,
а от независимых условий:

```text
OWNER_AUTHORIZED
+ StrategyActivation/execution permission
+ TECHNICAL_READY
+ exact release/account scope
+ no hard safety block
= EFFECTIVE_NEW_ENTRY
```

`OWNER_AUTHORIZED` создаётся только explicit OWNER ARM и привязан к exact
release/Strategy/version/fingerprint/TradingAccount/Connector scope. Техническая
деградация не является новым owner decision и сама по себе не должна стирать
это разрешение.

`TECHNICAL_READY` может автоматически блокировать NEW Entry при service/source/
account/runtime fault и автоматически восстановиться после свежего доказанного
recovery того же exact scope. Это **не** automatic OWNER ARM и не перенос
разрешения на новый release.

Automatic technical resume не разрешён после explicit OWNER DISARM, deploy/
LOADED_COMMIT change, Strategy/account scope change, unresolved ambiguous
Exchange mutation, unknown exposure, unproven account identity, unproven
protection/Exit ownership или текущем Entry-blocking lifecycle fault для
затронутого scope по §4.13. Сам historical OPEN/CRITICAL label не достаточен.

Existing StrategyPosition, protective Exchange orders, reconciliation и
Universal Exit сохраняют своих владельцев независимо от NEW Entry technical
block. Recovery existing position имеет приоритет над разрешением следующего
Entry.

Current physical `mainnet gate` остаётся legacy effective barrier до bounded
Stable Control Core migration. Этот раздел не разрешает прямой bypass текущего
gate и не считается IMPLEMENTED до отдельного tested cutover.

## 4.13 Допуск текущего Entry и независимый журнал проблем — OWNER DECISION 2026-11-04

### 4.13.1 Цель и приоритет

Стратегия определяет торговый смысл входа. Технический допуск проверяет,
можно ли **сейчас** корректно исполнить конкретный разрешённый вход и передать
позицию штатному Exit. Наличие старого дефекта, ERROR/CRITICAL в журнале,
непрочитанного уведомления либо незавершённого ремонта истории само по себе
не является основанием остановить новые Entry.

Это действующее уточнение fault-related gates §4.7, §4.12 и условий P90
notification waiver. Оно заменяет blanket требования «нет любых OPEN faults»
и «общий pending/unacknowledged count=0» для допуска стратегических Entry.
Журнал, severity, доставка, acknowledgement, escalation и задачи ремонта
сохраняются; финансовый допуск больше не выводится из их сырых счётчиков.
Owner diagnostic и специальные permission/recovery contracts §4.8 остаются
отдельными: это решение не снимает mutation-safety block произвольным ACK.

### 4.13.2 Три независимых результата

1. Strategy/Entry decision: соответствие фактических причинных данных exact
   StrategyVersion/EntryPlan; технический инцидент не переписывает policy.
2. Execution admission: текущий разрешённый scope и доказанная возможность
   безопасно выполнить/сопроводить вход — READY, ожидаемая подготовка либо BLOCKED.
3. Incident/repair ledger: что произошло, что не доставлено/не подтверждено,
   какие historical данные ещё неполны. Это самостоятельная видимая история.

Каждый фактически полученный StrategySignal/EntryAttempt должен получать
причинный сохраняемый результат, а не молча исчезать из-за unrelated health
flag. Недостающие обязательные market facts не заменяются выдуманным сигналом.
«Обрабатывать все» не означает открывать сделки против policy или исполнять
просроченный сигнал после восстановления: validity/TTL и exact event identity
проверяются при dispatch; неопределённая Exchange mutation не повторяется.
Расстояние текущей цены до Entry не является основанием менять эти правила.

### 4.13.3 Достаточные группы обязательных проверок

| Группа | Что доказывается для текущего входа | Когда допуска нет |
|---|---|---|
| Authorization/policy | Явный OWNER authorization, exact installed/loaded release, StrategyActivation/version/fingerprint, Execution permission и binding | DISARM, неподходящий release/scope, отсутствующее разрешение; это не выдаётся автоматически |
| Market facts | Approved MarketSource/Instrument, нужные закрытые свечи до exact границы, непрерывность/свежесть native events и иные факты exact EntryPlan | Обязательных фактов пока нет — PREPARING/NOT READY; недоказанная целостность — блок затронутого source/scope |
| Strategy | Exact EntryPlan, актуальная геометрия/сигнал/направление, policy limits и Strategy-scoped embargo | Условие стратегии не выполнено; это нормальный отрицательный результат, не поломка системы |
| Current account/execution | Exact TradingAccount/Connector identity; fresh signed inventory; известный исход существенных предыдущих команд; рабочий account Execution | Текущая exposure/identity не доказана, есть unresolved ambiguous mutation либо требуемый executor не готов |
| Capacity/physical slot | Актуальные обязательства, лимиты, маржа/режим, доступный капитал и единственный разрешённый physical slot | Нельзя доказать отсутствие конкурирующей позиции/заявки/резерва или достаточность ресурсов |
| Protection/Exit | Штатная возможность установки/подтверждения утверждённой initial protection и передачи exact ownership/ExitPlan; здоровый требуемый Exit path | Защита/ownership/сопровождение текущего риска не доказаны; соответствующий новый вход не допускается |

Проверяются **только зависимости данного Entry**, включая общие зависимости,
которые он действительно использует. Необязательный отчёт, research, Analyst,
Dashboard history/P&L projection либо старый delivery backlog не становится
обязательным trading dependency по факту существования процесса/таблицы.
Недостаточный капитал, занятый разрешённый slot, истёкшая validity и ожидаемая
подготовка — штатные admission outcomes. Непройденная проверка сама по себе
не означает runtime ERROR/CRITICAL: причина и нормальное состояние показываются
явно. Реальное нарушение целостности/identity и mutation ambiguity не скрываются.
Отдельно утверждённая обязательная capability не удаляется молча: её перенос
требует capability matrix и доказанного нового owner/consumer path.

### 4.13.4 Классификация и минимальная область блокировки

`ENTRY_BLOCKER` содержит конкретное недоказанное/нарушенное текущее условие
из §4.13.3 и минимальную доказанную область: signal/attempt, symbol/physical
slot, StrategyVersion, TradingAccount/Connector либо shared dependency.
MAIN fault не блокирует SUB только из-за общего списка инцидентов; дефект
одного symbol не становится account/global block без влияния на общие ресурсы.

GLOBAL block допустим для действительно общей обязательной зависимости,
explicit global DISARM или текущего финансового риска, который доказанно
нельзя безопасно локализовать. Отсутствие scope **исторической** записи само
по себе не является доказательством текущей общей опасности.

`ENTRY_PREPARATION_WAIT` — ожидаемое получение нужных фактов/синхронизация,
с видимым progress и finite deadline; сейчас NOT READY, без ложного runtime
ERROR. По исчерпании budget — видимый BLOCKED с точной причиной. Integrity,
identity и mutation ambiguity не прячутся в бесконечном «подождите».

`NON_BLOCKING_INCIDENT` — остающаяся видимой проблема, для которой доказано
отсутствие препятствия текущему Entry данного scope. Примеры: незавершённая
атрибуция старого закрытия/комиссий, отчёт/P&L, старый подтверждённый в прошлом
runtime exception, недоставленное historical уведомление. ERROR/CRITICAL severity
и OPEN/RESOLVED остаются отдельной осью и не заменяют эту классификацию.

Возраст записи сам по себе не доказывает NON_BLOCKING: классификация опирается
на текущий dependency/resource proof с временем/TTL. Для пакетного OWNER ARM
панель показывает verdict каждого account/Strategy/symbol scope; готовность
одного scope не переносит authorization или технический PASS на другой.

### 4.13.5 Историческое закрытие и текущая exposure — разные доказательства

Неизвестные дата/причина/attribution старого закрытия не тождественны неизвестной
**текущей** позиции. Historical repair может оставаться открытым, если fresh
signed Exchange inventory и независимый command/reconciliation/protection
path доказывают текущий account/slot/capacity без относящейся к нему ambiguity.
Строка закрытой сделки в Dashboard сама по себе такого доказательства не даёт.

**OWNER DECISION 2026-11-04 — единственное влияние закрытой сделки на Entry.**
Закрытая сделка имеет право влиять на последующие входы **только через SECOND48**:
учитываются фактические catastrophic HARD_STOP exact StrategyVersion по её
утверждённому правилу двух hard-stop за 48 часов с паузой новых входов на 48 часов.
Ни TP, ни trailing/protected stop, ни ручное/обычное закрытие, ни UNKNOWN reason,
ни отсутствие attribution/closed_at, ни старый fault/delivery backlog закрытой
сделки не создают запрет Entry и не требуют отдельного «доказательства отсутствия
влияния». UNKNOWN не считается HARD_STOP; история остаётся UNKNOWN до ремонта.
Вне применимого SECOND48 закрытая сделка не участвует в admission verdict.
MAIN/SUB и разные StrategyVersion не заимствуют друг у друга hard-stop события.

Свежая текущая Exchange exposure, действующая заявка/неопределённая команда,
фактически занятый slot и доступный капитал проверяются как **текущее состояние**,
а не как разрешение закрытой сделке блокировать входы. Старый status/claim сам
по себе не доказывает текущую позицию: расхождения исправляет reconciliation
owner без фабрикации history, ручного ACK или фиктивного освобождения капитала.

Для LTC 2026-11-04: если закрытие не является фактическим HARD_STOP, участвующим
в SECOND48, оно **не блокирует новые входы**. Недостающая атрибуция и уведомление
остаются отдельной задачей ремонта и не являются admission dependency.

### 4.13.6 Прозрачность решения

Каждый blocker/wait/non-blocking incident в read-model имеет reason code,
человеческое объяснение, owner, affected scope, проверяемую связь с текущим
Entry condition, evidence/source и время/TTL, критерий восстановления и статус
ремонта. Для отсутствующего required proof связь формулируется как конкретный
proof obligation, а не как неподтверждённая уверенность «риска нет».

На кнопке/панели видны separately: Strategy readiness, execution admission и
historical incidents. При отказе показывается точный blocker и область,
а не только «полная готовность не подтверждена».

Полный checklist собирает результаты всех независимо проверяемых условий,
а не обрывается на первом старом уведомлении. Для зависимого условия без
нужного parent proof показываются NOT CHECKED/NOT READY и точная зависимость,
не PASS. Итог учитывает свежесть всего evidence и повторяется атомарно перед
dispatch; сбор checklist не выполняет пробную финансовую мутацию.

Timer/progress имеют одного display owner, без взаимного перезаписывания
и прыгающего текста.
Delivery/read acknowledgement не создаёт financial authorization, не доказывает
устранение риска и не заменяет реальную readiness-проверку.

### 4.13.7 Ввод в runtime

Один canonical classifier/readiness adapter публикует это решение для Dashboard,
OWNER ARM и account Entry/Execution consumers; собственные несогласованные
списки blocker-ов в каждом слое запрещены. Financial transition owner остаётся
Stable Control Core target ARCH §53–54; competing gate writers мигрируют поэтапно.
Устаревший aggregate check удаляется только вместе с новым доказанным consumer
path. Это не разрешение отключить все safety checks одним флагом.

До cutover: scope/capability matrix, shadow parity, positive/negative/race и
disposable PostgreSQL tests. Обязательные сценарии: historical unread CRITICAL
не блокирует unrelated Entry; текущая unknown exposure/ambiguous mutation
блокирует affected scope; MAIN/SUB и symbols изолированы; нет двойного slot/
capital consumption; DISARM/release drift никогда не auto-arm; late signal не
исполняется задним числом; Exit продолжает работу при Entry block.

Статус: OWNER DECISION=YES; CANON=YES после merge; IMPLEMENTED=NO;
DEPLOYED=NO; RUNTIME_VERIFIED=NO. Текущий runtime не считается исправленным
этой документацией. До verified implementation старые физические gates не
обходятся вручную и OWNER ARM этим решением не выполняется.

## 4.14 OWNER ARM только из подтверждённой готовности — OWNER DECISION 2026-11-04
Кнопка открытия шлюза недоступна, пока **обязательная именно для выбранного
account/Strategy/source scope** техническая готовность не доказана, либо
отсутствует свежая успешная подготовка exact installed/loaded release.
Монолитный Observer ERROR/NOT_READY не является самостоятельным global veto:
отдельные proof/fault и минимальный scope классифицируются по §4.13/§4.18,
ARCH §60; подтверждение heartbeat/release обязательного owner сохраняется.
Отдельное действие «Проверить готовность» выполняет существующий bounded readiness
coordinator без ARM. Оно сохраняет capability запуска/восстановления обязательных
служб через прежний allowlisted broker. Успех подготовки не открывает шлюз:
после него требуется отдельный явный OWNER ARM. DISARM остаётся доступным при
неисправности. Изменение фактов между проверкой и кликом отклоняется сервером.
Проверка/ARM имеют один UI display owner; таймер не заменяет phase и не гоняется
с poll. Отображается exact current request, фаза и реальный blocker_detail;
старый request не выдаётся за текущую проверку. Ожидание отделено от неисправности.

## 4.15 Один OWNER ARM workflow — OWNER DECISION 2026-11-05
Это уточнение заменяет требование двух пользовательских действий §4.14: одна
кнопка открытия показывает модальное окно exact scope. Явное OK владельца
разрешает **эту одну ограниченную попытку**: подготовка -> полный checklist ->
проверка account Entry path -> staged gate CLOSED -> финальная проверка -> OPEN.
Подготовка и financial authorization остаются отдельными серверными фазами;
права не выдаются до доказанной готовности. Повтор/перезагрузка/старое согласие
не создают новый ARM. Существующий authenticated same-origin boundary сохраняется.

В модальном окне одна причинная последовательность: проверки версий/данных,
аккаунтов/Execution, Entry admission, protection/Exit, финальный ARM. PASS означает
реально выполненный check; зависимости без parent proof показываются WAIT/NOT
CHECKED. Ошибка не закрывает окно и показывает точную причину. Завершение —
подтверждённый server gate OPEN; техническое READY не выдаётся за открытие.
Отдельная кнопка подготовки из основной панели удаляется, но сама capability
coordinator/broker/evidence сохраняется внутри этого workflow.

Штатный отказ конкретного Entry (нет допуска/ресурса, закрытый gate, SECOND48)
получает сохраняемый account-scoped результат без Exchange/PAPER запроса, а не
исключение, отравляющее причинный market checkpoint/весь Observer. Потерянная
binding identity, неверный native provenance и реальное нарушение continuity
остаются errors. Exit tick/5m candle продолжают поступать независимо от Entry.

Закрытая StrategyPosition исключает её исторический lifecycle fault из нового
Entry (кроме применимого SECOND48 по §4.13.5). Unknown/nonterminal current entity,
реальные competing claims, pending commands, signed inventory/capacity и защита
проверяются прежними владельцами. Ни история, ни fault severity не переписываются.
Техническая подготовка и текущий Entry обязаны использовать один и тот же
account-state predicate; нельзя иметь PASS prearm при ином скрытом predicate
первого кандидата.

### 4.15.1 Development-delegated P90 OWNER ARM — OWNER DECISION 2026-11-16

На время текущего P90 REAL v3 stabilization/development cycle владелец явно
делегирует ChatGPT право самостоятельно повторять полный OWNER ARM / DISARM
цикл после исправления технических дефектов, не требуя нового browser click
между каждым repair/release. Это **не** generic server-maintenance право и не
изменение Strategy economics.

Делегация действительна только для exact current scope:

    strategy_version = 2.0-p90l90-real-main-sub-20261028
    MAIN              = p90l90_legacy_main_ltc_inj / LTCUSDT,INJUSDT
    SUB               = p90l90_legacy_sub_dot_arb_apt / DOTUSDT,ARBUSDT,APTUSDT
    Entry stake        = 10 USDT
    leverage           = isolated 1x
    MAIN cap           = 20 USDT
    SUB cap            = 30 USDT

Допустимы только два exact inert management entrypoint: development delegated
ARM и DISARM, установленные из protected Git release как static systemd
units и вызванные через connected SentinelX owner-management rail. Они не
принимают Strategy/symbol/account/stake/leverage/cap arguments и обязаны
проверять exact systemd cgroup, current installed release и immutable
owner-decision marker. Обычный shell/process от cripta, Service Start Broker,
Release Controller, readiness coordinator, SQL console или произвольный
SentinelX command **не** являются OWNER authorization.

Delegated ARM использует тот же единственный workflow §4.15:
preparation -> fresh technical evidence -> staged CLOSED gate -> stage-ready
readback -> final check -> finalize/open. Он не имеет отдельного financial
writer и не может ослабить freshness, account, source, protection, Exit,
reconciliation или release gates. После post-stage failure выполняется exact
DISARM cleanup. После deploy/release identity change новый delegated ARM
разрешён только после нового полного readiness/evidence PASS.

Делегация прекращается при owner revocation, завершении текущего stabilization
cycle либо любом изменении Strategy/version/fingerprint, TradingAccount/
Connector scope, symbols, stake, leverage или caps. Такое изменение требует
нового OWNER DECISION и обычного canon/release path. Dashboard same-origin/
session OWNER ARM остаётся действующим параллельным rail.


### 4.15.2 Рабочий открытый P90-шлюз: закрепление Entry/Gateway и независимый ремонт Exit — OWNER DECISION 2026-11-18

**Рабочий контрольный checkpoint (CHECKED HERE на host robot, 2026-11-18):** GitHub main, source mirror, immutable runtime/tooling и официальный INSTALLED_COMMIT совпадают на `21385b16898190d8a222b0ee3fa01a48ea514d5f`. После пользовательского открытия Gateway серверные read-only проверки показали `control.execution_gates.mainnet=1`, 2 enabled execution permissions и 5 ACTIVE account-live-arm records; MAIN: LTCUSDT, INJUSDT (cap 20 USDT); SUB: DOTUSDT, ARBUSDT, APTUSDT (cap 30 USDT); 10 USDT per Entry, isolated 1x. Entry, Exit, MAIN/SUB Private Runtime, Native MarketSource — active, NRestarts=0 в проверенном срезе. Снимок является **операционным эталоном**, не вечным разрешением или гарантией отсутствия будущих сбоев.

**ЗАПРЕТ ПОПУТНОГО ИЗМЕНЕНИЯ:** В течение отдельного исследования/ремонта Exit действующий Entry/Gateway контур, включая авторизацию OWNER ARM, persisted financial gates/permissions/sessions, MAIN/SUB StrategyBinding, EntryPlan/Execution, исходный пятисимвольный источник, account-scoped capital/slot и UI workflow открытия, считается **FROZEN**. Exit-only задача не редактирует эти owners, не выполняет повторный ARM/DISARM и не создаёт новую Entry/StrategyVersion. Exit может читать неизменяемые Entry/position ownership handoff и работать со своими ExitPlan, protection/position reconciliation, но не получать полномочия на новые входы.

**Физическая release-причина:** в текущем `install_verified_release.sh` общий `managed_services` включает Universal Entry и Universal Exit и при FULL cutover перезапускает обе стороны; financial readiness/OWNER ARM проверяет exact loaded `release_commit`. Поэтому Exit-only source patch через **нынешний общий CORE release** потенциально нарушает уже открытый Entry даже без изменения его формул. Это **подтверждённая связь в коде**, а не доказательство, что сегодняшние Entry/Exit неисправны. Не объявлять изоляцию реализованной только из-за этого канонического решения.

**Порядок работы:** Exit экспериментируют и проверяют отдельно от LIVE Entry (scoped branch/tests/replay, без изменения production). Перед будущим изменением запущенного Exit исполнитель обязан доказать либо протестированный **Exit-scoped release**, который сохраняет Entry PID/state, active authorized financial scope и защиту позиций, либо отдельный безопасный owner-reviewed full-release сценарий с явным Entry impact, проверенной Exchange protection и rollback; текущий работающий Gateway не используется как испытательный стенд. Отдельные Exit acceptance: сохранение active/historical Entry owner, отсутствие новых Entry/ARM writes, отсутствие ослабления существующего Exchange hard-stop/TP, causal Exit progression и recovery уже открытых позиций. Настоящая неизвестная Exchange exposure, unprotected position, stale private reconciliation или unsafe mutation сохраняет обычный emergency DISARM/containment — эта заморозка **не** запрещает защитное действие.

**Статусы:** `ENTRY_GATEWAY_WORKING_CHECKPOINT=CHECKED_HERE`; `EXIT_ISOLATED_DEPLOY=NOT IMPLEMENTED BY THIS DECISION`; `PRODUCTION_ENTRY_OR_GATE_MUTATION=NONE`; `NO_AUTOMATIC_LIVE_REARM`. Запрещено обещать «всегда открыт» вопреки реальным safety gates; цель — устранить ненужное закрытие/деградацию Entry от независимых работ с Exit.

## 4.16 Gateway-ready release acceptance — OWNER DECISION 2026-11-05

Execute the approved five-step plan: final closed data, bounded preparation retry,
consistent admission, one modal and verified installed release. Strategy geometry,
PREV7D, crossing, SECOND48, stake, leverage and Exit rules remain unchanged.
One modal OK may create a fresh exact-release preparation attempt; merely opening
or polling the modal never authorizes finance. A technical verification run can
finish READY_FOR_OWNER_ARM while mainnet gate/permissions/arms remain OFF.
A later explicit OWNER ARM still requires the existing staged/final fresh checks.
The approved ClosedCandleCorrection path is ARCH §58, not an Entry bypass.
All account fault checks, including dispatch and first-mutation checks, consume
the same current-vs-closed-history predicate. Safety at the moment of mutation
remains mandatory; CLOSED records influence entries only via actual SECOND48.

## 4.17 Recovery of a resolved REAL mutation latch — OWNER repair 2026-11-05

Implements §6 normal recovery and §4.13.5 closed-history isolation for the
owner-requested repair of the failed DOT first-fill handoff. A closed trade is
not a continuing mutation ambiguity. The persistent account latch must remain
until a distinct authenticated owner control operation proves resolution; it
must not be ignored by Entry or deleted ad hoc by a private worker.

The bounded recovery operation may remove only the exact existing
PRIVATE_ACCOUNT_MUTATION_SAFETY_BLOCKED latch for an approved P90 account and
connector, while all gates/permissions/generic and account arms are OFF.
Require a fresh independently signed FLAT account/UID proof, matching COMPLETE
account generation <=15s, zero current positions/orders/pending commands, exact
CLOSED StrategyPosition, original signed Entry IDs and all confirmed close
executions whose quantities cover the actual position. Its Entry command must be completed with exact account-local signed
execution lineage. The closing proof may follow **exactly one** path:
(a) a completed bot `close`/`strategy_exit` command whose exact
`orderLinkId`, position ID and proven close executions match, OR
(b) independently proven Exchange-native initial **TakeProfit**, with
no fabricated bot close command. Path (b) requires a `PROVEN`,
`Filled`, account/connector-local `runtime.exchange_order_history`
order, `stopOrderType=TakeProfit`, `createType=CreateByTakeProfit`,
`reduceOnly=true`, `closeOnTrigger=true`, the exact original
`initial_protection_evidence.takeProfit` trigger price,
matching original `positionIdx`, original recorded `exit_order_ids`,
and a complete distinct `PROVEN` execution set with identical orderId,
account/connector, symbol, opposite side, TakeProfit origin markers,
no bot orderLinkId, total quantity equal to the actual position and
order-history executed quantity. Any competing bot command, partial/extra
fill, unknown historical price/identity or mismatched origin blocks.
Path (b) does NOT admit StopLoss, liquidation, manual or generic close.
Both paths require exact `CLOSED` linkage, current signed-FLAT/COMPLETE
account proof, no pending mutations and no active financial permission.
Prove absence of current account/unknown-scope critical faults with the shared
current-vs-CLOSED predicate; historical faults remain visible and unchanged.
Unknown outcome, unmatched IDs/quantity, changed latch epoch, stale/wrong account
proof or any non-flat/unresolved current state must fail closed.

Append an immutable audit event (operator/request/release, old latch identity,
position, Entry/close IDs, signed proof/generation, recovered time) in the same
serialized transaction as deletion. No grant of table-wide DELETE to cripta,
no altered fault/history state, Strategy/SECOND48 change, Exchange mutation,
permission or ARM. Financial reopening remains a separate explicit owner step.
This does not widen diagnostic v3 §4.8 or the WS-only recovery contracts.

### 4.17.1 Manual Bybit operations and pre-send denial recovery — OWNER DECISION 2026-11-17 (#511)

ARCH §59.1 owns the account/exchange truth boundary. The ordinary signed complete Bybit inventory is authoritative for **currently** open positions and orders; PostgreSQL is authoritative only for exact Strategy provenance, immutable trade history and local command status. A fresh signed FLAT snapshot does not retroactively erase Execution records or prove an uncertain request was never sent.

After restart, external manual close must disappear from the Strategy **open-position** display once fresh independent flat proof is accepted. Reconciliation records external closure with exact owner/execution evidence where available; if fill/fee/close ID is not independently proven, report unresolved PnL/fees/close cause, preserve original position and audit, and do not fabricate hard-stop/TP/SL. Manual new position without CRIPTA identifiers remains unowned (visible in account inventory, not any Strategy), uses account capacity and blocks conflicting new Entry only in its exposed scope; it never receives automatic Strategy Exit/cancel/close operations.

**Three disjoint technical outcomes:**
1. `PRE_SEND_PROVEN_DENIED`: no exchange mutation sent; exact command and private producer's no-send proof. Transient scoped new-entry inhibit and bounded fresh signed inventory/reconciliation recheck, with durable audit; no automatic ARM, no legacy ambiguous-sent recovery function.
2. `SENT_OUTCOME_UNKNOWN` / partial fill / protection or Exit uncertainty: preserve current durable account/position block; reconcile matching exchange order/exec IDs, not from clock/DB assumptions. No bypass on flat snapshot alone.
3. `EXTERNAL_POSITION_CHANGE`: fresh complete signed current Bybit inventory differs from old DB; project actual open state and preserve historical provenance separately. Unmatched manual positions do not become Strategy positions. Missing/contradictory evidence is `UNKNOWN`, not `READY`.

An exact pre-send recovery contract must separately require account/connector/UID, original command/no-send proof, matching latch epoch, fresh complete generation+signed FLAT/known OPEN inventory, no pending/unknown commands, current scoped Exit/protection health, safe account reservations and serialization; preserve concurrent relatch. Any needed new SECURITY DEFINER/migration and audited Control action must be reviewed independently under DEV §13 and SECURITY. It does **not** reuse §4.17 `recover_closed_p90_mutation_safety` or the full-contour diagnostic recovery for a different evidence class. On recovery new Entry stays gated by existing OWNER permission; no auto re-arm.

**Acceptance:** replay manual-close-after-downtime; manual external open and ID mismatch; exact CRIPTA matching; pre-send denied versus ACK-unknown; partial fills and pending orders; stale/incomplete snapshots; missing close execution/fees; concurrent latch epoch; 60-position pagination; per-account isolation; restart/crash; repeated retries; release equivalence; never fabricate PnL or owner. `IMPLEMENTED=NO`, `LIVE_CHANGE=NO` until verified release/runtime proof.

## 4.18 PostgreSQL-first Entry/Exit и ответственность Observer — OWNER DECISION 2026-11-07

**Exact owner:** Strategy Materializer создаёт неизменяемые `EntryPlan` и
`ExitPlan`; Entry Engine проверяет утверждённые условия по причинным
рыночным фактам и выдаёт StrategySignal/EntryDecision. Обслуживающий
Observer/MarketSource adapter не принимает Strategy/Entry/Exit решений и
не выдаёт TradingAccount permission/OWNER ARM. Control/admission/Execution
проверяют финансовое разрешение и текущую возможность фактического
входа/защиты согласно §4.13; Exit owner сопровождает открытые позиции
независимо от разрешения новых Entry. Общий actor/consumer контракт —
ARCH §60, OBS §7.10.

1. **Данные перед решением:** каждому `EntryPlan`/`ExitPlan` соответствует
   exact manifest необходимых PostgreSQL facts, MarketSource, timeframe/event,
   UTC boundary, исторического периода, continuity/freshness и provenance.
   Уже сохранённые `analytics.closed_candles`, независимые
   `analytics.market_minutes` и `SECOND48` ledger читаются локально;
   утверждённый Bybit Public REST применяется только для bounded догрузки
   доказанных пробелов. `PREV7D` рассчитывается из требуемой закрытой
   истории и ATR seed; `SECOND48` — только actual HARD_STOP exact
   StrategyVersion в течение 48 часов. Нельзя смешивать эти периоды
   с доступностью каждого raw `publicTrade`.
2. **Native event causality:** если exact `publicTrade` `seq/execId` нужен
   для пересечения Entry либо MFE/Exit, общий MarketSource producer обязан
   сохранять необходимые native events и durable processing cursor прежде,
   чем признавать их доставленными. Начало нового доказанного WS cursor после
   рестарта — новая точка причинности, а не вымышленное восстановление
   старой истории. Не разрешается заменять exact native tick агрегированной
   свечой для принятия исхода уже открытого Exit.
**Owner clarification 2026-11-07 к пункту 2:** проверять обязательность native seq/execId по exact EntryPlan/ExitPlan и физическому потребителю, а не по окну 1000 последних REST сделок. Для нового Entry, не имеющего OPEN/pending causal obligation, новый проверенный WS epoch не требует полного replay старой raw-истории. Для открытой позиции сначала signed account exposure/protection, ExitPlan и MFE; подтверждённый price-time/trade-ID архив допускается для расчёта ценовых экстремумов лишь при доказанном покрытии и соответствии Exit/MFE consumer. Отсутствующий seq нельзя конструировать из исторического CSV; consumer, которому seq действительно обязателен, остаётся BLOCKED. Не допускать поздний Entry и глобальную блокировку unrelated scopes. Owner evidence contract: ARCH §60.2.1, OBS §7.10.2.

3. **Недостающая история:** подтверждённые факты за простой загружаются,
   проверяются и сохраняются с оригинальным временем и provenance, если
   доступны. Исторические StrategySignal/EntryAttempt, необходимые для
   анализа, воспроизводятся отдельно как audit/research evidence без
   произвольной переатрибуции или стирания старых событий. **Ни один**
   исторически восстановленный сигнал после истечения validity/TTL
   не создаёт запоздалую реальную биржевую заявку. Реальный новый Entry
   оценивается по актуальному плану/цене/условиям и authorization.
4. **Сначала открытая позиция:** при startup/restart account private owner
   самостоятельно получает свежий signed Bybit Private inventory MAIN/SUB:
   позиции и quantity/side, active/conditional SL/TP, pending orders и
   исполнения; затем reconciles локальные StrategyPosition/ExitPlan/MFE,
   source native anchor, Execution и Exit ownership. Реальная
   Exchange protection сохраняется, даже когда новый Entry NOT READY.
   Если точный Exit native/MFE доказать нельзя — это отдельный current
   affected position/Exit blocker с repair; нельзя утверждать, что одних
   биржевых стопов достаточно для полного Exit VERIFIED, либо ослаблять
   protection/ambiguous mutation checks для новых входов.
5. **Изоляция отказов:** нормальный отказ Entry по недостатку средств,
   запрещённому physical slot, SECOND48, отсутствующему permission либо
   account-specific safety — долговечный scoped negative admission result,
   **не** исключение из общего Observer epoch. Историческая ошибка,
   неподтверждённый unrelated report/старый source cursor, дефект
   неучаствующего инструмента не останавливают доказанно независимые
   MarketSource/Entry/Exit. Для truly shared mandatory source corruption
   или current financial uncertainty сохраняется fail-closed только
   доказанно affected scope (§4.13.4).
6. **Техническая готовность против финансового решения:** OWNER ARM
   из §4.14–4.16 проверяет один shared scoped readiness classifier
   MarketSource + account/Execution/Exit, а не raw состояние Observer.
   Нужные symbol/Strategy/account proofs свежие и atomically rechecked
   перед dispatch. Отказ readiness не создаёт право на торговлю и
   не снимает explicit DISARM, permission/StrategyVersion/release
   restriction, capital, risk и protection. Ни диагностика, ни
   автоматическая реабилитация транспорта не создают OWNER ARM.

**BEFORE → AFTER / preservation:**
`Observer global ERROR → whole gate veto` →
`typed producer facts/repair → one shared scoped classifier →
OWNER ARM/readiness and per-candidate Execution`.
Сохраняются immutable Strategy/ExitPlan, старые native checkpoints и
source identity, current safety barriers, signed account proof, Exit/MFE,
lot/capital permissions, incident history и отдельный финансовый owner.
Capability без доказанного replacement consumer пути не выключается.

**Acceptance:** historical PG availability, bounded Bybit repair, exact
source/native cursor, 2/48/48 embargo, live candidate without historical
late execution, multi-account/symbol isolation, first-fill+restart,
signed exposure/SL/TP and independently continuous Exit, transactional
processing and failed-case audit; DEV §58. Экономика и финансовые границы
P90L90 остаются прежними, новые Strategy и настройки не утверждаются.

Статус: `OWNER_DECISION=YES`; `CANON=YES AFTER MERGE`;
`IMPLEMENTED=NO`; `DEPLOYED=NO`; `LIVE_ARM=NO`.

## 4.19 Единый опубликованный market snapshot для Entry и Exit — OWNER DECISION 2026-11-10 (#470)

Каждый центр **торгового решения** (Entry Engine, Exit Engine, разрешённая Execution-side validity/safety часть) берёт рыночные цены, publicTrade и подтверждённую свечную геометрию **только из одной согласованной PostgreSQL market publication** по ARCH §60.5. Факт публикации задаёт source/instrument/UTC/epoch/watermark/immutable provenance; один Engine не вправе переподключаться к Bybit Public WebSocket либо Public REST, чтобы получить свою альтернативную текущую цену, свечу или пересчитать ту же Strategy geometry.

| Decision consumer | Рыночный вход только из общей PG publication | Иные обязательные факты |
|---|---|---|
| Entry geometry и EntrySignal | Exact fully closed 5m/15m/прочие candles и требуемый lookback/ATR seed; исходные publicTrade с native identity и точкой касания | Immutable EntryPlan, разрешённые context features, scoped admission/permissions |
| Exit geometry, TP/SL/runner observation | Те же подтверждённые candles/source identity/current market facts с собственной точной UTC границей | Immutable ExitPlan, StrategyPosition и initial protection |
| Exit first-fill / MFE | Original native publicTrade после фактического fill с verified coverage/seq/execId по требованию ExitPlan; никакого independent Observer mirror как второй торговой истины | Signed actual fill, position/SL/TP, pending mutations, persisted Exit/MFE state от account owner |
| Execution-side Strategy validity | Тот же market publication и source time/freshness; невозможно получать другую L5-3 geometry от прямого REST | Исполнение и current account/venue admissibility, exact price/tick/quantity, initial protection и независимый signed Bybit readback |
| Дополнительные consumer data | Общий PG producer/feature dataset по registered required-data manifest | Отсутствие необязательного поля не является blanket veto |

Непрерывный Bybit Public WS у единственного MarketSource producer принимает каждый оригинальный trade немедленно. Общая витрина обновляется ориентировочно каждую секунду/по committed event; это **не** разрешает семплировать source publicTrade с частотой 1 Hz. Свеча включается лишь после подтверждения close, а не по синтетическому промежуточному значению. Нужная история должна быть уже доступна в PG; только producer выполняет bounded approved upstream gap repair.

Уменьшение времени реакции не требует обхода PG: consumer awaken/notification и acknowledgement опираются на durable commit+cursor, а не на in-memory-only WS. До релиза измерить `exchange_event_at → WS_receive → PG_commit → publication → Entry/Exit_decision → command` отдельно по инструменту, включая p95/p99, backlog и negative tests. При неприемлемых измеренных задержках требуется новое owner decision, а не скрытый второй источник.

**Exchange truth — отдельная обязательная граница:** подписанные Bybit Private REST/WS для реальных позиций, ордеров, fill, SL/TP/trailing, баланса и mutation reconciliation могут оставаться прямыми. Независимый safety readback подтверждает биржевое состояние, не заменяет public market snapshot для Strategy. Missing current safety evidence — BLOCKED, не разрешение торговать по устаревшей базе. Уже открытые позиции защищаются на стороне биржи; Entry DISARM не прекращает обязательный Exit.

До доказанной замены current standalone public readers считаются migration findings; этот канон не удаляет код, не разрешает выкинуть capability или снять P90 OPEN Exit blocker. Физический план и приемка — DEV §59 / CURRENT_PROJECT_MAP.

`OWNER_DECISION=YES`; `CANON=AFTER_MERGE`; `IMPLEMENTED=NO`; `LIVE_ARM=NO`.


### 4.19.1 R07 подтверждение source epoch на границе финансовой команды — 2026-11-14 (#470)

Единственный архитектурный owner синхронизации: ARCH §60.5.2. Для P90 R07 Universal Entry Consumer последний source proof и запись уже принятого `EntryExecutionRequest` в command/dispatch выполняются внутри одной DB-транзакции с доказанным SHARED transaction source-epoch fence и shared checkpoint-row protection. Если guard отсутствует, отключён, не соответствует ABI, epoch перешёл в GAP или защита/lock не получены, новая команда запрещена; существующий Exit не блокируется. Финансовый admission/permission/slot/capital и owner LIVE ARM остаются дополнительными независимыми gates, а R06 по OBS §7.10.5.6 не создаёт финансовую заявку. Не заменять этот технический fence торговой Strategy policy или правами superuser.



### 4.19.2 R06 future-only financial promotion into Universal Entry — OWNER DECISION 2026-11-16 (Issue #642)

Для current P90 MAIN/SUB R06 по OBS §7.10.5.6 остаётся `SOURCE_ONLY/NO-ORDER`: он фиксирует exact qualified candidate и publication/native provenance, но не создаёт финансовое решение.

Финансовый owner расположен в существующем Universal Entry layer и исполняется account-scoped MAIN/SUB Consumer-ом. До ARM Consumer ведёт отдельный durable promotion checkpoint на текущей R06 decision boundary без StrategySignal/EntryDecision/request/slot/reservation. После exact release-bound account LIVE-arm только candidate **строго после** этого baseline может пройти обычный Entry admission:

```text
R06 candidate
-> Universal Entry financial promotion
-> AccountStateGeneration / binding / position-mode
-> slot claim + capital reservation
-> EntryDecision
-> ACCEPTED => EntryExecutionRequest
-> R07
```

Historical/source-only backlog до baseline запрещено исполнять. Если Consumer после ARM видит candidate старше Strategy-owned request freshness, он не создаёт поздний request и durable продвигает promotion cursor к текущей verified R06 границе. SECOND48, account safety, exact binding, slot ownership, capital, request TTL, initial protection, source provenance и R07 transaction fence остаются независимыми fail-closed gates.

R06 bootstrap OFF/no-exposure gate не является постоянным запретом уже после принятого source checkpoint: финансовые requests/positions могут существовать downstream, пока сам R06 сохраняет `trading_effect=NONE` и не выполняет admission. Ни этот handoff, ни технический PREARM автоматически не открывают mainnet или execution permissions. Architecture owner — ARCH §60.5.3; терминология — GLOSSARY §47.

### 4.19.3 R10 fresh executable quote vs unchanged lastPrice — OWNER DECISION 2026-11-19 (#854)

For the existing five P90 REAL LINEAR instruments, Execution-side initial-protection check immediately before first Bybit Exchange mutation uses the **one same native PostgreSQL `MarketPublication`**. Exact R10 source/epoch/producer/symbol/reference and physical `bid1Price` + `ask1Price` timestamps remain mandatory **<= 2 seconds** at the current pre-send clock; quotes must be positive, finite and noncrossed. Preserve the original `lastPrice` **with its actual unchanged source-field timestamp**; its age alone does not deny a new Entry if the current original bid/ask and whole publication pass. Never re-stamp or fabricate it, infer a missing trade, silently increase the stale price TTL or fetch an independent public market ticker from Exchange REST/WS.

P90 initial attached protection remains calculated by the existing immutable Strategy/EntryPlan and checked against **last, bid and ask simultaneously**: LONG `SL < min(last,bid,ask)` and `TP > max(last,bid,ask)`; SHORT `TP < min(last,bid,ask)` and `SL > max(last,bid,ask)`. Invalid tick/TP/SL, absent last price, aged bid/ask, missing physical row, stale source/ref, source gap, account/signed protection uncertainty or mixed epoch are **BLOCKED before mutation**; no post-hoc Entry and no relaxation of the R07 transaction fence. Store the precise sanitized pre-send reason for audit and latency attribution, not only the exception class. This is a narrowly scoped correction of **Execution R10 quote evidence**, not a change in Strategy Entry/Exit/TP/SL economic policy, R08 Exit source contract, LIVE authority or previous signals.

Canonical owner: ARCH §60.5.4. Implementation/CI/physical release and independent runtime proof are separate; **no automatic LIVE ARM**. `OWNER_DECISION=YES`; `CANON_AFTER_MERGE=YES`; `IMPLEMENTED_BY_DOCS=NO`; `LIVE_CHANGE=NO`.

### 4.19.4 Planned PostgreSQL maintenance pause and recovery — OWNER DECISION 2026-12-11 (#642)

DEV §48.3.1 owns the maintenance job and automatic/manual criteria; ARCH
§61.7 owns storage. Ordinary storage lifecycle must not create a trading gate.
Where a targeted physical rewrite requires a pause, the existing Entry
admission/control owner inhibits new entries before quiescing affected units,
drains or reconciles in-flight requests, and retains prior operator intent
and exact release/ARM identity. Do not create a new financial gate writer.
No stale signals or backlog replay after pause: recover current data,
continuity and future-only admission using §§4.18–4.19.3 and existing
Strategy/TTL/permission requirements. Service restart is not OWNER ARM;
resume previously allowed behavior only under still-valid canonical
permissions, otherwise remain disarmed pending authorized ARM.

Automatic FULL uses the verified empty MAIN/SUB safe window described by DEV.
Manual FULL may proceed with protected OPEN positions and orders under
explicit owner/administrator decision; OPEN itself is not a veto.
Exchange-native SL/TP and other actual protection remain on Bybit and
are not modified by Maintenance. A planned pause of local dynamic Exit
means its adaptive rules are temporarily unavailable, not equivalent to
full live management; verify effective exchange protection and disclose
that impact before affected trading services are stopped. Preserve
unresolved commands/order/position ownership and do not close, cancel,
move protection or submit orders merely for storage maintenance. Where
protection is unverified, preserve the necessary owner and resolve the
specific risk before pausing it. Keep private/Exit/position owners running
where they do not conflict; a verified limited pause under the manual
contract is not itself a blocker.

On return, Private Runtime/Execution/Lifecycle reconcile actual paginated
Bybit inventory and order/execution/fill history over the downtime,
protection, ownership/ExitPlan and unknown outcomes per DEV §45 and
ARCH §§46–47. Positions can legitimately change during the pause; no
requirement for identical before/after inventory. Separate technical
maintenance acceptance from trading readiness. Do not silently ARM,
replay stale orders or weaken Strategy/Exit/Execution gates.
Current one-time #642 owner downtime acceptance is limited by DEV §48.3.1.
