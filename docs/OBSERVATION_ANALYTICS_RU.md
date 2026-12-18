# CRIPTA — наблюдение, контекст, мониторинг и аналитика

**Версия:** 2.11
**Дата:** 2026-12-18
**Статус:** активный канонический контракт наблюдательно-аналитического контура

**Целевой runtime (OWNER DECISION 2026-12-18):** ARCH §62 является owner физической topology. MarketSource обслуживает exact market fact requirements; Strategy Monitor рассчитывает активные Strategy и независимо публикует INPUT_OK/OUTPUT_OK и causal candidate facts в PostgreSQL. Старые MAYAK/Dispatcher/Observer/Supervisor не являются обязательными runtime dependencies; наблюдательная/исследовательская семантика остаётся отдельной, optional read-only. §3.3 legacy UI projection не является новым вычислительным сервисом; §7.10 data integrity, coverage и provenance сохраняются с новым owner; status-file/IPC не переносятся как target dependencies.

Этот документ объединяет MAYAK, Dispatcher, Monitoring, Lifecycle Supervisor,
Position Supervisor, Analyst и Research. Ни один из этих компонентов не получает торговые права из-за
того, что наблюдает, классифицирует или анализирует рынок.

# 1. MAYAK — независимое наблюдение рынка

## 1.1 Назначение

MAYAK отвечает только на вопрос:

> Что объективно происходит во внешнем рынке?

Он работает независимо от наличия активных Strategy, сигналов, позиций и
результатов нашей торговли.

## 1.2 Разрешённые данные

MAYAK может причинно наблюдать и нормализовать:
- public trades и цену;
- spot/derivatives исполненный поток отдельно;
- объём;
- OI;
- funding/premium/mark/index;
- обычный стакан и его динамику;
- ликвидации;
- breadth/synchronization/divergence;
- данные нескольких CEX/DEX;
- on-chain;
- внешние макро/политические события, если источник утверждён;
- data quality/freshness/provenance.

Неизвестные данные фиксируются как неизвестные, а не как ноль.

## 1.3 Запреты MAYAK

MAYAK:
- не знает правила конкретной Strategy;
- не оценивает прибыльность нашей Strategy;
- не создаёт StrategySignal;
- не разрешает и не запрещает Entry;
- не выбирает LONG/SHORT;
- не меняет stop/Exit;
- не отправляет ExecutionRequest;
- не мутирует Exchange;
- не учится автоматически на PnL.

## 1.4 Причинность

Live и historical replay должны использовать одинаковый физический смысл
признаков.

Для состояния в момент T используются только данные, реально доступные к T.

Нет точного raw-источника — слой сохраняет `NO_DATA`, а не синтетическую
замену, если эквивалентность не доказана.

## 1.5 Многобиржевость

Архитектура MAYAK не привязана к Bybit.
Каждый источник подключается адаптером с exact provenance.

## 1.6 Выход MAYAK

Выход — versioned strategy-agnostic market facts/context с:
- event/observed/received times;
- source lineage;
- quality;
- freshness;
- coverage;
- version/fingerprint.

Интерпретация этих фактов за конкретную Strategy происходит downstream.

## 1.7 Strategy-parameterized geometry facts

MAYAK/наблюдательный контур может причинно материализовать Geometry state/timeline по exact GeometrySpec, полученному из Strategy layer. MAYAK не выбирает depth/ATR/width/gap/stabilization. Один exact fingerprint рассчитывается один раз на symbol и может переиспользоваться consumers; иной result-affecting parameter => иной fingerprint. Timeline хранит достаточные current/previous boundaries, component extrema, ATR, structural-change/stability timestamps и provenance для причинного replay. Торговая интерпретация остаётся только в EntryPlan/ExitPlan.

## 1.8 MarketRegime и persistent episode

MAYAK обязан различать мгновенное движение и устойчивый общерыночный режим.

Один короткий horizon не может быть единственным физическим смыслом
MarketRegime. Канонически MAYAK должен иметь causal multi-horizon evidence,
достаточный минимум для различения:

~~~text
INSTANT STATE
SHORT-HORIZON REGIME
PERSISTENT REGIME
~~~

Exact horizons/thresholds не являются global defaults и утверждаются только
после research/owner decision.

OWNER DECISION 2026-10-03: исследованный adaptive multi-window слой пока
сохраняется только как объективное evidence с
`UTILITY_NOT_CONFIRMED`. Для каждого symbol причинно сохраняются раздельные
`1w / 2w / 4w` trailing-window evidence по направлению движения и доступным
`60m / 120m / 180m` horizons. Эти окна не усредняются в один threshold,
не выбирается универсальный winner, и `C1/C2/C3` consensus не становится
канонической классификацией.

Research evidence 2026-10-03 подтверждает, что наличие long-horizon evidence
физически устойчивее short-only impulse в исследованном focus15, но полезность
этого слоя для Strategy, CoinMarketRating, Dispatcher suitability либо
автоматического MarketRegimeEpisode **не подтверждена**. Поэтому:
- evidence хранится с exact window/horizon/direction/provenance/quality;
- disagreement между `1w/2w/4w` не маскируется усреднением;
- исследованные debounce `0/1/2/3m` и adaptive `P25/P50/P75` не становятся
  policy/default;
- evidence не меняет Entry/Position/Exit и не создаёт trading rights;
- promotion в regime classification/episode policy требует нового
  `RESEARCH RESULT -> OWNER DECISION -> CANON`.

MarketRegime должен опираться на versioned набор объективных факторов, где
доступны: direction, breadth, synchronization, persistence/duration,
acceleration/deceleration, BTC/ETH anchors, data quality/coverage и
money/OI/liquidation/liquidity evidence без подмены missing -> neutral.

Устойчивое состояние материализуется как causal MarketRegimeEpisode с минимум:

~~~text
regime_id
started_at
last_confirmed_at
duration
direction
severity
breadth
synchronization
quality
evidence/provenance
~~~

Episode не является Strategy signal и не содержит LONG/SHORT command.

## 1.9 Continuity, quality и MarketObservationAlert

MAYAK является инфраструктурным источником наблюдения, поэтому continuity
само является измеряемой частью качества.

Для требуемой snapshot cadence должны быть доступны минимум:

~~~text
EXPECTED_SNAPSHOTS
ACTUAL_SNAPSHOTS
MISSING_SNAPSHOTS
MAX_GAP
COVERAGE_PCT
~~~

Пропущенная временная корзина не маскируется следующим snapshot.

Quality обязана позволять различить как минимум независимое доверие к price/
regime, money flow, positioning/OI/funding, liquidations, liquidity/order book
и composite context.

Если значимый объективный рыночный режим меняется либо деградирует качество
критичного observation source, наблюдательный контур обязан уметь создать
durable MarketObservationAlert.

Минимальные классы:

~~~text
REGIME_CHANGE
MARKET_WIDE_STRESS
SYNCHRONIZATION_SPIKE
LIQUIDATION_CASCADE
DATA_QUALITY_DEGRADATION
SOURCE_OUTAGE
~~~

Alert сообщает факт внешнего рынка/качества, имеет durable event/delivery/
retry/acknowledgement либо explicit escalation, но не является Entry/Exit
command и не создаёт trading rights MAYAK/Dispatcher. UI-only без durable
delivery не считается доставленным alert, если класс события настроен как
owner-notifiable.

# 2. DISPATCHER — объективный прикладной контекст

## 2.1 Назначение

Dispatcher находится между MAYAK и Strategy и публикует удобный
strategy-agnostic прикладной контекст.

Он не отвечает на вопрос:
> подходит ли рынок конкретной Strategy?

## 2.2 Основные классы данных

Dispatcher может публиковать:
1. глобальный контекст рынка;
2. контекст конкретного инструмента/монеты;
3. объективный `CoinMarketRating`, если формула отдельно утверждена;
4. состояние торговой ёмкости аккаунта.

Account capacity минимум различает:
- total/equity;
- used;
- reserved;
- free;
- available_for_new_trading;
- freshness;
- source exchange/account.

## 2.3 Границы Dispatcher

Dispatcher:
- не читает PnL Strategy как рыночный признак;
- не знает Entry formula;
- не создаёт Strategy profiles/suitability;
- не включает и не выключает Strategy;
- не выбирает LONG/SHORT;
- не создаёт StrategySignal;
- не резервирует средства по своей воле;
- не отправляет ордер;
- не закрывает позиции.

## 2.4 Strategy-specific интерпретация

Один и тот же Dispatcher context разные Strategy могут трактовать
противоположно.

Историческая пригодность конкретной Strategy для монеты (`StrategyCoinFit`)
относится к Analyst/research, а не к Dispatcher rating.

## 2.5 Качество

Каждый context обязан быть причинным, versioned, quality/freshness-aware и
иметь provenance.

Missing/stale/partial не становятся neutral.

## 2.6 Dispatcher обязан добавлять прикладную структуру, а не скрытую Strategy policy

Dispatcher не должен быть простым byte-for-byte transport MAYAK и одновременно
не имеет права возвращаться к Strategy suitability.

Его canonical работа — causal strategy-agnostic normalization объективной
среды в устойчивый прикладной context, включая там, где доступны: global
direction, stress/severity, regime_id/regime age/transition, breadth,
synchronization, money pressure, positioning/OI, liquidation state, liquidity,
BTC/ETH anchors и quality/coverage/freshness.

Это описание среды, не решение ALLOW/BLOCK, не GOOD_MATCH конкретной Strategy
и не выбор LONG/SHORT.

## 2.7 CoinMarketContext / CoinMarketRating

Для каждого инструмента Dispatcher обязан иметь структурированный
CoinMarketContext, сохраняющий раздельный физический смысл price, money,
liquidity, positioning, liquidations, relative strength и quality.

CoinMarketRating допускается только как strategy-agnostic объективная
характеристика состояния инструмента. Он не может использовать PnL, success
rate наших Entry или suitability конкретной Strategy.

До отдельного owner-approved research/formula один scalar rating не
придумывается. Вектор объективных dimensions предпочтительнее ложной единой
оценки. Текущий implementation status хранится в CURRENT_PROJECT_MAP.

## 2.8 Per-symbol self-normalized CoinMarketContext — OWNER DECISION 2026-10-15

Цель этого capability — описывать объективное текущее состояние **одного
конкретного symbol**, а не ранжировать монеты между собой и не выдавать
Strategy suitability.

Канонический инвариант нормализации:

~~~text
RAW FACT FOR SYMBOL
-> CAUSAL HISTORY OF THE SAME SYMBOL
-> SELF-NORMALIZED EVIDENCE
~~~

Если dimension переводится в percentile/z-score/relative stress band, baseline
строится только по собственной причинной истории того же `symbol`. Нельзя
нормализовать APT через BTC, LTC через ARB либо использовать одинаковый
абсолютный USD threshold для разных инструментов. Cross-symbol/BTC/ETH relative
strength может сохраняться отдельной objective dimension, но не является
self-baseline монеты.

CoinMarketContext сохраняет физические dimensions раздельно. Первая
implementation/research stage обязана поддержать, где exact source доступен:

- price return/amplitude минимум `1m/5m/15m/30m/60m`;
- LONG/SHORT liquidation notional/count раздельно минимум `1m/5m/15m`;
- liquidation intensity относительно собственного OI и derivatives turnover;
- liquidation velocity и acceleration по каждой стороне;
- OI change / clearance;
- causal price response на forced liquidation flow;
- spot/derivatives executed flow;
- liquidity/depth/spread evidence, если источник доступен;
- mark/index/funding derivative state;
- multi-venue confirmation, если exact approved feeds доступны;
- freshness/coverage/quality/provenance для каждой используемой dimension.

Знак/название liquidation side обязаны следовать exact source semantics.
До доказанного parser/source mapping нельзя переименовывать exchange `Buy/Sell`
в `long_liquidation/short_liquidation` по догадке.

Self-normalized evidence обязано хранить одновременно raw value и описание
baseline, достаточное для replay:

~~~text
symbol
dimension_id
raw_value
normalized_value / percentile [если рассчитано]
baseline_spec_id
baseline_window
sample_count
observed_at
quality
provenance
version/fingerprint
~~~

Точные baseline windows, percentile boundaries, weights и state thresholds не
становятся global defaults. `1d/7d/30d/90d`, `q90/q95/q97.5/q99` и подобные
наборы разрешены только как research grid до отдельного
`RESEARCH RESULT -> OWNER DECISION -> CANON`.

До такого решения Dispatcher публикует вектор objective dimensions /
`CoinSelfBaselineEvidence`; единый `CoinMarketRating` не вычисляется.
Наблюдательный deployment этого capability обязан сохранять
`trading_effect=NONE`.

Strategy может использовать этот context только через exact versioned
`Strategy Context Policy` по TRADING_CONTOUR. Автоматический Entry block/allow,
Position action или Exit action не возникает из MAYAK/Dispatcher. Promotion:

~~~text
OBSERVATION / REPLAY
-> RESEARCH / OOS
-> OWNER DECISION
-> NEW STRATEGY VERSION / CONTEXT POLICY
-> TEST / SHADOW
-> LIVE EQUIVALENCE
-> MICRO_LIVE
-> LIVE
~~~

Missing/stale/partial source не становится `0`, `NORMAL` или хорошим состоянием.
Если exact liquidation history отсутствует, status = `NO_DATA`; proxy может
существовать только как отдельно названный/versioned research object.

# 3. MONITORING — наблюдение и UI

## 3.1 Два разных смысла мониторинга

Нельзя смешивать:
1. сбор/наблюдение рыночных данных по широкому universe;
2. Strategy-specific мониторинг условий торговли.

## 3.2 Market/coin monitoring

Технический market monitor может наблюдать больше монет, чем торгует конкретная
Strategy.

Наличие symbol в monitor:
- не разрешает торговлю;
- не включает Strategy;
- не создаёт allocation;
- не является Entry condition.

## 3.3 Strategy Monitor

Strategy Monitor отображает состояние как минимум в координате:

```text
Strategy version × symbol × direction
```

Один symbol может иметь несколько строк разных Strategy с разными Entry и
состоянием.

Trading universe конкретной Strategy определяется только её StrategyCard.

## 3.4 UI/read-model

UI/read-model:
- показывает факты;
- позволяет владельцу управлять только разрешёнными control-сущностями;
- не содержит скрытую торговую policy;
- не пересчитывает Entry независимо от канонического runtime;
- неизвестное показывает как неизвестное;
- в operational monetary surfaces показывает **один итог после комиссий**;
  gross PnL и отдельные fee components остаются audit/internal evidence, но не
  дублируются в operator-facing money result;
- положительный monetary result = green, отрицательный = red, zero = neutral;
  MAE как adverse metric также отображается red, а не warning-orange.

Deployment contract presentation/read-model layer:
- presentation HTML/CSS и read-only Dashboard projections/aggregations могут
  обновляться независимо от trading runtime;
- такой deploy не требует disarm, Strategy deactivation или restart Entry/Exit/
  private runtime/observer/lifecycle services;
- если меняется read-only Dashboard backend, допустим restart **только**
  `cripta-dashboard.service`;
- auth, control/mutation endpoints, Strategy/Entry/Exit/Execution semantics,
  gates/permissions/LIVE-arm и decision-affecting code не входят в этот scope;
- status.json сервиса является только текущим liveness snapshot и не является
  durable журналом ошибок;
- caught Universal Entry observer exception, прерывающий observer epoch /
  Strategy evaluation, обязан до retry зафиксировать durable operational fault,
  canonical token которого определён в CRIPTA_GLOSSARY_RU*.md;
- следующий успешный status refresh/restart не имеет права молча удалить или
  resolve такой fault; Dashboard обязан показывать unresolved fault красным
  в текущей ленте и в журнале истории до explicit operator/owner resolution;
  для reset текущей ленты действует узкое уточнение §7.6;
- OWNER DECISION 2026-10-15: каждый `UNIVERSAL_ENTRY_OBSERVER_RUNTIME_ERROR`,
  включая severity `ERROR`, показывать в существующей центральной панели
  Dashboard «События системы»; повторы одной exact signature агрегируются
  через occurrence_count, без требования отвечать на каждое сообщение;
- явное закрытие после устранения общей причины допускает групповую работу
  оператора, но не автоматическое снятие unresolved fault при успешном epoch;
  каждый закрытый exact fault сохраняет reason/operator/time audit;
- для ошибок наблюдателя нужен отдельный durable delivery path
  `DASHBOARD_INBOX` в той же центральной панели, без обязательного клика
  оператора на каждое повторение; `OWNER_WEBHOOK` остаётся отдельным каналом,
  его условия доставки и получатели не меняются;
- запись в журнал, выдача через API и отображение в браузере — разные
  состояния. `DELIVERED` для `DASHBOARD_INBOX` допустимо только после
  подтверждения браузером фактического отображения уведомления, не от одного
  read-model/API fetch; отсутствие такого подтверждения сохраняет pending
  и требует retry/escalation. Успешный показ не закрывает underlying fault;
- повтор одного exact fault обновляет счётчик/последнее время и не порождает
  поток идентичных карточек; подтверждение показа не означает, что оператор
  устранил причину или согласился на resolution;
- migration/worker/read-model/client должны быть введены одним тестируемым
  release change; до этого `DASHBOARD_INBOX` не считается implemented,
  а показ старого banner не считается доказательством durable delivery;
- OWNER DECISION 2026-10-15: совместимый Observer/runtime и отдельно
  идентифицированный Dashboard bundle выпускаются согласованно из одного
  проверенного Git commit; до DB/schema cutover проверяются exact UI bytes,
  затем переключаются runtime и Dashboard identities до старта managed services.
  Частичная смена одного слоя без другого не считается успешным release;
  rollback после миграций требует отдельной проверки и не подразумевается
  автоматически при неудаче installer;
- exact Dashboard presentation/read-model bytes имеют отдельную
  `DASHBOARD_UI_COMMIT` identity.

## 3.5 Lifecycle Supervisor

Lifecycle Supervisor — технический сквозной контролёр lifecycle. Он не является
торговым слоем и не владеет trading policy.

Единственная каноническая lifecycle-chain находится в
docs/CRIPTA_ARCHITECTURE_RULES_RU_*.md §9.1. Этот документ её не дублирует.

Supervisor обязан видеть exact lineage/IDs и выявлять нарушение обязательных
handoff/invariants, включая:
- CAPITAL_RESERVATION_STUCK;
- EXCHANGE_POSITION_OWNERSHIP_INVARIANT_BROKEN;
- EXCHANGE_POSITION_MODE_MISMATCH;
- POSITION_WITHOUT_EXIT_OWNER;
- POSITION_WITHOUT_CONFIRMED_INITIAL_PROTECTION;
- потерянный/неподтверждённый required handoff/reconciliation.

Owner decision 2026-10-11 — exchange protection и Exit Engine ownership являются
**разными независимыми состояниями**, не заменяют друг друга:
- фактическая позиция, принятые биржей TP и Hard Stop подтверждаются
  read-only Exchange/account evidence для exact account + symbol + positionIdx;
  отсутствие свежего account evidence = UNKNOWN, не «защищена»;
- Exit Engine claim, last_seen heartbeat, active consumer и exact ExitPlan
  подтверждаются собственными operational evidence, независимо от TP/SL;
- потеря подтверждённого сопровождения открытой StrategyPosition остаётся
  CRITICAL / POSITION_WITHOUT_EXIT_OWNER и блокирует **новые** Entry по
  operational-safety contract даже при биржевом TP/SL;
- биржевой TP/SL не даёт права считать Exit Engine работоспособным, а healthy
  heartbeat не доказывает наличия актуального TP/SL на бирже;
- Dashboard обязан дать устойчивый красный приоритетный сигнал о потере
  сопровождения (без прокрутки консоли), exact position_id/symbol, причину,
  observed_at и recoverability; отдельное состояние биржевой защиты:
  VERIFIED / NOT_VERIFIED / UNKNOWN. UI refresh не очищает durable fault;
- repeat incidents группируются для восприятия, но все исходные
  события/отказы EntryDecision остаются доступными для аудита;
- восстановление требует доказанного active exact claim / heartbeat
  и штатного reconciliation. Нет обхода критического Entry gate,
  тихого auto-resolve, auto-close или изменения Strategy TP/Hard Stop.

Owner decision 2026-10-12 — временная credential model для independent
Supervisor Exchange verification:
- до отдельного security release разрешено использовать существующий
  approved Bybit account credential для **read-only REST calls** Supervisor;
  это не передаёт Supervisor владение торговыми мутациями;
- Supervisor code path не импортирует торговые mutation functions и не
  вызывает create/amend/cancel/close endpoints; credential доступ ограничен
  точным service principal и systemd credential delivery;
- independent account evidence обязательно свежие position/TP/SL и exact
  account/symbol/positionIdx; PostgreSQL и WS projection не могут выступать
  единственным доказательством VERIFY;
- проверяются оба фактически действующих TP и SL относительно current
  approved protection state/ExitPlan, а не только начальных Entry prices:
  legitimate Exit changes не должны ошибочно выглядеть как breach;
- отсутствие, устаревание и ошибка чтения = UNKNOWN (not VERIFIED);
  неверная фактическая защита = NOT_VERIFIED с durable fault/evidence;
- **TECHNICAL_DEBT / SECURITY**: разделить Exchange credentials на
  trading-mutation и least-privilege read-only, затем удалить использование
  общего trading credential из Supervisor; не считать временную модель
  permanent approved least-privilege architecture;
- это решение не подтверждает implementation/deploy/runtime; для включения
  независимого контроля нужны тесты read-only isolation, точных цен/rounding,
  dynamic TP/SL, failed/stale reads, actor-path/systemd permissions и
  release verification. LIVE re-arm остаётся отдельной owner operation.

EXCHANGE_POSITION_OWNERSHIP_CONFLICT не является critical lifecycle fault:
это штатный fail-closed EntryDecision outcome до real request.

Точные определения tokens принадлежат docs/CRIPTA_GLOSSARY_RU*.md.

Lifecycle Supervisor не имеет права лечить faults торговой догадкой.
Automatic protection reassert/reduce-only close допустим только если exact
Strategy version заранее содержит соответствующую owner-approved emergency/
protection-failure policy.

Critical fault обязан доходить до владельца через durable alert delivery:
событие/очередь, retry, acknowledgement либо explicit escalation state.
Отображение только в UI не считается доставкой. Потеря critical alert delivery
сама фиксируется как operational fault.

Lifecycle Supervisor:
- не создаёт StrategySignal;
- не создаёт EntryDecision/ExitDecision;
- не меняет stop/TP/trailing;
- не закрывает позицию по собственной оценке;
- не выбирает Strategy.

## 3.6 Position Supervisor

Position Supervisor наблюдает конкретную фактически открытую StrategyPosition.

Он может сохранять:
- current price;
- MFE/MAE;
- protection;
- current H9/H3/other Strategy geometry snapshots;
- смещения;
- current MAYAK/Dispatcher context.

Position Supervisor не получает право самостоятельно изменить Exit policy.

Он отвечает на вопрос «что фактически происходит с этой позицией сейчас?»,
тогда как Lifecycle Supervisor отвечает «правильно ли эта сущность проходит
обязательный сквозной lifecycle?».

# 4. ANALYTICS / RESEARCH — доказательный контур

## 4.1 Назначение

Analyst/research объясняет, что произошло, и создаёт доказательный материал.

Он не торгует и не меняет Strategy автоматически.

## 4.2 Единица анализа

```text
StrategyActivation / exact Strategy version
-> EntryPlan + ExitPlan fingerprints
-> causal market refs
-> signal_id (одна Strategy)
-> strategy_attempt_id
-> EntryDecision
-> optional EntryExecutionRequest/order/fill
-> optional StrategyPosition
-> optional ExitDecision
-> optional ExitExecutionRequest/close/protection fill
-> actual economics
```

Две Strategy в один момент имеют два независимых `signal_id`.

## 4.3 Причинность

При анализе состояния в T используются только данные, доступные к T.
Будущие данные используются только как outcome.

Связь по `symbol + ближайшее время` не заменяет exact IDs/source refs, если
точная связь должна существовать.

## 4.4 Observed vs Consumed

Различать:
- `OBSERVED_CONTEXT` — существовавший причинный контекст;
- `CONSUMED_CONTEXT` — контекст, реально использованный EntryPlan/ExitPlan.

## 4.5 Исследование никогда не канон

Любое исследование — старое, новое, OOS, holdout, replay, pilot, full-universe
или завершённое сегодня — остаётся доказательным материалом до отдельного
решения владельца.

Новое исследование не обязано наследовать постановку предыдущего исследования.

Если владелец ставит новый вопрос, исполнитель строит методику от:
1. текущего активного канона;
2. канонического словаря;
3. текущих доступных данных;
4. буквального нового вопроса.

Запрещено рассуждать:
> раньше Entry V1 делал так, поэтому и сейчас начнём с этого

если владелец явно не попросил сравнить с Entry V1.

## 4.6 Переиспользование старых данных

Большой накопленный dataset можно быстро переиспользовать, если доказано, что
его физические поля совместимы с новым вопросом.

Переиспользование данных не означает наследование старых thresholds, старой
Strategy, старого Entry, старых названий или старых выводов.

## 4.7 Новое исследование

До массового расчёта требуется:
- однозначно определить термины;
- зафиксировать объект/границы/единицы;
- проверить причинность;
- выполнить малый сквозной тест;
- проверить физически правдоподобный пример;
- только затем считать полную базу.

Если пользовательская формулировка содержит термин вне словаря — сначала
уточнение, а не догадка.

## 4.8 Геометрические исследования

Запрещён неоднозначный показатель вроде `h3_edge`.

Нужно явно указывать физический объект, например:
- lower_boundary_inner_edge;
- upper_boundary_inner_edge;
- entry_relative_near_edge;
- entry_relative_opposite_edge;
- working_range_width;
- exact depth/timeframe.

При повторных H9-touch research различает raw attempt/touch, exact candidate_id и причинный H9 episode; повторные касания одной устойчивой геометрии не выдаются автоматически за независимые рыночные возможности. Для текущего H3 research сохраняется H3/H9 timeline, directional distance от фиксированного H9 Entry до противоположной combined inner H3 boundary, переходы исследуемых порогов, возврат/невозврат к H9 Entry и последующие MFE/MAE/outcomes. H3<1%/H3>=1% — research classes, не канонический threshold.

## 4.9 Counterfactual / псевдосделки

Если Entry condition выполнился, но real Entry не состоялся по одной из явно
разрешённых admission-причин, Analyst может вести отдельную counterfactual
псевдосделку.

Разрешённые причины минимум:
- INSUFFICIENT_AVAILABLE_FUNDS;
- EXCHANGE_POSITION_OWNERSHIP_CONFLICT.

Counterfactual обязан сохранять exact Strategy/EntryPlan/ExitPlan lineage,
strategy_attempt_id, EntryDecision и counterfactual_block_reason.

Причины не смешиваются: capital shortage и slot conflict остаются разными
аналитическими классами.

Counterfactual:
- не резервирует капитал;
- не получает physical slot claim;
- не создаёт ExecutionRequest;
- не имеет Exchange mutation rights.

STALE_OR_UNKNOWN_REQUIRED_STATE и operational faults автоматически не
превращаются в полноценную псевдосделку, если causal replay нельзя доказать.

Counterfactual outcome всегда отделяется от фактического PnL.

## 4.10 Экономика

Торговые отчёты пользователю формулировать по-русски и различать:
- до комиссий;
- комиссии;
- после комиссий;
- funding;
- slippage;
- фактический PnL;
- counterfactual.

## 4.11 Из исследования в live

```text
ДОКАЗАТЕЛЬСТВА
-> РЕШЕНИЕ ВЛАДЕЛЬЦА
-> НОВАЯ STRATEGY / ВЕРСИЯ ДОКУМЕНТА
-> TEST/SHADOW
-> LIVE EQUIVALENCE
-> MICRO_LIVE
-> LIVE
```

Точные обязательные условия real arm определены в
docs/TRADING_CONTOUR_RU*.md §4.7. Ни liveness сервиса, ни DEPLOY, ни зелёные
unit tests сами по себе не дают LIVE rights.

## 4.12 Observation Replay Contour

OWNER DECISION 2026-10-03: modern exact replay для наблюдательного контура
означает полный causal strategy-agnostic pipeline:

~~~text
historical market events
-> MAYAK
-> quality / continuity
-> Dispatcher V2
-> MarketObservationAlert stage
~~~

Обязательные свойства:
- historical event ordering причинный. Для одного exact physical stream
  `(market_source_id, transport_epoch_id, product/topic/symbol)` provider
  `event_time` и применимая native sequence/identity не движутся назад;
  реальная same-stream regression остаётся fail-closed. Независимые streams
  не обязаны образовывать глобальный total order по provider `event_time`:
  exact timestamps сохраняются, а deterministic cross-stream merge replay
  следует durable receiver order (`received_at` / `accepted_at`) с
  source cursor/identity как stable tie-break. `MarketPublication.as_of_second`
  и replay snapshot time глобально монотонны. Cross-stream provider-time
  interleaving само по себе не является GAP/UNKNOWN и не разрешает
  придумывать latency/holdback window;
- MAYAK replay использует тот же `LiveMayakEngine`, а не копию feature formulas;
- Dispatcher replay использует те же production `dispatcher_v2` builders,
  config fingerprints, freshness/coverage/data-quality semantics;
- missing/stale/partial сохраняются как quality states и не становятся neutral;
- provenance сохраняет source lineage и `trading_command=false`;
- replay output не содержит Strategy suitability, CoinMarketRating formula,
  StrategySignal, Entry/Exit/Execution command;
- trading/account capacity не обязана входить в market replay и может
  добавляться только отдельным causal technical input;
- alert stage присутствует всегда.

До отдельной owner-approved alert generation policy alert stage имеет exact
статус `NO_POLICY`. В таком состоянии replay не генерирует
`REGIME_CHANGE`, `MARKET_WIDE_STRESS`, `SYNCHRONIZATION_SPIKE`,
`LIQUIDATION_CASCADE`, `DATA_QUALITY_DEGRADATION` или `SOURCE_OUTAGE` по
неутверждённым thresholds. Он может причинно воспроизвести явно существующий
MarketObservationAlert fact с его exact class/payload/provenance.

Observation Replay Contour заканчивается до Strategy и не является
LIVE EQUIVALENCE торгового контура сам по себе.

**OWNER DECISION 2026-11-15 / Issue #470 — R11 causal ordering, variant A.**
Эта stream-scoped трактовка supersedes прежнее возможное чтение
`event/snapshot time не движется назад` как единой глобальной provider-time
шкалы для независимых SPOT/LINEAR/topic/symbol streams. Она сохраняет тот же
`LiveMayakEngine`, exact provider timestamps, source frame/sequence/execId,
durable receiver order и fail-closed same-stream regression. Новый глобальный
event-time reorder/holdback buffer либо иной искусственный latency threshold
требует отдельного owner decision после измеренного latency contract и не
может вводиться как скрытый implementation detail.

# 5. Общая граница наблюдательного контура

MAYAK, Dispatcher, Monitoring, Lifecycle Supervisor, Position Supervisor и
Analyst могут расширять видимость системы, но не становятся владельцами торговой policy.

Наблюдение, классификация, рейтинг, корреляция и статистическая полезность сами
по себе не создают право открыть, закрыть или изменить позицию.


# 6. Operator-visible critical state delivery

OWNER DECISION 2026-10-07: Dashboard sound delivery must distinguish routine
execution noise from operator-relevant safety transitions.

When Dashboard sound is enabled, exactly one alarm event is queued for a single
poll cycle if either condition becomes newly true:

- global mainnet new-Entry gate transitions `OPEN -> OFF`;
- a previously unseen open `CRITICAL` row appears in
  `runtime.lifecycle_faults`.

The alarm applies regardless of the currently selected trading subpage. Seen
critical fault IDs and the previous gate state are kept in browser-local state
only to suppress repeated sound for the same unchanged incident; PostgreSQL
remains the durable fault/state authority.

Routine PostOnly Entry order acknowledgement, waiting for fill, ordinary
zero-fill cancellation and other Bybit Entry-attempt noise belong to the
dedicated Bybit log/read-model and must not masquerade as an opened trade or a
critical audible alarm.

Browser audio policy still applies: if audio playback has not yet been unlocked
by a user gesture, the existing Dashboard sound queue holds the alarm until
playback becomes available.

# 7. Market-source vs trading-account identity — OWNER DECISION 2026-10-16

ARCH §49 owns Venue / MarketSource / TradingAccount identity. MAYAK, Dispatcher
and Analytics must preserve this separation.

## 7.1 Public market observation grain

Public/objective market facts are keyed causally by:

~~~text
market_source_id
instrument_id
observed/event time
source-specific event identity where applicable
~~~

venue_id is preserved directly or through immutable MarketSource lineage.
trading_account_id is not part of the public market-data grain.

Therefore N subaccounts on one Venue do not create N copies of price, public
trades, OI, funding, liquidations, public order book or CoinMarketContext when
the underlying MarketSource is the same.

## 7.2 Private account observation grain

Account/trading-capacity observations are a separate contour keyed by exact
trading_account_id and AccountConnector provenance. Wallet, free balance,
margin, private positions/orders, account mode and account health must not be
published as if they were market facts.

Dispatcher may consume both:
- strategy-agnostic market context from MarketSource;
- separate TradingAccount capacity/admission evidence.

These inputs remain distinct in provenance and retention. Trading-account
capacity is not duplicated into long-horizon market replay merely to accompany
each market minute.

## 7.3 Multi-venue and DEX observation

Different Venues keep distinct MarketSource facts even when their prices track
closely. CrossVenueMarketContext, venue spread, lead/lag, divergence, basis or
other cross-venue aggregates are derived contexts and must preserve contributor
IDs/freshness/quality.

For DEX/on-chain observation the market source may identify chain/network,
protocol/pool and block/event provenance instead of a centralized Exchange
feed. The same separation remains: public pool/chain state is market evidence;
the CRIPTA wallet used to transact is TradingAccount/private execution identity.



## 7.4 Compact analytical history

The compact analytical representation from ARCH §48 uses
MarketSource + InstrumentIdentity + time as its market grain. Strategy/account
labels are joined only when the research question requires actual
decision/execution/economics lineage; they must not cause physical duplication
of identical public market rows.

This section grants no trading command or Strategy policy.

## 7.5 Единственный общий producer закрытых свечей (ARCH §48.4)

Канонический MarketSource-адаптер наблюдательного контура загружает, проверяет и
материализует точные подтверждённые OHLCV 5m/15m и иные разрешённые интервалы
в единственном `analytics.closed_candles`, независимо от StrategyActivation.
Для startup/restart он **сначала** проверяет уже доступную историю в
production PostgreSQL по manifest exact потребителя, затем дозагружает только
недостающие closed candles из exact approved MarketSource через bounded Bybit
Public REST, без принудительного ожидания формирования полного live-окна. Ключ `MarketSource +
InstrumentIdentity + timeframe + UTC close`. MAYAK/Dispatcher не создают
отдельных физических копий тех же свечей; `analytics.market_minutes` остаётся
самостоятельным **производным** compact-minute dataset и не выдаётся за OHLC.
Наблюдательный контур отвечает за source/freshness/coverage/provenance.
Strategy/Entry/Exit отвечают только за свои вычисленные state/checkpoints.
Не создавать новый live cursor из исторических OHLC: trade continuity
проверяется отдельно по ARCH §48.4.


### 7.5.1 Ожидаемая подготовка Observer — OWNER DECISION 2026-11-04

Ожидаемая догрузка подтверждённой истории при холодном запуске является
`OBSERVER_PREPARING`, а не `UNIVERSAL_ENTRY_OBSERVER_RUNTIME_ERROR`.
Проекция: `state=PREPARING`, `observer_ready=false`, «Подготовка данных ·
ожидайте / NOT READY», конкретные symbol/timeframe/expected/actual и deadline.
Штатный этап не создаёт ERROR incident и не требует закрытия аварии владельцем.
Это узкий типизированный preparation outcome, не blanket suppression exceptions.

Все символы, которые действительно участвуют в **одном exact атомарном
Strategy/EntryPlan/consumer scope**, должны иметь проверенный общий причинный
конец 5m/15m истории перед fresh WS attestation; независимые
Strategy/account/instrument consumers не блокируются чужим недостающим symbol.
Пересечение границы свечи требует
дозагрузки хвоста и новой проверки, а не допуска по устаревшему окну. Source,
UTC, closed-only, count/gap/immutability и signed proof lifetime не ослабляются.
Historical candles не создают native trade cursor. Ожидание ограничено finite
attempt/deadline budget; исчерпание отображается как `BLOCKED` с причиной,
без бесконечного «подождите». Integrity/identity/ambiguous mutation и иные
неожиданные runtime exceptions остаются настоящими durable faults.

Этот cold preparation path не заменяет open-position recovery: подтверждённые
позиции сохраняют exact ownership/protection/Exit, а Entry NOT READY не
отключает их сопровождение. PREPARING/BLOCKED никогда не создаёт OWNER ARM,
не открывает gate и не считается техническим READY. Исторические faults не
удаляются и не закрываются автоматически вследствие этой классификации.

## 7.6 Incident visibility отдельно от допуска Entry — OWNER DECISION 2026-11-04

Owner допуска — TC §4.13; architecture capability matrix — ARCH §55.
Monitoring/Lifecycle/notification owners обязаны сохранять, доставлять и
показывать проблемы независимо от того, блокируют ли они текущий вход.
Неотправленный historical OWNER_WEBHOOK, unread notification, OPEN severity
label, historical report/close-attribution defect либо отсутствие ACK не
являются самостоятельным запретом новых Entry.

Read-model раздельно показывает current execution readiness и журнал ремонта.
У каждого incident есть scoped Entry-impact classification, текущий evidence
и связь с конкретным обязательным condition либо доказанный NON_BLOCKING
статус. Consumer не вправе выводить global block из общего fault/delivery count.
Отсутствующий mandatory proof означает scoped NOT READY, не optimistic PASS.

Actual current protection/Exit/exposure/identity/uncertain-mutation fault
по-прежнему блокирует затронутый Entry scope и запускает соответствующий repair;
existing position/Exit не прекращается из-за запрета новых входов. Нельзя
отмечать прочтение/доставку либо resolution без реального события только для
снятия gate. Новый classifier не переписывает исторические записи.

Dashboard обязан показывать точный текущий blocker отдельно от прошлых ошибок,
affected account/symbol/dependency и условие восстановления. Readiness progress
имеет одного presentation owner; timer и poll не перебивают друг друга.
Исторический RED может оставаться RED в журнале, но не должен выдаваться за
доказательство текущего global execution block.

**OWNER DECISION 2026-11-07 — очистка активной ленты старых уведомлений
после архитектурного перехода (Issue #470).** По прямому распоряжению владельца
операторский *текущий* список ошибок и его звуковые сигналы начинаются с
`2026-11-07T19:18:25Z` (UTC). Старые Observer runtime faults, historical
lifecycle critical, старые release incidents и старые неподтверждённые
delivery rows не должны появляться как **новое** событие, даже если у них
сохраняется старый `OPEN`/pending/escalation. Точный повтор той же fault
signature **после** порога считается новым проявлением и снова требует
операторского внимания. Отсутствие фактического browser display/ACK нельзя
выдавать за доставку.

Это **сброс представления, а не DELETE/AUTO-ACK/AUTO-RESOLVE**: оригинальные
`runtime.lifecycle_faults`, `runtime.lifecycle_fault_deliveries`,
owner escalation, идентификаторы, причины, счётчики и события остаются в
долговечном журнале и доступны в отдельном режиме истории/аудита, где
незакрытые faults сохраняют собственный красный статус. Исторический OPEN
не становится RESOLVED от наступления порога. Текущие независимо доказанные
риски position/protection/Exit/exposure/identity/ambiguous mutation и
основные safety/readiness banners отображаются **вне** фильтра уведомлений
даже при старом fault ID: фильтрация уведомлений не обходит финансовый gate
и не объявляет старую P90 позицию EXIT_READY. Любая ошибка после порога
не может быть автоматически скрыта из-за происхождения в старой epoch.

**Startup классификация:** ожидаемое ограниченное ожидание первых публичных
native cursors при восстановлении старой OPEN позиции — отдельное
`PREPARING/BLOCKED` affected-source состояние, если доказан source-only
fallback с mainnet OFF и отсутствием реальных Entry permissions.
Оно не должно превращаться в новое общее `UNIVERSAL_ENTRY_OBSERVER_RUNTIME_ERROR`
исключительно из-за истечения допустимого ожидания для *старой* позиции.
Ошибки настоящей source integrity, смены epoch, неизвестной экспозиции,
несовпадения прав/аккаунтов, отсутствия безопасного fallback либо иные
неожиданные exceptions сохраняют старый fail-closed и durable ERROR.
Это правило **не** восстанавливает пробел ~34 часа, MFE или Universal Exit,
не меняет ожидание 10 секунд, не создаёт trade permission. Implementation
и проверка фактического поведения обязательны отдельно; изменение
документа не очищает UI и не запускает сервисы.

Статус: CANON target; implementation/cutover обязательны по DEV §54.

Уточнение OWNER DECISION 2026-11-04 (TC §4.13.5): закрытые сделки влияют
на новые Entry исключительно через фактические HARD_STOP события применимого
SECOND48 exact StrategyVersion. Другие причины закрытия, UNKNOWN и неполная
атрибуция/история/доставка не являются admission blockers. Для них не требуется
отдельный proof отсутствия влияния. Текущие exposure/команды/ресурсы проверяются
независимо; исторические ошибки остаются видимыми без подделки фактов.

## 7.7 Временная недоступность PUBLIC_TRADE audit — 2026-11-04
SSL/network timeout после двух bounded REST попыток не доказывает потерю native
событий. Он переводит Observer в RECONNECTING/ready=false через ту же bounded
transport recovery policy, что WebSocket disconnect. Новая epoch допускает Entry
только после штатного причинного восстановления. Три transport failures за 60s
создают durable ERROR; malformed/negative/unknown continuity proofs не считаются
сетевым ожиданием. Исторический fault не стирается последующим RUNNING.

## 7.8 Observer работает, Entry отказан — 2026-11-05
OPERATIONAL_SAFETY_BLOCKED для одного account Entry — результат допуска, а не
UNIVERSAL_ENTRY_OBSERVER_RUNTIME_ERROR. Сохранять точный reason/scope без потери
market checkpoint и без остановки независимого Exit. Реальные source/identity
нарушения сохраняют durable ERROR и existing runtime guard.
Trade audio выдаётся только по подтверждённому актуальному событию позиции;
operational gate/CRITICAL предупреждение должно быть явно отдельным типом и не
использовать тот же тройной звук. История не генерирует повторную тревогу при
первой загрузке/восстановлении вкладки. Цвет журнала не означает OPEN gate.

## 7.9 Gateway preparation recovery — OWNER DECISION 2026-11-05

Near-boundary REST OHLCV is provisional until the approved adapter completes
its bounded closed-tail confirmation. Expected finality lag is PREPARING, not
an incident. A real immutable conflict is persisted once, then BLOCKED with its
exact market identity/root reason; it is not retried into a generic deadline.
Only a newer active authenticated readiness request for the same installed
release/scope may reset a terminal preparation budget. GET/status polling,
old requests and passage of time alone cannot do so. This is in-process cold
preparation, not expansion of the START-only Service Broker to RESTART.
Existing positions/uncertain mutations retain separate strict recovery owners.

## 7.10 PostgreSQL-first MarketSource/Observer contract — OWNER DECISION 2026-11-07

**Роль:** Observer — техническая обслуживающая система: approved Bybit
Public WebSocket (native `publicTrade`, kline), approved Bybit Public REST,
проверка MarketSource/InstrumentIdentity, сбор и атомарное сохранение фактов
в CRIPTA PostgreSQL, покрытие/свежесть/повторное подключение, read model
исправности и доставка exact facts потребителям. Observer **не** является
Strategy, Entry/Exit Decision, execution-admission owner, финансовым gate writer
или самостоятельным issuer общего торгового запрета. Разделение owners —
ARCH §60, допуск — TC §4.13/§4.18.

### 7.10.1 Обязательная доступность данных и bounded repair

На каждый участвующий EntryPlan, ExitPlan, MFE либо market/research consumer
существует конкретный `required-data manifest`: physical writer/reader,
canonical PostgreSQL table/effective immutable view, MarketSource/Instrument,
symbol/timeframe/event type, точный lookback и ATR seed, UTC boundary,
min/max evidence time, source contract, count/coverage/gaps/duplicates,
freshness TTL, checkpoint identity, durable retention, repair owner и deadline.
Manifest — **проверяемый контракт, не новый глобальный фильтр**; точные
числа определяются действующими планами и существующим TC, не Observer.
Слепое ожидание заполнения live окна при уже сохранённой истории запрещено.

Порядок подготовки:
1. прочитать PostgreSQL и вычислить exact needed slice/coverage;
2. если он complete и current — передать его потребителю без ненужного REST;
3. если есть gap — bounded approved Bybit REST fetch **только gap/tail**,
   closed-only и immutable-identity check, затем один canonical physical write
   с provenance и independent readback;
4. если authentic provider не может дать нужные native `seq/execId` —
   сохранить точный gap/repair evidence, не фабриковать факты и не выдавать
   потерянную причинность за восстановленную;
5. публиковать отдельные состояния `READY`, `PREPARING`,
   `RECONNECTING`, `BLOCKED`, `ERROR` **по dependency/affected scope**:
   expected preparation не durable runtime fault; source corruption —
   явный typed incident. Новое реальное Entry не допускается без
   необходимых ему mandatory facts, но unrelated consumers продолжаются.

Исторические недостающие факты, доступные достоверно, восстанавливаются
для анализа даже после истечения торгового сигнала; `EntryAttempt`/audit
хранят original event time, source and replay provenance. Observer не выдаёт
задним числом биржевые ордера, не меняет immutable Strategy/EntryPlan/ExitPlan.

### 7.10.2 Exact native tape и PostgreSQL checkpoint

Закрытые свечи `analytics.closed_candles`, `analytics.market_minutes`,
снимки MAYAK/Dispatcher и агрегаты **не** являются эквивалентом
отдельных `publicTrade` `seq/execId`. Для активных exact native
Entry/Exit/MFE consumers MarketSource producer обязан обеспечивать
**ограниченный обязательствами потребителей durable publicTrade journal**
в production PostgreSQL с exact source identity, UTC event_time, price,
qty, side, native sequence and execId, source/provenance, ingest time,
dedup/ordering/QC и durable cursor. Физическая схема/индексы/retention и
атомарная `journal-before-processing-checkpoint` фиксация вводятся
проверенной migration. Не принимать лишь память WebSocket buffer за
restart storage. Append-only native audit, pin открытых позиций и causal
Exit не подпадают под простое 24h удаление рекомпьютируемых полных JSON
контекстов. Но это **не** разрешение бесконтрольного raw market lake:
горизонт и ёмкость обоснованы конкретными active consumers и
оставшимися обязательствами.

На disconnect/restart separate evidence фиксирует previous epoch,
gap start/end, last `seq/execId` и все same-seq IDs, actual Bybit WS
session/ACK и новый verified cursor. Исторический gap audit не уничтожается
обнулением счётчиков; lifetime gaps не должны автоматически превращать
каждую независимую доказанно новую session в неисправную.
Если точная ретроспективная native последовательность недоступна через
текущий recent-trade API, проверять другие approved authentic archives
и не называть одно API доказательством «данные потеряны».
Ни `closed_candles`, ни агрегаты не синтезируют native `seq`.

**Owner clarification 2026-11-07 к §7.10.2 (Issue #470).** Observer публикует отдельно PRICE_HISTORY_VERIFIED (аутентичная price-time/trade-ID история и полное покрытие exact необходимого интервала), NATIVE_IDENTITY_VERIFIED (проверенные seq/execId для нужных causal points), NATIVE_CONTINUITY_VERIFIED (только если полный native replay требуется конкретному consumer), EXIT_READY (только независимый Position/Exit owner). Ни один из этих статусов не следует автоматически из другого. Bounded Bybit recent-trade <=1000 — optional fast path, а не универсальное условие восстановления после долгого простоя. PostgreSQL-first, затем проверенные issuer/hash/interval/dedup/provenance внешние архивы и approved retrieval; архивные trdMatchID/time/price без seq достаточны только для доказанных price-history задач, не для выдуманного native seq. Исторический gap не разрушает новую подтверждённую WS epoch unrelated scopes; при OPEN недоказанный обязательный Exit/MFE факт остаётся BLOCKED только в affected scope, Exchange protection сохраняется.

### 7.10.3 Позиция прежде нового Entry; fault scope

Существующая позиция/ее protection — отдельный приоритетный consumer:
signed Bybit Private MAIN/SUB inventory и original
StrategyPosition/ExitPlan/MFE/Execution ownership восстанавливаются
соответствующими account/Position/Exit owners, **не** Observer.
Observer обеспечивает требуемые market facts для сопровождения, но
отказ нового Entry по account permission/capital/SECOND48 не прерывает
market ingest, checkpoint и Exit handoff.

Одна ошибка native восстановления OPEN-position не должна автоматически
убивать общий transport/MarketSource worker, если независимая доставка
текущих фактов и другие consumers доказанно исправны. Ошибка обязательного
shared physical source integrity локализуется по доказанной shared
dependency, а не маскируется обычным admission denial. Existing
account latch/unknown exposure/required protection остаются у своих
owners. Состояние `observer_ready=false` — health evidence, **не**
самостоятельный blanket financial veto; конкретный admission verdict
публикует общий scope-aware classifier (ARCH §55, TC §4.18).

### 7.10.4 Read-model, errors, acceptance

Dashboard/оператор видит per-symbol/source/consumer: actual SQL slice,
required vs actual UTC bounds/count/coverage, native last cursor/epoch/gap
и причина отсутствующего proof; per-account: актуальный signed snapshot,
open position/SL/TP, Exit ownership и отдельный account safety blocker.
Исторические incidents/notifications/audit не удаляются и не помечаются
RESOLVED без фактического события. Бесконечный общий 2s retry
после невосстановимого native anchor запрещён: конечная classified
repair работа со статусом `WAIT_FOR_EVIDENCE`/BLOCKED и независимым
продолжением не затронутых consumers.

Обязательные tests: PG-first warmup PREV7D/SECOND48, gap REST ingest,
original immutable store, native journal+checkpoint atomicity and
same-seq, 21h gap with exact archive vs unavailable proof, signed
protected position first, Exit on Entry refusal, per-account/per-symbol
isolation, source disconnect, restart, release/provenance/TTL and UI
scoped read-model parity. Owner LIVE-arm/permissions не выдаются.

Статус: `OWNER_DECISION=YES`; `CANON=YES AFTER MERGE`;
`IMPLEMENTED=NO`; `DEPLOYED=NO`; `LIVE_CHANGE=NO`.

### 7.10.5 Один публичный сбор и одна согласованная витрина для всех consumers — OWNER DECISION 2026-11-10

ARCH §60.5 владеет архитектурой, TC §4.19 — торговой семантикой. Observer/MarketSource реализует **один physical acquisition owner** для публичных raw/normalized market facts всех утверждённых потребителей, а не отдельный WebSocket для Entry, другой для Exit и третий для отдельной Strategy.

**Пятисимвольная стадия (owner correction 2026-11-10, Issue #470):** новый capture/publication сейчас только по `APTUSDT / ARBUSDT / DOTUSDT / INJUSDT / LTCUSDT`. Подписки, REST polling и PostgreSQL ingest для иных symbols не включать автоматически ради общей архитектуры или исторического MAYAK universe. На этом этапе не объявлять full consumer parity: существовавшие 20-symbol MAYAK market-monitoring feed и его consumers сохраняют старую capability до документированного безопасного решения о её новом owner/сокращении. Это не разрешает удалять публичный сбор или полные доказательства открытых позиций. Конечный принцип единого producer остаётся целью, но частичный пять-symbol source не равен завершённой миграции R11/R14.

1. **Collect:** независимо от числа/типа consumers один общий MarketSource capture service собирает необходимые approved topics Bybit Public WS (native `publicTrade` с каждым `seq/execId`; confirmed closed kline; остальные event/ticker/book/OI/liquidation data только по consumer manifest). Разные необходимые биржевые подключения spot/linear являются внутренними transport instances того же owner; producer отдельного вида факта может иметь module/adapter, но не конкурентный самостоятельный owner/write path. Получение событий идёт непрерывно по факту прихода, не один REST GET раз в секунду.
2. **Journal:** исходные native rows сохраняются вместе с source session/watermark и idempotent checkpoint в production PostgreSQL прежде доставки; `analytics.closed_candles` остаётся единственным хранилищем подтверждённых OHLCV; производные features сохраняют свои typed tables/source refs. Допускаются отдельные таблицы для разных grains; не допускается два самостоятельных writer для того же market fact либо вторая копия raw candles в каждой Strategy.
3. **Publish:** общая `MarketPublication`/единый SQL read-model строится как версионированный согласованный срез *ссылок на immutable facts*, `market_source_id`, `instrument_id`, `publication_id`, UTC as-of, per-stream event watermarks, closed candle boundaries, field-level TTL/quality/coverage/gaps/lineage. Один PostgreSQL transaction-visible publication boundary; процесс не выдаёт полупустую/частично устаревшую комбинацию как полную. Ориентир обновления публичной витрины ~1 секунда плюс event-driven committed changes; original trades **не прореживаются** с частотой 1 Гц.
4. **Consume:** каждому market consumer выдаётся один `publication_id` и exact required-data manifest; по нему он читает нужные поля, архивные окна и event intervals из canonical PG. Entry/Exit/Execution Strategy validity/MAYAK/Dispatcher/Position Supervisor и другие approved consumers не ведут собственную другую торговую ленту цен/свечей/тиков. Reader не делает public Bybit REST recovery: при gap выставляет typed request своему MarketSource owner.
5. **Repair/latency:** producer один отвечает за bounded provider REST/archive gap repair, authentic provenance и quality. Отдельно измерять event→WS→PG→publication→consumer lag, p50/p95/p99, фактическую частоту источника, очередь, size, TTL и задержки подтверждения close. `LISTEN/NOTIFY` или сходный signal — только wakeup; replay/ACK основаны на committed rows. Перегрузка, disconnect, restart и source gaps имеют scoped typed outcomes, а не silent lag. Не ждать нового live семидневного окна, если история уже есть.
6. **Producer/consumer migration:** сначала фиксировать BEFORE/AFTER для старого Observer mirror, прямого REST L5-3 Exit Shadow, REST R1 validity/P90 price in Execution и собственных spot/linear потоков MAYAK/Position Supervisor. Переключение этих consumers только после full per-capability parity. In-memory mirror, не заменённый по exact OPEN-position Exit/restart доказательствам, удалять запрещено. Private Bybit account/position/protection authenticated readers — отдельный authority и не переходят во владение публичного producer.

Витрина содержит полный утверждённый **универсум нужных фактов**, но не обязана синхронно обновлять необязательные для конкретной Strategy поля и не должна становиться бесконечным raw lake. Потеря одного необязательного OI/Book не отказывает unrelated Entry/Exit. Список обязательных dataset и retention растёт только из проверенных потребностей и зарегистрированных manifest, без silent default.

Статус: `OWNER_DECISION=YES`; `CANON_AFTER_MERGE=YES`; `CAPTURE_CONSOLIDATED=NO`; `CONSUMER_CUTOVER_VERIFIED=NO`; `LIVE_CHANGE=NO`.


#### 7.10.5.1 R01 exact five-symbol required-public-feed contract — OWNER DECISION 2026-11-11 (#470)

Владелец разрешил вывести per-consumer TTL, обязательность и cadence из
проверенных текущих producers/readers и утвердить **операционную политику
качества источника**, не изменяя торговую Strategy/Exit/Execution policy.
Source-controlled machine-readable contract:
`operations/monitoring/required_public_feeds.json` (120 отдельных
consumer requirements, 5 symbols, 45 уникальных WS topic identities,
15 REST symbol/category/dataset inputs). Installed destination:
`/etc/cripta/market-source/required_public_feeds.json`; **наличие файла
в GitHub не означает его установку на сервере или активацию source union**.
Current native producer holds one advisory lock. Consumers remain unchanged
until separately accepted roadmap stages.

Точный approved source universe: `APTUSDT, ARBUSDT, DOTUSDT, INJUSDT,
LTCUSDT`; each instrument has separate `SPOT`/`LINEAR` identity.
`RequiredPublicFeed.freshness_seconds` означает **максимальный возраст
последнего опубликованного факта**, не обещание периодичности trade/liquidation
и не доказательство непрерывности original source epoch. При отсутствии
торговли новый event не синтезируется; freshness как таковая не заменяет
heartbeat/seq/coverage/gap audit. Required/optional действует **только
внутри указанного consumer**. Отсутствие optional liquidation/OI/book
не является глобальным отказом Entry/Exit. `NOT LISTED`, отсутствующий
факт, stale, непроверенная история и источник GAP не становятся READY.

| Consumer / точный fact | `freshness_seconds` | История / cadence | `required` |
| --- | ---: | --- | --- |
| `ENTRY_P90` / `EXIT_P90` LINEAR original `PUBLIC_TRADE` | 90 | Каждый raw `seq/execId` → native journal; не 1Hz сэмпл, continuity отдельно | true |
| `ENTRY_P90` / `EXIT_P90` LINEAR confirmed `CLOSED_KLINE 5/15` | 315 / 915 | 2600 / 999 баров: точный текущий полный preparation/ATR seed | true |
| `EXIT_SHADOW` LINEAR confirmed `5` / ticker | 315 / 5 | 240 closed bars; независимый диагностический lastPrice | true |
| `EXECUTION_R1` LINEAR confirmed `5` / ticker | 315 / 2 | 240 closed bars в source; фактический per-request history_limit 205–240 обязателен; no independent REST geometry cutover до parity | true |
| `EXECUTION_P90` LINEAR ticker | 2 | Current public pre-mutation lastPrice; separate signed Exchange truth | true |
| `POSITION` LINEAR forming `1` / confirmed `1` | 8 / 75 | Forming current minute + 6 completed for bounded 1m feature; forming НЕ равен immutable confirmed close | true |
| `POSITION` LINEAR ticker / orderbook.50 | 2 / 3 | Восстановленный top-25 snapshot по original book-50 delta + seq; без фактического resync parity consumer cutover запрещён | true |
| `MAYAK` LINEAR ticker / trade | 5 / 90 | Original full events; per-minute feature snapshot остаётся отдельным MAYAK owner | true |
| `MAYAK` SPOT trade / book-50 | 90 / 5 | Optional для конкретного символа: физически SPOT может быть NOT_LISTED; не добавлять новую монету | false |
| `MAYAK` LINEAR book-50 / liquidation | 5 / 3600 | Book optional analytics; ликвидации event-driven, отсутствие события не «0 ликвидаций» | false |
| `MAYAK` LINEAR account ratio `5min` | 650 | Source-owned public REST poll 300 секунд; две пропущенные попытки → stale | false |
| `MAYAK` SPOT+LINEAR instrument-info | 1800 | Source-owned exact-symbol REST poll 900 секунд; `NOT_LISTED` сохраняется как quality | false |

Временные допуски closed bars: один полный boundary interval плюс
15 секунд provider settling/grace; это только stale-quality, не
разрешение использовать незакрытую свечу. Для `1m` +15 секунд, для
`5m` +15 секунд, для `15m` +15 секунд. Position source использует
latest forming+completed одновременно, их источники нельзя смешивать.
Для `MAYAK` REST свежесть выбрана как 2× текущая source cadence
плюс ограниченный запас: 300→650, 900→1800. Эти интервалы не изменяют
частоту торговли, параметры Strategy или ограничения Execution.

**Retention и роль писателей:** уже существующий original native
journal, source sessions/cursors, confirmed OHLCV, correction/replay и
OPEN-position causal evidence **не подвергаются TTL-delete** при R01.
Для `5m` необходимо 2600 последовательных подтвердившихся баров,
для `15m` 999, для `1m` 6; historical row count, quality и epoch
проверяются независимо от freshness. Native raw history и private audit
сохраняются до отдельного доказанного consumer/OPEN-position
retention/архивного решения. R01 не создаёт новую PG-таблицу,
data purge, backup job, live writer, cron или второй transport owner;
PG/WAL/backup+rollback capacity gate до R02–R05 физических writes
остаётся обязательным по DEV §5.1, §19, §50.5.1/§59.

**Ограничение пятисимвольного этапа:** старый MAYAK 20 symbols, его
SPOT/LINEAR transports и analytical context остаются неизменёнными,
пока R11/R14 не предъявят полный BEFORE→AFTER и owner decision.
`ENTRY_P90` и `EXIT_P90` P90 v2 per-symbol MAIN/SUB lineage
не эквивалентны новым финансовым ARM. Ни одна optional публичная
серия не подменяет независимые signed Bybit позиции/SL/TP/first-fill
и OPEN Exit obligations.

**R01 release gate:** source file и CI — только source artifact. Exact
operator config installation must separately verify file source
SHA/content, intended management installer/writer, parents+ACL/mode,
backup/rollback and loaded consumer's **read-only** parser acceptance.
It must remain inert (`CRIPTA_SOURCE_UNION_CAPTURE=0`) until the
approved one-producer native cutover and independent signed
Exit/protection preflight. Do not claim R01 DEPLOYED or RUNTIME VERIFIED
from GitHub merge or a test fixture.

#### 7.10.5.2 R04 — независимость отказов optional public feeds — OWNER DECISION 2026-11-11 (#470)

**Физический owner остаётся один:** Native/MarketSource producer с одним PG advisory lock и единственным writer-path. SPOT и LINEAR, а также необходимые WS topics и REST polls — отдельные внутренние transport/fact scopes. Изоляция transport failures не создаёт второго producer, writer или authority.

**Владелец качества и граница отказа:** MarketSource producer обязан фиксировать durable quality/continuity evidence на доказуемом scope venue + market/source + product (SPOT/LINEAR) + topic/dataset + instrument + transport/source epoch. Невозможность подтвердить более узкий scope должна оставаться явно UNKNOWN, а не скрываться под READY. GAP требует доказанного continuity break, NO_DATA обозначает отсутствие доказанного факта, STALE — consumer-specific freshness expiry, NOT_LISTED — подтверждённое отсутствие конкретного SPOT/LINEAR instrument. Event-driven отсутствие торговли/ликвидаций не означает GAP или нулевой рыночный факт. У ошибок и восстановления сохраняются причина, timestamps, scoped epoch, provenance и audit; успешный reconnect сам по себе не закрывает старый GAP.

**Изоляция обязательных LINEAR источников:** отказ необязательного по R01 manifest SPOT connection/subscription, runtime disconnect/heartbeat, malformed optional topic/book delta или REST poll/queue не должен разрывать исправную LINEAR original publicTrade native session, R03 confirmed 1m/5m/15m candle writer, журнал/cursors и Observer ACK. Аналогично optional LINEAR topic fault не делает глобальный GAP. Обязательность и TTL определяются для каждого consumer, не для общего process. Неизвестная required data блокирует только affected consumer/decision. Если граница общей ошибки не доказана, affected source fail-closed, без false READY; global PG/advisory lock corruption остаётся критичной ошибкой всего producer.

**Recovery:** ограниченный retry/backoff по product/topic и доказанная новая epoch; missing events, closed bars и old source continuity не синтезируются. Decoder, network worker, REST и backpressure faults получают отдельный typed quality outcome и bounded queues, не unconditional common stop для unrelated LINEAR. Для любой реконструкции required history нужен authentic source, exact lineage и независимый QC.

**Физический R04 gate:** до enable R04 source union RED→GREEN tests: optional SPOT subscribe rejection, runtime disconnect/heartbeat, malformed optional book, optional REST absence/timeout, queue overflow and reconnect; доказать сохранность five native LINEAR cursors, journal, 15 closed windows, same-session Observer ACK, scoped durable quality/epochs. Требуется disposable PostgreSQL16 integration, restart/rollback proof, measured per-day PG+WAL+system-backup amplification and headroom, actor/path and bounded retention for NEW compact/REST/forming datasets. Native original journal, R03 closed candles и OPEN Exit evidence не подвергать TTL purge без отдельного approved решения. До выполнения gate CRIPTA_SOURCE_UNION_CAPTURE выключен; R05 publication остаётся выключена.

**Preservation:** только пять symbols APTUSDT/ARBUSDT/DOTUSDT/INJUSDT/LTCUSDT в новом capture. Existing MAYAK 20-symbol capability, Strategy/Entry/Exit/Execution, signed Private safety и financial LIVE-arm не меняются. CANON UPDATE не означает IMPLEMENTED, DEPLOYED или RUNTIME BEHAVIOR VERIFIED.

### 7.10.5.3 MAYAK seven-symbol observation scope — OWNER DECISION 2026-11-11 (#470)

**Новое прямое решение владельца, уточняющее ранее сохранённый 20-symbol MAYAK:** отдельный существующий MAYAK v2 observation collector должен в будущей установленной версии охватывать **ровно семь** инструментов: `APTUSDT`, `ARBUSDT`, `DOTUSDT`, `INJUSDT`, `LTCUSDT`, `BTCUSDT`, `ETHUSDT`. Первые пять — действующая торгуемая панель P90, BTC/ETH — market-regime/relative reference anchors, не новый Strategy Entry/Execution scope. Ранее наблюдавшиеся 20 символов остаются **историческим BEFORE**, а не текущим обязательным 20-symbol AFTER. Сокращение 13 остальных символов непосредственно разрешено владельцем; старые их данные и audit/lineage **не удаляются**.

**Точная граница:** одобренный R01–R05 **новый** public/native capture, его per-consumer `required_public_feeds.json`, original native trade journal, 15 свечных окон, Observer, Exit и Strategy остаются строго **пятисимвольными**. BTC/ETH не добавляются в native producer, MarketPublication, новый REST/compact store или торговые Strategy. MAYAK аналитически продолжает использовать семь собственных входов до отдельного R11 consumer cutover; новый второй collector не создаётся. Dispatcher и downstream consumer могут получать объективный MAYAK context лишь по этим семи, без синтеза контекста исключённым 13 и без неявного fallback на старые 20.

**Неэквивалентность и проверка:** сокращение глобальной ширины/market breadth с 20 до 7 объективно меняет контекст MAYAK/Dispatcher, базовые доли и покрытие рынка; это сознательное изменение панели, **не** сохранение численной эквивалентности прежнему 20-symbol режиму. Запрет на торговую интерпретацию MAYAK сохраняется; никакие Strategy thresholds, Entry/Exit, live positions или финансовые ARM не пересматриваются без отдельного исследования/owner decision. Каждый live consumer, которому действительно требовались 13 исключённых инструментов, должен получить явный degraded/not-covered scope или отдельно доказанный BEFORE→AFTER; выдавать старые 20 как fresh/ready нельзя. На cutover требуется новый `config_fingerprint`/source-epoch quality, корректный WARMUP, проверка BTC/ETH anchors, причинных минут и integrity snapshots/Dispatcher; старые immutable records не переписывать.

**Storage/release:** уменьшение подписок и новых per-coin writes **не освобождает историческое место автоматически** и не даёт разрешения на delete/TTL purge raw original trades, shared closed candles, OPEN Exit, fault/audit или pinned contexts. Storage class/retention/actor/backup/rollback и headroom сохраняются по ARCH §48 и DEV §5.1/§19/§50.5.1/§59. При owner-approved сокращении не требуется эквивалентная замена 13 добровольно исключённых MAYAK-only inputs, но активные торговые и safety consumers обязаны сохранить доказуемо необходимые данные. Само решение не запускает service restart/release или R04/R05 флаги. `OWNER_DECISION=YES`; `CANON=AFTER_PROTECTED_MERGE`; `MAYAK_SEVEN_RUNTIME=NOT_VERIFIED`; `LIVE_CHANGE=NO`.

#### 7.10.5.4 R04 bounded storage acceptance amendment — OWNER DECISION 2026-11-11 (#470)

Владелец подтвердил намерение **закрыть R04 физическим cutover** и принять конечный риск роста PostgreSQL/WAL, одновременно сократив самостоятельный MAYAK с 20 до 7 инструментов (OBS §7.10.5.3). Это не разрешение безусловно исчерпать data-disk, удалить историю или ослабить защиту открытых сделок.

Для **одного контролируемого R04 native cutover** допускается bounded operational measurement: при доказанных clean exact main, approved CI, signed MAIN/SUB flat/protected, single-writer source GAP/rollback, проверенном существующем PG/backup и свободном data-disk не менее **10 GiB после резервирования дополнительного предрелизного backup** можно включить пять R04 источников и **измерить фактический** PG/WAL/backup growth по новому source epoch в первые 20 минут работы. Число 10 GiB — нижний операционный safety reserve для первоначального наблюдения, не разрешение продолжать unlimited writes на таком остатке. Следующий 24-часовой прогноз должен явно учитывать baseline legacy/native writes, новые compact seconds+REST+forming+quality, WAL, backups и доступный headroom. Пока этого измерения нет, статус R04 = DEPLOYED/PARTIAL при выполнении install gate, но **не RUNTIME BEHAVIOR VERIFIED / CLOSED**.

Если первые показатели показывают depletion до следующего подтверждённого контрольного окна или запас падает ниже 10 GiB, R04 нельзя закрывать: нужны утверждённые safe rollback/retention/volume expansion, с сохранением independent R03/OPEN Exit safety. Старые оригинальные сделки, неизменяемые свечи, pinned MAYAK/Dispatcher и OPEN Exit records не удалять «для очистки» без точной dependency+backup проверки. R05 publication и financial LIVE-arm остаются выключенными. Это owner-approved уточнение порядка capacity proof именно для R04; остальные producer/consumer и DEV release gates не ослабляются.

#### 7.10.5.5 R04 storage risk stays with owner; progression correction — OWNER DECISION 2026-11-11 (#470)

Владелец 2026-11-11 повторно подтвердил, что оцененный ресурсный риск для уже выполненного R04 **принимает под собственное операционное управление** и не поручает ChatGPT расширение, очистку, перенос PostgreSQL, изменение retention или дальнейшее планирование дисков. Это специальное более позднее уточнение §7.10.5.4 **только для приёмки уже работающего R04**: после фактического >20-минутного post-cutover измерения PG/WAL/backup, сохранённого rollback, data-disk reserve ≥10 GiB и доказанной source/Observer/LINEAR/SPOT/signed safety-приёмки оценка root free-space и прогноз заполнения не являются самостоятельным условием задерживать milestone R04. В Issue #470 владелец поручил продолжить R05, а не проводить инфраструктурное расширение.

Это не объявляет измеренные риски несуществующими и не предоставляет разрешений на delete/purge, неожиданные writer, перенос PGDATA или bypass ENOSPC/DB errors. Ошибки фактической записи/транзакции остаются fail-closed, source epoch и quality не подменяются READY; R05 publication и consumer/live activation требуют собственной отдельной C/M/I/T/D/R-приёмки по DEV §59.2 и ARCH §60.5. Прямое распоряжение владельца не является физическим включением R05. Current 11 docs/pre-read/routes/Project Source без изменений.

#### 7.10.5.6 R06 — Entry начинает с новой подтверждённой публикации — OWNER DECISION 2026-11-12 (#470)

Владелец отклонил полную повторную обработку прежней native-сессии для подготовки R06 и утвердил **новую причинную точку входа, установленную по будущей согласованной `MarketPublication`**. Цель: новый Entry consumer использует только опубликованные актуальные 5-symbol PG originals, confirmed 5m/15m, полный causal lookback/ATR и exact plan, без восстановительного проигрывания всех прежних входов. Выбранная точка должна наступить **после остановки собственного старого public WS/REST Entry decision-reader и после подтверждения новой витрины**, чтобы исторический промежуток до точки считался явно не подлежащим новому исполнению. Исторические оригиналы и старые checkpoints не удалять и не переименовывать.

Условия физического bootstrap в существующем `strategy_entry.p90_scoped_native_consumer_checkpoints`: immutable `publication_id`, точная ACTIVE native source epoch, producer/consumer code ABI, original seq/execId/frame bounds, две одобренные P90 Strategy/Entry/ExitPlan identities, доказанные 2600×5m+1000×15m source candles и причинная геометрия/ATR; **свежая будущая полностью закрытая 5m граница** и отсутствие исходных replay-решений до неё. Новая публикация не является автоматическим `READY`: `WATERMARKS_ONLY` требует собственных доказательств для Entry. Инициализация должна быть однократной, idempotent, атомарной и с долговременным audit происхождения (bootstrap publication/UTC/epoch/version). Ни `analytics.native_public_trade_observer_delivery`, ни старый PAPER/REAL cursor не копируются. При отсутствии подтверждения безопасной границы `BLOCKED`, без подстановки старого offset.

**Строгий OFF/safety gate:** переключение разрешено только для отдельного no-order SOURCE_ONLY Entry наблюдения при нуле выбранных ExecutionPermissions, выключенном mainnet, подтверждённом отсутствии OPEN/RECONCILIATION/PENDING exposure, неотправленных Entry/Exit requests и актуальной подлинной signed MAIN/SUB flat проверки. Нельзя из SOURCE_ONLY включать реальные решения или исполняемые запросы. Независимый Exit, Account, Safety, MarketSource и MAYAK остаются за прежними владельцами. Для обычных Strategy/OPEN-pending scopes, неподтверждённой private safety или отсутствующей новой эквивалентной capability — HARD_STOP на физический cutover; старые public-источники не отключать.

Один проход R06 acceptance включает per-consumer source/seed readiness, positive/negative candidate geometry parity на точно одинаковых originals, подтверждённую стартовую границу, restart/backlog+negative failure, event→publication→Entry p50/p95/p99, ровно один новый Entry decision-owner и контролируемый rollback. Полный historical replay не является prerequisite; **bounded** after-checkpoint recovery при crash для сохранения непрерывности не равен повторной обработке всей истории. Если независимая текущая физическая проверка не доказала эти ворота, фиксировать конкретный `R06 BLOCKED` и не создавать исполняемый checkpoint или не выключать старый путь молча. Без отдельного OWNER ARM R07/LIVE не включаются.


#### 7.10.5.7 R07 native source epoch versus Consumer dispatch — 2026-11-14 (#470)

ARCH §60.5.2 — единственный owner межкомпонентного lock contract. Native MarketSource сохраняет один прежний session-level writer lock для единственности producer и отдельно использует versioned DB-transaction epoch guard при `ACTIVE/GAP`/session identity transition. Guard не удерживается на обычном event journal/frame/last_accepted_at. Устанавливает его только authorized migration actor `postgres`, а не Consumer `cripta`; старые права не расширяются. Независимая R06 `SOURCE_ONLY/NO-ORDER` остаётся no-order, не становится financial Entry producer из-за появления блокировки. Current source-only checkpoints и published native originals сохраняются.



#### 7.10.5.8 R11 approved observational reference-source extension — OWNER DECISION 2026-11-14 (#470)

**Позднейшее owner exception к §7.10.5.3:** BTCUSDT и ETHUSDT разрешено добавить в тот же физический Native MarketSource/MarketPublication только как независимые MAYAK observation anchors. Это не новое P90/Entry/Exit/Execution trading universe, не изменение Strategy и не второй WS producer. Существующие `APT/ARB/DOT/INJ/LTC` сохраняют P90 source/decision contract; `BTC/ETH` разрешены только в MAYAK consumer requirements, c отдельно квалифицированными SPOT+LINEAR original trades/book/ticker/liquidation/REST и per-topic quality/coverage. Запрещены implicit auto-subscribe и превращение BTC/ETH event в финансовое решение. R01 исторический пятимонетный manifest и оригиналы остаются evidence; новая R11 добавка имеет собственные точные потребительские строки/версии и approved source-only migration.

**Cutover gate:** до полной причинной parity по семи символам, native original-event continuity per provider/topic, R11 source/transport epochs, PG publisher cursors, BTC/ETH anchors, REST, MAYAK 5–900s features, Dispatcher coin contexts, WARMUP, fingerprint, downstream consumer and rollback старые MAYAK WS не отключать. Требуются RED/GREEN негативные tests и disposable PG16, exact permissions/storage/headroom, безопасная no-start install и отдельные physical runtime acceptance. Публикация с `PHYSICAL_FRAME_REF_ONLY` не доказывает непрерывность рынка. `R11_CANON=APPROVED_AFTER_MERGE`; `R11_IMPLEMENTED/DEPLOYED/BEHAVIOR_VERIFIED=NOT_PROVEN_BY_CANON`; `LIVE_CHANGE=NO`.


#### 7.10.5.8.1 Временная пауза R11/MAYAK при P90_MINIMAL — OWNER DECISION 2026-11-18 (#642)

Архитектурный owner решения — ARCH §60.5.1.2. На этапе восстановления простого рабочего P90 текущий семисимвольный MAYAK и его BTC/ETH/SPOT/raw-original dependencies имеют статус `PAUSED_BY_DATA_SCOPE`, не `FAILED`, не `READY` и не право самостоятельно подписываться на альтернативный публичный Bybit источник. Прежние R11 checkpoints, исторические факты, SQL tables и код остаются; пауза не разрешает fabricated continuity, silent backfill либо trade-side fallback на устаревшую геометрию. Dashboard/read-model должен честно показывать отсутствие текущего MAYAK и его запрет на использование как готового источника; любые обязательные context-поля конкретного EntryPlan остаются scoped `BLOCKED` до доказанной замены/потребления.

Текущий единственный производитель обслуживает ровно пять текущих LINEAR P90/Position symbols, исходную native-tape последовательность и опубликованные факты для Entry/Exit/Execution с явной проверкой потребительского манифеста. При необходимости нового исследовательского dataset его topic/REST scope активируется отдельным owner-approved source/release cutover, а не blanket capture. Восстановление семисимвольного MAYAK требует отдельного fresh source epoch, SPOT+LINEAR originals, provider continuity и WARMUP/Dispatcher parity по §7.10.5.8; historical checkpoint не делает новую сессию READY. LIVE права и signed private Bybit защиты этим решением не изменяются.

#### 7.10.5.9 R06 remains SOURCE_ONLY after financial owner is restored — OWNER DECISION 2026-11-16 (Issue #642)

ARCH §60.5.3 closes the capability gap without returning financial rights to Observer/R06. R06 may persist an **immutable exact candidate envelope** alongside its publication/native provenance so the downstream Universal Entry owner can deterministically reproduce the same StrategySignal identity. This payload is source evidence, not EntryDecision/request and has `trading_effect=NONE`.

The separate per-account financial promotion checkpoint belongs to Universal Entry, not to MAYAK/Observer/R06. While mainnet and account arms are OFF it tails the accepted R06 decision checkpoint, thereby declaring all prior SOURCE_ONLY observations non-executable. After ARM only future observations newer than that baseline are eligible; stale/restarted backlog is skipped rather than replayed into finance.

The R06 no-exposure/no-permission check remains mandatory for **initial physical cutover/bootstrap** and any new source epoch that requires a new future-only boundary. Once that R06 checkpoint exists, downstream Entry requests, slot/reservations and positions do not by themselves invalidate the source observer; R06 continues to observe and publish no-order candidate evidence. Missing source/session/plan identity or an unproven transition remains fail-closed. R07 remains the command-dispatch source fence and does not become the financial producer.

### 7.10.6 Storage lifecycle obligations of producers and consumers — OWNER DECISION 2026-12-11 (#642)

ARCH §61.7 is the canonical physical lifecycle policy and DEV §48.3.1 the
execution owner. Extend existing required-data manifest (§7.10.1) with
the data family's precise lifecycle contract: logical relation/partition
boundary, source and exact event interval, current/future/late-arrival
routing, retention horizon justified by consumers, protected generations,
pins and unresolved obligations, archive/recoverability class, consumer
checkpoint/coverage and eligible retirement criteria. Producer/consumer
owners provide this evidence; Maintenance consumes it, never invents
new trading or research retention rules. Default 24-hour HOT telemetry
limit and exact native/P90 exceptions remain in ARCH §§48,61 and §7.10.2.

Use native PostgreSQL lifecycle where compatible; do not duplicate
facts in hot tables or perform row-trigger copy/delete merely to implement
TTL. Prove identity/consumer parity across physical migrations, including
restart, late arrivals, native sequence/epoch, causal Exit/MFE, references,
current generation and minimum required history. Ordinary partition
retirement or VACUUM must not require trading inventory or shut down
unrelated consumers. If a bounded physical repair needs an actual pause,
report scoped preparation/recovery and preserve unaffected availability;
do not synthesize missing observations or re-stamp stale publications.
TC §4.19.4 owns trading recovery. This section changes no strategy horizons,
freshness threshold, market source or financial owner.
