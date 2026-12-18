# CRIPTA — канонический словарь

**Версия:** 3.24
**Дата:** 2026-12-18
**Статус:** обязательный канонический терминологический контракт

**Термины нового target contour (OWNER DECISION 2026-12-18, ARCH §62):**

- **Strategy Monitor** — независимый вычислительный runtime активных immutable StrategyCard/EntryPlan, публикующий требования данных, EntryCandidateFact и scoped состояния через PostgreSQL; не UI projection, не admission или Execution.
- **EntryCandidateFact** — причинный факт точки входа exact активной Strategy и плана, с оригинальной identity рынка, validity и deterministic durable identity. Не Strategy Candidate (черновик карточки), не StrategySignal и не order.
- **INPUT_OK / OUTPUT_OK** — независимые scope-specific признаки доказанной готовности inputs и завершённого/корректного output path; отсутствие сигнала не означает ошибку. Не финансовый допуск.
- **PostgreSQL-only target contour** — пять владельцев ARCH §62, взаимодействие через DB facts, demands, requests и state contracts; никаких обязательных legacy process links. Legacy names ниже сохраняются для текущего runtime/migration/rollback, не как обязательные target roles.

Если термин владельца отсутствует здесь или допускает несколько трактовок,
исполнитель обязан уточнить смысл до разработки, исследования или расчёта.

# 1. Strategy

**Strategy / Стратегия** — утверждённый владельцем торговый смысл конкретного
способа торговли и его lifecycle внутри Strategy layer.

**StrategyCard** — пассивная неизменяемая версионированная карточка утверждённой
Strategy. Она не наблюдает рынок и сама не создаёт сигнал во времени.

**Strategy Materializer** — компонент внутри Strategy layer, который
детерминированно преобразует exact StrategyCard/version в immutable EntryPlan и
ExitPlan и публикует их для универсальных Engines. Он не является отдельным
верхнеуровневым слоем и не добавляет торговую policy от себя.

**Strategy Candidate / Strategy Draft / кандидат / черновик Strategy** —
изменяемое исследовательское описание предполагаемого способа торговли до
утверждения владельцем. Candidate/Draft не является StrategyCard, не получает
StrategyActivation и не имеет live trading rights. Внутри Candidate/Draft можно
изменять параметры без создания новой production Strategy version. После
явного решения владельца утверждённый снимок Candidate/Draft становится новой
immutable StrategyCard/version.

**StrategyActivation** — отдельное состояние включена/выключена. Не изменяет
StrategyCard.

**Strategy settings / настройки Strategy** — все decision/execution-affecting
параметры конкретной Strategy, разложенные по явным policy-блокам StrategyCard
(`entry_policy`, `touch_policy`, `capital_policy`, `protection_policy`,
`exit_policy`, `lifecycle_policy` и context policies). Это не глобальные
defaults и не отдельный скрытый runtime-конфиг.

**Базовая защитная рамка / initial protection** — Strategy-owned защита,
передаваемая в Execution при открытии позиции и, когда Strategy этого требует,
устанавливаемая на Exchange вместе с opening order. Она может включать hard
stop и TP как fixed percent либо exact Strategy-owned price/fact reference.
Наличие такой рамки не передаёт Entry/Execution ownership последующей
динамической Exit policy.

Для исторической R1 (RETIRED 2026-10-26, TC §1.10) initial protection состояла из catastrophic SL `-10%` и
price-based TP на Exit-owned RAW структурном экстремуме L5-3:
LONG -> `max(high36)`, SHORT -> `min(low36)` по полностью закрытым 5m свечам, без ATR200.
После Entry последующее изменение TP принадлежит Universal Exit.

**Экспериментальная Strategy version** — owner-approved immutable снимок
Strategy Candidate/Draft для конкретного воспроизводимого теста/shadow/
MICRO_LIVE прохода. Неустойчивость исследуемых параметров не разрешает менять
такую карточку на месте: следующий вариант получает новую Strategy version.
Параметры экспериментальной версии не становятся глобальными defaults.

**EntryPlan / ExitPlan** — материализованные неизменяемые планы exact Strategy
version для универсальных Entry/Exit Engines.

**ActivePlanRegistry** — durable/read-model registry опубликованных exact
EntryPlan/ExitPlan, доступных универсальным Engines. Registry не владеет
торговой policy и не изменяет планы.

**StrategyPosition** — логическая позиция exact Strategy version после
confirmed open fill, связанная с Strategy/EntryPlan/ExitPlan lineage и
фактическими exchange/order/fill refs.

# 2. Entry

**Entry / Вход** — специализированная часть Strategy и универсальный механизм
поиска момента выполнения EntryPlan.

**Entry Engine** — активный универсальный наблюдатель/исполнитель EntryPlan.
Получает рыночные факты и активные планы, проверяет совпадение условий и создаёт
StrategySignal.

**Entry zone / зона входа** — общее понятие области, в которой конкретная
Strategy допускает/ищет вход. Не является одной универсальной формулой.

**Entry point / Entry price / точка входа** — конкретная цена фактического или
моделируемого входа. После состоявшегося fill фактическая Entry price является
неизменяемым историческим фактом.

**Exit Engine** — активный универсальный исполнитель ExitPlan. Получает
StrategyPosition + exact ExitPlan, наблюдает разрешённые планом факты и при
выполнении условия создаёт ExitDecision.

**ExitDecision** — формализованное решение Exit Engine выполнить конкретную
разрешённую ExitPlan мутацию: protection change, reduce, close или иной
предусмотренный планом action.

**OWNER_FULL_CONTOUR_TRIGGER** — exact authenticated owner diagnostic fact,
который имитирует только первый причинный факт «Entry condition сработал» для
отдельной full-contour diagnostic Strategy. Он не является рыночным сигналом P90
и не разрешает Dashboard создавать StrategySignal/EntryDecision напрямую.

**OWNER_FULL_CONTOUR_EXIT_TRIGGER** — exact одноразовый diagnostic
ExitObservation, который разрешён только после доказанного OPEN
StrategyPosition той же full-contour diagnostic Strategy и подтверждённой
initial protection. Он проходит через обычный Universal Exit Engine и может
создать только ExitPlan-owned CLOSE decision. Это не direct close command и не
обход Universal Exit/Execution.

# 3. StrategySignal

**StrategySignal** — факт того, что Entry Engine установил выполнение EntryPlan
конкретной Strategy на причинных данных.

**signal_id** — идентификатор одного StrategySignal одной exact Strategy.
Разные Strategy получают разные `signal_id`, даже если возникли на одном symbol
и в один момент.

`strategy_attempt` / attempt — exact lifecycle-попытка одной Strategy после
StrategySignal: она связывает проверку условий, capital reservation outcome,
EntryDecision и optional EntryExecutionRequest. Attempt не является fill и не
означает ACCEPTED.

**EntryDecision** — формализованный итог допуска одного strategy_attempt к
real Entry.

Каноническая таблица token -> entity:

| Token | Entity | Смысл |
| --- | --- | --- |
| ACCEPTED | EntryDecision | admission полностью успешен; разрешён EntryExecutionRequest |
| STRATEGY_CONDITION_REJECTED | EntryDecision | attempt отклонён Strategy condition |
| INSUFFICIENT_AVAILABLE_FUNDS | EntryDecision | capital reservation не получена |
| EXCHANGE_POSITION_OWNERSHIP_CONFLICT | EntryDecision | physical slot занят/pending/ownership не доказан |
| OPERATIONAL_SAFETY_BLOCKED | EntryDecision | required state известна, но несовместима с operational contract |
| STALE_OR_UNKNOWN_REQUIRED_STATE | EntryDecision | обязательная state missing/stale/unknown |
| EXPIRED | EntryDecision | attempt истёк до принятого request |
| CANCELLED | EntryDecision | attempt отменён до принятого request |
| REQUEST_PENDING | EntryExecutionRequest state | request создан, dispatch ещё не завершён |
| REQUEST_DISPATCHED | EntryExecutionRequest state | request передан execution path |
| REQUEST_ACKNOWLEDGED | EntryExecutionRequest state | request подтверждён downstream |
| REQUEST_EXPIRED | EntryExecutionRequest state | уже созданный request истёк |
| REQUEST_CANCELLED | EntryExecutionRequest state | уже созданный request отменён |
| REQUEST_RECONCILIATION_REQUIRED | EntryExecutionRequest state | outcome mutation нельзя доказать |
| REQUEST_TERMINAL | EntryExecutionRequest state | request завершён terminal outcome |
| EXCHANGE_POSITION_OWNERSHIP_INVARIANT_BROKEN | lifecycle fault | фактическая state нарушила правило одного physical owner |
| EXCHANGE_POSITION_MODE_MISMATCH | operational/lifecycle fault | mode/positionIdx несовместим с approved contract |

`EXCHANGE_POSITION_MODE_MISMATCH` остаётся operational/lifecycle fault.
Он может быть указан как causal `block_reason` у
`EntryDecision=OPERATIONAL_SAFETY_BLOCKED`. Использование token в поле
`block_reason` не меняет его entity и не превращает его в EntryDecision token.

ACCEPTED возникает только после successful required-state validation,
physical slot claim и capital reservation.

EntryDecision.EXPIRED/CANCELLED и request-state
REQUEST_EXPIRED/REQUEST_CANCELLED — разные сущности.

**ENTRY_CANCEL_CONFIRMED_ZERO_FILL:<actual cause>** — causal audit/release
reason после Exchange reconciliation, доказавшей `Cancelled + zero fill` для
уже отправленного Entry order. Суффикс сохраняет фактическую Strategy-owned
причину отмены, например `R1_EXACT_ENTRY_LEVEL_CHANGED`. Это не новый
EntryDecision token и не новый EntryExecutionRequest state: request остаётся
`REQUEST_CANCELLED`. Историческое
`LIMIT_TTL_CANCEL_CONFIRMED_ZERO_FILL` сохраняется как legacy evidence старых
событий и не используется для новых non-TTL cancellations.

# 4. Геометрия

**Геометрия** — рассчитанная по правилам Strategy пространственная структура
цены. Конкретная формула, таймфрейм, глубина и параметры принадлежат Strategy.

**GeometrySpec** — exact immutable спецификация расчёта геометрии из Strategy-owned параметров; все result-affecting поля входят в устойчивый fingerprint.

**Geometry state / snapshot** — причинно рассчитанное состояние exact GeometrySpec на момент T; наблюдаемый факт без торгового решения.

**Geometry timeline** — причинная временная последовательность versioned geometry states одного `symbol + GeometrySpec fingerprint`; может переиспользоваться Entry/Exit/Position Supervisor/Analyst без повторного вычисления той же геометрии.

**Таймфрейм** — длительность одной свечи/бара, например 5m или 15m.

**Глубина геометрии** — длительность причинной истории в минутах/часах, которую
использует конкретный расчёт. Глубина не равна автоматически числу баров.

Пример: глубина 9 часов означает 540 минут:
- на 5m это 108 свечей;
- на 15m это 36 свечей.

# 5. H9

**H9** — геометрия с временной глубиной ровно 9 часов = 540 минут.

H9 не означает 130 баров.

H9 не является глобальной константой проекта. Это название геометрии,
использующей 9-часовую глубину в той Strategy/исследовании, где она явно задана.

Для текущего первого Strategy Candidate H9 строится как совмещение:
- 5m-геометрии на глубине 9 часов;
- 15m-геометрии на глубине 9 часов.

Правила совмещения принадлежат Strategy.

Baseline текущего Candidate: `range_high=MAX(high)`, `range_low=MIN(low)` на глубине H9; Wilder ATR(200) отдельно на каждом timeframe; half-width зоны = `ATR*0.5`. ATR period и multiplier принадлежат Strategy и не являются global defaults.

# 6. H3

**H3** — геометрия с временной глубиной ровно 3 часа = 180 минут.

Для текущего исследовательского подхода H3 строится как совмещение:
- 5m-геометрии на глубине 3 часа;
- 15m-геометрии на глубине 3 часа.

Baseline H3 математически идентичен H9 по формуле компонентов/зон и правилам совмещения; отличается depth: 180m вместо 540m. Это 36 закрытых 5m и 12 закрытых 15m свечей для extrema. ATR period остаётся отдельным Strategy-owned параметром; baseline = 200.

H3 сейчас не является условием Entry текущего первого Strategy Candidate.
Она используется и исследуется как геометрия сопровождения/Exit.

Наблюдение H3 в момент Entry является исследовательским наблюдением и не
превращает H3 в условие входа.

# 7. Физические части геометрии

Чтобы не путать LONG и SHORT, основная терминология направленно-нейтральна.

**Нижняя граничная зона** — нижняя по абсолютной цене рассчитанная широкая
область геометрии.

**Верхняя граничная зона** — верхняя по абсолютной цене рассчитанная широкая
область геометрии.

**Рабочий диапазон** — пространство между внутренними границами нижней и
верхней граничных зон. Это не третья зона.

**L5-3** — Strategy-parameterized локальная геометрия на 5m: последние 36
закрытых 5m-свечей (3 часа), `range_high=max(high36)`,
`range_low=min(low36)`, Wilder ATR200, `half_width=ATR×0.5`. Нижняя и верхняя
граничные зоны строятся вокруг `range_low`/`range_high`; рабочий диапазон L5-3
— пространство между их внутренними границами. Для LONG Entry целевая точка
лимитного входа — внутренняя граница нижней зоны, а initial TP
для LONG — сырой противоположный структурный экстремум `max(high36)` без ATR200;
для SHORT — зеркально (`min(low36)` как initial TP). После confirmed fill Entry snapshot
не двигает protection: актуальную L5-3 геометрию может использовать только
owner-approved ExitPlan той же Strategy version.

**L5-1** — локальная геометрия на 5m, математически идентичная L5-3 по формуле
границ и ATR, но с глубиной 1 час: последние 12 полностью закрытых 5m-свечей,
`range_high=max(high12)`, `range_low=min(low12)`, Wilder ATR200,
`half_width=ATR×0.5`. Нижняя и верхняя граничные зоны и рабочий диапазон
определяются так же, как для L5-3. L5-1 предназначена как более быстрая
наблюдаемая геометрия для Research/Analyst и сама по себе не создаёт Entry,
Exit, protection mutation или LIVE trading rights. Использование L5-1 в
торговом решении требует отдельного owner-approved Strategy/ExitPlan contract
после research evidence.

**Внутренняя граница** — край граничной зоны, обращённый к рабочему диапазону.

**Внешняя граница** — край граничной зоны, обращённый наружу от рабочего
диапазона.

LONG/SHORT не переименовывают физические объекты. Strategy отдельно определяет,
какую роль они играют для конкретного направления.

Термины `support`/`resistance` допускаются только как контекстная
интерпретация, но не как первичное имя физического объекта, если это создаёт
неоднозначность.

# 8. Текущая геометрия после Entry

**Entry snapshot** — исторический снимок фактов/геометрии, которыми был
обоснован состоявшийся Entry. Он сохраняется для аудита и не изменяется.

**Текущая геометрия** — геометрия, заново причинно рассчитанная на актуальных
данных по правилам Strategy после Entry.

Текущая H9 «дышит»: может двигаться вверх, вниз, стоять, менять границы и
структуру много раз, пока позиция живёт.

Для сопровождения важна текущая геометрия относительно:
- фиксированной Entry price;
- предыдущего состояния геометрии;
- текущей цены/позиции.

Историческая Entry-геометрия не должна искусственно подменять актуальную
геометрию сопровождения.

# 9. Стабилизация

**Стабилизация геометрии** — состояние, при котором геометрия не изменяется
достаточное заданное время и её микроколебания больше не рассматриваются как
рыночная вибрация для соответствующего правила Strategy.

Параметр стабилизации:
- задаётся в минутах;
- может отличаться для разных геометрий/компонентов;
- принадлежит Strategy;
- не является глобальной константой Entry Engine.

Найденное исследованием время стабилизации не становится каноном автоматически.

# 10. MAYAK и Dispatcher

**MAYAK** — независимый наблюдатель внешнего рынка.

**Dispatcher** — strategy-agnostic структурированный контекст рынка и торговой
ёмкости аккаунта.

**OBSERVED_CONTEXT** — контекст, объективно существовавший к моменту события.

**CONSUMED_CONTEXT** — контекст, который конкретный EntryPlan/ExitPlan реально
прочитал и использовал.

**Market fact / рыночный факт** — причинный strategy-agnostic факт внешнего
рынка, принадлежащий MAYAK observation semantics. Сам по себе не является
торговым решением.

**MarketRegime** — versioned причинная классификация объективного состояния
рынка, которая различает не только мгновенный импульс, но и устойчивый режим
по multi-horizon evidence. Exact thresholds/horizons не следуют из термина.

**MarketRegimeEvidence** — причинный strategy-agnostic набор объективных
multi-horizon наблюдений, достаточный для последующей оценки режима, но сам по
себе не являющийся MarketRegime, MarketRegimeEpisode или торговой policy.
Текущий owner-approved research contour сохраняет раздельные `1w/2w/4w`
trailing-window evidence и не усредняет их в один threshold.

**UTILITY_NOT_CONFIRMED** — статус исследовательского evidence, означающий:
объект/признак разрешено сохранять и анализировать, но его полезность для
Strategy, Dispatcher suitability, CoinMarketRating, alert/regime policy либо
другого decision-affecting использования не подтверждена. Такой статус не
разрешает автоматическое operational/trading применение.

**MarketRegimeEpisode** — причинный interval/episode одного устойчивого
MarketRegime с exact start/last-confirmed/duration, severity, breadth,
synchronization, quality и provenance. Не является StrategySignal.

**MarketObservationAlert** — durable уведомляемый факт значимого изменения
рыночного режима либо качества observation source. Не является trading command
или Strategy policy.

**Dispatcher Market Context** — strategy-agnostic прикладная нормализация
market facts/regime для downstream consumers с freshness/quality/coverage и
provenance. Не отвечает, подходит ли рынок конкретной Strategy.

**CoinMarketContext** — objective per-instrument context, сохраняющий физически
раздельные price/money/liquidity/positioning/liquidation/relative-strength/
quality dimensions. Если dimension нормализуется, сравнение выполняется только
с причинной историей того же `symbol`; absolute cross-coin thresholds и
нормализация одной монеты историей другой запрещены. Relative-strength остаётся
отдельной dimension и не подменяет собственный baseline symbol.

**CoinSelfBaselineEvidence** — versioned causal strategy-agnostic evidence
самонормализации одной dimension одного `symbol`: raw value + optional
normalized value/percentile + exact baseline spec/window/sample count +
observed_at/quality/provenance/fingerprint. Exact окна/quantiles/weights
утверждаются только через research/owner decision. Сам объект не является
StrategySignal, Entry/Exit decision или `CoinMarketRating`.

**CoinMarketRating** — опциональная strategy-agnostic оценка объективного
состояния инструмента по отдельно утверждённой формуле. Не использует PnL или
success rate наших Strategy/Entry и не является StrategyCoinFit.

**Strategy Context Policy** — immutable часть exact Strategy version,
интерпретирующая разрешённые objective MAYAK/Dispatcher context facts для
конкретной фазы ENTRY/POSITION/EXIT. Только Strategy владеет торговым смыслом
такой policy.

# 11. Execution

**ExecutionRequest** — immutable запрос на исполнение уже принятого Entry или
Exit decision с exact Strategy/Plan/decision lineage.

**EntryExecutionRequest** — ExecutionRequest для EntryDecision=ACCEPTED.

**ExitExecutionRequest** — ExecutionRequest для принятого ExitDecision и exact
StrategyPosition.

**Execution** — технический слой исполнения уже рассчитанной Strategy policy.
Он выбирает утверждённую среду исполнения, но не меняет Entry/Exit смысл.

**Execution mode / режим исполнения** — runtime state одной активной Strategy:
`PAPER` либо `REAL`. Это не Strategy version и не торговый параметр.
`StrategyActivation` управляет жизнью Strategy, а real execution permission
разрешает REAL environment. Для одного `strategy_attempt`: PAPER XOR REAL.

**EntryExecutionIntent** — mode-neutral immutable intent после
`StrategySignal`/`strategy_attempt`, содержащий exact Strategy/EntryPlan/ExitPlan
lineage и рассчитанные Strategy-owned execution semantics до real admission или
PAPER simulation. Он не является Exchange mutation и не равен
`EntryDecision=ACCEPTED`.

**PAPER execution adapter** — simulation adapter того же Entry/Exit lifecycle.
Он не мутирует Exchange, не создаёт фиктивный physical slot/capital reservation
и не подделывает real EntryDecision/Exchange acknowledgement.

**REAL execution adapter** — execution environment, который после mandatory
real admission создаёт/потребляет real ExecutionRequest и выполняет Exchange
mutation/reconciliation.

**PAPER_REAL_DECISION_PARITY** — обязательный pre-arm invariant: на одинаковых
causal facts PAPER и REAL используют одну Strategy/Entry/Exit semantics и
различаются только разрешёнными real-only admission/exchange facts и
execution-result evidence. FAIL/UNKNOWN блокирует real arm.

**Exchange** — внешняя торговая площадка и источник фактической истины об
orders/fills/positions/account state.

**Exchange position slot** — физически отдельный position inventory,
определяемый exchange/account/product/instrument/position-mode identity.

exchange_position_key — стабильная technical identity physical slot.

**Physical slot claim** — durable exclusive claim одного real lifecycle на
exchange_position_key. Claim создаётся до EntryDecision=ACCEPTED, после
confirmed fill связывается с exact StrategyPosition и освобождается только
после доказанного отсутствия mutation либо final flat/reconciliation.

exchange_position_slot_claim_id — immutable identity physical slot claim.

**Position mode state** — причинный snapshot фактического Exchange position mode
для exact exchange/account/product/instrument scope с positionIdx, freshness и
provenance.

**AccountStateGeneration** — атомарно используемое поколение private Exchange
account state для real Entry admission. Состояния generation:
COLLECTING -> COMPLETE | FAILED. COMPLETE связывает wallet/account type,
positions, active orders, available capital и exact position-mode refs active
real symbols. Current production admission использует generation identity, а
не независимые wall-clock age checks его компонентов. Новый COLLECTING не
инвалидирует предыдущий COMPLETE; новый terminal FAILED блокирует новые real
entries до следующего COMPLETE.

**One-way mode** — режим, где один symbol использует один directional slot.
Для текущего утверждённого Bybit Unified linear contract ожидается
positionIdx=0.

EXCHANGE_POSITION_OWNERSHIP_CONFLICT — штатный fail-closed EntryDecision:
требуемый physical slot уже имеет другого active/pending owner либо ownership
нельзя доказать. Новый real EntryExecutionRequest не создаётся. Сам outcome не
является аварией системы.

EXCHANGE_POSITION_OWNERSHIP_INVARIANT_BROKEN — lifecycle fault: durable,
runtime или Exchange state показывает более одного owner, потерянный ownership
binding либо иное нарушение single-owner invariant.

EXCHANGE_POSITION_MODE_MISMATCH — operational/lifecycle fault: фактический
position mode или positionIdx не соответствует owner-approved execution/slot
contract. Новые mutation блокируются до reconciliation либо отдельного
owner-approved изменения канона.

# 12. Аналитика и исследование

**Lifecycle Supervisor** — технический наблюдатель сквозного lifecycle от
Strategy activation/materialization до final close/economics. Проверяет exact
handoff/acknowledgement/IDs, но не создаёт торговых решений и не изменяет
позицию по собственной оценке.

**Position Supervisor** — наблюдение фактического состояния конкретной
StrategyPosition; не владелец Strategy/Exit.

**Strategy Monitor** — read-model/monitoring представление состояния exact
Strategy version × symbol × direction. Он не определяет universe и не создаёт
trading policy.

**MFE (Maximum Favorable Excursion)** — максимальное благоприятное для
направления Strategy отклонение цены/результата от Entry за выбранный lifecycle
интервал. Единицы и учёт комиссий должны указываться явно.

**MAE (Maximum Adverse Excursion)** — максимальное неблагоприятное для
направления Strategy отклонение от Entry за выбранный lifecycle интервал.
Единицы и учёт комиссий должны указываться явно.

**Analyst** — постфактум-аналитика и research без торговых прав.

**StrategyCoinFit** — strategy-specific историческая/исследовательская оценка
пригодности symbol для exact Strategy version. Принадлежит Analyst/research и
не является Dispatcher market rating.

**CoinMarketRating** — strategy-agnostic оценка объективного состояния symbol,
которую может публиковать Dispatcher только по отдельно утверждённой формуле.
Она не говорит, выгодна ли конкретная Strategy.

**Counterfactual trade / псевдосделка** — аналитическая моделируемая сделка,
которая могла бы быть открыта по Strategy, но не стала real Execution по явно
сохранённой причине, например INSUFFICIENT_AVAILABLE_FUNDS или
EXCHANGE_POSITION_OWNERSHIP_CONFLICT. Не резервирует капитал, не получает
physical slot claim и не имеет Exchange mutation rights.

**Исследование / research** — получение доказательств. Не канон и не Strategy.

**R1** — историческая, **RETIRED 2026-10-26**, label прежней owner-approved L5-3 Strategy Candidate и её exact historical implementation contract. R1 более не является текущим Strategy/Entry/Exit implementation target; прежняя `r1_five_symbols` StrategyActivation деактивирована. Исторический контракт сохраняется в `TRADING_CONTOUR §1.10`, evidence и research lineage — в `RESEARCH_COMPUTE §19`, но не переиспользуется как policy новой Strategy и не даёт ни MICRO_LIVE, ни LIVE rights.

**Evidence / доказательный материал** — результат исследования/runtime-наблюдения.

**Канон** — только явно утверждённые владельцем активные документы и точная
owner-approved Strategy version.

# 13. Капитал и lifecycle

**Atomic capital reservation** — техническая атомарная фиксация части
проверенного доступного капитала внутри real Entry admission до ACCEPTED и до
Exchange mutation. Она выполняется в одном all-or-nothing admission contract с
physical slot claim: отсутствие capital reservation не может оставить durable
slot claim. Не является отдельным торговым слоем и не ранжирует Strategy.

**First-come-first-served capital V1** — если несколько независимых Entry
конкурируют за ограниченный капитал, право получает первый успешно завершивший
atomic reservation. При нехватке средств real Execution не создаётся.

**POSITION_WITHOUT_EXIT_OWNER** — critical lifecycle fault: подтверждённая
StrategyPosition не имеет подтверждённого exact ExitPlan binding/Exit Engine
claim.

`CAPITAL_RESERVATION_STUCK` — lifecycle fault: reservation не может быть
безопасно финализирована/освобождена из-за неизвестного или несогласованного
order/fill state и требует reconciliation.

`POSITION_WITHOUT_CONFIRMED_INITIAL_PROTECTION` — critical lifecycle fault:
real StrategyPosition существует, но обязательная owner-approved initial
protection не подтверждена на Exchange.

**Initial protection / loss-containment contract** — owner-approved Strategy
policy, ограничивающая риск real position независимо от экспериментального
dynamic Exit. Exact stop/граница не является global default.

**Terminal loss-containment/close path** — заранее доказуемый путь, который
может привести real position к ограниченному риску/flat state без изобретения
новой trading policy. Для real Strategy хотя бы один такой путь обязателен.

**Emergency policy** — заранее утверждённая часть `lifecycle_policy`/
protection-failure contract, задающая, какое техническое действие разрешено при
конкретном operational fault. Наличие execution command `EMERGENCY_CLOSE` само
по себе policy не создаёт.

`owner kill` — явный owner control, запрещающий/останавливающий mutation в
заданном contract. Сам по себе не означает автоматический close уже открытой
позиции.

UNIVERSAL_ENTRY_OBSERVER_RUNTIME_ERROR — operational fault: Universal Entry
observer поймал runtime exception, из-за которого текущий observer epoch /
Strategy evaluation не может считаться успешно завершённым. Fault сохраняется
durable независимо от перезаписываемого status.json; следующий успешный epoch
не имеет права молча удалить/resolve эту запись. Повтор того же fault может
агрегироваться через occurrence_count/last_seen_at. Закрытие требует явного
operator/owner resolution; сам fault не создаёт Entry/Exit/Exchange mutation.

**Critical fault delivery** — durable механизм доставки critical operational/
lifecycle fault владельцу: alert/event с retry, acknowledgement либо explicit
escalation state. Наличие записи только в UI/read-model не считается доставкой.

**OWNER_WAIVED_FOR_P90_PORTAL_MICRO_LIVE** — отдельный durable LIVE-arm
evidence status, **не** `PASS`: OWNER DECISION 2026-10-30 разрешает только
exact P90 REAL v3 MICRO_LIVE scope из `TRADING_CONTOUR §4.7` временно arm при
`critical_delivery.configured=false`, пока владелец работает через
аутентифицированный Dashboard portal и внешний `OWNER_WEBHOOK` отложен.
Token валиден только для exact двух P90 Strategy IDs/version и их пяти символов,
при active `cripta-dashboard.service` и отсутствии текущих `ENTRY_BLOCKER`
для допускаемого scope по `TRADING_CONTOUR §4.13`. Historical fault/delivery
backlog не является самостоятельным gate; stake/leverage/caps проверяются
отдельным `MICRO_LIVE_LIMITS`. Token не означает доставку, не отключает durable
fault/delivery/retry/ack/escalation и не переносится на другой Strategy/version,
symbol cohort, увеличенный риск или расширенный LIVE scope.

**DASHBOARD_INBOX** — отдельный от `OWNER_WEBHOOK` durable delivery channel для
`UNIVERSAL_ENTRY_OBSERVER_RUNTIME_ERROR` severity `ERROR`: запись в БД имеет
`PENDING` до подтверждения браузером фактического показа в центральной панели
«События системы». Успешная выдача API без показа не считается доставкой.
Подтверждение показа без отдельного клика оператора переводит delivery в
`ACKNOWLEDGED` (receipt уровня отображения, **не** operator resolution);
отсутствие такого receipt к deadline -> `ESCALATION_REQUIRED`; запись исходного
fault остаётся `OPEN` до отдельного явного решения оператора. Этот channel
не отправляется через `OWNER_WEBHOOK` и не назначает торговых прав.

`mainnet gate` — технический execution gate, разрешающий или запрещающий
реальную Exchange mutation. Не является Entry/Exit policy и не заменяет
StrategyActivation/execution permission.

`fail-closed` — обязательное поведение при missing/unknown/stale/unsupported
required state: не придумывать default и не продолжать опасную activation/
decision/dispatch/mutation; блокировать действие, сохранить evidence и требовать
reconciliation/исправление.

**reconciliation** — восстановление exact фактической истины между durable
lifecycle state и Exchange после unknown/ambiguous/stale результата. До
reconciliation нельзя освобождать ownership/capital или повторять mutation по
догадке.

**fee-aware break-even / безубыток** — уровень защиты около Entry, цель
которого — не зафиксировать текущую накопленную прибыль, а не допустить обычный
выход позиции в минус после учёта явно заданных комиссий и утверждённого
технического резерва. Strategy-owned автоматическое правило по-прежнему требует
явного ExitPlan и не имеет глобального numeric default. Отдельная явная
owner/operator-команда Dashboard `break_even` является control-plane action, а
не Strategy rule; её current R1 MICRO_LIVE contract определён TRADING_CONTOUR
§4.8.1.

**hedge** — Strategy-owned lifecycle policy противоположной экспозиции.
Сам термин не означает Exchange hedge-mode. Реальное исполнение требует exact
request/reservation/slot lineage, capital accounting и совместимый Exchange
position-mode contract. В текущем one-way contract same-symbol hedge unsupported
и обязан fail-closed; встречный order не может молча считаться hedge.

**Observation Replay Contour / observation-contour replay** — causal historical
воспроизведение полного strategy-agnostic наблюдательного pipeline:

~~~text
historical market events
-> MAYAK production feature semantics
-> MAYAK quality / continuity
-> Dispatcher V2 production builders
-> MarketObservationAlert stage
~~~

Граница replay заканчивается до Strategy. Observation Replay Contour не создаёт
StrategySignal, EntryDecision, ExitDecision, ExecutionRequest и Exchange
mutation. Account/trading-capacity state не входит в обязательный market replay
и может присутствовать только как отдельно предоставленный causal technical
input.

Alert stage является обязательной частью полного contour, но отсутствие
owner-approved alert generation policy означает `NO_POLICY`: replay не имеет
права придумывать thresholds, severity или alert из самого факта наличия
market/quality evidence. Явно предоставленный causal MarketObservationAlert
может быть воспроизведён как observation fact; автоматическая генерация
разрешена только exact owner-approved policy/version.

**NO_POLICY** — fail-closed статус stage, для которого архитектурное место и
контракт существуют, но decision/generation policy не утверждена. `NO_POLICY`
не равен `NO_DATA`, `NORMAL`, `NONE` или отсутствию stage.

# 14. Качество данных

`NO_DATA`, `UNKNOWN`, `STALE`, `PARTIAL` — реальные состояния качества.
Их нельзя превращать в ноль, `NONE`, neutral или safe.

# 15. Runtime / release / validation terms

SHADOW — режим decision/lifecycle логики без права создавать real Exchange
mutation.

LIVE EQUIVALENCE — доказанное соответствие production live path проверенному
SHADOW/replay/test path по semantics, inputs, policy lineage, consumer behavior
и execution contract. Не равно «тесты прошли».

MICRO_LIVE — owner-approved ограниченный real execution этап после LIVE
EQUIVALENCE с отдельными limits/gates/evidence.

LIVE — owner-approved режим реальной Exchange mutation после выполнения
обязательного LIVE-arm readiness contract. DEPLOY, service liveness или
mainnet-capable code сами по себе не означают LIVE.

**Runtime liveness verified** — доказано, что expected service/process запущен,
не падает и публикует ожидаемый heartbeat/read-model. Это не доказывает
правильность behavior на требуемом lifecycle scenario.

**Runtime behavior verified** — на фактическом runtime path доказано заявленное
поведение конкретного contract/scenario с causal evidence. Нулевая выборка,
отсутствие позиции или просто faults=0 не является behavior verification.

**RUNTIME VERIFIED** — umbrella-статус, который нельзя писать как одиночное YES
без указания dimensions. В status matrix отдельно указываются LIVENESS и
BEHAVIOR.

runtime_build_ref — audit identity реально загруженного runtime artifact/source
commit/build.

**Dashboard presentation/read-model release** — отдельный verified
release operator-facing Dashboard presentation assets и строго read-only
projection/aggregation code. Он не меняет auth/control/trading semantics и
может обновляться без остановки реальной торговли; read-only backend change
может требовать restart только Dashboard service.

**DASHBOARD_UI_COMMIT** — exact verified Git commit, из которого загружен
current Dashboard presentation/read-model bundle. Это отдельная identity и она
не заменяет `INSTALLED_COMMIT` / `LOADED_COMMIT`.

**OPERATIONAL_DELTA_COMMIT** — verified Git commit, из которого точечно
применён отдельный production file/unit/config без полного package/release
deploy. Он не заменяет `INSTALLED_COMMIT` и не превращает mixed operational
state в единый release identity. Для нескольких одновременных delta указывается
полный набор `OPERATIONAL_DELTA_COMMITS` + exact affected paths.

**Implementation pass Pn** — временная нумерация проходов разработки/
стабилизации; не слой архитектуры и не торговый термин.

Process-state vocabulary для development/research/compute/install:

- **PREPARED** — код/задача/запуск подготовлены, но фактическое выполнение ещё не доказано;
- **RUNNING** — реальный worker/process подтверждён текущим runtime evidence;
- **COMPLETE** — конкретная операция/расчёт завершены успешно и результат проверен;
- **FAILED** — процесс упал/убит либо результат неполон/некорректен;
- **BLOCKED** — выполнение запрещено gate/каноном либо отсутствуют обязательные данные/transport/условия.

Эти process-state terms не заменяют META evidence/status vocabulary
`CHECKED HERE / NOT CHECKED HERE / FINDING / RESEARCH RESULT / OWNER DECISION /
CANON / IMPLEMENTED / DEPLOYED / RUNTIME VERIFIED`.

Operation/capability vocabulary:

- **CAPABILITY_ID** — стабильный semantic identifier узкой capability family;
  это не shell wildcard и не доказательство, что capability физически внедрена.
- **COMMAND_SCHEMA** — проверяемая форма вызова: executable/subcommand,
  допустимые flags, типизированные dynamic arguments, actors, roots/targets и
  output/time bounds.
- **ACTOR_MISMATCH** — вызов сформирован или выполнен не тем canonical Unix/DB/
  service actor, которого требует operation. Не равен отсутствию прав у
  правильного actor.
- **COMMAND_SCHEMA_REJECTED** — tool/parser отклонил форму вызова до целевой
  операции. Не равен Unix `EACCES`, DB grant denial или project prohibition.
- **SENTINEL_POLICY_GAP** — доказано отсутствие минимальной current SentinelX
  capability для уже разрешённой exact operation при существующем штатном
  admin route. Не равен автоматическому разрешению менять policy.
- **UNIX_PERMISSION_GAP** — правильный effective Unix actor достиг host, но
  exact path/ACL/sandbox не допускает требуемую операцию.
- **DB_GRANT_GAP** — правильная доказанная PostgreSQL role достигла DB, но
  actual grant/ownership не допускает canonical operation. `SELECT` другой
  роли или fixture этого не доказывает и не опровергает.
- **SECURITY_POLICY_CHANGE_REQUIRED** — требуемая capability отсутствует и её
  добавление/расширение является отдельной administrative mutation; одного
  denial недостаточно для такого решения.
- **SECURITY_DENIED_EXACT_PATH** — явный security denial прекращает exact
  actor/tool/transport/payload path без автоматического retry или обхода; он не
  является global hard stop для независимой разрешённой работы.
- **OUTCOME_UNKNOWN** — неизвестно, исполнилась ли mutation; до reconciliation
  повтор запрещён.
- **STOP_OPERATION**, **STOP_RELEASE**, **TERMINAL_HARD_STOP** — соответственно
  остановка exact operation, запрет release до PASS и доказанная невозможность
  обязательной зависимой задачи. Эти состояния не взаимозаменяемы.

`TOOL_TRANSIENT`, `APPLICATION_BLOCKED`, `OWNER_ACTION_REQUIRED`, `COMPLETED`,
legacy evidence tokens `SECURITY_DENIED`/`BLOCKED_UPSTREAM_OPENAI` и их точные
переходы принадлежат DEVELOPMENT_RELEASE §19.6.3–19.6.4. Термины словаря не
выдают полномочия и не заменяют operation/actor/capability evidence.

**Architecture capability** — требуемая системная способность с exact owner,
contract, consumer/provider path и доказательством реализации.

**Architecture capability gap** — состояние, когда ранее требуемая capability
удалена/ослаблена/перенесена, но новый owner, contract, implementation или
consumer path отсутствует/не доказан. Это Hard Stop до owner decision/canon.

**Owner-controlled real execution smoke-test** — explicit owner-triggered
diagnostic real order used to prove the production Execution/private-runtime ->
Exchange mutation/fill/protection path. It is not StrategySignal,
EntryDecision, EntryExecutionRequest or StrategyPosition evidence and is not
counted as Strategy performance.

**owner_controlled_live_test** — exact runtime source marker for the current
implementation of the execution-only diagnostic command.

**Owner-controlled full-contour REAL diagnostic** — explicit authenticated
owner-triggered diagnostic run with a dedicated diagnostic Strategy identity.
Only the initial fact `OWNER_FULL_CONTOUR_TRIGGER` is operator-originated;
StrategySignal, strategy_attempt, EntryDecision, EntryExecutionRequest,
StrategyPosition and Exit decisions are created by their ordinary production
owners. The run uses fixed bounded diagnostic risk, is excluded from P90
performance/research semantics and never impersonates a P90 Strategy signal.

**OWNER_FULL_CONTOUR_TRIGGER** — exact control fact consumed only by the
dedicated full-contour diagnostic EntryPlan. It is not a P90 market fact,
not a P90 Entry condition and cannot be created autonomously.

# 16. Запрещённые/исторические обозначения

**M3** — ошибочный исторический артефакт голосового распознавания слова
`Entry`. Самостоятельного смысла, таймфрейма, Strategy или математической
семантики не имеет. В новом коде, документации и исследовании не использовать.

**H4** — не использовать как замену H3.

**«верх H3», «низ H9», «линия H3/H9», «h3_edge»** без уточнения физического
объекта считаются неоднозначными. Нужно указывать конкретную граничную зону,
внутреннюю/внешнюю границу, рабочий диапазон или точную метрику.


# 17. Filesystem contours

**SOURCE contour / SOURCE_ROOT** — опубликованный source-контур проекта.
Current server target: `/srv/cripta/source_checkout`, synchronized mirror
GitHub `main`. Не является live runtime и не принимает research outputs.

**RUNTIME contour / RUNTIME_CODE_ROOT** — физический контур executable
production release composition. Target root: `/srv/cripta/runtime`. Runtime
может иметь отдельные approved state/report roots (`/var/lib`, shared reports),
но executable code не должен зависеть от research contour.

**RESEARCH contour / RESEARCH_ROOT** — физически изолированный контур
исследований на data-disk. Target root: `/data/cripta/research`. В нём живут
research worktrees, source snapshots, run outputs, temporary files, manifests и
caches. Research не получает trading mutation rights из-за расположения здесь.

**Research source snapshot** — сохранённый до запуска exact набор
result-affecting source bytes/provenance, достаточный для воспроизведения
исследовательского расчёта даже если исходный worktree позже удалён.

**ARCHIVE contour / ARCHIVE_ROOT** — historical/offload storage
`/data/cripta/script_archive`. Архив не является current source, runtime или
research execution root.

# 18. Exchange-time / operator-alert terms

**STALE_LIVE_ARM_RETIREMENT** — смена состояния старой release-bound LIVE-arm
сессии ACTIVE -> CLOSED после доказанной отсутствующей Exchange exposure и
незавершённых локальных операций в exact scope, с immutable audit evidence.
Это НЕ перенос разрешения на новый release и НЕ новый owner arm.

**Bybit Time Calibration** — fresh observation of Bybit public server time
bound to a local monotonic midpoint. It is used to construct authenticated
Bybit timestamps without requiring the host wall clock to be numerically equal
to Bybit. Host-vs-Bybit offset remains diagnostic telemetry.
A Bybit probe RTT covers remote network/CDN, TLS and HTTP processing; it is
not a measure of local NTP clock drift. Use UTC epoch timestamps, NTP for host
clock, official Bybit time calibration at the mutating safety boundary, and
fail-closed RTT evidence. Do not set host system time from a remote HTTP reply,
do not infer shared datacenter or Bybit NTP peers from server location, and do
not silently loosen the calibrated RTT safety limit. Each RTT refusal logs the
per-attempt measurements and exact configured Bybit REST endpoint; it is not
proof of clock desynchronization.

**PRE_MUTATION_SAFETY_BLOCK** — deterministic refusal before an Exchange
mutation is sent because a required execution-safety prerequisite cannot be
proved. It is not an ambiguous Exchange mutation. For Entry it releases the
pre-exchange reservation/slot through the non-ambiguous failure path and may
disarm new Entry.

**EXCHANGE_MUTATION_BARRIER** — state in which a mutating Exchange request may
have been sent but exact exchange outcome is not yet deterministic locally.
Requires fail-closed reconciliation/recovery and must never be used merely for
a pre-send clock/calibration refusal.

**Operational audible alert** — Dashboard notification emitted for an
operator-relevant state transition such as mainnet Entry gate `OPEN -> OFF`
or appearance of a new open `CRITICAL` lifecycle fault. Routine accepted
PostOnly Entry orders and normal zero-fill cancellations are not operational
audible alerts.

## 31. Recovery terminology — OWNER DECISION 2026-10-08

**Exchange-authoritative current state** — fresh complete authenticated account inventory of open positions/orders and protection, independent of historical fills.

**Recovery epoch** — idempotent per-connector and per-account reconciliation with complete pagination, before/after delta, exchange evidence IDs and operator notification.

**HISTORICAL_OUTCOME_UNKNOWN** — verified absent current exposure but insufficient exchange execution evidence to reconstruct exact exit and net result after fees. The alert and accounting work persist without automatically blocking unrelated Entries.

**Scoped mutation ambiguity** — uncertain sent/possibly sent Exchange command whose restriction applies only to its proven affected identity/slot/account. Empty current exposure does not prove the command was never filled.


## 32. Storage / recoverability terminology — OWNER DECISION 2026-10-16

**CRIPTA_IRREPLACEABLE_DATA** — data/evidence whose exact future reconstruction
is impossible or not sufficiently guaranteed for CRIPTA audit, recovery or
decision explanation. It remains durable while required, but need not remain in
hot PostgreSQL forever; verified cold archive is allowed.

**EXTERNAL_RECONSTRUCTIBLE_DATA** — approved external data that can be reacquired
for the required range with exact source semantics and provenance. Permanent
local retention is not required by default.

**EXTERNAL_NON_RECONSTRUCTIBLE_DATA** — externally observed facts for which exact
later reacquisition is unavailable or not sufficiently guaranteed. Preserve
only the compact exact facts/events justified by audit or analytics value.

**DERIVED_RECOMPUTABLE_DATA** — data deterministically reproducible from retained
canonical facts plus exact versioned code/config/provenance. Duplicate long-term
full representations are prohibited unless one copy is separately required as
event-linked audit evidence.

**HOT_OPERATIONAL_DATA** — full recent telemetry/current context required for
live observation, recent diagnostics and restart/recovery. For high-frequency
market telemetry the canonical default maximum HOT retention is 24 hours unless
the owner separately approves a longer full-fidelity window.

**Canonical analytical representation** — compact causal strategy-agnostic
history used for long-horizon replay/research. In multi-venue operation it
preserves minute, venue/source, symbol, objective facts/features,
quality/freshness and exact provenance/version identity without requiring
permanent raw-trade/order-book archives or duplicate full MAYAK/Dispatcher
payloads.

## 33. Venue / market-source / trading-account terminology — OWNER DECISION 2026-10-16

**Venue / venue_id** — stable CRIPTA identity of the physical trading
venue/protocol where an instrument exists. Includes centralized exchanges and
approved decentralized/on-chain venues. Venue is broader than the legacy word
Exchange.

**MarketSource / market_source_id** — exact strategy-agnostic source identity for
public/objective market facts. It preserves provider/origin semantics and
provenance. Several TradingAccounts on one Venue normally consume one shared
MarketSource; different providers for the same Venue are distinct MarketSources
until equivalence is proved.

**InstrumentIdentity / instrument_id** — stable CRIPTA identity of one exact
tradable/observable instrument within its Venue/product semantics. A raw symbol
string alone is not guaranteed to be globally unique. DEX identity may require
chain/network/protocol/pool semantics.


**CRIPTAUser / cripta_user_id** — независимая от биржи внутренняя identity пользователя CRIPTA, определяющая границу доступа к принадлежащим ему TradingAccounts, настройкам и приватной статистике. Не равно Bybit MAIN/SUB, provider UID, AccountConnector, API key или Unix actor. Нынешнее единственное пользовательское окружение — исходный случай; multi-user capability ещё не реализована (ARCH §49.7).

**TradingAccountOwnership** — авторизованная и аудируемая связь одного текущего CRIPTAUser с конкретным TradingAccount. Один CRIPTAUser может иметь множество счетов на разных Venues. Биржевой `parentUid`/MAIN и создатель записи (`created_by`) не определяют этого внутреннего владельца. Смена ownership сохраняет историческую атрибуцию. Дата-модель/хранилище ownership ещё не реализованы.

**TradingAccount / trading_account_id** — stable opaque CRIPTA identity for one
exact private execution account, CEX main/subaccount or approved on-chain wallet
execution identity. It is not Venue, account type, API key, credential name,
BYBIT:UNIFIED or another descriptive composite.

**external_account_ref** — provider-side account/subaccount/wallet reference
used as provenance when available. It does not replace trading_account_id and
must not expose secrets.

**AccountConnector / account_connector_id** — versioned/runtime connection
identity authorized to obtain private state and/or perform permitted mutations
for one TradingAccount. Credential rotation/replacement does not change
trading_account_id.

**StrategyExecutionBinding** — durable/effective mapping from one
StrategyActivation + ExecutionLeg to one exact TradingAccount for REAL
execution. The binding is execution placement/configuration, not StrategyCard
trading logic.

**ExecutionLeg** — named physical execution leg of a StrategyActivation. Normal
single-venue execution has PRIMARY. Multi-leg Strategy may have LEG_A/LEG_B/etc.
The term alone does not define hedge/arbitrage policy.

**DEDICATED_STRATEGY account isolation** — default REAL allocation model where
one TradingAccount is not concurrently shared by independent REAL
StrategyActivations. One Strategy may own several accounts through distinct
ExecutionLegs.

**SUBORDINATE_DIAGNOSTIC account allocation** — exact exceptional
StrategyExecutionBinding allocation mode for the owner-controlled full-contour
REAL diagnostic only.  It may coexist with one exact parent P90 REAL v3
`DEDICATED_STRATEGY` binding on the same TradingAccount because the diagnostic
is a temporary subordinate verification capability rather than an independent
normal Strategy allocation.  It does not authorize generic shared accounts,
cross-Strategy capital pooling, internal netting, fallback routing or a second
independent dedicated owner.  Exact scope and lifetime are owned by
TRADING_CONTOUR §4.8.2 / §7.3 and ARCH §7.1.

**CrossVenueMarketContext** — derived strategy-agnostic context combining facts
from several Venue/MarketSource identities while preserving contributor
lineage, quality and freshness. It never replaces the underlying venue facts.

Existing **Exchange** remains the execution/provider term for a centralized
exchange adapter and exchange-authoritative private truth. Where a rule applies
to CEX and DEX alike, Venue is the broader canonical term.

Existing **Exchange position slot** is now understood as exact
TradingAccount-scoped physical inventory:
TradingAccount + product/category + InstrumentIdentity + position-mode identity.


**Independent Strategy copy / Create based on** — creation-time copy of a
Strategy configuration into a *new strategy_id* with independent immutable
versioned policy/configuration, financial results and authorization. Parent
origin is audit lineage, not runtime inheritance; an unchanged copy may differ
only by allowed instrument universe or account assignment.

**Strategy fan-out** — one approved EntryPlan selecting multiple eligible
StrategyExecutionBindings for independent, account-scoped execution. It is
neither shared-account netting nor cross-Venue atomic execution.

**Strategy capacity** — Strategy-owned limits on allowed instruments,
concurrent positions and directional sides. The physical slot remains exact
TradingAccount + instrument/product + position-mode/side scoped; no implicit
one-position-per-Strategy limit exists.

**Release readiness / READY_FOR_OWNER_ARM** — verified technical/pre-arm
evidence for the exact deployed release and intended Strategy/account scopes.
It is *not* ACTIVE LIVE-arm and never enables new REAL Entry. OWNER ARM is
explicit and rechecks freshness at action time.

## 34. Research measurement contract / analytical cube — OWNER DECISION 2026-10-18

**Research Measurement Contract** — канонический для исследования способ определения физической величины, формулы, единицы измерения, числителя/знаменателя, normalizer, окна и времени доступности. Единственный procedural owner — `RESEARCH_COMPUTE §21`; словарь не дублирует формулы.

**Per-Instrument Feature** — наблюдаемая или производная feature одного exact `InstrumentIdentity`, `MarketSource`, периода, окна и версии алгоритма. Общая формула не означает общую нормализацию, распределение, порог или торговую интерпретацию для разных монет.

**Analytical Cube / аналитический куб** — многомерное представление с обязательными осями Instrument × Time × Indicator и сохраняемыми source/venue, quality, direction, formula/window version, provenance и causal timing; допускает сравнение, но не автоматическое усреднение значений по монетам.

**Feature Passport** — версионированная регистрация measurement contract и QC/evidence для точной пары инструмент × индикатор × версия × data scope. Статус `RESEARCH-READY` присваивается отдельно по каждой паре только после gate из `RESEARCH_COMPUTE §21.6`. Не равен торговой готовности, Strategy policy или LIVE.

**Coin capacity / ёмкость монеты** — не один универсальный знаменатель, а семейство строго типизированных мер конкретной монеты: капитализация, торговый оборот, доступная глубина и другие независимо определённые физические величины. Всегда называть exact kind/source/units/time; это не общая ликвидность крипторынка.

## 35. Instrument research history / coin reference view — OWNER DECISION 2026-10-21

**InstrumentResearchRecord / запись исследования инструмента** — долговечный compact, отдельно versioned evidence-result для одного exact InstrumentIdentity и одного exact research run/scenario/period. Содержит методику/параметры, размеры выборок, комиссии/номинал, положительные и отрицательные закрытия и чистый P&L, hard stops, QC, provenance и ограничения, **даже если raw research inputs позже удалены**. Это не торговое правило, не прогноз прибыльности и не StrategyCard.

**InstrumentResearchLedger / история исследований монеты** — логический неизменяемый/версионированный справочный ряд InstrumentResearchRecord, включая отрицательные и частично завершённые эксперименты. Привязка по exact instrument/venue, а не только ticker string. Не равен live trade ledger и аналитическому кубу market indicators.

**InstrumentResearchCardView / раздел исследований карточки монеты** — read-only UI/read-model проекция summary + chronological records из InstrumentResearchLedger; отражает результаты, а не исполняет Entry/Exit. Источник истины по цифрам остаётся в Research evidence registry. Физическое DB/API/UI размещение до отдельного implementation decision не считается существующим.

**REPRODUCIBILITY_LIMITED** — запись сохраняет проверенные конкретные цифры и методику, но независимое переисполнение невозможно/непроверено из-за отсутствующих исходных данных либо исходного кода. Не означает QC PASS на новом периоде.

Content/retention и mandatory registration: RESEARCH_COMPUTE §23; storage/projection boundaries: ARCH §48, §51.

**Git-versioned InstrumentResearchLedger primary store** — единственный долговечный исходный JSON в текущем GitHub main, точный путь `operations/dashboard/instrument_research_catalog.json`; Dashboard snapshot является только read-only consumer. Решение — ARCH §51 / INDEX §48, published registration — RESEARCH_COMPUTE §23. Наличие файла в ветке или runtime не означает регистрацию без публикации в main.

## 36. P90L90 independent RAW H9 research terminology — OWNER DECISION 2026-10-24

**P90L90** — исследовательский 90-дневный контур для пяти exact Bybit instruments за `[2026-05-18T00:00:00Z, 2026-08-16T00:00:00Z)`; не StrategyCard, не LIVE-arm и не версия прежнего 29-дневного research.

**RAW H9 Union Span** — знаменатель нормализованной глубины L5-3, охватывающий объединённые RAW high/low экстремумы двух независимо завершённых компонент H9-5m/H9-15m. Формула и условия применимости принадлежат исключительно `RESEARCH_COMPUTE §22.1`; это НЕ прежний H9 working-range denominator из §22.

**FIXED90** — hindsight/in-sample фильтр по фиксированной медиане ширины L5-3 за весь объявленный P90L90 window, `LOOKAHEAD=YES`.

**PREV7D** — причинный фильтр ширины L5-3 по медиане семи полностью завершённых предыдущих UTC calendar days.

**SECOND48 / Strategy-scoped Hard-Stop Embargo** — настраиваемое правило `Strategy.lifecycle_policy`, при котором два (или заданное число) фактически зафиксированных катастрофических `HARD_STOP` в указанном скользящем UTC-окне запрещают только **новые** Entry на заданную продолжительность. Область счётчика и deadline — точная Strategy ID+Version+Fingerprint, общая для её символов и LONG/SHORT, независимая от другой Strategy и её TradingAccount. Открытые позиции не закрываются. Старый единый пяти-монетный исследовательский SECOND48 и две самостоятельные Strategy — разные модели. Настройки и владелец семантики — исключительно `TRADING_CONTOUR §7.6` (OWNER DECISION 2026-10-28); изменение параметров требует новой immutable StrategyVersion и исследования, не перезаписи карточки.

**RAW Boundary Crossing Candidate** — исследовательское событие первого пересечения RAW-границы L5-3 соседними записями public trades; само по себе не доказывает ни отправку ордера, ни подтверждённое исполнение.

Детальная методика, TP/SL/Exit, комиссии, QC и разделение старой/новой research версии: `RESEARCH_COMPUTE §22/§22.1`. Глоссарий не является вторым владельцем их параметров.

## 37. P90L90 full 90-day warmup and 10-day analytics — OWNER DECISION 2026-10-24

**P90L90_90D_WARMUP_V2** — отдельная исследовательская версия §22.2, для которой все 90 календарных суток `[2026-05-18T00:00:00Z, 2026-08-16T00:00:00Z)` обязаны быть причинно готовы с первого дня. Это НЕ переименование сохранённых `P90L90_EXIT_V1_2` / `COMMON82` / частичного `EXTENDED_FIXED90`.

**ATR200 warmup** — торговые public-trade архивы *до начала исследуемого окна*, служащие только причинному посеву Wilder ATR200 и закрытых L5/H9-5m/H9-15m состояний. Минимум проверяемого входного диапазона — May 8–17 UTC, с более ранним стартом при обнаружении недостающей полноты; точная готовность определяется §22.2, а не календарным предположением.

**PREV7D/90D** — предыдущие семь **полностью завершённых** UTC дней ширины L5-3 для каждого дня оценки; для 18 мая требуется полнота 11–17 мая. **FIXED90/90D** — медиана всего оценочного 90-дневного окна, `LOOKAHEAD=YES`.

**10D disjoint bin / rolling 10D** — соответственно девять непересекающихся UTC окон по 10 суток от 18 мая и ежедневное скользящее 10-дневное окно. Realized model net относится к UTC времени **закрытия**, а не открытия; censored исключены из реализованного PnL. Первое — аддитивная разбивка, второе — перекрывающаяся диагностика, которую нельзя складывать как независимые интервалы.

Версия, ATR seed, исходные файлы и итоговые журналы принадлежат `RESEARCH_COMPUTE §22.2`; торговые Strategy/LIVE контракты не меняются.


## 38. P90L90 lineage versus executable release — OWNER DECISION 2026-10-28

**P90_DATA_LINEAGE_ID** — stable, immutable, audited identity of one exact five-symbol P90L90 causal 5m/15m market fact lineage and its restart-boundary seed evidence. Not an alias of GitHub `main`, `source_commit`, `INSTALLED_COMMIT` or `LOADED_COMMIT`.

**PRODUCER_RELEASE_COMMIT** — exact Git release of the code that actually wrote an individual newly committed P90 market fact or checkpoint generation. Historical rows retain their original persisted `source_commit` as origin evidence, without rewriting to another SHA.

**P90_LINEAGE_COMPATIBILITY_ATTESTATION** — durable, versioned and append-only checked mapping from one `P90_DATA_LINEAGE_ID` and its verified original source digest/schema to one exact verified loaded release and compatible causal consumer contract. Neither a successful source sync nor a newer code SHA alone is proof of compatibility.

**P90_LINEAGE_COMPATIBILITY=PASS / NOT_VERIFIED / BLOCKED** — evidence status for the exact data lineage plus loaded release. `PASS` requires the stored signed-off compatibility record, immutable data/geometry verification and approved source/actor/CI/runtime checks; no status automatically grants PAPER, REAL or LIVE.



## 39. Shared Closed Candle Source — OWNER DECISION 2026-10-28

**Canonical Closed Candle Store** — единственное рабочее физическое хранение
точных verified fully-closed OHLCV market bars: `analytics.closed_candles`;
ключ `market_source_id + instrument_id + timeframe + closed_at UTC`.
Поставщик — MarketSource-adapter наблюдательного контура, потребители —
MAYAK/Dispatcher/Strategy/Entry/Exit. Legacy 17,995 P90 свечей —
неизменяемый historical audit exception, а не второй рабочий writer.

**Candle Warmup Contract** — вычисленная для конкретного immutable
StrategyCard/EntryPlan/ExitPlan полная потребность в исторических закрытых
свечах, включая H9, L5-3, ATR, PREV7D и прочие утверждённые окна.
History загружается on-demand из approved MarketSource, не ждёт накопления
живых баров. Проверка полноты/порядка/provenance — обязательна.

**Native Epoch Boundary** — явно доказанный переход после
pause/restart/gap: historical bars позволяют восстановить geometry, но
не заменяют пропущенные `publicTrade execId/seq`. Новые Entry
допустимы лишь после фактического нового native cursor и независимых
position/pending/reconciliation gates. Старый checkpoint сохраняется.

## Release Controller — OWNER DECISION 2026-10-30 / 2026-11-03

`Release Controller` — постоянный узкий management-plane entrypoint для проверенного exact GitHub-main deploy; один разрешённый SentinelX command не означает произвольный sudo, выбор SHA или OWNER ARM. Он принимает только отдельно аутентифицированную однократную заявку и различает два fail-closed purpose: `EXACT_VERIFIED_SOURCE_RELEASE` для full application/trading runtime и `DASHBOARD_PRESENTATION_RELEASE` для independent presentation/read-model Dashboard bundle. Второй purpose вызывает только canonical Dashboard UI verifier/deployer и не меняет `INSTALLED_COMMIT` / `LOADED_COMMIT`.

`RELEASE_REQUEST_APPROVED` — отдельно аутентифицированная однократная заявка для exact SHA, exact purpose, соответствующего baseline и nonce; это не разрешение MICRO_LIVE или OWNER ARM. Для `DASHBOARD_PRESENTATION_RELEASE` baseline — current verified `DASHBOARD_UI_COMMIT`. `RELEASE_CONTROLLER_VERIFIED` — только после реализации, тестов, deploy и runtime evidence. Owner: DEVELOPMENT_RELEASE §50.5; tracking: Issues #288, #381.

**Dashboard Release Controller mode** — bounded mode того же permanent no-argument Release Controller, а не второй arbitrary deployment shell. Он может переключать только verified Dashboard presentation/read-model bundle по DEV §8.1 и сохраняет независимую `DASHBOARD_UI_COMMIT` identity.

## 40. REAL readiness control-plane terminology — OWNER DECISION 2026-11-02

**REAL Readiness Coordinator** — непривилегированный control-plane owner технической подготовки exact REAL scope. Ведёт durable state запроса, определяет required service profile через утверждённый execution route, вызывает только bounded broker, затем собирает существующие readiness/reconciliation/account/Exit evidence. Не является Strategy/Entry/Exit owner и не выдаёт OWNER ARM.

**Service Start Broker** — отдельный least-privilege OS control owner, которому разрешён только bounded `START` заранее допущенных CRIPTA systemd units при exact release identity. Не принимает arbitrary shell/unit, не делает restart/stop/permission repair, не имеет DB/Exchange/LIVE rights.

**REAL preparation operation** — idempotent owner-initiated technical operation from `REQUESTED` through checking/start/reconciliation/validation to `READY_FOR_OWNER_ARM` or `BLOCKED`. `READY_FOR_OWNER_ARM` retains the existing GLOSSARY meaning: technical status only, not trading authorization.

**Development-delegated OWNER ARM** — временный owner-approved authentication
source только для exact P90 REAL v3 stabilization scope: connected SentinelX
starts one reviewed static systemd ARM unit, which reuses the canonical
staged/final OWNER ARM workflow after fresh readiness. It is not readiness,
automatic resume, generic Unix permission, generic SentinelX permission or a
new financial transition owner. Exact scope/expiry: TRADING_CONTOUR §4.15.1;
physical rail: DEVELOPMENT_RELEASE §51.4.1.

## 41. Stable Control Core / Surgical Change terminology — OWNER DECISION 2026-11-04 (Issue #413)

**Stable Control Core** — защищённый детерминированный внутренний control-plane
kernel, владеющий каноническими runtime-состояниями, допустимыми переходами,
REAL authorization/gate invariants и typed failure semantics. Не является
новым торговым слоем, не содержит Strategy-specific policy и не выполняет I/O.
Authority и границы: ARCH §53.

**Core Event / Control Event** — типизированный факт/намерение, передаваемый
Stable Control Core адаптером/owner-компонентом. Event сам по себе не является
разрешением Exchange mutation и не даёт компоненту право обойти transition
table.

**Core Evidence** — типизированное доказательство текущего состояния внешнего
owner/adapter (например source/runtime/account readiness), которое Core может
использовать при переходе. Provider-specific payload не становится частью
Core contract.

**Control Action / Transition Decision** — детерминированный результат Stable
Control Core для exact current state + event + evidence + control policy.
Физическое применение action принадлежит approved transition store/adapter.

**Protected Surface / защищённая поверхность** — код/контракт, который для
текущей задачи доказан working и не принадлежит defect owner. Его изменение в
этом changeset запрещено без предварительного scope expansion.

**Surgical Change Rule / правило хирургического изменения** — процессный
контракт `ONE DEFECT -> ONE PROVEN OWNER -> ONE MINIMAL PATCH SURFACE` с
запретом opportunistic refactor/rename/move/global format cleanup и с
обязательным regression + diff audit. Owner процесса: DEVELOPMENT_RELEASE §52.

**CORE_CONTRACT_VERSION** — версия protected state/transition/invariant contract
Stable Control Core. Её изменение означает изменение Core semantics и требует
отдельного OWNER DECISION и canonical/release cycle; обычная Strategy/adapter
версия не меняет CORE_CONTRACT_VERSION.

## 42. Runtime availability / recovery terminology — OWNER DECISION 2026-11-04 (Issue #415)

**OWNER_AUTHORIZED / Owner Live Authorization** — durable exact-scope
разрешение владельца на REAL NEW Entry, созданное только explicit authenticated
OWNER ARM. Привязано к exact release/Strategy/version/fingerprint/
TradingAccount/Connector scope и не создаётся техническим recovery.

**TECHNICAL_READY / Technical Entry Readiness** — machine-owned readiness
runtime для NEW Entry. Может автоматически переходить READY/BLOCKED/RECOVERING
по свежему evidence и не является финансовым разрешением.

**EFFECTIVE_NEW_ENTRY** — derived результат Stable Control Core для нового REAL
Entry: OWNER_AUTHORIZED + Strategy authorization + TECHNICAL_READY + exact
release/account scope + отсутствие hard safety block.

**Runtime Recovery Supervisor** — control-plane adapter, наблюдающий
behavior-heartbeat/evidence и создающий bounded recovery operation. Не владеет
Strategy/Entry/Exit policy и не выдаёт OWNER authorization.

**Recovery Broker** — отдельный least-privilege OS capability для bounded
START/RESTART только reviewed exact-release allowlisted units по approved
RECOVERY_CLASS. Не является Service Start Broker §40 и не принимает arbitrary
shell/unit.

**RECOVERY_CLASS** — canonical recovery category сервиса: `SAFE_RESTART`,
`STATEFUL_RECONCILE_RESTART` или `MANUAL_ONLY`. Категория определяет допустимый
restart/reconciliation contract, но сама не даёт LIVE rights.

**automatic technical resume** — восстановление TECHNICAL_READY/derived
EFFECTIVE_NEW_ENTRY для того же уже OWNER-authorized exact scope после полного
recovery evidence. Не является новым OWNER ARM и запрещено при release/scope
change, explicit DISARM или unresolved hard-safety condition.


**OBSERVER_PREPARING** — ожидаемый ограниченный этап подготовки проверенной
рыночной истории перед новой рабочей epoch Observer. Status `PREPARING`,
`observer_ready=false`; UI «Подготовка данных · ожидайте / NOT READY».
Не runtime ERROR и не торговое разрешение. Конкретный progress и finite
attempt/deadline budget обязательны; исчерпание — `BLOCKED` с причиной.
Integrity/identity/continuity violations не маскируются этим статусом.
Owner contract: OBSERVATION_ANALYTICS §7.5.1 (2026-11-04).

## 43. Scoped Entry admission — OWNER DECISION 2026-11-04

**ENTRY_BLOCKER** — доказанное нарушение либо недоказанный обязательный
**текущий** proof, без которого нельзя корректно исполнить/защитить конкретный
Entry по TC §4.13. Обязательны reason, canonical owner, affected scope,
связь с текущей dependency, evidence/source/time/TTL и recovery criterion.
Это не синоним любого OPEN/ERROR/CRITICAL incident или непрочитанного сообщения.

**ENTRY_PREPARATION_WAIT** — ожидаемая ограниченная подготовка обязательных
фактов/синхронизации для текущего допуска. NOT READY с progress/deadline,
не ложный ERROR; исчерпание budget — BLOCKED с причиной. Для холодной истории
Observer конкретная проекция — `OBSERVER_PREPARING` (OBS §7.5.1).

**NON_BLOCKING_INCIDENT** — сохраняемая видимая проблема/repair task, для
которой доказано отсутствие препятствия текущему Entry рассматриваемого scope.
Severity, OPEN/RESOLVED и delivery/ack state остаются независимыми атрибутами.
Классификация не стирает history, не подделывает resolution/delivery, не
превращает неизвестную текущую exposure в безопасную и не даёт OWNER ARM.

**Affected scope для Entry admission** — минимальный доказанный набор текущих
attempts/symbol-slots/StrategyVersions/TradingAccounts/Connectors/shared
dependencies, затронутый недоказанным условием. GLOBAL требует основания из
TC §4.13.4; unrelated account/symbol не наследует запрет по общему fault count.

Уточнение OWNER DECISION 2026-11-04 (TC §4.13.5): закрытые сделки влияют
на новые Entry исключительно через фактические HARD_STOP события применимого
SECOND48 exact StrategyVersion. Другие причины закрытия, UNKNOWN и неполная
атрибуция/история/доставка не являются admission blockers. Для них не требуется
отдельный proof отсутствия влияния. Текущие exposure/команды/ресурсы проверяются
независимо; исторические ошибки остаются видимыми без подделки фактов.

**RECONNECTING (Observer transport)** — временная недоступность обязательного
публичного транспорта/REST audit с конечной политикой повторов, ready=false.
Это не proof continuity и не financial authorization. После budget exhaustion
публикуется реальная durable ошибка (OBS §7.7). OWNER ARM для affected required MarketSource/Strategy/TradingAccount scope
не допускается без обязательного доказательства; неисправность unrelated
Observer scope не является глобальным veto (TC §4.14/§4.18). Техническая
подготовка сама gate не открывает.

## 43.1 ClosedCandleCorrection — OWNER DECISION 2026-11-05

An immutable, explicitly reviewed repair record for one exact canonical closed
candle key, preserving its original values/provenance and confirmed replacement
values/provider evidence. Only an approved migration actor writes it. All shared
candle consumers read the same effective view; runtime neither edits originals
nor creates corrections automatically. It grants no trading permission and
never relabels or replays historical causal checkpoints. Owner: ARCH §58.

## 44. PostgreSQL-first Observer and source recovery — OWNER DECISION 2026-11-07

**Required Data Manifest (обязательный контракт данных потребителя)** —
точно перечисленные факты, которые необходимы текущему
`EntryPlan`/`ExitPlan`/MFE/аналитическому consumer: owner/reader,
физический PostgreSQL store/effective view, approved MarketSource/
InstrumentIdentity, symbol/timeframe либо native event type, UTC
boundary, lookback/seed, required count/continuity/TTL, provenance,
retention и способ bounded repair. Не является фильтром Strategy,
финансовым разрешением либо самостоятельным решением Observer.
Owner: ARCH §60.1; OBS §7.10.1; TC §4.18.

**PostgreSQL-first market readiness** — проверка и потребление уже
сохранённого canonical slice из production PostgreSQL **до**
необходимой догрузки по approved Bybit Public REST; результат
`READY/PREPARING/BLOCKED` относится к конкретной зависимости.
Не означает, что любая старая запись считается свежей или что
`analytics.market_minutes` может заменить exact `publicTrade`.

**Bybit Public WebSocket** — реальный approved transport получения
новых `publicTrade` и kline (с native identity и временем);
**Bybit Public REST** — API верификации и bounded gap fetch
(у recent-trade ограниченное последнее окно, не универсальный
исторический архив); **Bybit Private signed API** — независимый
current inventory конкретного TradingAccount (positions, resting/
conditional orders, actual fills/protection). Это exact физические
источники. Термин «живой источник» без указания конкретного
MarketSource, транспорта и instrument **не является каноническим**.

**Durable Native PublicTrade Journal** — будущий общий bounded
append-only PostgreSQL source-evidence store для подтверждённых
exact `seq/execId/event_time` и provenance, необходимых активным
native Entry/Exit/MFE/restart consumers. Не равен OHLCV,
`market_minutes`, native sequence-id witness table или
in-memory mirror; actual таблица/retention вводятся отдельно
reviewed migration, `IMPLEMENTED=NO`. Нельзя удалять
необходимый Exit/position evidence по общей 24h HOT JSON policy.

**Source Gap / scoped source recovery** — доказанная недостающая
часть exact required facts, с оригинальной границей, affected
MarketSource/Instrument/consumer и точной причиной. Восстановленные
аутентичные события годятся для исторического анализа, но не
создают права на поздний Execution. Если native `seq` отсутствует,
не восстанавливать его из свечей или суммарных цен.

**PRICE_HISTORY_VERIFIED** — proof ровно требуемого consumer-ом price-time/trade-ID
интервала с approved source, UTC bounds, source artifact issuer/hash,
original IDs/duplicates/ordering, покрытием и provenance. Полные исторические
цены не восстанавливают WS native seq; этот proof сам по себе не является
доказательством актуального Exit/MFE или торговым разрешением.

**NATIVE_IDENTITY_VERIFIED** — original native seq/execId в тех точках, где
конкретный causal consumer требует эту пару, с immutable MarketSource/
InstrumentIdentity и same-seq siblings. Нельзя выводить seq из CSV trdMatchID.

**NATIVE_CONTINUITY_VERIFIED** — доказательство полного original native
event interval через independent approved source/WS-chain coverage witness;
наличие start/end в PG либо последнее окно <=1000 recent-trade **не**
доказывает большой недостающий интервал. Требуется только для реально
зависимого от exact native replay consumer, не глобально для MarketSource.
Технические witness kind идентификаторы
`APPROVED_FULL_NATIVE_SOURCE_ARCHIVE_V1` и
`VERIFIED_ATOMIC_PUBLIC_WS_SESSION_CHAIN_V1` обозначают тип источника
доказательства, **не** утверждают, что такой producer уже реализован
или что произвольный объект с этим полем может быть принят как proof.

**EXIT_READY (source/position scoped)** — независимый итог Position/Exit
owner после signed Bybit inventory/protection, immutable ExitPlan,
durable MFE and necessary market facts. Ни один одиночный proof
PRICE_HISTORY_VERIFIED/NATIVE_IDENTITY_VERIFIED/NATIVE_CONTINUITY_VERIFIED
не создаёт EXIT_READY, не выдаёт permission и не снимает OWNER DISARM.
Owner: ARCH §60.2.1 / §60.3, OBS §7.10.2, TC §4.18.

**Existing-position-first reconciliation** — при startup/restart
account/Execution/Position/Exit owners сначала сверяют signed Bybit
Private positions + SL/TP + fills с PostgreSQL StrategyPosition/
ExitPlan/MFE/command ledger; продолжают Exchange protection и
восстанавливают обязательный Exit независимо от нового Entry.
Не означает автоматический flat, bypass ambiguous mutation или
полностью VERIFIED Exit по одним биржевым SL/TP.

**Scoped Observer readiness** — typed per-required-dataset,
symbol/source/Strategy/account dependency proof, потребляемый
единственным TC §4.13/§4.18 admission classifier. Общий
`Observer ERROR` сохраняется как monitoring incident, **но не
самостоятельный глобальный запрет**. Mandatory actual source,
current exposure, ambiguous command, capital/slot, Exit protection,
OWNER ARM и release identity остаются строгими. Owner:
ARCH §55/§60, OBS §7.10, TC §4.18.

Статус изменений: OWNER DECISION; CANON AFTER MERGE;
новый durable native store / новый scoped adapter NOT IMPLEMENTED;
финансовый LIVE state не изменяется документацией.

## 45. Общая торговая витрина MarketSource — OWNER DECISION 2026-11-10 (#470)

**Единый публичный producer / Single Public MarketSource Capture Owner** — один уполномоченный физический сервис/owner, который получает утверждённые public Bybit market feeds по нужным topics и InstrumentIdentity и один раз записывает каждый уникальный market fact в соответствующее canonical хранилище CRIPTA PostgreSQL. Не означает одно TCP-соединение, один Bybit REST request в секунду или смешение spot/linear разных источников. Не может существовать конкурентного Entry-owned/Exit-owned publicTrade/kline collector для той же trade-decision identity. Owner: ARCH §60.5, OBS §7.10.5.

**Общая торговая витрина / MarketPublication** — согласованная PostgreSQL transaction-visible read-model publication с неизменяемой версией `publication_id`, точным `MarketSource + InstrumentIdentity + UTC as_of`, per-feed source epoch/cursor/watermark, native event interval, ссылками на canonical `analytics.native_public_trade_*`, `analytics.closed_candles`/effective correction и other registered market datasets, field-level coverage/freshness/quality/lineage. Витрина **не второй независимый массив сырых рыночных данных** и не биржевой account snapshot. Для event-driven processing требуется исходная durable sequence, а не только последняя цена.

**Секундный срез / Per-second publication target** — целевая частота обновления общей текущей витрины около одной секунды или после confirmed committed event, отдельно от частоты Bybit source messages. Не допускает прореживание оригинальных `publicTrade` или подделку отсутствующего тика, свечи, OI/ликвидации. У разных полей свой `observed_at`, TTL, presence и signed-off source contract.

**Единый market read consumer** — любой утверждённый Entry/Exit/Execution Strategy-validity/аналитический потребитель, читающий **только PostgreSQL MarketPublication и referenced immutable market facts** данного approved source. Не владеет вторым Public WS/REST для рыночного решения; recovery request адресуется общему producer. Это не отменяет независимых signed Bybit Private аккаунтных reads, Exchange safety/admissibility proof и реального order mutation.

**Dual market truth (запрещённое состояние после cutover)** — самостоятельное получение одной Strategy/Exit/Execution/Position/analytics текущей цены/свечей/native trades из прямого Bybit Public WS/REST при параллельно работающем общем PG источнике, так что один и тот же decision boundary видит разные исходные факты или timestamps. До доказанной замены старый путь — именованный migration finding, не источник права удалить незаменённую capability. Owner: TC §4.19, DEV §59.

Текущий статус: `OWNER_DECISION=YES`; `CANON=AFTER_MERGE`; `IMPLEMENTED=NO`; `LIVE_CHANGE=NO`.

**R07 Source Epoch Transaction Fence** — отдельная от lifetime exclusive MarketSource producer lock версия PostgreSQL transaction-level advisory lock одного exact `market_source_id`. Database-side source-session transition удерживает EXCLUSIVE до commit/rollback; R07 Consumer удерживает SHARED от последней source-проверки до commit/rollback уже разрешённой команды. Это техническая синхронизация причинности, не StrategySignal, EntryDecision, разрешение торговли или owner ARM. Канонический контракт — ARCH §60.5.2, рабочий порядок — DEV §59.5.

## 46. P90L90-only production data boundary — OWNER DECISION 2026-11-13 (#642)

**P90_ONLY_HOT_SCOPE** — the owner-approved minimal *operational*
PostgreSQL dataset supporting the two current P90L90 MAIN/SUB StrategyVersions,
their five exact instrument/MarketSource identities, current eligibility,
EntryPlan/ExitPlan, necessary PREV7D + ATR seeds, native causal Exit/MFE,
financial accounts, immutable execution/protection and bounded recovery.
This is a **storage retention boundary**, not a new StrategyVersion, Entry
filter, LIVE-arm or permission. Authoritative boundary: ARCH §61.

**LEGACY_RETIRED_FROM_HOT** — history or full-derived data proven to have
no active consumer, current P90 position/audit pin, uniqueness/recovery
obligation or remaining write-path. It may be removed from *hot PostgreSQL*
under DEV R11/R12 after complete gates; the term alone is not DELETE approval.

**POSITION_EVIDENCE_PIN** — an immutable reference and required time interval
protecting original fills, orders, account/protection/Exit/MFE records and
necessary original MarketSource identity for an actual OPEN/pending or audited
position, regardless of a general 24h/7d data window.

**HOT_RECLAIMED_BYTES** — actual physical freed ext4 space verified after
approved PostgreSQL physical reclamation, distinct from stale-row count,
table size before purge, dead tuples, logical `pg_database_size` and
promised compression gain.


## 47. R06 financial promotion — OWNER DECISION 2026-11-16 (Issue #642)

**R06 Financial Promotion / account-scoped financial promotion** — техническая стадия существующего Universal Entry layer, которая берёт exact future-only R06 qualified candidate и только после current account-scoped arm/safety выполняет обычный real Entry admission. Она не является новым верхнеуровневым слоем, Strategy, Observer capability, Execution capability или прямым order producer.

**R06 Financial Promotion Checkpoint** — durable per-`TradingAccount + StrategyVersion` курсор границы между SOURCE_ONLY evidence и допустимым будущим финансовым Entry. В состоянии `DISARMED_BASELINE` он синхронизирован с current verified R06 decision checkpoint при закрытых financial gates и не создаёт StrategySignal/EntryDecision/request. После ARM он может двигаться только вперёд по обработанным future candidates. Исторический candidate до baseline не получает торговых прав.

**Candidate payload / immutable candidate envelope** в этом contract — exact сериализованный `MarketFactEnvelope` квалифицированного R06 crossing с StrategySignal provenance, достаточный для детерминированного Universal Entry replay **того же сигнала**, но сам по себе не является StrategySignal, EntryDecision или ExecutionRequest.

Owner: ARCH §60.5.3; trading lifecycle: TC §4.19.2; observation boundary: OBS §7.10.5.9. R07 Source Epoch Transaction Fence остаётся отдельной сущностью после принятого `EntryExecutionRequest`.

## 48. Directed component compatibility — OWNER DECISION 2026-12-04 (#865)

**Component Contract / контракт компонента** — стабильный именованный
интерфейс данных или вызовов, задаваемый `contract_id`, semantic version/range
и canonical schema/behavior digest. Git commit и artifact SHA256 подтверждают
реализацию, но не заменяют контракт совместимости.

**Directed Component Dependency / направленная зависимость компонента** —
запись `consumer -> required contract -> provider`. Проверять совместимость
обязан потребитель входа. Поставщик не проверяет версии downstream consumers.

**Compatibility Registry / реестр совместимости компонентов** — единый
control-plane набор immutable component releases/contracts, направленных
requirements, active deployment generations, resolutions и audit events.
Единственный writer — Release Controller; runtime-компоненты читают только
необходимое для собственных входов. Реестр не является trading hot path.

**Deployment Generation / поколение развёртывания** — атомарно выбранный
набор component release identities и разрешённых направленных contract
resolutions, имеющий предыдущую generation для точного rollback.

**Sealed Compatibility Receipt / герметичный receipt совместимости** —
component-local неизменяемое доказательство exact deployment generation,
loaded release и выбранных provider contracts. Оно позволяет проверить уже
принятое решение при временной недоступности control-plane DB, но не создаёт
новую совместимость и не заменяет registry authority.

**BLOCKED_INPUT_CONTRACT** — типизированное состояние только той
функциональной линии consumer, чей обязательный provider contract отсутствует,
неоднозначен, устарел или несовместим. Новые зависимые финансовые действия
запрещены; health/alert/retry и несвязанные линии сохраняются. Само состояние
не означает обязательный process exit и не даёт права остановить provider.

**TRANSITIONAL_ACCEPTED / переходно допущен** — ограниченный статус технической
регистрации component release в initial deployment generation, когда exact
текущие source/artifact identity, actor/ACL/path boundaries и минимальная
функциональная роль проверены, но историческая lineage (например, старый
PID/start time или invocation receipt) не может быть доказан. Это **не** полный
`ACCEPTED`, не доказательство upstream compatibility, не runtime stability,
не readiness, не OWNER ARM и не разрешение нового финансового действия.
Статус обязан содержать exact component/release identity, immutable reason,
проверенные и пропущенные проверки, разрешённые lanes и точное условие
закрытия/истечения. `TRANSITIONAL_ACCEPTED` допускается только через Release
Controller и только для явно перечисленных технических/наблюдательных lanes.

**TRANSITIONAL_UNVERIFIED / переходно не подтверждено** — значение lineage или
historical-evidence поля, а не самостоятельный admission status. Оно означает,
что старое invocation/observation доказательство не восстановлено; его нельзя
повысить до `ACCEPTED` без новой проверки. Одного запуска, heartbeat или
наблюдения процесса недостаточно: такой случай без отдельной текущей
functional-role проверки классифицируется как `OBSERVED_ONLY` и не допускается
в initial generation.

**Legacy Cohort Compatibility / legacy cohort digest** — переходный механизм,
который связывает несколько независимо выпускаемых компонентов общим digest,
hard-coded commit allowlist или статическим compatibility JSON. Это не target
architecture и не разрешение расширять cohort; migration contract — ARCH
§50.1.1 и DEV §50.6.1.
