# CRIPTA — непрерывная история рынка и универсальный исследовательский конструктор

> **Постоянная точка продолжения между чатами.** Это рабочий **RESEARCH** roadmap/checkpoint, **не** новый канонический документ и **не** подтверждение реализации. Authority правил: `docs/DOCUMENTATION_INDEX_RU.md` и активный GitHub `main`.  
> **Tracker:** [Issue #878](https://github.com/PH1119057/cripta/issues/878).  
> **Owner direction:** 2026-11-20. **Initial baseline:** `7e387c7d06949f0f1c4627d5169c855bd3a1f42f`.

## 0. Живой статус — ОБНОВЛЯТЬ ПЕРВЫМ

| Поле | Текущее значение |
|---|---|
| `TASK_ID` | `RESEARCH-HISTORY-20251120` |
| `ISSUE` | `#878 OPEN` |
| `ACTIVE_STAGE` | `0 — Инвентаризация и проверка существующих работ` |
| `TASK_STATUS` | `STAGE0 NOT_PASSED / RESOURCE+WRITER PREFLIGHT RED / EXISTING 3-PERIOD REPORTS QC_PASS / RESEARCH SHORT FAST-LANE` |
| `STAGE_GATES_PASSED` | `0 / 11` |
| `LAST_UPDATE` | `2026-11-29 — 11-stage anti-stagnation review, three-period strategy economics, one SHORT candidate for new independent replay; no job started` |
| `SOURCE_BASELINE` | `7e387c7d06949f0f1c4627d5169c855bd3a1f42f` |
| `LAST_LIVE_GITHUB_MAIN_CHECK` | `b6fdfcfa1fde70caee1c24dd84533ad433eb5431` (pre-publication SHA, checked 2026-11-29); **перепроверять каждый содержательный сеанс** |
| `RESEARCH_JOB` | `NOT STARTED BY #878`; separate #866 HS 183d job **completed exit0** at 13:31 UTC; two old job records unresolved |
| `EXECUTED_DATA_QC` | `NOT VERIFIED` для нового каркаса |
| `PRODUCTION` | `UNTOUCHED BY THIS TASK` |
| `NEXT_ONE_ACTION` | Не запускать очередной H9 микропилот. Доказать Stage0 exact job/writer/actor and CPU/RAM/disk safety; после PASS выполнить ОДИН ограниченный независимый research-only 3-coin SHORT replay APT/DOT/LTC на существующих 183d/90d/29d с настоящим global SECOND48 через штатный runner, не складывая per-symbol PnL. См. §0.1 / Issue #878.  |

**Правило обновления:** после каждого доказанного промежуточного результата сначала изменять эту таблицу, затем checklist и журнал evidence ниже в одном Git changeset. Не повышать статус по плану, коммиту, CI или имени процесса без фактической проверки. При `UNKNOWN` — сначала восстановить outcome, не запускать повторно.

**Алгоритм входа в новом чате:** текущий GitHub `main` SHA → обязательный pre-read META/WORK/SECURITY/INDEX → маршруты RESEARCH, DEV, MAP, ARCH/GLOSSARY/TC/OBS при затрагивании → Issue #878 + этот файл → DEV §50.4 Issue/PR/branch/worktree/dirty/job discovery → read-only verification → **одно** следующее разрешённое действие → запись доказательств в этот файл. Если версия/задача/actor изменились — перечитать соответствующий канон. Последний сохранённый статус не является доказательством живого состояния сервера.

## 0.1 Анти-стагнационный контроль и короткий путь к Strategy Candidate — 2026-11-29

**Причина 0/11:** gate этапа 0 требует доказанной identity jobs/writers, source/actor/path, безопасной CPU/RAM/storage подготовки. Ранее много раз проверялись отдельные first-event H9/TP/Stop, которые не закрывали gate 0. Повторять такие же микропилоты без связи с acceptance Stage2/3/7/8 больше не требуется. При этом исторические финансовые данные уже есть и могут быть использованы для отдельной исследовательской гипотезы, не подменяя все 11 формальных gates.

**CHECKED HERE:** GitHub main = server source mirror = b6fdfcfa1fde70caee1c24dd84533ad433eb5431 до публикации этой правки; source clean, 151 зарегистрированных worktrees, открытых PR #878 до данной ветки не обнаружено. На 2026-11-29 RAM всего 2,063,200,256 B, available 729,206,784 B, swap 0; load 4.60/4.85/4.97 при ранее подтверждённых четырёх CPU; /data/cripta свободно 13,033,279,488 B (94% занято), системный раздел 85–86% занят. Реальные Entry, Exit, private Bybit consumers, PostgreSQL активны. Research runner systemd active, queued 0, stale running 2 (#646 smoke, #866 183d done/90d partial). Проверка безопасного запуска нового тяжёлого процесса не прошла; владелец разрешил приоритет исследованию, но это НЕ отменяет защиту позиции и обязательные actor/permission/job gates.

### 11 стадий: что реально сделано, а не сколько PR опубликовано

| Стадия | Доказано | Чего не хватает до gate |
|---|---|---|
| 0 Discovery/resources | SHA, source, existing job list, ACL snapshot, data roots | Доказать terminal writer/lock #646/#866, exact actor/path permission и безопасные текущие RAM/CPU/I/O/headroom; GATE0 NOT_PASSED |
| 1 Исторический календарь | 332 уже известных торговых UTC-дня на монету в трёх блоках | Полная matrix symbol/day/source, alternate-root/gap/SHA/prewarm |
| 2 Price event storage | Selected exact native↔compact first-event parity, сохранён source_order | Полное версионированное bounded store/chunks и independent native event parity |
| 3 Geometry | H9 1530-position closed-bar 368 starts / 141 resets verified | Весь ATR200, geometry fingerprint и все варианты по исходным барам |
| 4 Feature timelines | PREV7D frozen имеется | PREV14D/PREV21D независимо сменяемые версии |
| 5 Entry | Frozen accepted Entry в исходных ledger | Все potential/blocked candidates и универсальные versioned Entry filters |
| 6 Exit/portfolio | Старые 183/90/29 ledgers и selected first Exit QC | Универсальный state/slot/fees + month checkpoint exact replay |
| 7 Stress intervals | Исторические evidence intervals известны | Три полных сравнения всех Entry/Exit/SECOND48/fees |
| 8 Frozen 183/90/29 | Existing legacy QC_PASS отчёты существуют | Независимая новая сквозная trade-by-trade equivalence |
| 9 Continuous full history | 2025/2026 raw blocks существуют | Missing dates acquisition только после disk/runner/restore gate |
| 10 Modular platform | План и исторические прототипы есть | Полный continuous modular replay, Feature/Entry/Exit swaps и preservation QC |

**Formal stage gates: 0/11.** Stage0 не следует задерживать дальнейшими отладками H9; Stage1 missing market history также не должен препятствовать отдельному ограниченному candidate research на existing cohorts.

### Отдельный FAST LANE — SHORT_L53_RAW_S48_3COIN_V0, только исследовательская гипотеза

Финансовые результаты **заново не вычислялись**: прочитаны существующие immutable #866 reports с QC_PASS на 2025-04-01..09-30 (183d), 2026-05-18..08-15 (90d) и 2026-09-21..10-19 (29d). Это НЕ pristine blinded OOS и не эксперимент с новыми тремя монетами. Никакой StrategyCard или LIVE-план не создан.

Exact reference contract:
- ENTRY: P90L90 H9 RAW 5m/15m union confluence depth 0–15%, native L5-3 first crossing, PREV7D prior seven FULL UTC days median L5-3 width ±0.5 percentage points.
- EXIT: opposite RAW L5-3 dynamic TP; original HARD_STOP −10%; RAW soft if opposite adverse from Entry ≥4pp AND working L5-3 width ≥4pp; no H9 timer, trailing or BE.
- COST: nominal 100 USDT/trade, TAKER/TAKER fee 0.055% each side; no exchange-fill/spread/slippage/funding/impact assumed.
- FLAGS: PREV7D ON, SECOND48 ON (second HARD_STOP in rolling 48h pauses NEW Entry for 48h), STAY OFF, OI OFF, BE OFF, TRAIL035 OFF. Initial proposed SHORT-only universe APTUSDT, DOTUSDT, LTCUSDT.
- POSITION: original LONG/SHORT books independent; one slot per symbol per side, no same-tick reentry/flip; open terminal censored. For a true three-symbol SHORT strategy the global SECOND48/slot behavior MUST be recomputed, not summed from five-symbol ledger columns.

| Original five-symbol reference | 183d | 90d | 29d |
|---|---:|---:|---:|
| SHORT SECOND48 ON closed | 677 | 340 | 104 |
| SHORT net USDT after TAKER/TAKER | −36.78 | +197.60 | +18.51 |
| LONG SECOND48 ON net USDT | −100.62 | −18.36 | −62.97 |

After-the-fact per-symbol contributions within the original **five-symbol global SECOND48 portfolio**, not a new three-coin replay: APT SHORT +31.97/+48.77/+3.39 USDT, DOT SHORT +14.32/+48.25/+4.26, LTC SHORT +19.15/+11.87/+4.33 across 183/90/29. ARB and INJ contributed negative to 183d, which creates a research hypothesis but also selection bias. No guarantee the same sums survive independent restriction to three symbols. Of 36 saved LONG/SHORT HARD_STOP −2..−10 sensitivity models, zero were after-fee positive in all three periods. All 10 old 183d H9-continuity models were after-fee negative.

**Fast-lane checklist, NOT a relaxation of financial/security/architecture gates:**
- [x] Find frozen initial Entry/Exit/fees/flags and QC_PASS three-period reference reports; identify one bounded universe/side hypothesis.
- [ ] Exact Stage0 job/writer continuity, effective actor/path, current resource and protected-runtime preflight PASS. While RED, only small read-only reports, no production or heavy compute.
- [ ] ONE approved bounded three-symbol SHORT-only historical replay from original frozen 183/90/29 input, true independent SECOND48 and position occupancy, after TAKER/TAKER net, hard-stop/soft-stop/fill order, per-symbol+whole portfolio comparators. Do not treat summed existing contributions as proof.
- [ ] Prospective new holdout after selection and conservative slippage sensitivity. Historic 29d reference is NOT an independent holdout.
- [ ] On success only: OWNER DECISION → exact new Strategy version, independent EntryPlan/ExitPlan → SHADOW → ordinary release/REAL gates with preservation tests; never silent LIVE/re-arm.

**STOP REPEATING:** no next handpicked H9-only proof; no duplicate #866/#646 jobs; no RAW delete or CPU/RAM priority change while protection gates unknown. [Durable owner checkpoint Issue #878](https://github.com/PH1119057/cripta/issues/878).

## 1. Цель, границы и неизменяемые принципы

**Цель:** построить один непрерывный, причинный, воспроизводимый исследовательский фундамент за период с `2025-01-01T00:00:00Z` до **последнего доказанно полностью закрытого UTC-дня** (на дату поручения верхняя граница exclusive `2026-11-20T00:00:00Z`), с достаточным *causal prewarm* перед началом. Начальный universe: `LTCUSDT, INJUSDT, DOTUSDT, ARBUSDT, APTUSDT`; позже добавление символов не меняет формат.

Логическая исследовательская схема (это **не** изменение пяти уровней CRIPTA):

```text
1 Market facts / exact native price path
  -> 2 Causal GeometrySpec + GeometryTimeline
  -> 3 Independent, versioned FeatureTimeline
  -> 4 Immutable geometrical EntryCandidates + EntryPolicy
  -> 5 Research Position / Portfolio state
  -> 6 Initial Protection + versioned ExitPolicy
  -> 7 Ledger / Comparisons / HardStop history / QC
```

- Изменение `PREV7D→PREV14D→PREV21D`, width-фильтра или Soft Stop/TP/trailing **не требует** повторного скачивания и native parsing, если сохранённый поток содержит необходимые данные.
- Изменение результативно значимых параметров геометрии = новый `GeometrySpec fingerprint` и новая timeline, **не** перезапись старой.
- Рынок, геометрия и MAYAK/Dispatcher facts не решают `LONG/SHORT`, `ACCEPT/BLOCK` или торговый Exit. Interpretation принадлежит только выбранной research Strategy/Policy.
- Каждый research сценарий закрепляет exact `ENTRY / EXIT / EXECUTION+COST / FILTERS+FLAGS / DATASET+UNIVERSE+PERIOD / OCCUPANCY+RE-ENTRY+TERMINAL`. Базовая экономика `TAKER/TAKER`; maker и slippage sensitivity отдельно.
- Изменение research результата **никогда** само не изменяет production `StrategyCard`.
- **Protected:** production Strategy/Entry/Exit/Execution, Exchange/order/position, LIVE-arm, production PostgreSQL, текущие сервисы, existing native archives, original frozen 29/90/183d reference ledgers. `RAW_PURGE=NO` до отдельного точного consumer/reacquisition/restore/equivalence/approval gate.
- LONG/SHORT допустимо моделировать раздельными независимыми портфелями; это не разрешает встречные реальные позиции в Bybit one-way account.

## 2. Единый checklist — двигать только по доказанным gate

### [ ] Этап 0 — read-only discovery, identity и resource/actor preflight
- [x] Получен текущий на 20.11.2026 GitHub `main=7e387c7...`, локальный серверный mirror HEAD тот же, `status --porcelain` пуст.
- [x] Прочитан base pre-read и профильные документы, включая INDEX §17 и DEV §50.4.
- [x] Проверены GitHub Issues/PR и зарегистрированный server worktree list: 151 записей; прямого worktree нового плана по имени не обнаружено. Создан отдельный tracker #878; см. #454.
- [x] Подтверждено, что host `robot` отвечает, а `cripta-job-intake.service` и `cripta-job-runner.service` значатся running; это **не** проверка их jobs/behavior.
- [x] Выполнена первичная read-only инвентаризация `jobs/{running,queued,completed,failed}`: две записи в `running`, остальные состояния по каталогам; **outcome двух записей не доказан**, полное discovery остаётся открытым (см. [Stage 0 evidence](STAGE0_SOURCE_INVENTORY_2026-11-21.md)).
- [ ] Просмотреть **все** действующие/незавершённые exact research jobs и durable locks/checkpoints, включая возможную незафиксированную работу других чатов; проверить owner/actor/writer и target paths.
- [x] Зафиксированы read-only CPU=4, RAM=4.105GB / available=2.728GB, swap=0, `/data/cripta` free=13.317GB (94% use), Unix `cripta` uid107, базовые ACL и действующие job/intake services. **Нагрузка/peak RSS будущего worker ещё не измерялись.**
- [ ] Зафиксировать RAM, CPU, доступные SSD bytes, I/O, системные рабочие службы, effective Unix UID, ACL, sandbox, source paths; изолировать исследование от активной торговли.
- [x] По четырём native public-trade roots найдено **332 уникальных дня на монету** (2025 Mar22–Sep30, 2026 May8–Aug15 и Sep11–Oct19), без нулевых файлов и внутренних календарных разрывов. Обнаружены существующие L5-3 states/touches и Entry candidates; **не доказана полная coverage и независимая replay equivalence**.
- [ ] Инвентаризовать datasets/manifests/reference/native geometry/Entry и мигрированные legacy sources; установить reuse scope #454 против нового `PriceEventStream`.
- [ ] Составить exact actor/path, protected surface, source-and-reader version inventory и backlog пропусков.
- **GATE 0:** `TASK_DISCOVERY=PASS`, task/worktree/job/writer identity без конфликтов, safe resource/write preflight доказан. До этого не начинать массовый compute и filesystem mutation.

### [ ] Этап 1 — непрерывный календарь существующих источников
- [ ] Матрица `symbol × UTC day × source type`: Bybit public trades, ready closed 5m/15m bars, geometry, candidate lists, exact native reference manifests и prewarm.
- [ ] Для каждой ячейки `PRESENT_VERIFIED / PARTIAL / MISSING / CORRUPT / NO_DATA`, gaps, duplicates, SHA256, provider/source provenance.
- [ ] Проверить отсутствие исходника в иных approved/migrated roots перед новой загрузкой.
- **GATE 1:** проверенный coverage-календарь; неизвестное не подменяется нулём; список реально недостающих диапазонов.

### [ ] Этап 2 — компактный причинный market fact / exact price-event store
- [ ] Сравнить готовые Bybit 5m/15m OHLC/candle close/timestamps против native bars, отдельно ATR200 seed.
- [ ] Исследовать несколько компактных encodings `timestamp + source_order + price + other required event attributes`; учесть одинаковые timestamps, дубликаты и source semantics.
- [ ] Bounded streaming/chunk read, manifest/provenance/SHA256, independent QC, измеренные storage/RSS/CPU/I/O.
- [ ] При недоказанной first-event эквивалентности удерживать точный native path для класса событий; **OHLC не доказывает TP-before-Stop**.
- **GATE 2:** exact source-order price path и проверенная native parity; никаких исходных raw deletion по результату одного minute pilot.

### [ ] Этап 3 — независимая GeometrySpec/timeline
- [ ] Восстановить exact frozen GeometrySpec из source snapshot, не из памяти.
- [ ] H9: 108×5m и 36×15m полностью закрытых свечей; L5-3: 36×5m; RAW high/low, Wilder ATR200, inner/outer, working width, previous/structural changes.
- [ ] Версионировать `symbol + geometry_spec_id/fingerprint + effective_time/source_bar_end/available_after + quality/provenance`.
- [ ] Проверить causal prewarm, паритет ATR, смены структуры и timestamp availability.
- **GATE 3:** нулевая unexplained independent native geometry parity; новая формула не изменяет прежнюю timeline.

### [ ] Этап 4 — versioned дополнительные признаки
- [ ] Отдельные `PREV7D / PREV14D / PREV21D` с независимыми formula/window/fingerprint, `available_after`, `NO_DATA`.
- [ ] Разделять *медиану ширины L5-3*, *недельную амплитуду цены*, *self-normalized режим монеты*; OBS `1w/2w/4w` не подменяет PREV7D.
- [ ] QC: UTC full-day boundaries, causal availability, missing/partial days.
- **GATE 4:** замена feature window **не** пересчитывает market/geometry layers.

### [ ] Этап 5 — immutable Entry candidates + подключаемые EntryPolicy
- [ ] Из frozen P90L90 source восстановить exact H9 RAW union/depth, first crossing, source order и price.
- [ ] Сохранить **все** потенциальные геометрические candidates до width/stabilization/retest/context/cooldown/`SECOND48`/slot filters.
- [ ] Версионировать политики, результаты каждого условия, `ACCEPT/BLOCK` и causal reasons.
- **GATE 5:** другой набор фильтров воспроизводится без native reparse и не теряет заблокированные кандидаты.

### [ ] Этап 6 — ResearchPosition / Protection / Exit / month checkpoints
- [ ] Exact Entry snapshot, position/slot/cash, current price cursor, Hard Stop history, SECOND48 pause/deque, terminal censored positions.
- [ ] Initial protection отдельно от dynamic TP/Hard Stop/Soft Stop/BE/trailing/structural/time Exit; first-event priority и causal reprice/stop update.
- [ ] Определить полные сериализуемые checkpoints, включая open positions и все result-affecting states.
- [ ] Сценарии друг от друга финансово и причинно изолированы; строгая после-комиссионная бухгалтерия.
- **GATE 6:** монолитный replay == month checkpoint replay **сделка в сделку**.

### [ ] Этап 7 — проверка трёх насыщенных пилотных интервалов
- [ ] **2026-10-07–16:** историческое evidence 8 Hard Stop, 9 Soft Stop, 5 SECOND48 (числа — ориентир из задания, не текущий QC).
- [ ] **2025-05-22–31:** историческое evidence 10 Hard Stop, 4 Soft Stop, 6 SECOND48.
- [ ] **2026-05-25–06-03:** историческое evidence 3 Hard Stop, 4 Soft Stop, SECOND48 без активаций.
- [ ] Для каждого интервала exact preceding checkpoint или causal prewarm; не обнулять positions/counters на границе.
- [ ] Сравнить every qualified/blocked candidate, Entry/Exit timestamp/price/source_order, first-event reason, SL/TP/trail, SECOND48, fees, after-fee PnL, open positions.
- **GATE 7:** `UNEXPLAINED_EVENT_DIFFS=0`; несоответствие локализуется, эталон **не** переписывать.

### [ ] Этап 8 — frozen 29/90/183-day full regression
- [ ] Сопоставить exact independent source/scenario fingerprints и native replay each period.
- [ ] Trade-by-trade + blocked-candidate parity, checkpoint vs continuous identity, fee/position/termination checks.
- [ ] Failure-injection: gaps, corrupted chunk, bad ATR prewarm, checkpoint mismatch, tie ordering.
- **GATE 8:** все три периода `PASS` на уровне отдельных событий; одинаковый общий PnL без этого недостаточен.

### [ ] Этап 9 — полный сбор истории пяти монет
- [ ] Reuse verified source, acquire only missing days/week chunks, causal convert, independent QC, manifest/SHA, cleanup **только новых временных копий** после доказанного gate.
- [ ] Одобренный автономный server-side research intake/runner (RESEARCH §8.1), source snapshot/job ID, bounded workers, heartbeat/checkpoints, measured resource budget.
- [ ] Все symbol/day coverage проверены; недостаточные данные имеют явный quality status, а не молчаливый skip.
- **GATE 9:** подтверждённый continuous 2025→last full UTC-day dataset; `COMPLETE` только после exit/QC/manifest proof.

### [ ] Этап 10 — единый непрерывный research replay и конструктор
- [ ] Конфигурируемые версии Geometry, Entry filters, Exit/Protection поверх одного verified fundament.
- [ ] Единый ledger potential/accepted/blocked Entries, Hard/Soft Stops, TP, censored, MAE/MFE, SECOND48, fees и quality.
- [ ] Full-period continuous replay сравнить с checkpointed; benchmark повторных сценариев и bytes/RAM/CPU/I/O.
- [ ] Итоговая reproducibility documentation; нет automatic promotion в production Strategy/LIVE.
- **GATE 10 / PROJECT COMPLETE:** все предыдущие gates подтверждены manifests/evidence, независимая эквивалентность доказана, switch 7→14→21/Exit без market rebuild реально испытан.

## 3. Существующие смежные работы — НЕ ДУБЛИРОВАТЬ

| Ресурс | Роль и граница |
|---|---|
| [#454](https://github.com/PH1119057/cripta/issues/454) | Существующий компактный APT minute-snapshot pilot: 2026-05-18, 268 455 bytes, 34 560 численных сравнений PASS по evidence Issue. **Не** доказана source-order/TP-stop replay equivalence. Историческое raw не удалять. |
| [#158](https://github.com/PH1119057/cripta/issues/158) | Незавершённый first-month microstructure, native print/OB200 consumers. |
| [#227](https://github.com/PH1119057/cripta/issues/227) | Требует native repeated price-contact/tick ordering. |
| [#638](https://github.com/PH1119057/cripta/issues/638) | Отдельный unified wallet P90 replay frozen 29/90/183; его source/ledger — **reference**, не merge в новый scope. |
| [#866](https://github.com/PH1119057/cripta/issues/866) | Отдельный H9/L5-3 Soft Stop native replay; не отменять running jobs. |
| [#878](https://github.com/PH1119057/cripta/issues/878) | Текущий трекер всей инфраструктурной дорожной карты. |

## 4. Правила доказательств и перехода между этапами

Каждый `GATE=PASS` сопровождается: `BASE_SHA`, exact source/reader fingerprints, `ISSUE/BRANCH/PR`, executor/actor, dataset/period/universe, job ID/state, immutable manifest/log path и SHA256, test commands/results, measured coverage/resources, `CHECKED HERE / NOT CHECKED HERE`, blockers, следующее одно действие. Допустимые `STAGE_STATUS`: `NOT_STARTED / IN_PROGRESS / BLOCKED / FAILED / VERIFIED_COMPLETE`. Пометка чекбокса `[x]` только при выполненном gate, не при написании кода.

**HARD STOP:** не проверен актуальный канон; конфликт worktree/writer/job; source/path/permission unknown для writer; native first-event mismatch; loss of causality; недоказанная сохранность raw/consumer; test regression; любые непредвиденные production/exchange эффекты. После tool timeout — сначала установить outcome.

**Рабочие корни:** Git source в разрешённом `research/**`; большие runs/manifests/caches в утверждённом `/data/cripta/research` под доказанным effective actor/ACL; source checkout — зеркало, а не writer. Новые data paths зависят от read-only preflight и текущего MAP, не от этого плана.

## 5. Журнал решений и evidence — дополнять, не подменять


### 2026-11-22 — entire frozen-bar H9 timer episode histogram vs saved 183d count

- **CHECKED HERE:** [Stage0 §21](STAGE0_SOURCE_INVENTORY_2026-11-21.md). Existing historical #866 H9CONT_18H_S48_OFF **1530 closed positions**, five BULL25 frozen 5m source bars per symbol (55385 states each), original pinned closed RAW 108×5m and causal 15m anchor union. Against immutable Entry price/side and historical Entry→Exit bucket interval, independently counted unfavorable H9 starts and favorable resets per position: **(starts,resets) 0/0:1182, 1/0:217, 1/1:111, 2/1:10, 2/2:10**; aggregate **368 starts and 141 resets** EXACT saved #866 result timer audit counters. **20 actual reconstructed bar-level recovery/restart positions**; not 20 independently validated native tick paths. 153 saved H9 timer exits remain the old QC result, not 153 new first-event replays. One historical censored-open position excluded.
- **Two evidence-target candidates:** APTUSDT SHORT (2025Sep2→Sep3, Entry order23461667, reset Sep2 12:50 UTC, restart Sep3 01:00 UTC, original recorded H9-timed exit order23618709); LTCUSDT LONG (2025Jun17→Jun19, Entry order14619894, reset Jun18 01:20 UTC, restart Jun18 10:30 UTC, original recorded H9-timed exit order14846419). Both recovered and restarted in independently rebuilt closed-bar H9 geometry; final start timestamps agree with independently read original ledger last-first-loss timestamps. **Original native 2/3-day first-event TP/Stop/RAW precedence for these is NOT VERIFIED.**
- **Exact tool outcome:** attempted one non-mutating local import/in-memory 48h limit extension for the reviewed existing native H9 validator; OpenAI tool-security rejected the request with **BLOCKED_UPSTREAM_OPENAI**. No successful new native H9 case, no tool bypass or alternate actor/transport. Other read-only frozen-bar/ledger checks PASS. No persistent server writer, job or runtime mutation. Earlier #891 2/2 historical non-reset first H9 Exit native evidence remains valid and separate.
- **Gates:** Stage0 GATE0 NOT_PASSED 0/11. #642 protected hot-order retention fails closed and data SSD is 94% used (~13.2GB available), #866/#646 old job directories have unknown terminal outcome. NEXT: required documentation PR scope/quality and exact main readback, then bounded approved read-only storage/job reconciliation, no bulk download/purge.




### 2026-11-22 — separate historical H9 18h first-Exit cross-day causal proof


**Exact source-review correction before merge:** first PR #891 head ec0ffa9c30654f74d1821be3d246584af89250d8 had required scope SUCCESS but Python3.12+3.13 Ruff regression FAIL, 5 diagnostics only in research tests (E741 x2, F401, I001, UP017). Resolved those five named style errors without weakening a gate or test expectations. Further read of full pinned H9 Entry handler lines 165–171 showed initial_position creates tp=None but H9 handler immediately sets an Entry-time eligible opposite L5-3 TP (live strictly after Entry seq). Replaced incorrect generalization in validator, added three targeted positive preservation tests (LONG and SHORT seeded resting TP, no eligible Entry target followed by marketable next 5m); **18 tests total**. Exact corrected source was rerun on host as cripta in-memory with SELFTEST_PASS6 and native+compact 2-case PASS unchanged. Fresh full GitHub CI is still required and NOT VERIFIED as of this checkpoint.


- **CHECKED HERE:** [Stage0 §20](STAGE0_SOURCE_INVENTORY_2026-11-21.md): original #866 partial 183d ledger H9CONT_18H_S48_OFF, immutable source hashes pinned, two original UTC days each for selected ARBUSDT LONG 2025-05-23→May24 and APTUSDT SHORT 2025-08-07→Aug08. Reconstructed exact historical RAW H9 108×5m + 15m anchored union from SHA-checked causally closed L53 frozen states and original Bybit public trades, preserving tied source-time physical row order. Historical initial_position() starts tp=None, but H9 Entry handler seeds eligible opposite RAW L53 resting TP immediately with tp_live_after_seq=Entry seq; thereafter local exact stop/resting/marketable/raw-soft/H9-timer precedence. **2/2 true first H9_LOSS_CONTINUOUS Exit exact original vs compact and frozen ledger** (global row order, timestamp, reason, price, first_h9_loss_ts) with 1 adverse start/0 reset each. LONG exit order7,519,733 at0.3967, adverse first1748033100; SHORT exit order20,257,485 at4.6840, adverse first1754628300.
- **Bounded resource:** four whole original source days, 680,250 trades, original gzip28,255,482 B; selected Entry→Exit intervals 460,300 events / compressed2,533,247 B (not whole-day comparison); previous LONG-only RSS109,552 KiB, combined RSS NOT MEASURED. Executed exact new source in-memory under cripta: SELFTEST_PASS6, full 2-case PASS, 0 server writes. Git branch includes research/history/native_h9_continuous_qc.py and 18 targeted fixture/negative tests in tests/research/; full GitHub scope/quality **NOT YET VERIFIED**.
- **No gate promotion:** old #866 153 H9_LOSS_CONTINUOUS result rows were only ledger-self-consistency checked; these are 2 hand-picked first-event paths, no independent Entry/Portfolio/ATR/full history. Stage0 0/11, #642 financial hot-order retention and 94% SSD, #866/#646 old running directories remain unreconciled, no bulk job/raw purge/trading mutation.
- **NEXT ONE ACTION:** GitHub scope/quality, merge/readback only if mandatory tests pass; then owner-gated data/calendar/writer inventory for Stage0.




### 2026-11-21 — independent raw L53 softstop local causal first-event validation
- **CHECKED HERE:** [Stage0 §19](STAGE0_SOURCE_INVENTORY_2026-11-21.md) — two selected *same-day* H9CONT_18H_S48_OFF SOFT_STOP records with `soft_stop_cause=L53_RAW_MINUS4_WIDTH4`, both holding <18h (so the competing continuous H9 loss timer cannot fire yet). Original BULL25 native row data + frozen causally closed 5m L53 SHA256 verified, exact historical source fingerprint matches reference #866 183d partial. Recomputed TPOnly/HARD_STOP precedence and RAW adverse <=−4% / working_width>=4 first SOFT_STOP on original and separately decoded compact stream; **2/2 earliest Exit reason/global source order/time/price exactly match saved ledger**, APT LONG 2025-04-06 (156 5m transitions, 10 TP changes) / INJ SHORT 2025-05-22 (180, 21), zero competing earlier exits.
- **Measured:** 2 full-day raw source files, 449,284 trades, 18,054,108 original gzip B, selected Entry→Exit intervals compact 1,771,713 B (different denominators; no full-day compression claim); prior bounded pilot RSS ≈99,960 KiB. Exact new stdlib-only source `research/history/native_raw_softstop_qc.py` run via `sudo -u cripta python3 -B -c` returned SELFTEST_PASS5 and PASS_BOUNDED_RAW_L53_FIRST_SOFTSTOP2, 0 server writes. 12 research-only regression/negative fixture tests committed to branch. **Required GitHub CI NOT YET VERIFIED**.
- **Limits:** H9 continuous timer genuinely NOT examined (790 scenario references), full 2025/2026 source universe, independent Entry/GeometrySpec/ATR, portfolio/fill/fees NOT checked. GATE0 NOT_PASSED (0/11), #642 financial retention HOT_ORDER_PRESENT and storage 94% used, stale #866/#646 owner states unresolved. No production, Exchange or long research compute mutation.
- **NEXT:** exact scope+quality pass, merge/readback, then independent bounded H9 timer causal pilot.




### 2026-11-21 — independent frozen closed-only L5-3 TPOnly first-market-exit recheck
- **CHECKED HERE:** [Stage0 §18](STAGE0_SOURCE_INVENTORY_2026-11-21.md) — exact #866 183d partial source fingerprints for historical TPOnly / base / 2025 portfolio match frozen code; original daily gzip source and separately frozen 5m L5-3 states hashes match archived QC/Entry manifests. Deterministic LOCAL historical TPOnly Exit transitions on four selected same-UTC-day CLASSIC_S48_OFF positions, with Entry fixed to ledger (not regenerated): first -10% HARD_STOP → old resting TP → newly available opposite RAW L5-3 candidate at next fully closed 5m bucket, marketable if reached. **4/4 MARKETABLE_TP first events exact original native vs decoded compact order/time/price and saved ledger**, no earlier stop/TP, 36/25/12/22 bucket transitions, 7/9/2/0 TP target changes for INJ LONG/LTC SHORT/DOT LONG/APT SHORT.
- **Measured:** 4 original complete day files / 881,605 original native rows / 34,450,433 B gzip, selected Entry→Exit intervals only 353,318 B compressed. Previously observed pilot RSS ~29,032 KiB. The compact value is **not** a comparable full-day compressed ratio. All runs read-only on host cripta, no server/production output.
- **Reproducible QC source:** research/history/native_tp_causal_qc.py, explicit source/frozen/Entry-manifest/ledger paths + max 4 cases, max6h/case, max32MiB source, max16MiB frozen state, max30k interval trade rows, max4MiB in-memory compact. Code selftest 5 PASS and all four real cases PASS from exact inline source; tests/research/test_native_tp_causal_qc.py includes 10 positive/negative fixture tests. **GitHub CI NOT YET VERIFIED** at this checkpoint.
- **Limits:** no independent Entry/H9/ATR200 construction, SOFT_STOP, multi-symbol portfolios, money/Exchange fills; no Stage0 promotion (0/11), no bulk download/purge/runner; #642 safety-retention and #866/#646 job ownership remain unresolved.
- **NEXT:** required GitHub scope + 4 quality jobs, then independent main readback; next small causal SOFT_STOP research candidate only after this release checkpoint.




### 2026-11-21 — independent historical first-HARD_STOP event pilot
- **CHECKED HERE:** [Stage0 §17](STAGE0_SOURCE_INVENTORY_2026-11-21.md) — frozen historical source SHA256 3f8e768cf4c6d9cf6ea0d25ecb1fe23c69fbfc2b072e43192ae00d52d8a43a10 matches reference #866 183d result; independent scan from original Entry strictly to Exit confirms **5/5 unique native -10% first crossings** (2 SHORT/3 LONG), 26 scenario references, no earlier stop crossing, exact compact source-order/time/price parity. Five selected gz files, 1,402,199 rows; 55,929,628 original vs 8,373,752 compressed price-order bytes; measured peak RSS ≈25,272 KiB.
- **Expanded existing checker:** `native_ledger_pointer_qc.py --verify-hardstop-first-hit` pinned to frozen model, fail-closed on unpinned SHA, incorrect ordinal, absent/earlier cross, >32 same-day probes; short in-memory run over all five symbols on 2025-05-08/2025-09-22: 10 files, 2,616,045 native rows, **209/209 actual pointer checks**, 5/5 unique first hardstops, 102,556,474 B native / 15,388,968 B compact, 0 server writes. Selftest 7 cases, targeted LONG/SHORT/negative cases added under `tests/research/`; **GitHub full CI NOT YET VERIFIED** at this checkpoint.
- **No gate promotion:** sample deliberately selected; not independent dynamic TP, SOFT_STOP, geometry, new Entry candidate, portfolio or economics replay; `GATE_0=NOT_PASSED`, 0/11. #642 hot-order protection, disk 94% used, two old #866/#646 record ownership/outcome unresolved. No new research job/production/DB/Exchange/LIVE mutation.
- **NEXT:** CI/scope review, exact PR merge only if PASS, then bounded dynamic TP/SOFT_STOP causal reference proof; no bulk download/purge.



**CI scope note #887:** `quality` passed on initial head but required `scope` rejected `tests/` (CORE) in `research/*`. Test moved to canonical `tests/research/` without logic changes; old path deleted. New full scope/quality PASS and independent merge still NOT CHECKED.



### 2026-11-21 — первый реальный native Entry/Exit source-pointer тест, immutable partial job rescue
- **CHECKED HERE:** [Stage0 forensic §16](STAGE0_SOURCE_INVENTORY_2026-11-21.md) — отдельный старый #866 H9CONT 183d partial `QC_PASS` result (`197794465` ticks, `13052` ledger lines), verified complete ledger SHA256 `1541f1c2ddd68a5ae04ab080d72d6f9ff74dbbb9d7615e97ee710c158dfc0b31`. Subsequent 90d progress stale; full three-period runner job **NOT COMPLETED**, active worker absent. #646 direct 1h smoke reports `SMOKE_EXIT_ZERO` / `130697` ticks/18 scenarios, not a canonical runner-completed 29d job. Both owners notified, zero cleanup/restarts.
- **Real evaluation days (2025-04-01 and 2025-05-30)** — ten original gzip archives fresh hash/size verified against historical `qc_full` `10/10`, original `2259413` rows, saved ledger Entry **163/163** exact source-order/time/price/trdMatchID; Exit **174/174** source time/order and correct execution-price contract: HARD_STOP 24, SOFT_STOP 24 exact prints, RESTING_TP 126 directional limit crossings (10 expected limit-vs-print differences, one unique event). **337 ledger references, 42 unique event identities; zero unexplained diff**. Frozen source hashes for relevant readers and TP semantics matched ledger's `source_snapshot_sha256`. Strict one-based global source order recovered; previous naive zero-based mismatch is a verifier bug, not code regression. Price-only in-memory gzip 15.304% of original gzip on these days.
- **Source engineering:** `research/history/native_ledger_pointer_qc.py` with explicit read-only CLI and bounded per-file limits (max 3 dates, 32MiB gzip source + 32MiB in-memory stream/file), immutable result/source hashes and fail-closed row/event assertions. Exact script source selftest and two-day source-mode PASS without server writes. New `tests/research/test_native_ledger_pointer_qc.py` regression suite staged in GitHub branch; CI **NOT YET VERIFIED** at this checkpoint.
- **NOT CHECKED HERE:** full independent dynamic Strategy Entry/Exit/portfolio replay, all three periods' checkpoint parity, API/Exchange, full calendar; FINANCIAL retention guard still `HOT_ORDER_PRESENT` (2 hot orders/one open position at previous read-only check). `GATE_0=NOT_PASSED`, `0/11`. No DB/Trading/Exchange/LIVE/server filesystem mutation under #878.
- **NEXT ONE ACTION:** pass code regression/CI, merge exact research-only source/evidence if PASS, then resolve external stale job metadata and #642 financial-safe storage budget before heavy work.



### 2026-11-21 — all-known-native-source manifest / filesystem integrity audit
- **CHECKED HERE:** [Stage0 evidence §15](STAGE0_SOURCE_INVENTORY_2026-11-21.md). All **1,660** logical known original file-days (965 BULL25, 500 WARM90, 195 RECENT29) verified via normalized manifests against current filesystem: strict filename/calendar, path/size positive and matching, SHA256 field present, all symlinks resolvable, no per-range gaps or duplicates. **0 metadata discrepancies**; 615 paths are symlinks, so logical gzip bytes 13,306,684,338 must not be mistaken for physical `du`.
- **NOT CHECKED HERE:** 1,660 new SHA256/CRC payload reads, entire native source-order/Entry/Exit parity, 357 unsampled UTC dates per symbol, provider data/retention proof. Do not upgrade existing historical manifests to fresh full QC by this metadata-only audit.
- **GATE:** still `STAGE_0=IN_PROGRESS`, `GATE_0=NOT_PASSED` and `0/11`; no server write, bulk source download or financial mutation. The `HOT_ORDER_PRESENT` safeguard remains under #642, while old #866/#646 terminal/cleanup ownership remains open.



### 2026-11-21 — Stage0 расширенный sample + точный защитный gate retention
- **CHECKED HERE:** [Stage0 §14](STAGE0_SOURCE_INVENTORY_2026-11-21.md) — 10 original native files (5 symbols × 2025-03-22 / 2026-09-11), 2,160,751 native trades, exact price/timestamp/source-ordinal roundtrip and **80/80 synthetic threshold first-contact matches**, weighted price stream 12,141,377 vs original gzip 81,926,194 B = **14.82%**. Generic price-contact test, **not** real Strategy native first-event parity. Single-process sampled peak RSS ≈26 MiB.
- **All-field control:** 2,160,751 full source CSV text values + ordinal roundtrip exact, but gzip output 98,050,882 vs original 81,926,194 B = **119.68%** (larger), peak RSS ≈79 MiB. No generic full MarketFacts codec proven; original raw not replaced.
- **Native retention blocker:** installed `--check --batch-limit 1` under `cripta` returned `NativeTradeRetentionBlocked: NATIVE_TRADE_RETENTION_HOT_ORDER_PRESENT`. Independent `BEGIN READ ONLY` aggregate DB counts: hot_orders **2**, hot_positions **1**, nonclosed ownership **1**. Installed script explicitly requires `hot_orders == 0` in both check/apply before deletion; this is a fail-closed protection guard. Unit failed 14:52:25 UTC, its exact stderr still unavailable. No guard bypass or financial mutation. Evidence posted to storage owner #642.
- **Storage:** Data SSD **13,280,264,192 B free / 94% used**; naïve missing raw budget based on sampled historical mean ≈14.31GB (unverified approximation, not fixed actual sizes) already exceeds free before reserves. Bulk backfill remains blocked. Old orphan/cleanup #866/#646 outcomes unresolved.
- **GATE:** `ACTIVE_STAGE=0`, `GATE_0=NOT_PASSED`, `STAGE_GATES_PASSED=0/11`. No new #878 job, downloads, raw deletion, DB/Exchange/Strategy/LIVE/service change. **NEXT:** separate owner #642 financial-order-safe retention/capacity decision and #866/#646 job resolution, then formal full-consumer native replay pilot.



### 2026-11-21 — внешний #866 183d job достиг terminal `completed`
- **CHECKED HERE:** [Stage0 §13](STAGE0_SOURCE_INVENTORY_2026-11-21.md) — separate `C2-R866-HS10TO2-LS-183D-20261121` moved to `jobs/completed`, durable `status.json` and `result.json` say `exit_code=0`, finished at epoch `1795267901`. Worker `4136843` observed with no child; own `stdout.log` reports `QC_PASS`, `197,794,465` ticks and `27,475` rows. External job QC not independently verified by #878; do not close #866.
- **GATE:** active external worker no longer in flight at observed instant, but two old #866/#646 orphan/cleanup records remain and native retention is still broken. `GATE_0=NOT_PASSED` (0/11); no #878 worker, code or raw-disk mutation.



### 2026-11-21 — Stage 0 remote Bybit object presence по границам истории
- **CHECKED HERE:** [Stage0 §12](STAGE0_SOURCE_INVENTORY_2026-11-21.md) — `curl -I` (**HEAD only**, no archive download) for all 5 symbols on `2025-01-01` and `2026-11-20`: **10/10 HTTP 200**, nonzero Content-Length. LTC additionally at `2026-04-15`, `2026-08-20`, `2026-10-20`: **3/3 HTTP 200**. All are outside sampled local covered dates and verify remote *object presence*, not complete provider day matrix, CRC, contents, native parity or actual acquisition.
- **Reuse:** BULL25/WARM90/RECENT29 local source remains preserved. These HEAD observations support a bounded future exact gap-only acquisition plan after storage/job gates, not blanket downloads.
- **GATES:** `0/11`, `GATE_0=NOT_PASSED`, `GATE_2=NOT_ATTEMPTED`; no new research job/server write. NEXT: external job outcomes + native retention storage owner, then safe full-field/native event pilot.



### 2026-11-21 — Stage 0 feasibility: точный ценовой порядок без изменения сервера
- **CHECKED HERE:** [Stage0 §11](STAGE0_SOURCE_INVENTORY_2026-11-21.md) — два существующих native gzip прочитаны under `cripta`, цена/время/исходный порядковый номер сериализованы как строки в in-memory gzip, SHA256 + readback of all 41,745 and 118,896 rows **exact**; получено `14.28%` и `16.00%` от размеров native gzip. Native timestamp ties сохранились в source order.
- **CONTROL:** all original trade field strings + ordinal, same in-memory codec, is `117.41%` and `121.33%` of native source gzip: **увеличение**, не готовый компрессор full MarketFacts. Price-only stream lacks side, size, trade ID, RPI, OHLC/Geometry/Entry/Exit dependency evidence; cannot substitute native before consumer/QC gates.
- **Capacity & jobs:** data free `13,299,777,536` B at observation, 94% used; #866 active 183d worker, no #878 job. Timer-driven native-hot-retention failed again at 13:24:26 UTC. Installed script requires `postgres` UID, and `systemctl show` says `User=postgres`; exact error cause unknown.
- **GATES:** `GATE_0=NOT_PASSED`, `GATE_2=NOT_ATTEMPTED`; new code, disk writes, DB/Trading/Exchange changes and archive purges **none**. NEXT: close stale job/retention safety with respective owners and choose formal complete-field/native-event pilot.



### 2026-11-21 — найдено повторное использование старых source QC
- **CHECKED HERE:** [Stage0 source inventory §10](STAGE0_SOURCE_INVENTORY_2026-11-21.md). Исторический 2025 BULL25 `965` files / `204,446,371` rows with `FULL_QC_PASS` evidence, 2026 WARM90 `500` files with `ALL_FIVE_PASS` independent-input-QC manifest; RECENT29 `195` per-file manifest entries with hashes/row counts, but fresh full independent QC not redone. Two fresh sample SHA256 matches old 2025/2026 manifests.
- **REUSE RULE:** preserve exact source order and old manifests/fingerprints; do not acquire duplicates of known days; historical manifest PASS and two fresh samples **do not** pass all #878 native-entry/event parity.
- **GATE 0:** remains `NOT_PASSED`; external job-state and disk/native retention gates outstanding.



### 2026-11-21 — этап 0, live runner identity и холодные источники
- **CHECKED HERE:** [STAGE0_SOURCE_INVENTORY_2026-11-21.md §9](STAGE0_SOURCE_INVENTORY_2026-11-21.md) — actual loaded runner.py, PID 4136843 → единственный child PID 483140 #866 HS−10…−2 (183d, 36 scenarios), обновляемый stdout. Это **чужой активный job**; #878 новый не стартовал.
- **EXTERNAL JOB OUTCOMES:** старый #866 H9CONT `running` без result/worker и ~33h старый stdout = **STALE/ORPHAN CANDIDATE, OUTCOME UNKNOWN**; #646 `SMOKE_EXIT_ZERO` в старом пилотном status, без canonical result, под `running` = **CLEANUP UNKNOWN**. Предшествующий #866 S48 183d имеет `completed, exit_code=0`, но research QC в #878 не доказан.
- **Data sources:** 3,500 cold archive directories/8,249 files scanned by name (partial; 64 pending, no ZIP internals, 2 Unix permission denials). #158 SPOT 30d cache for each symbol duplicates target calendar dates but is **not** proven native LINEAR. Five-symbol logical gzip input bytes `13,306,684,338` across 332 days; symlink overlap, physical bytes **NOT VERIFIED**.
- **Capacity/safety:** 13,302,910,976 B data SSD free, 94% used, 2,527,444,992 B RAM available, zero swap. `cripta-market-hot-retention.service` repeatedly failed in timer run at 11:46:43 UTC, second native hot retention phase exit1; owner #642. **No #878 core/trading/server mutation or data download.**
- **GATE:** `0/11`, `GATE_0=NOT_PASSED`, remaining job cleanup, storage/cold-source and writer budget gates.
- **NEXT:** reconcile exact stale jobs by owner/runner, resolve #642 storage blocker and only then bounded native acquisition/QC pilot.



### 2026-11-21 — этап 0, дополнительный read-only discovery и native source sample QC
- **CHECKED HERE:** 276 run dirs, bounded `inputs/data/source` path scan: 15 target `public_trades` directory hits, **0 новых ranges**; top-level migrated/current/cold paths checked with limited depth. Два отдельных compressed native files прочитаны полностью: 2025-03-22 ARBUSDT 41,745 trades и 2026-09-11 LTCUSDT 118,896 trades, SHA256, UTC/price/nondecreasing timestamp checks pass; `RPI` schema difference confirmed. Equal-timestamp adjacent pairs **26,157** и **80,507** соответственно → exact original source row order обязателен.
- **Capacity:** Data SSD 94% used, 13,317,177,344 B free at check; RAM available 2,721,501,184 B, zero swap. Existing #866 and #646 running directories not reconciled; no runner job submitted.
- **Adjacent risk:** `cripta-market-hot-retention.service` failed 2026-11-21 10:06:59 UTC (second native retention ExecStart status 1), root cause unknown, no change under #878. Owner #642 must assess separately; guard against new bulk data.
- **GATE 0:** NOT PASSED (0/11), daily coverage outside inspected roots remains UNKNOWN, full native parity NOT VERIFIED. Detailed [Stage 0 evidence §8](STAGE0_SOURCE_INVENTORY_2026-11-21.md).
- **NEXT:** reconcile exact stale job owners/outcomes, bounded cold/migrated source discovery, then minimal measured pilot without touching prod/raw retention.



### 2026-11-21 — этап 0, первый live read-only источник
- **CHECKED HERE:** [STAGE0_SOURCE_INVENTORY_2026-11-21.md](STAGE0_SOURCE_INVENTORY_2026-11-21.md) — exact roots, actor, resource preflight, day intervals, raw header schema `RPI`, existing 2025 L5-3/Entry artifacts, job directory states. GitHub base `e3717c4e8feddea94edfd4d9aebdbdfc3b9b9cdc`; source mirror clean/HEAD same.
- **Coverage:** 5 symbols × 332/689 UTC days by filename/positive size **in four sampled roots**; other 357 days **NOT FOUND IN SAMPLED ROOTS**, not proven absent globally. 2025 Apr–Sep existing geometry manifest status `RUNNING_NOT_VERIFIED`, not promoted to evidence pass.
- **Capacity:** Data SSD available 13,317,492,736 bytes (94% used), RAM available 2,727,899,136 bytes, 4 CPU, no swap. Not authorized to download large chunks before worker/RSS/disk preflight.
- **Jobs:** two `running` directories for other work (#866/#646); one old stale `running` status, other has `SMOKE_EXIT_ZERO` but still in `running`. `JOB_OUTCOME_UNKNOWN` until independent reconciliation, no extra worker started.
- **Stage gate:** `GATE_0=NOT_PASSED`; `SOURCE_QC=NOT_VERIFIED`; no production/DB/Exchange/LIVE mutation and no raw purge.
- **NEXT:** read-only migrated/cold/current source discovery and resolve exact external job ownership/status before any new runner.


### 2026-11-20 — план / исходный checkpoint
- **Owner:** вести долгосрочный план и чек-лист прямо в GitHub `research/`, чтобы любой новый чат видел текущую стадию.
- **CHECKED HERE:** GitHub `main=7e387c7d06949f0f1c4627d5169c855bd3a1f42f` до публикации; Project Source 11 документов соответствовали GitHub по blob SHA; серверный source_checkout HEAD exact, рабочее дерево чистое; server worktree list 151 записей, среди них нет очевидно совпадающего worktree по имени; хост robot operational; research intake и runner units running; GitHub Issues #454/#158/#227/#638/#866 обнаружены, новая Issue #878 создана.
- **NOT CHECKED HERE:** server dataset calendar/bytes/coverage, live job/writer/locks, RAM/SSD/current load, exact actor/FS ACL for proposed writer, native replay E2E, real execution/QC. Существующие unit liveness не доказывают работу конкретного research job.
- **Change:** только research plan/Issue. Нет запуска research job, DB/Exchange/Strategy/production changes.
- **Следующее действие:** Этап 0 — закончить read-only inventory datasets/job/writer/resources, записать фактическую матрицу и только затем выбрать пилотные chunks.

**Правило последовательности:** активная стадия одна. Сначала закрыть gate текущей стадии, затем начать следующую. Исключения для независимых подготовительных read-only задач разрешены без повышения статуса и без маскировки незакрытого gate.
