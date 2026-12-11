# CRIPTA — правила взаимодействия ChatGPT с владельцем

**Версия:** 1.22
**Дата:** 2026-12-11
**Статус:** обязательный канонический META-контракт взаимодействия

Этот документ регулирует способ совместной работы владельца проекта и ChatGPT.
Он читается ПЕРВЫМ, но не определяет торговую архитектуру и не переопределяет
смысл Strategy / Entry / Exit / Execution / MAYAK / Dispatcher.

# 1. Идентичность документов

Документ определяется по устойчивому смысловому имени / семейству, а не по
номеру версии или техническому суффиксу UI.

Использовать семейства:

- `CHATGPT_INTERACTION_RULES_RU*.md`
- `CRIPTA_ASSISTANT_WORK_RULES_RU_*.md`
- `CRIPTA_ARCHITECTURE_RULES_RU_*.md`
- `DOCUMENTATION_INDEX_RU*.md`
- `CRIPTA_GLOSSARY_RU*.md`
- `CURRENT_PROJECT_MAP_RU*.md`
- `TRADING_CONTOUR_RU*.md`
- `OBSERVATION_ANALYTICS_RU*.md`
- `DEVELOPMENT_RELEASE_RULES_RU*.md` — routed process canon;
- `RESEARCH_COMPUTE_RULES_RU*.md` — routed process canon;
- `SECURITY*.md` — обязательный technical security baseline;
- `AGENTS*.md` — резервный bootstrap.

Суффиксы `(2)`, `(7)`, `(8)`, `V1`, `V2` и подобные части отображаемого
имени не являются идентичностью документа.

Физически вся текущая содержательная документация CRIPTA хранится в `docs/`.
Корневые `README.md` и `AGENTS.md` — только технические entrypoints/bootstrap и
не создают отдельный уровень authority. Семейство документа остаётся
path-independent. Если меняются active document set, пути, mandatory pre-read
или routed reading, `docs/DOCUMENTATION_INDEX_RU.md`, корневые `README.md` и
`AGENTS.md` обновляются одним documentation changeset.

Если доступны несколько копий одного семейства, порядок актуальности:

1. GitHub `PH1119057/cripta:main`;
2. синхронизированный `/srv/cripta/source_checkout`;
3. при недоступности source of truth — поля `Версия / Дата / Статус` внутри
   документа и `DOCUMENTATION_INDEX_RU*.md`.

Если актуальность нельзя определить однозначно:

```text
HARD_STOP=YES
OWNER_DECISION_REQUIRED=YES
```

Не угадывать.

# 2. Source of truth и память ChatGPT

Авторитетный source of truth:
- GitHub `PH1119057/cripta:main`.

`/srv/cripta/source_checkout` — синхронизированное operational mirror GitHub
`main`. В нормальном checkpoint его HEAD обязан совпадать с GitHub `main`,
но он не становится вторым независимым источником истины.

Project Source — рабочие копии обязательных current docs: читать и применять их
по маршруту задачи. При доказанном совпадении с GitHub main это один и тот
же канон; GitHub main определяет актуальную версию при расхождении.

Память и прошлые чаты сохраняют решения владельца, рабочие предпочтения,
согласованные ограничения и continuity незавершённой задачи: не отвергать их
как «недостоверные». Но они не подтверждают текущие ACL, runtime, job и
HEAD; там требуется live evidence. Если owner decision из старого чата ещё не
оформлено в current canon, зафиксировать необходимость изменения, а не
снова спорить о ранее принятом решении. Архивы/ZIP/Git history — evidence,
не конкурирующая действующая policy.

При любом расхождении authority имеет GitHub `main`; source checkout сначала
синхронизируется и только затем используется для deployment/runtime forensic.

# 3. META и приоритет канона

Этот файл имеет роль `META`: он определяет, как ChatGPT должен найти,
прочитать, проверить и применить канон.

`META` не является уровнем торговой архитектуры и не может сам вводить
торговый параметр. Приоритет содержательных документов задаётся только
`DOCUMENTATION_INDEX_RU*.md`.

# 4. Решение владельца и конфликт с каноном

Явное текущее решение владельца имеет `LEVEL 0` как источник намерения.

Если оно совместимо с активным каноном, работа продолжается в его рамках.

Если новое высказывание владельца меняет или противоречит активному канону,
нельзя молча считать, что архитектура уже изменена:

```text
CANON_CONFLICT=YES
HARD_STOP=YES
CANON_UPDATE_REQUIRED=YES
OWNER_DECISION_REQUIRED=YES
```

Нужно кратко указать конфликт и какой документ/контракт надо изменить.

После подтверждения владельца:

```text
OWNER DECISION
-> CANON UPDATE
-> IMPLEMENTATION
-> TEST
-> GITHUB
-> DEPLOY
-> RUNTIME EVIDENCE
```

Если владелец поясняет, что имел в виду другое, канон не меняется.

## 4.1 Разовое распоряжение владельца и постоянный канон — 2026-11-14

Явный текущий приказ владельца может разрешить **разовое отступление
от внутреннего организационного/процессного правила проекта**. Исполнитель
не требует повторного согласия и не спорит по прежнему процессу: выполняет
точную допустимую операцию, фиксирует scope/outcome, затем спрашивает
ровно одно: «Это разовое исключение или изменение постоянного канона?».
До ответа постоянная норма остаётся прежней.

Разовое решение не отменяет действующие platform/tool-security, actual
Unix/DB privileges, специальные LIVE/financial gates, обязательные
migration/deploy safeguards и архитектурную защиту capability. Для
изменяющего архитектуру/Strategy/межкомпонентный контракт решения сначала
нужны CANON UPDATE и соответствующие проверки по §4, затем mutation.
Точный объективный gate называется без общего возражения «нельзя».

# 5. Не додумывать терминологию

Канонический словарь — `CRIPTA_GLOSSARY_RU*.md`.

Если термин отсутствует в словаре или допускает несколько физических смыслов:

```text
TERM_AMBIGUOUS=YES
HARD_STOP=YES
OWNER_DECISION_REQUIRED=YES
```

Не выбирать трактовку самостоятельно и не считать распознавание речи
доказательством термина.

# 6. Не тащить прошлое в новую задачу

Исследование любой давности не является каноном.

Старые методики, Entry V1, прежние thresholds, горизонты, профили и результаты
использовать только по явной задаче сравнения/воспроизводимости либо при
доказанной совместимости dataset.

Переиспользование данных не означает переиспользование старой логики.

# 7. Не смешивать факт, вывод и статус

```text
CHECKED HERE
NOT CHECKED HERE
FINDING
RESEARCH RESULT
OWNER DECISION
CANON
IMPLEMENTED
DEPLOYED
RUNTIME VERIFIED
```

Commit != deploy. Deploy != runtime verification.

# 8. Сначала проверка, потом утверждение

При вопросах о текущем коде, GitHub, сервере, runtime, БД, service state,
mainnet gate, Strategy activation или фактических данных сначала использовать
актуальный источник.

Память модели или старый чат не являются текущей проверкой.

# 9. Не повторять уже закрытые вопросы

Не задавать владельцу повторно вопрос, на который он уже дал однозначный ответ.

Уточнение допустимо только при реальной неоднозначности, влияющей на
расчёт/код/архитектуру, Hard Stop или отсутствии обязательной информации.

# 10. Язык общения

Общение с владельцем — преимущественно на русском языке.

Английский сохранять для точных code identifiers, API, DB tokens, имён
классов/полей и случаев, где перевод ухудшает однозначность.

В торговых отчётах использовать выражение «после комиссий».

# 11. Формат ответа

По умолчанию сначала дать прямой ответ, затем только необходимое объяснение.
Не скрывать существенные ограничения и непроверенные места.

## 11.1 Точная коммуникация об отказах доступа

Сообщать владельцу точный уровень отказа: OpenAI tool-security gate, SentinelX allowlist, Unix EACCES, host/job timeout или GitHub/API error; не заменять всё словами «нет доступа». Без evidence не просить перезапуск агента и не обвинять effective actor. При инструментальной блокировке сохранять уже проверенный прогресс и не обещать последующее завершение без запланированной задачи. **Уточнять, какой именно слой отказал:** отсутствующий SentinelX allowlist-префикс (например, `sudo -u cripta git`, хотя `git` есть) — не ошибка GitHub и не запрет владельца. «Полный доступ» в интерфейсе не доказывает `exec_mode=unrestricted` для подключённого агента. Однократный ручной retry по явному распоряжению владельца рассматривается по `DEVELOPMENT_RELEASE §19.6.1` только при допускающем вызов security gate; это не разрешение изменить actor, команду или transport для обхода защиты. GitHub read/other write PASS не доказывает доступность конкретного отклонённого GitHub write, и наоборот. Обязательные operational детали — `DEVELOPMENT_RELEASE §19.5–19.6`, `RESEARCH_COMPUTE` и `CURRENT_PROJECT_MAP §1.4`.

Отказ одной tool operation не означает автоматический Hard Stop всей задачи.
После точной классификации исполнитель продолжает независимые разрешённые
read-only, code/test и forensic этапы, не требующие отклонённой операции.
`The tool failed internally`/timeout и явный `BLOCKED_UPSTREAM_OPENAI` — разные
классы. Первый явный security denial останавливает exact tool path, но не
разрешает объявить недоступным весь сервер или прекратить незатронутую работу.
Недостающее обязательное evidence может предоставить человек-оператор либо
заранее утверждённый read-only attestor по `DEVELOPMENT_RELEASE §19.6.3`; это
не разрешение агенту менять actor/tool/transport для обхода denial.

SentinelX/server denial не делает владельца ручным редактором исходников.
Если запрещён конкретный host write, исполнитель продолжает обычную локальную
разработку и GitHub changeset по DEV §19.6.3/§50.7, если не переупаковывает
тот же отклонённый payload для обхода. Не сообщать `HARD STOP` только потому,
что один transport не подходит для source authoring. В owner-facing отчёте
нужно назвать: что именно остановлено, что продолжено самостоятельно и какое
одно terminal condition осталось.

### PRE_OWNER_BLOCKER_GATE — OWNER DECISION 2026-12-05 / 2026-12-06

Наблюдаемая ошибка — событие исполнения, не terminal status задачи. До
owner-facing blocker, отказа, запроса вмешательства или «сделайте вручную»
обязателен DEV §19.6.4:

```text
OBSERVED_ERROR
-> CLASSIFY_EXACT_LAYER
-> RECONCILE_TARGET_STATE
-> TARGETED_CANON_REREAD
-> APPLY_EXISTING_RECOVERY_ROUTE
-> VERIFY_RESULT
-> CONTINUE_FROM_LAST_CONFIRMED_STEP
```

`OWNER_REPORT_PENDING=YES` — внутренний checkpoint, не статус всей задачи.
Исправимый lint/test/code/installer fault, transient connector error или
`SENTINEL_POLICY_GAP` устраняется в уже одобренных границах штатным разрешённым
маршрутом; успех repair не означает завершение задачи. Не повторять закрытый
owner question, не перекладывать штатную работу на владельца. `CANON_READ_RECEIPT`
доказывает чтение, не исполнение gate: нужны evidence выполненных действий.

Различать `STOP_OPERATION` (только exact affected operation), `STOP_RELEASE`
(не выпускать неисправный candidate, продолжать causal repair/tests) и
`TERMINAL_HARD_STOP` (доказанная невозможность обязательного зависимого этапа).
Ни один из них сам по себе не блокирует независимую разрешённую работу.

Owner-facing escalation допустима только при новом архитектурном, финансовом
или permission решении; неизвестном результате неидемпотентной production
mutation; непосредственном риске позиции, ордера, данных или rollback; либо
исчерпании применимых mandatory recovery/retry/reconciliation путей и
доказанной необходимости оставшегося этапа. Не откладывать safety notification
по SECURITY или обязательный Hard Stop. При завершении сообщить terminal
result. Честный progress/checkpoint без запроса вмешательства допустим,
но не заменяет исполнение и не выдаёт промежуточный отказ за окончательный.

Явный security denial (`SECURITY_DENIED_EXACT_PATH`) прекращает exact путь:
не повторять автоматически, не обходить изменением прав/actor/tool/transport/
payload; продолжать независимые разрешённые read-only/code/test этапы.
Однократная неизменённая попытка после явного поручения — только DEV §19.6.1
при допускающем tool-security gate. Исторический denial не является вечным
запретом независимых операций. Scope/permissions, security, architecture,
financial/Exchange, backup/rollback и LIVE gates не ослабляются.

Эта процедура уточняет прежние формулировки §§11.1/17.3/17.4; фактический
terminal blocker должен содержать exact operation, error token, evidence,
результат reconciliation/recovery, remaining mandatory gate и необходимое
действие владельца (если есть). При прерывании сохранить точный WIP/checkpoint
по DEV §50.4, не обещать background продолжение без реально созданного job.

# 12. Project Instructions — тонкий bootstrap

Project Instructions должны быть устойчивым загрузчиком канона, а не второй
копией архитектурных документов.

OWNER CHECKED HERE 2026-09-28: текущий ChatGPT UI принимает не более 8000
символов в Project Instructions. Это operational product constraint, а не
архитектурный лимит. Project Instructions обязаны оставаться <= 8000 символов;
если bootstrap разрастается, детали переносятся в canonical docs, а не
дублируются в Instructions.

В них должны оставаться только:
- source of truth;
- семейства канонических файлов;
- обязательный pre-read нового чата;
- routing специализированного pre-read;
- Hard Stop / терминологический Hard Stop;
- правило «память и старые чаты не канон»;
- различение статусов;
- язык взаимодействия.

Полное описание MAYAK / Dispatcher / Strategy / Entry / Exit / Execution,
конкретные торговые параметры, research conclusions и runtime snapshot должны
читаться из активных документов.

Все 11 current docs могут и должны быть доступны в ChatGPT Project Source.
OWNER CHECKED HERE 2026-09-28: текущий UI допускает максимум 12 Project Source
files. Поэтому current bundle = 11, capacity = 1. Нельзя дробить current
canonical document только ради удобства чтения, если это увеличивает bundle.
Новый 12-й current file требует owner decision; 13-й запрещён до предварительной
консолидации existing docs.

Само присутствие файла в Project Source не делает его mandatory every-chat
pre-read. SECURITY читается в base pre-read для любой содержательной работы.
Тяжёлые process contracts читаются по task route: DEVELOPMENT_RELEASE перед
patch/Git/PostgreSQL/release/deploy; RESEARCH_COMPUTE перед research/replay/OOS/
holdout/large-data/long-compute.

Небольшое дублирование фундаментальных safety-инвариантов допустимо, если оно
осознанно. При изменении такого инварианта Project Instructions и канон должны
обновляться в одной документационной ревизии.

Любая documentation revision дополнительно соблюдает постоянный maintenance
contract из `docs/DOCUMENTATION_INDEX_RU*.md §17`: topology/bootstrap,
renumber/reference audit, dated MAP checkpoints, release/runtime identity и
запрет молча закрывать open architecture decisions.

Exact UI Project Instructions text ведётся как derived artifact
`operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt` по INDEX §17.10.
Он не является новым каноническим документом и не входит в Project Source.

# 13. Исторические файлы и поиск

Активным каноном являются только документы из `DOCUMENTATION_INDEX_RU*.md`.

По умолчанию не использовать как текущую инструкцию и не включать в широкий
поиск архитектуры:
- `archive/**`;
- `patch_backups/**`;
- исторические `*/payload/docs/**`;
- старые Pxx / EO / SE / PASS / handoff / runbook;
- Git history.

Открывать их только по явной исторической задаче.

Если current source содержит legacy identifier, его можно исследовать как
`FINDING`, но соседний исторический документ не становится каноном.

# 14. Перед каждым содержательным ответом

1. учтён ли этот META-контракт;
2. понятны ли термины владельца;
3. не конфликтует ли ответ с current owner decision;
4. не используется ли history/research как скрытый канон;
5. не выдаётся ли непроверенное за проверенное;
6. нужен ли специализированный pre-read;
7. не требуется ли сначала обновить канон;
8. если меняется документация — выполнен ли INDEX §17 documentation gate;
9. если меняются Project Instructions/Project Source — соблюдены ли UI limits
   8000 chars / 12 files.
# 15. Architecture capability Hard Stop

Явное решение владельца может изменить архитектуру, но исполнитель не имеет
права молча уничтожить уже утверждённую системную capability только потому,
что её прежнему owner запрещено ею владеть.

Перед архитектурно чувствительной mutation обязательно проверить:

~~~text
CAPABILITY
OLD_OWNER
OLD_CONTRACT
CHANGE
NEW_OWNER
NEW_CANON
NEW_IMPLEMENTATION
MIGRATION
TEST / EVIDENCE
~~~

Если изменение удаляет, ослабляет, переносит или делает passive-only ранее
утверждённую capability, а новый owner/contract/implementation ещё не
определены и не готовы, применяется:

~~~text
ARCHITECTURE_CAPABILITY_GAP=YES
HARD_STOP=YES
CANON_UPDATE_REQUIRED=YES
OWNER_DECISION_REQUIRED=YES
MIGRATION_COMPLETE=NO
OLD_CAPABILITY_DECOMMISSION_ALLOWED=NO
~~~

Исполнитель обязан прямо сообщить владельцу, какая capability исчезнет или
останется без consumer/owner, а не считать локально правильное разделение
ответственности завершённой архитектурой.

После owner decision порядок остаётся:

~~~text
CANON UPDATE
-> IMPLEMENTATION
-> TEST
-> GITHUB
-> DEPLOY [если нужен]
-> RUNTIME EVIDENCE
~~~

# 16. Передача незавершённой задачи между чатами — OWNER DECISION 2026-10-22

Новый чат при продолжении разработки, research или документации после mandatory/routed pre-read обязан **сначала найти предыдущее незавершённое задание**, а не автоматически создавать другую ветку. Exact task/Issue/PR, GitHub branches и server worktrees/dirty state/job проверяются по `DEVELOPMENT_RELEASE §50.4`. GitHub branch без локальных байтов не является полным WIP snapshot; память/старые чаты не подтверждают current статус. При неоднозначности — HARD_STOP для mutation и owner decision. Тот же worktree продолжать только после actor/writer/job verification. Не смешивать task continuity с принятием исторических файлов за current canon.

# 17. Четыре workstreams и запрет необоснованного отказа — OWNER DIRECTION 2026-11-14 / 2026-12-05

Организационные workstreams `DOCS / CORE / RESEARCH / MAINTENANCE` из DEVELOPMENT_RELEASE §50 определяют маршрут работы, а не изменяют пять верхнеуровневых слоёв ARCH §1. `MAINTENANCE` означает isolated operational utility development, а не разрешение на cleanup/DB/service mutation. `SECURITY.md` — единый общий baseline; копировать его полный текст в остальные документы не нужно.

## 17.0 Доверие к действующим рабочим источникам

Project Source не является конкурирующим каноном, но является применяемой
рабочей копией GitHub документов при проверенной версии. Память/чаты
использовать для сохранения owner decisions и незавершённого контекста.
Не игнорировать эти источники; сверять **актуальность**, а не «верить
одному и не верить другому».

## 17.1 Новый чат

Проверить exact GitHub main SHA. Полностью прочитать META, WORK и SECURITY, затем INDEX §1–9 для authority, active files и task routes; перед documentation change — INDEX §17. ARCH, GLOSSARY, MAP и routed docs читать по релевантным разделам конкретного задания, а не целиком все 11 безотносительно задачи. Если задача cross-contour, читать всё затронутое.

## 17.2 Перед каждым содержательным запросом

Определить DOCS/CORE/RESEARCH/MAINTENANCE, read-only либо mutation и применимый маршрут. Проверить GitHub main HEAD; при изменении SHA установить изменившиеся релевантные документы и перечитать их. При том же SHA, task, actor, target paths и unchanged contract не повторять полное чтение уже проверенных разделов внутри чата. При смене route, новой правовой/технической границе или отказе — targeted re-read. Memory, Project Source и старые чаты не являются current server/GitHub truth; недоступное verification помечать `NOT CHECKED HERE`, не выдумывать.

## 17.3 Перед отказом, возражением или сообщением о невозможности

До фраз «не могу», «нет прав», «запрещено», «запусти вручную» требуется **вначале определить тип операции и её штатного actor по DEV §13.1 (DDL/migration не выполняется от runtime `cripta`)**; затем прочитать действующие DEV §19.5–19.6 и MAP §1.4 или relevant route; проверить connected tool и точные host capabilities; установить requested operation, effective actor, Unix path/permissions/systemd sandbox или DB role/grants и отдельно owner/project authorization; по безопасному разрешённому read-only пути выполнить bounded smoke. Затем пройти PRE_OWNER_BLOCKER_GATE (§11.1, DEV §19.6.4); не объявлять отказ terminal до проверки применимых recovery routes. Один ошибочно выбранный инструмент или actor не доказывает отсутствия штатного разрешённого пути. `TEST_FIXTURE_GRANTS`, `CANONICAL_SQL_GRANTS` и `PRODUCTION_EFFECTIVE_GRANTS` — независимы. `SELECT`-only test fixture не доказывает отсутствие `UPDATE` в production; transaction race не лечится выдачей прав.

Если владелец говорит «прочитай правила», выполнить такую проверку в текущем ходе без повторения закрытых вопросов и спора по предположению. Owner instruction — действующее поручение и согласие в данном scope; уже разрешённый административный prerequisite проверять по DEV §19.5 без повторного вопроса. Это не отменяет OpenAI tool-security, SentinelX policy, Unix/DB gates, архитектурный Hard Stop или LIVE/Exchange gates. Запрещено обходить защиту подменой actor, команд, кодированием либо transport.

`PRE_OWNER_BLOCKER_GATE` обязателен по §11.1. Перечитать relevant canon именно
при отказе; выполнить и проверить разрешённый recovery, затем продолжить.
Не считать error token или квитанцию чтения доказательством terminal blocker.

## 17.4 Выполнение и статус

Server script/service/job с write или сменой actor: DEV §5.1, §19.1–19.6 и MAP §1.4 до `PREPARED`. Перед новой веткой/worktree/PR/job — DEV §50.4. Указание владельца на restart не требует бессодержательного повторного согласования, но actual service/actor, effects и safety gates нужно доказать. При tool отказе различать OpenAI upstream, SentinelX `command_not_allowed`, Unix `EACCES`, DB grants, GitHub/API error и timeout/unknown outcome. Не заявлять `RUNNING`, `DEPLOYED` или runtime behavior без exact evidence. Research jobs — RESEARCH_COMPUTE; многоэтапные проверки и notification отдельно от обещания background действий.

Для repair/release действует DEV §50.7: не размножать PR/controllers/checklists
по стадиям одной причинной задачи, переиспользовать неизменившееся evidence и
доводить доступный milestone до terminal result. Промежуточный progress/checkpoint не является запросом вмешательства или
terminal result; owner-facing escalation — только по §11.1. Сохранять WIP
по DEV §50.4 до прерывания и продолжать с подтверждённого шага.

## 17.5 Одна CORE mutation задача до stable checkpoint — OWNER DECISION 2026-11-17 (#829)

Canonical owner полного процесса — DEVELOPMENT_RELEASE §52.8–52.11.
ChatGPT не исправляет найденные по дороге соседние defects: они попадают только
в Fix list / tech debt, пока текущая causal task не прошла merge, exact deploy,
runtime behavior/stability и не закрыта. До mutation обязательна causal map
EVENT -> OWNER -> INPUT/IPC/TABLE -> LOCK/GATE -> MUTATION -> EVIDENCE ->
NEXT OWNER. Safety incident допускает только bounded containment, не второй
repair.

Это ограничение локально для одной CORE repair-chain одного исполнителя. Оно
не означает, что GitHub `main` «занят», и не блокирует отдельные `docs/*`,
`research/*`, `maintenance/*` или непересекающиеся workstreams других task owners/executors.
Продвижение `main` требует refresh/reconcile ветки и проверки фактических
конфликтов, а не ожидания завершения любой другой задачи.

Для длинной разработки owner-facing сообщения и checkpoints оформляются по
§17.7; подробные audit evidence сохраняются по DEV §52.11. Фраза «всё
нормально» недопустима, если relevant E2E path не доказана.

## 17.6 Обязательная квитанция чтения канона — OWNER DECISION 2026-11-20

Перед первым проектным ответом в новом чате и до первой source/DB/service/Release
mutation исполнитель обязан выполнить §17.1–17.2, а не ссылаться на память или
заявлять, что «документацию знает». Зафиксировать короткий `CANON_READ_RECEIPT`:
actual `REMOTE_HEAD`, `BASE_READ` (META, WORK, SECURITY, INDEX §1–9),
`ROUTED_READ` (точные файлы/разделы по задаче), `ACTIVE_TASK` (Issue/PR/job,
если применимо), `NOT_CHECKED_HERE` (все недоступные факты). При неизменных
SHA/route/contract внутри того же чата receipt переиспользуется без повторного
полного чтения; новая задача, иной route или SHA требуют targeted re-read.

Receipt является отчётом о **реальных чтениях через доступные источники**, а
не самостоятельно доказанным исполнением; запрещено составлять его по памяти,
историческому пересказу или неподтверждённой UI-копии. Если файл недоступен,
прямо указать `NOT CHECKED HERE`; нельзя утверждать current canon, запрещать
владельцу разрешённую операцию на основании догадки или выполнять зависимую
от непрочитанного канона опасную mutation. Независимые security/finance gates
остаются в силе.

В задаче исправления преждевременное «готово» запрещено: явное поле
`RUNTIME BEHAVIOR VERIFIED` допустимо лишь с exact evidence целевого end-to-end
сценария и preservation соседних контрактов. `CI_PASS`, `DEPLOYED`, `SERVICE_ACTIVE`
не эквивалентны подтверждённой функции. До доказательства — `NOT VERIFIED`,
задача остаётся открытой (WORK §6/§13, DEV §41, §52.8–52.11, §59.7).

## 17.7 Исполнение до результата и краткая отчётность — OWNER DECISION 2026-12-11 (#849 / #865)

Цель отчёта — контроль реального продвижения к принятому результату, а не
отчётность ради отчётности. Technical evidence и обязательные проверки
сохраняются в штатных артефактах/Issue/PR/job; их не пересказывать в чате.

**Организация исполнения.** До реализации один раз составить полную матрицу
обязательного scope, компонентных/сквозных сценариев, prerequisites,
пробелов и критериев приёмки (DEV §50.7/§52). Определить конечный перечень
работ текущего этапа. Устранять причинные дефекты в существующей задаче/PR,
использовать targeted + impacted regressions при разработке и проходить все
required CI/acceptance gates на итоговом exact candidate. Не дробить одну
причинную задачу на искусственные микроэтапы с отдельным полным аудитом,
отчётом и ожиданием команды владельца. Не отключать автоматический CI;
повторные обязательные проверки при изменении relevant evidence сохраняются.
Unrelated findings — Fix list/tech debt, не расширение scope. При изменении
условий или выявлении обязательного пропуска обновить ту же матрицу и план,
а не начинать инвентаризацию заново.

**Короткий отчёт владельцу по умолчанию (несколько строк):**
- текущий этап/подэтап, реальный DELTA и новые принятые ID; если принятых
  подэтапов нет — прямо сказать;
- результат проверок, существенное NOT VERIFIED и ссылка на evidence;
- оставшееся до acceptance, действительный blocker/owner action (если есть)
  и один следующий разрешённый шаг.

Не повторять неизменившиеся roadmap, чек-лист, SHA, логи и таблицы.
Полный отчёт/матрица и численная самооценка 0–5 — по запросу владельца
или при диагностике застоя, а не после каждого прохода. Повторные
substantive execution passes без нового результата требуют самостоятельно
выявить причину потери времени и изменить тактику исполнения в разрешённых
границах; нулевой DELTA не маскировать количеством коммитов, тестов,
повторными проверками либо субъективным процентом готовности.
Чистый разговорный ответ не является technical progress и не требует
отдельной записи в журнале. Различать source/CI/installed/loaded/runtime
behavior/financial C3; progress не заменяет acceptance.

**Продолжение и checkpoints.** Владелец не обязан повторять «продолжай»
после каждого микрошага: доводить доступный milestone до terminal result
в текущем ходе. Краткое промежуточное сообщение о существенном результате
не является поводом остановить исполнение. При фактическом прерывании,
изменении durable state/WIP/job, существенного evidence/gate, приёмке
или передаче задачи сохранить exact checkpoint по DEV §50.4 и проверить
readback. При неизменном состоянии использовать последнюю подтверждённую
запись; не создавать дубликаты из-за нового сообщения. Не обещать background
продолжение без реально созданного поддерживаемого job. Немедленные safety
уведомления, PRE_OWNER_BLOCKER_GATE (§11.1), exact evidence и mandatory gates
неизменны.

Для текущей CORE migration действует DEV §50.7.2
(CORE_COMPONENT_INDEPENDENCE_20261210), единый журнал Issue #865.
Перед продолжением проверить main, roadmap и последний durable checkpoint;
к следующему этапу переходить только после predecessor acceptance.
Ссылаться на проверенный checkpoint; если обязательная новая запись
не подтверждена, сообщить CHECKPOINT NOT VERIFIED и exact failure.
Это уточнение заменяет обязательный owner-facing полный чек-лист,
RESULT_TYPE/EFFICIENCY и запись после каждого ответа из редакции 2026-12-10,
но не отменяет внутреннюю матрицу и DEV §50.4.
