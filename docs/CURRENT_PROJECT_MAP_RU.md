# CRIPTA — текущая карта проекта

**Версия:** 12.55
**Дата:** 2026-12-12
**Статус:** текущая карта реализации; не заменяет архитектурный контракт

# 1. Source of truth

Авторитетный source of truth:

```text
GitHub PH1119057/cripta:main
```

/srv/cripta/source_checkout — синхронизированное operational mirror GitHub
main, а не второй независимый authority.

Installed runtime, PostgreSQL и Exchange truth проверяются отдельно от source.

## 1.1 Автоматическая синхронизация server source mirror

IMPLEMENTED / DEPLOYED / RUNTIME VERIFIED 2026-09-27:

- `cripta-source-sync.timer` enabled/active;
- периодическая проверка GitHub `main` выполняется примерно каждые 5 минут;
- sync работает от repository owner `cripta`;
- разрешён только clean `main` -> exact remote `main` fast-forward;
- dirty worktree, unexpected branch, divergent/non-fast-forward history,
  fetch/remote mismatch блокируют изменение checkout;
- sync не выполняет deploy, не перезапускает trading services и не меняет
  PostgreSQL/Exchange/mainnet gate;
- clean fast-forward, dirty-worktree block и divergent-history block покрыты
  автоматическими тестами;
- первый production run завершён `SOURCE_SYNC=UP_TO_DATE`, а bootstrap
  installation не перезапустила ни одного уже работающего CRIPTA service.

GitHub `main` остаётся единственным authority. Автоматический mirror sync не
означает deploy: `SOURCE_HEAD`, `INSTALLED_COMMIT` и `LOADED_COMMIT`
по-прежнему проверяются раздельно.

## 1.2 Historical operational identity / delta — CHECKED HERE 2026-09-28

Exact pre-publication identity snapshot for this documentation revision:

```text
REMOTE_HEAD      = 52b5fc3e94a0052ab304cac79ed108734bf11c2a
SOURCE_HEAD      = 52b5fc3e94a0052ab304cac79ed108734bf11c2a
INSTALLED_COMMIT = 5a3ea5aba545d5fb97cef108562eac41d35bc47c
LOADED_COMMIT    = 5a3ea5aba545d5fb97cef108562eac41d35bc47c
                  [application runtime release]
```

Active operational deltas outside the last full package release:

```text
OPERATIONAL_DELTA_COMMITS =
  6cf5ae08917e3eb99124053a59766f155773a2ef
  109dd2fd7f33c584d5f2d0ed107d9aede8b1481d
```

- `6cf5ae0...` removed `cripta-private-runtime.service` from Dispatcher
  `Wants=`; live affected path:
  `/etc/systemd/system/cripta-dispatcher-v2.service`;
- `109dd2f...` added effective-actor permission preflight and hardened passive
  MAYAK report units; live affected paths:
  `/usr/local/sbin/cripta-permission-preflight`,
  `/etc/systemd/system/cripta-mayak-v2-report.service`,
  `/etc/systemd/system/cripta-mayak-v2-weekly-report.service`;
- live SHA256 этих четырёх files совпадает с current source bytes;
- Universal Entry observer/consumer и trade-lifecycle current symlinks всё ещё
  указывают на release `5a3ea5aba545d5fb97cef108562eac41d35bc47c`.

Следовательно full `INSTALLED_COMMIT` и application `LOADED_COMMIT` остаются
`5a3ea5a...`; точечные unit/helper changes не маскируются под новый full
release. До сведения operational deltas в один exact verified release
`SOURCE_LIVE_IDENTITY` для real-arm не может быть PASS.

Private-runtime finding:
- до `6cf5ae0...` private runtime был disabled, но Dispatcher запускал его
  через `Wants=`; из-за `Restart=always` и schema mismatch накопилось 68973
  restart attempts;
- fail-closed mismatch:
  `expected=runtime-schema-2026-09-20-slot-v1`,
  `actual=runtime-schema-2026-09-02-v1`;
- после fix private runtime остаётся `inactive/disabled`; schema contract
  намеренно не мигрировался.

Safety evidence at that historical checkpoint:
- Dispatcher, Universal Entry observer, Lifecycle Supervisor,
  Universal Exit shadow и dashboard — active;
- Universal Entry consumer и private runtime — inactive;
- mainnet gate=0;
- real execution permissions=0;
- open/reconciliation positions=0;
- active slot claims=0;
- active capital reservations=0;
- queued/running commands=0;
- pending Exchange orders=0;
- `runtime.position_mode_states=0`;
- `control.live_arm_evidence=0`;
- `control.live_arm_sessions=0`.

## 1.2.1 Current T3 operational identity — CHECKED HERE 2026-09-30

Exact pre-publication identity snapshot:

```text
REMOTE_HEAD      = 72797f38b20f2051a40de4669be80089f7575bdc
SOURCE_HEAD      = 72797f38b20f2051a40de4669be80089f7575bdc
INSTALLED_COMMIT = 72797f38b20f2051a40de4669be80089f7575bdc
LOADED_COMMIT    = 72797f38b20f2051a40de4669be80089f7575bdc
RESEARCH_TOOLING = 72797f38b20f2051a40de4669be80089f7575bdc
```

T3 deployment/liveness evidence:
- canonical installer завершился `DEPLOY_EXACT_VERIFIED_COMMIT=PASS`;
- `/srv/cripta/runtime/current` указывает на exact release `72797f38...`;
- `/data/cripta/research/tooling/current` указывает на tooling release того же commit;
- core runtime и Dispatcher import preflight PASS; locked runtime содержит SQLAlchemy 2.0.52 и greenlet 3.5.5;
- все 17 expected previously-active runtime/research-tooling services после deploy active;
- фактические process cmdline/WorkingDirectory там, где применимо, разрешаются через `/srv/cripta/runtime/current` либо `/data/cripta/research/tooling/current`;
- checked active unit definitions не содержат ссылок на legacy runtime code roots;
- Universal Entry consumer, private runtime, Strategy Dispatcher, Universal Entry shadow и causal context correlator остались inactive/disabled; Entry shadow scanner RETIRED by owner decision 2026-10-01;
- mainnet gate=0; real execution permissions=0; open/reconciliation positions=0; active slot claims/reservations=0; pending commands/orders=0; active LIVE-arm sessions=0.

Backup T3:
`/data/cripta/script_archive/release_backups/20260930_080922_d4800b4ab132e37f896c71801621d245f6af12c5_to_72797f38b20f2051a40de4669be80089f7575bdc`.

Historical-origin helper `/usr/local/sbin/cripta-permission-preflight` остаётся отдельно установленным operational artifact; CHECKED HERE его SHA256
`38cc16c08ba396e485bb72d03ec5b8bd96f743e66ce7fbe8b9bf338e6fd778a1` совпадает с current source bytes.

T3 liveness/loaded-path evidence не является T4 runtime-behavior verification и не даёт MICRO_LIVE/LIVE rights.

## 1.2.2 T4 runtime behavior + legacy-root cleanup — CHECKED HERE 2026-09-30

T4 runtime verification after T3:
- two independent post-deploy snapshots over 20 seconds showed stable PIDs and `NRestarts=0` for the checked active runtime services;
- connectivity message count and status timestamp advanced;
- MAYAK status advanced and `mayak_v2.snapshots` / `mayak_v2.coin_market_contexts` row counts advanced;
- Dispatcher status advanced and `dispatcher_v2.global_market_contexts` / `dispatcher_v2.coin_market_contexts` row counts advanced;
- Lifecycle Supervisor and Universal Exit heartbeat/status advanced with `trading_rights=NONE` / `execution_rights=NONE`;
- Universal Entry observer remained `observer_ready=true`, `state=IDLE`, `trading_effect=NONE`, reason=`no enabled StrategyActivation`;
- Exit Runtime heartbeat advanced;
- Safety observer remained `healthy`, open positions/orders = 0;
- mainnet gate=0 and real execution permissions=0 throughout.

Component provenance clarification:
- Dispatcher runtime code/package remained unchanged from component origin `ff259fdc173841a02cc6bb633af5ed5765614df1`;
- Dispatcher V2 context-correlator code remained unchanged from component origin `6d6bfd035128bac090809127d9c9e56e4cf2ce98`;
- therefore those `source_commit` fields are component-code provenance, not stale `LOADED_COMMIT`.

Pre-existing findings not caused by T3/T4 migration:
- `cripta-health-monitor` remains RED because it still treats intentionally disabled private/trade WS as unhealthy and its `/var/lib/cripta/backup/latest.json` points to an old verified backup; monitoring history shows the same RED state before T3;
- latest Dispatcher trading-capacity snapshot is correctly marked `STALE`; private runtime remains intentionally inactive/disabled, so this is not represented as fresh capacity.

Legacy runtime cleanup preconditions:
- live `/proc` cmdline/cwd/exe/maps scan: zero references to the legacy runtime roots;
- active systemd/cron/local-sbin scan: zero live references to the legacy runtime roots;
- current operational source has no runtime dependency on those roots; installer retains only conditional historical-link backup checks;
- exact archive root preflight PASS (`/data/cripta/script_archive`, root:cripta 750).

Verified archive before removal:
- archive: `/data/cripta/script_archive/runtime_legacy_cleanup_T4_20260930_0844/legacy_runtime_roots.tar`;
- tar SHA256: `aa7a7f8de0fa56645dffd39be56d030bbd92d008155c329ef4cef8b069046ab0`;
- source/restored manifests each contain 61,367 objects and are byte-identical;
- manifest SHA256: `fb952c92860c2098f721a6482bfa8129d3eea81f95809646e17993fd125c5fb1`;
- restore verification used tar ACL/xattr/numeric-owner preservation and completed PASS.

Removed only after the above gates:
`/srv/cripta/production`, `/srv/cripta/monitoring`, `/srv/cripta/connectivity`,
`/srv/cripta/dashboard`, `/srv/cripta/trade_lifecycle`,
`/srv/cripta/universal_entry_observer`, `/srv/cripta/universal_entry_consumer`,
`/srv/cripta/control`, `/srv/cripta/jobs`.

Post-removal verification:
- all 17 expected active runtime/research-tooling services remained active with unchanged PIDs and `NRestarts=0`;
- runtime heartbeats/status/DB rows continued to advance;
- mainnet gate=0, real execution permissions=0, hot positions=0, pending hot orders=0;
- R4 research compatibility bridges were not modified by T4.

T4 completion does not imply MICRO_LIVE/LIVE readiness or re-arm.

## 1.2.3 Health/backup operational repair — CHECKED HERE 2026-09-30

Post-T4 forensic выявил пропущенный operational debt:
- `cripta-health-monitor` считал намеренно disabled private/trade WS аварией;
- штатный `cripta-backup.timer` существовал, но был disabled, поэтому
  `/var/lib/cripta/backup/latest.json` оставался на verified backup 2026-09-03;
- `cripta-backup.service` исполнял `/srv/cripta/backup/backup.sh`, то есть
  один executable legacy root остался вне T1/T4 inventory.

Git-first repair:
- implementation commit: `23988f8f8f3bb69bd707359e41a0223cb3d02871`;
- runtime installer теперь упаковывает `research/server/backup` и устанавливает
  `cripta-backup.service` + `cripta-backup.timer` из exact runtime release;
- backup ExecStart:
  `/usr/bin/bash /srv/cripta/runtime/current/research/server/backup/backup.sh`;
- health unit явно задаёт `CRIPTA_EXPECT_PRIVATE_WS=0` и
  `CRIPTA_EXPECT_TRADE_WS=0` для current intentionally-disabled private runtime;
- strict backup freshness check сохранён;
- targeted tests 4/4 PASS, governance 21/21 PASS, full pytest
  1463 passed / 64 skipped;
- legacy health-monitor Ruff debt не расширен:
  baseline diagnostics=20, repaired diagnostics=16, `NEW_DIAGNOSTICS=0`.

Deployment/runtime evidence:
```text
REMOTE_HEAD      = 23988f8f8f3bb69bd707359e41a0223cb3d02871
SOURCE_HEAD      = 23988f8f8f3bb69bd707359e41a0223cb3d02871
INSTALLED_COMMIT = 23988f8f8f3bb69bd707359e41a0223cb3d02871
LOADED_COMMIT    = 23988f8f8f3bb69bd707359e41a0223cb3d02871
```

- canonical installer: `DEPLOY_EXACT_VERIFIED_COMMIT=PASS`;
- mainnet gate=0; real execution permissions=0;
- open/reconciliation positions, hot positions, pending commands/orders = 0;
- `cripta-backup.timer` enabled/active;
- `Persistent=true` immediately triggered the missed daily backup;
- verified backup: `/data/cripta/backups/system/20260930T094231Z`;
- backup service `Result=success / ExecMainStatus=0`;
- backup payload contains verified `cripta.pgdump`, `project.tar.gz`,
  `configuration.tar.gz` and `SHA256SUMS`;
- health monitor after backup: `state=green`, `issues=[]`;
- next timer trigger observed:
  2026-10-01 03:26:57 UTC (randomized daily 03:20 UTC schedule);
- old `/srv/cripta/backup` passed process/system/source zero-reference gate,
  was archive/restore verified and removed;
- legacy backup archive:
  `/data/cripta/script_archive/legacy_srv_backup_20260930_1000/legacy_srv_backup.tar`;
- archive SHA256:
  `f4ef2ac80434ce5e9ec7dfdb047a4244a927d4784e22e57abe56bf6d7315e220`.

Этот repair не меняет Strategy/trading policy и не даёт MICRO_LIVE/LIVE rights.

## 1.3 Filesystem permission hardening — CHECKED HERE 2026-09-28

FINDING был подтверждён реальными runtime failures, а не только static audit:

- research worker получил `PermissionError` на
  `/data/cripta/research_runs` 2026-09-26;
- MAYAK daily report получил `PermissionError` на
  `/srv/cripta-share/reports` 2026-09-26 и 2026-09-27;
- у report unit уже был `ReadWritePaths=/srv/cripta-share/reports`, но Unix
  owner/group/mode всё равно запрещали write actor'у `cripta`.

DEPLOYED / VERIFIED:
- `/data/cripta/research_runs = cripta:cripta 2770`; existing SentinelX ACL
  `user:sentinelx:rwx` сохранён;
- `/srv/cripta-share/reports = cripta:cripta-share 2750`;
- active research job services имели latent create-path defect:
  `/data/cripta/jobs` и `/data/cripta/jobs/intake` были `root:root 755`,
  хотя service user `cripta` по source contract может создавать в них state
  directories; оба exact parents приведены к `cripta:cripta 750`;
- read-only `cripta-permission-preflight` проверяет exact actor/path до
  mutation;
- create/delete smoke от Unix actor `cripta` PASS на research/report roots
  и на обоих job-state parents;
- daily и weekly MAYAK report service прошли real service-context preflight и
  завершились `Result=success / ExecMainStatus=0`;
- static audit всех current non-disabled CRIPTA services показал: каждый
  существующий `ReadWritePaths` доступен service `User` на write+traverse;
  disabled legacy units с отсутствующими state paths в этот PASS не включались.

Эта правка не меняет trading policy и не выдаёт real-execution rights.

## 1.4 Current server execution profile — CHECKED HERE 2026-09-28

Этот раздел — operational snapshot текущего production host, а не торговая
архитектура. Перед mutation фактическое состояние всё равно перепроверяется по
DEVELOPMENT_RELEASE §19.1–19.4.

### Actors

```text
root
  -> только OS-level mutation: systemd/unit install, daemon-reload,
     exact chown/chmod, privileged backup/restore where required
  -> НЕ normal runtime/research actor
  -> НЕ repository mutation actor

cripta
  -> основной CRIPTA runtime/service actor
  -> repository/source mirror owner
  -> runtime/research/job filesystem writer на явно разрешённых paths
  -> member of cripta-share

postgres
  -> отдельный PostgreSQL system/migration actor where required
  -> НЕ заменяется cripta/root по удобству

sentinelx
  -> management/tool rail
  -> его собственные filesystem capabilities НЕ доказывают права cripta,
     postgres или systemd service User
```

Credential/key/SSH details в этот snapshot не входят.

### Release Controller migration actor — CHECKED HERE 2026-12-09 (#511)

Actual diagnostic on robot, 14:35 UTC: permanent
`cripta-release-controller.service`, UID/GID 0, effective/permitted
`000001fff7fcff7f`, bounding `000001fff7fcffff`, NoNewPrivs=1,
Seccomp=2. `CAP_SETGID=true`, `CAP_SETUID=false` in effective/permitted,
although bounding permits it. PID1 full capability sets; Python3.12
has no security.capability xattr. Unit has no drop-in, no explicit
CAP_SETUID removal in checked source or manager configuration; exact
source of the effective/permitted restriction remains NOT ESTABLISHED.
Historical `runuser` failures happened before SQL mutation/stop intent;
PAM optional keyinit warning corroborates actor problem, but does not
prove policy origin. External postgres peer read-only smoke PASS does
not attest controller authority.

Diagnostic receipt `successor-actor-diagnostic-784aa755c013928971187656f4790948bf060f4b3a776cbcc60ca803b7cb45a9.json`
on reviewed main `eb047103eebbf0e387976b6a3c987b483ef08b56`:
CONTROLLER_ACTOR_CAPABILITY_MISSING, sql_executed=false,
activation_authority=false. See Issue #511 comment 7554496130.
Existing retry journal remains fenced; schema and prior Supervisor
unchanged. Stage 4 remains BLOCKED, not DEPLOYED.

Subsequent causal finding, same date: installed systemd
255.4-1ubuntu8.18; upstream v255.4 `src/core/exec-invoke.c` line 4914
calls `drop_capability(CAP_SETUID)` after explicit UID enforcement in
the keep-seccomp-privileges branch when the capability is absent from
ambient set. Unit explicitly uses User=root and seccomp-triggering
hardening; actual systemd-journald PID244 (NoNewPrivs=1, Seccomp=2,
User unset) retains CAP_SETUID. This is a strong source/host match,
not proof of the exact Ubuntu-patched executable's control flow.
Installed management launcher schema3 bootstrap commit
48d8cbe1288661e7c1eff23554d3244987a81c14, current sealed management
commit afe897a6d40ddafdf38facaed2472ae4ae449d5b, unit SHA256
d37fabb215d771403bc6de0277c1937dac93d58c2e92b55ebee6ed250fb7ee48.
Its existing _update_scope permits only the previous exact timeout
and address-family unit changes. No general capability exclusion
in PID1; no evidence of PostgreSQL privilege rejection. Owner
approved exact management repair, #511 comment 7556512223.
DEV §13.1 owns the new narrow contract; proposed unit, new launcher,
actual installation and migration remain NOT VERIFIED.
Recheck live state before any future operation.

### Source checkout

CHECKED HERE:

```text
/srv/cripta/source_checkout       owner=cripta:cripta
/srv/cripta/source_checkout/.git  owner=cripta:cripta
.git/index                        owner=cripta:cripta
core.autocrlf=false
core.eol=lf
cripta-source-sync.timer          enabled/active
```

Правила:
- нормальная доставка опубликованного GitHub `main` на server checkout идёт
  через штатный source-sync, а не через ручной root checkout/reset;
- read-only Git forensic выполняется repository owner'ом с
  `GIT_OPTIONAL_LOCKS=0`;
- обычный root `git status`/checkout/add/commit в server checkout запрещён;
- source mirror не является live runtime и его обновление не является deploy;
- tool-generated `.bak.*`, temp/overlay files не допускаются в staged
  changeset и удаляются из isolated worktree до final status/staging.

### SentinelX exact command policy — CHECKED HERE 2026-10-24

Это **датированный снимок ответа инструмента**, а не утверждение о вечных
правах сервера или о режиме, выбранном в интерфейсе владельца.
`sentinel_capabilities(detail=full)` на host `robot` сообщает:
агент `0.11.14`, **87** разрешённых командных префиксов;
`git` и `sudo -u cripta python3` присутствуют, но префикс
`sudo -u cripta git` отсутствует. Режим `exec_mode=unrestricted`
в полученном ответе **не подтверждён**.
Две исходные read-only команды для `git worktree list --porcelain`
и `git status --porcelain=v1` с префиксом `sudo -u cripta git`
получили от SentinelX `command_not_allowed`, **не** Unix `EACCES`.
Штатный `sudo -u cripta python3 -c 'import os; print(os.geteuid())'`
вернул `107`, `exit_code=0`; это не проверка Git worktree.

Для `file_ops` подтверждены, в частности, `/srv` — read-only и
`/data/cripta/research` — read/write; прямое чтение `/data/cripta/datasets`
через `sentinel_list` получило `path_not_allowed`. Этот отказ не
доказывает Unix-недоступность сырых архивов для `cripta`.
Tool policy, фактический Unix actor и разрешение владельца — отдельные gates
по DEVELOPMENT_RELEASE §19.5–19.6. Изменений `config.yaml`, allowlist,
прав Unix, сервиса SentinelX или торговых runtime здесь **не выполнялось**.

### SentinelX scoped postgres installer rail — CHECKED HERE 2026-10-28

OWNER instruction: add only a dedicated postgres-actor installer command for two NEW passive P90L90 LEGACY StrategyCards, without enabling trading. On connected host robot agent v0.11.14:

- /etc/sentinelx/config.yaml was backed up by the structured SentinelX editor to /etc/sentinelx/config.yaml.bak.20261027-190436-916974.
- The editor performed exactly one literal replace and validated YAML successfully, adding the narrow allowlisted prefix: `sudo -u postgres python3 /srv/cripta/runtime/current/operations/implementation/install_p90l90_legacy_passive.py`.
- The SentinelX self-restart request lost the connection while in flight (`agent_disconnected/read_loop_ended`); no duplicate restart was attempted. New `sentinel_ping` succeeded and a fresh `sentinel_capabilities(detail=full)` explicitly returned the exact new postgres prefix. **CONFIG_APPLIED=PASS.**
- This is NOT a general `sudo -u postgres python3` grant, NOT proof of a deployed or executable installer, NOT a DB mutation, NOT an installed StrategyCard/EntryPlan/ExitPlan, NOT a TradingAccount binding and NOT an Exchange/LIVE authorization. A file metadata check from the SentinelX management identity returned Unix `Permission denied`; installed script bytes/existence were NOT confirmed by that read.
- Future registration and the script itself require exact GitHub-reviewed code, released/installed script identity, actual `postgres` actor and filesystem/DB permission preflight, atomic identity-preserving transaction, disabled StrategyActivation, financial-account binding scope and post-write readback. Project gates in DEVELOPMENT_RELEASE §§5,19,48,50 and TRADING_CONTOUR §7.6 remain controlling.

### Current writable roots relevant to CRIPTA jobs/reports

```text
/var/lib/cripta                  = cripta:cripta 750
/data/cripta/research            = cripta:cripta 2770
/data/cripta/research/worktrees  = cripta:cripta 2770
/data/cripta/research/runs       = cripta:cripta 2770
/data/cripta/research/cache      = cripta:cripta 2770
/data/cripta/research/manifests  = cripta:cripta 2770
/data/cripta/research/tmp        = cripta:cripta 2770
/data/cripta/jobs                = cripta:cripta 750
/data/cripta/jobs/intake         = cripta:cripta 750
/srv/cripta-share/reports        = cripta:cripta-share 2750
/srv/cripta-share/reports/jobs   = cripta:cripta-share 2750
/srv/cripta-share/incoming/jobs  = cripta-sftp:cripta-share 2770
```

Эти modes/owners являются current operational facts, а не вечными constants.
Если service contract требует новый write path, сначала меняется/проверяется
его explicit ownership/ACL/sandbox contract; новый script не должен
самостоятельно «чинить весь сервер».

### Server-side запреты

На текущем host нельзя считать безопасным следующее:

- `ReadWritePaths=` без проверки Unix owner/group/mode/ACL;
- root-created work/output directory, который позже должен писать `cripta`
  или `postgres`;
- `chmod 777` или recursive `chown/chmod` как generic permission repair;
- запуск workload от root только потому, что intended actor получил DENIED;
- создание state/output child directory без проверки write+execute на parent;
- вывод `systemctl is-active` как доказательство runtime behavior;
- ручная mutation source checkout для «догоняния» уже опубликованного GitHub;
- смешивание `SOURCE_HEAD`, `INSTALLED_COMMIT`, `LOADED_COMMIT` и
  operational delta в одно слово «версия».



### Read-only access route — CHECKED HERE 2026-10-15

На host `robot` проверено через SentinelX:

- `sentinelx` — service principal управления (в проверенном контексте
  `uid=994`); его невозможность прочитать protected runtime path сама
  по себе не означает отказ Unix actor `cripta`.
- `sudo -u cripta python3 -c '...'` через отдельный `sentinel_exec`
  успешно работает от `cripta` (`uid=107`), если точная команда
  соответствует allowlist и tool security policy.
- `/srv/cripta/runtime/current` читается этим actor; snapshot symlink
  указывает на release `dbecd991566484fdfb0724f308fbd023ca6d455a`.
- `/var/lib/cripta/universal_entry_observer/status.json` читается от
  `cripta`; это liveness/status snapshot, не durable fault table.
- PostgreSQL socket smoke под Unix `cripta` с
  `dbname=cripta user=cripta` подтвердил `current_user=cripta`,
  `current_database=cripta`; `runtime.lifecycle_faults` доступна для
  SELECT (фактически прочитана).
- `/var/lib/cripta/release/INSTALLED_COMMIT` прочитан от `cripta`:
  `dbecd991566484fdfb0724f308fbd023ca6d455a`.
- `SOURCE_HEAD` на дату проверки =
  `29edfcaa693bd35c8f97e8ed81cadb325bead937`;
  этот SHA совпал с найденным GitHub `main`.
- SentinelX `exec` с chained shell `;` и неразрешённым
  `sudo -u cripta ls` возвращал `command_not_allowed`, а попытки
  `script_run` отклонялись отдельной защитой инструмента.
  Эти отказы не являются доказательством Unix permission defect.
- `journalctl` от `sentinelx` не получил доступ к system journal;
  journal-read как `cripta` / privileged reader **не проверен здесь**.

Операционный маршрут, с которого начинать следующие диагностики:

1. Прочитать `DEVELOPMENT_RELEASE §19.5` и current MAP §1.4.
2. Проверить `sentinel_capabilities`, actor и exact tool operation.
3. Для protected CRIPTA read-only facts использовать already approved
   `sudo -u cripta python3 -c '...'` — **одна команда на один вызов**.
4. Для PostgreSQL проверить `current_user` и SELECT scope; ничего не
   менять в БД без отдельной матрицы и approval.
5. Для write/deploy идти по §5.1 + §19.1–19.4, не переносить доказанные
   read permissions на write permissions.

Это датированное `CHECKED HERE`, а не вечная конфигурация.
Никаких новых sudo/Unix/DB прав данным documentation update не выдаётся.

## 1.5 Filesystem contour separation — OWNER DECISION / CHECKED HERE 2026-09-29

Target contract:

```text
SOURCE_ROOT        = /srv/cripta/source_checkout
RUNTIME_CODE_ROOT  = /srv/cripta/runtime
RESEARCH_ROOT      = /data/cripta/research
ARCHIVE_ROOT       = /data/cripta/script_archive
```

Final filesystem state, CHECKED HERE 2026-09-30:

```text
SOURCE_ROOT        = /srv/cripta/source_checkout   PRESENT / current
RUNTIME_CODE_ROOT  = /srv/cripta/runtime           PRESENT / current
RESEARCH_ROOT      = /data/cripta/research         PRESENT / current
ARCHIVE_ROOT       = /data/cripta/script_archive   PRESENT / current

/srv/cripta top-level project roots:
  source_checkout
  runtime

/data/cripta current operational/data roots:
  backups
  datasets
  jobs
  reports
  research
  script_archive
  lost+found [filesystem-owned, not CRIPTA contour]
```

Current shared report storage:
- `/srv/cripta-share/reports` and `/data/cripta/reports` resolve to the same
  backing directory on this host at this checkpoint;
- this is current operational report storage, not a legacy research root.

Final cleanup removed all transition-only roots, including:
`/srv/cripta/reports`, `/srv/cripta/patches`, `/srv/cripta/current`,
`/srv/cripta/releases`, `/srv/cripta/tests`, `/srv/cripta/u5_oi30s_source`,
`/srv/cripta/universal_entry_shadow`, `/srv/cripta/docs`,
`/srv/cripta/backups`, `/srv/cripta/operations`, `/srv/cripta/config`,
`/srv/cripta/dataset`, `/data/cripta/research_cache`,
`/data/cripta/research_stage`, `/data/cripta/system_offload_20260911`,
`/data/cripta/archive`, `/data/cripta/legacy`, `/data/cripta/lifecycle_v1`,
`/data/cripta/cache`, `/data/cripta/staging` and `/data/cripta/workspace`.

Migrated historical research evidence remains discoverable under canonical
Research rather than old absolute paths:
- `/data/cripta/research/runs/_legacy_srv_reports_20260911`;
- `/data/cripta/research/runs/_legacy_data_research_stage_20260909`;
- `/data/cripta/research/runs/_legacy_system_offload_research_runs_20260911`;
- `/data/cripta/research/cache/_legacy_data_research_cache_20260930`;
- earlier R1-R4 migrated legacy bundles already present under
  `/data/cripta/research/runs`, `/data/cripta/research/cache` and
  `/data/cripta/research/worktrees`.

Cold historical/offload material is consolidated under
`/data/cripta/script_archive`; notable final-cleanup bundles include:
- `legacy_patches_20260911`;
- `legacy_data_archive_20260930`;
- `legacy_data_legacy_20260930`;
- `legacy_data_lifecycle_v1_20260930`;
- `legacy_srv_residuals_20260930`;
- `final_legacy_srv_roots_20260930`;
- `legacy_srv_root_markers_20260930`.

Research internal cleanup / owner decision 2026-10-01:
- `cripta-entry-shadow-scanner.service` retired and removed from current release/systemd contract;
- completed NEW15/EO4 continuation launchers that depended on legacy
  `minute_entry_book_v1` / `universal_entry_v1` worktrees were removed from
  current source; Git history and research outputs remain evidence;
- after verified deploy the two legacy worktrees are re-homed to
  `ARCHIVE_ROOT`, not kept as current Research worktrees;
- current registered Research Git worktrees are limited to active feature work
  plus explicitly current research/data-maintenance bundles.

System backup retention / owner decision 2026-10-01:
- `/data/cripta/backups/system` keeps exactly the 2 latest verified generations;
- latest verified generation at this checkpoint:
  `/data/cripta/backups/system/20261001T032409Z`;
- deploy rollback backups are governed separately by
  `DEVELOPMENT_RELEASE_RULES §14.1`;
- heavy datasets and Research runs are not included in system backup and are
  not covered by this two-generation retention rule.

Bybit KZ quarantine data cleanup / owner decision 2026-10-01:
- current quarantined symbols: `1000PEPEUSDT`, `DOGEUSDT`, `NEARUSDT`,
  `XLMUSDT`;
- these symbols are excluded from Research acquisition/latency/opportunity
  defaults and from frozen dataset expansion;
- their symbol-specific payload under `/data/cripta` is retired/deleted;
- PostgreSQL historical trading/audit records are preserved;
- re-adding any quarantined symbol requires a new owner decision.

Reusable `L5-3 CLEAN` research baseline — OWNER DECISION / CHECKED HERE
2026-10-03:

```text
DATASET_ID = L5-3 CLEAN v1
ARTIFACT   = /data/cripta/research/runs/l53_clean_v1_20261003
FAST_QUERY = /data/cripta/research/runs/l53_clean_v1_20261003/results/l53_clean.sqlite
RAW_ROOT   = /data/cripta/datasets/raw/20260518_20260816
RANGE      = 2026-05-18 .. 2026-08-15
SYMBOLS    = 15
STATES     = 385813
TOUCHES    = 116867
```

Symbols:
`LINKUSDT, UNIUSDT, HBARUSDT, LTCUSDT, XRPUSDT, AVAXUSDT, DOTUSDT,
AAVEUSDT, SUIUSDT, ARBUSDT, BCHUSDT, ADAUSDT, APTUSDT, OPUSDT, INJUSDT`.

Dataset contract:
- geometry is exact canonical L5-3: 36 fully closed 5m bars,
  `range_low=min(low36)`, `range_high=max(high36)`, Wilder ATR200,
  `half_width=ATR200*0.5`, gap=0;
- `results/parts/states_<SYMBOL>.csv.gz` contains every causal L5-3 state
  available at `state_effective_ts`;
- `results/parts/touches_<SYMBOL>.csv.gz` contains the first raw public-trade
  touch per `state + side`: LONG = lower inner boundary, SHORT = upper inner
  boundary;
- `results/l53_clean.sqlite` is the primary fast analytical surface; schema,
  per-symbol counts and provenance are stored beside it;
- CLEAN contains no width threshold, STAND6, Entry/Exit rule, occupancy,
  TP/SL/outcome, approach, H3/H9 confluence, MAYAK/Dispatcher or market-regime
  filter;
- working width is preserved as absolute width plus explicitly named percentage
  metrics relative to lower inner boundary, upper inner boundary and midpoint.
  To reproduce the 2026-10-03 research convention called
  `working_width_pct`, use `working_width_pct_lower`; this is a research
  retrieval convention, not a Strategy default;
- pilot exact-equivalence against a known current L5-3 event = PASS;
  SQLite integrity = PASS; build stderr = empty.

This artifact is a reusable RESEARCH baseline/evidence. It does not itself
define Strategy policy, activate Strategy, change Entry/Exit behavior or grant
Execution rights. New research should prefer filtering this baseline over
re-reading multi-gigabyte raw public trades when its stored causal fields are
sufficient.

Current Research cleanup checkpoint, CHECKED HERE 2026-10-01:

```text
REMOTE_HEAD      = 8abc9155cfae487de00bd8f468a192eca6a83f8f
SOURCE_HEAD      = 8abc9155cfae487de00bd8f468a192eca6a83f8f
INSTALLED_COMMIT = 8abc9155cfae487de00bd8f468a192eca6a83f8f
LOADED_COMMIT    = 8abc9155cfae487de00bd8f468a192eca6a83f8f
RESEARCH_TOOLING = 8abc9155cfae487de00bd8f468a192eca6a83f8f
```

Research worktrees after internal cleanup:
- `entry_l53_reference` — active feature worktree;
- `exit_dynamic_l53` — active feature worktree;
- `legacy_srv_research` — intentionally retained data-maintenance bundle for
  enabled `cripta-download-expansion.service`;
- retired `minute_entry_book_v1` and `universal_entry_v1` are absent from
  `RESEARCH_ROOT/worktrees` and preserved under
  `/data/cripta/script_archive/retired_entry_shadow_scanner_worktrees_20261001`;
- `RESEARCH_ROOT/tmp` contains no payload objects;
- `RESEARCH_ROOT/tooling/releases` contains only the current tooling release;
- `cripta-entry-shadow-scanner.service` is absent from systemd and remains
  listed only as an installer retirement tombstone.

Final executable path repair/deploy:
- implementation commit:
  `44fac5628c741cbee8ba1f4d659d77560327fd77`;
- `operations/server_resources` and Strategy Dispatcher profile consumers now
  resolve through `/srv/cripta/runtime/current`;
- `cripta-dataset-manifest.service` is canonical-installer managed and executes
  `/data/cripta/research/tooling/current/research/server/dataset/build_manifest.py`;
- the dataset unit remains `static/inactive` until invoked by its existing
  workflow; `cripta-download-expansion.service` retains
  `OnSuccess=cripta-dataset-manifest.service`.

Exact pre-publication identity checkpoint:

```text
REMOTE_HEAD      = d3daa49892a57e45002d28866012f7847ce36611
SOURCE_HEAD      = d3daa49892a57e45002d28866012f7847ce36611
INSTALLED_COMMIT = d3daa49892a57e45002d28866012f7847ce36611
LOADED_COMMIT    = d3daa49892a57e45002d28866012f7847ce36611
RESEARCH_TOOLING = d3daa49892a57e45002d28866012f7847ce36611
```

Final zero-reference/runtime evidence:
- forbidden legacy project roots physically absent;
- current executable/config/system references to those roots = 0;
- live process references to those roots = 0;
- checked core services active;
- mainnet gate=0; real execution permissions=0; hot positions=0;
  queued/running trade commands=0; pending Exchange orders=0;
- `FILESYSTEM_RESTRUCTURING=COMPLETE`.

Historical Markdown/evidence may still quote an old absolute path as part of a
dated past checkpoint. Such text is not a current executable dependency and
must not be interpreted as a live path.

The migration checkpoints below are retained only as historical evidence; they
do not override the final state above.

Research PHASE R1 и R2 выполнены: target root и subroots созданы с
`cripta:cripta 2770`; зарегистрированные research worktrees перенесены в
`/data/cripta/research/worktrees`; завершённые/неактивные research runs
перенесены в `/data/cripta/research/runs`; legacy
`/data/cripta/research_runs` удалён после завершения последнего активного
расчёта.

Физические legacy research payloads из `/srv/cripta/research_runs`,
`/srv/cripta/research`, `/srv/cripta/research_cache` и
`/srv/cripta/research_inputs` перенесены на data-disk с byte/checksum
verification. R4 завершён: после Git-first path repair и zero-reference checks
все transition-only `/srv` compatibility names удалены. Новые research
worktrees/runs/cache/inputs используют только approved `/data` paths.

T2 staging evidence, historical checkpoint 2026-09-29:
- `/srv/cripta/runtime/releases/d4800b4ab132e37f896c71801621d245f6af12c5`
  присутствует как `cripta:cripta 750`;
- `/srv/cripta/runtime/current` указывает на этот exact release;
- runtime `.venv` import preflight PASS (`pydantic=2.13.5`, `psycopg`,
  `websocket`, Universal Entry/Exit/Lifecycle imports);
- `/data/cripta/research/tooling/current` указывает на tooling release того же
  source commit;
- это только staged release layout: loaded systemd services на этом checkpoint
  ещё используют legacy `/srv/cripta/...` paths, поэтому `DEPLOYED` и
  `LOADED_COMMIT=d4800b4...` до T3 не объявляются.

T3 CHECKED HERE 2026-09-30: active runtime consumers переключены на
`/srv/cripta/runtime/current`.

T4 CHECKED HERE 2026-09-30: broader runtime behavior подтверждено повторными
срезами, затем legacy runtime directories удалены после zero-reference и
archive/restore equivalence gate.


R4 CHECKED HERE 2026-09-30:
- GitHub/source path-repair commit:
  `64cb90d747d4168a1c1cd91144f058344a5052e8`;
- current operational source references to
  `/srv/cripta/research_runs`, `/srv/cripta/research`,
  `/srv/cripta/research_cache`, `/srv/cripta/research_inputs` and
  `/srv/cripta/test_gate_venv` = 0;
- governance regression test added; full gate:
  1459 passed, 64 skipped; Ruff PASS; shell syntax PASS;
- enabled `cripta-download-expansion.service` remains inactive but now executes
  directly from
  `/data/cripta/research/worktrees/legacy_srv_research/download_frozen_segment.py`;
- disabled untracked `cripta-minute-entry-book-v1.service` was archived and
  removed from systemd;
- live process/system-config/source zero-reference gates passed before bridge
  removal;
- `/srv/cripta/research_runs` contained symlinks only at deletion time;
- removed:
  `/srv/cripta/research_runs`, `/srv/cripta/research`,
  `/srv/cripta/research_cache`, `/srv/cripta/research_inputs`,
  `/srv/cripta/test_gate_venv`;
- target objects under `/data/cripta/research` remained present;
- job intake/runner stayed active with stable PIDs/restart counters;
- runtime safety remained unchanged: mainnet gate=0, real execution
  permissions=0;
- cleanup evidence archive:
  `/data/cripta/script_archive/r4_bridge_cleanup_20260930_0905`;
- bridge manifest SHA256:
  `3eb773005eaf9b3648ca45c4d591f079299be5a45efef95da0592d22e7fd0940`;
- stale unit backups are preserved in the same archive;
- three temporary T3/T4 worktrees accidentally created under
  `/srv/cripta/worktrees` were diff/status-archived and removed; new repair
  worktrees are under `/data/cripta/research/worktrees`.

Migration order / state:

```text
PHASE R1  COMPLETE  create /data/cripta/research contour + permissions
PHASE R2  COMPLETE  route all NEW research writes/worktrees/runs to target
PHASE R3  COMPLETE  finish exact active legacy job and remove legacy data root
PHASE R4  COMPLETE  compatibility bridges removed; research paths are direct /data
PHASE T1  COMPLETE  active runtime consumers inventoried
PHASE T2  COMPLETE  build /srv/cripta/runtime release layout in Git/release contract
PHASE T3  COMPLETE  exact verified release deployed; loaded-path/liveness cutover PASS
PHASE T4  COMPLETE  runtime behavior/repeat checks PASS; legacy runtime code roots archived+removed
```

T1 active-consumer inventory, historical checkpoint 2026-09-29:

- Dispatcher, MAYAK v2, M3 Analyst, Position Supervisor и Exit Runtime используют
  legacy `/srv/cripta/monitoring` / `/srv/cripta/production/src`;
- Dashboard использует `/srv/cripta/dashboard` + symlink на
  `trade_lifecycle/current`;
- Lifecycle Supervisor и Universal Exit shadow используют
  `/srv/cripta/trade_lifecycle/current`;
- Universal Entry observer использует
  `/srv/cripta/universal_entry_observer/current`;
- latency/safety paths используют `/srv/cripta/connectivity`;
- job intake/runner используют `/srv/cripta/jobs`;
- research watchdog всё ещё исполняется из `/srv/cripta/research_watchdog`;
- `/srv/cripta/test_gate_venv` физически перенесён в
  `/data/cripta/research/cache/test_gate_venv` и оставлен compatibility symlink,
  потому что active observer/lifecycle services всё ещё имеют его в `PYTHONPATH`;
- ни один active production service не импортирует и не исполняет код напрямую
  из `/data/cripta/research`.

Hard invariants during transition:
- no new research output is allowed on `/srv`;
- after PHASE R2 no new research output is allowed in
  `/data/cripta/research_runs`;
- runtime never imports/executes from `/data/cripta/research`;
- archive under `/data/cripta/script_archive` is restore/forensic-only;
- legacy path removal requires zero active refs + verified archived/restored
  copy where preservation is required.


# 2. Верхняя архитектура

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

# 3. Документационный контур

ChatGPT Project Source содержит все 11 current docs, перечисленных в
docs/DOCUMENTATION_INDEX_RU*.md.

Base pre-read состоит из META, WORK, ARCH, INDEX, GLOSSARY, MAP и SECURITY.
TRADING_CONTOUR, OBSERVATION_ANALYTICS, DEVELOPMENT_RELEASE и
RESEARCH_COMPUTE читаются по task route. Наличие routed doc в Project Source
не делает его mandatory every-chat reading.

TRADING_CONTOUR_RU*.md объединяет Strategy + Entry + Exit + Execution.
OBSERVATION_ANALYTICS_RU*.md объединяет MAYAK + Dispatcher + Monitoring +
Lifecycle Supervisor + Position Supervisor + Analyst/Research.

Historical payload/archive docs не являются текущим каноном.

# 4. MAYAK

MAYAK — strategy-agnostic объективное наблюдение внешнего рынка без trading
mutation rights.

# 5. Dispatcher

Текущая архитектура Dispatcher — strategy-agnostic:
- global market context;
- per-coin context;
- trading capacity snapshot;
- объективный rating только после отдельного утверждения формулы.

Dispatcher не создаёт Strategy profile/suitability и не принимает торговое
решение.

CHECKED HERE 2026-09-18:
- `cripta-dispatcher-v2.service` active/enabled;
- legacy `cripta-strategy-dispatcher.service` inactive/disabled;
- legacy source/config всё ещё содержит `M3_V1_*` identifiers и старый
  profile-based contour.

Последний пункт — `FINDING`, а не текущая архитектура. Перед разработкой
старого profile-кода требуется отдельная migration/cleanup задача.

# 6. Strategy / Entry / Exit

CANON после решения владельца 2026-09-18:

- StrategyCard остаётся passive immutable policy;
- Strategy layer включает Strategy Materializer;
- Materializer создаёт exact immutable EntryPlan + ExitPlan;
- Entry Engine универсально исполняет EntryPlan;
- после confirmed fill создаётся StrategyPosition;
- Exit Engine универсально исполняет exact ExitPlan этой StrategyPosition;
- Entry/Exit Engines не зависят от количества Strategy и не содержат скрытой
  Strategy-specific policy;
- Execution исполняет typed Entry/Exit requests.

Текущий source реализует основной универсальный contour этой модели:
- StrategyActivation;
- EntryPlan/ExitPlan materialization;
- ActivePlanRegistry;
- UniversalEntryEngine;
- ParameterizedCausalMarketWatch;
- StrategySignal -> strategy_attempt -> EntryDecision;
- atomic slot + capital admission;
- typed EntryExecutionRequest / request-state lifecycle;
- StrategyPosition exact lineage;
- Universal Exit Engine и typed Exit execution bridge;
- Lifecycle Supervisor;
- Analyst/counterfactual;
- PostgreSQL evidence/read-model;
- shadow recovery/restart contracts.

Real cutover при этом не выполнен: Universal Entry consumer и private runtime
остаются inactive, mainnet gate закрыт. Текущие enabled Strategy являются
monitoring Strategy, а их ExitPlan пока не содержит executable rules. Поэтому
наличие реализованного contour не даёт real execution rights.

# 7. Текущий первый Strategy Candidate

Текущая геометрическая идея остаётся `Strategy Candidate / Draft`, пока
владелец не утвердил immutable StrategyCard/version.

```text
H9 = 9 часов = 540 минут
5m component  = 108 закрытых 5m свечей
15m component = 36 закрытых 15m свечей
```

Это не универсальная константа Entry Engine.

## 7.1 Strategy settings authoring

Owner decision 2026-09-19:

- Strategy-specific settings остаются внутри явных StrategyCard policy-блоков;
- базовая защитная рамка отделяется от динамического Exit;
- новый authoring template содержит explicit disabled slots для hard stop, TP,
  break-even, trailing, geometry Exit, local-zone Exit и time Exit;
- numeric trading defaults в authoring template отсутствуют;
- `geometry_exit` зарезервирован, но его включение fail-closed до появления
  точного executable consumer contract;
- нестабильные H3/touch/trailing параметры остаются Strategy Candidate/Draft
  либо отдельной experimental Strategy version, а не global defaults;
- текущие активные Strategy records в PostgreSQL этой ревизией не меняются.

Классический исследовательский пример хранится только как non-canonical
implementation example и не получает StrategyActivation/execution rights.

# 8. H3

```text
H3 = 3 часа = 180 минут
```

H3 сейчас не является Entry condition текущего Strategy Candidate и относится к
сопровождению/Exit research.

Owner-confirmed baseline 2026-09-25: H9=108x5m+36x15m на 540m; H3=36x5m+12x15m на 180m; одна formula extrema/zones; Wilder ATR200 по каждому timeframe; zone half-width=ATR*0.5; gap=0; legacy shock/reset вне baseline. H3>=1% сейчас RESEARCH condition, не утверждённый Entry rule.

## 8.1 Geometry timeline

OWNER DECISION 2026-09-25: одинаковую Strategy-defined геометрию причинно рассчитывать один раз и сохранять versioned timeline для Entry/Exit/Position Supervisor/Analyst. Strategy сохраняет ownership параметров; observation получает exact GeometrySpec/fingerprint. `CANON=YES; IMPLEMENTED=NOT CHECKED/NOT CLAIMED; DEPLOYED=NO CLAIM`.

# 9. Стабилизация

Стабилизация задаётся Candidate/Strategy в минутах и не является global default.

# 10. Post-fill geometry

Entry price фиксируется как факт сделки.
Текущая geometry после Entry продолжает причинно пересчитываться.

# 11. Execution / Exchange

Execution исполняет уже принятое торговое решение. Bybit — текущий provider, но
не архитектурная константа.

Текущий approved real account contract остаётся:

```text
Bybit Unified linear
position_mode = ONE_WAY
positionIdx = 0
```

Это не считается вечным account state. Перед real arm и далее по freshness
contract требуется новое подтверждённое `position_mode_state`.

OWNER DECISION 2026-11-01: утверждены два разных owner diagnostic capability.
Existing execution smoke остаётся downstream transport-проверкой без Strategy
lineage. `Owner-controlled full-contour REAL diagnostic` предназначен для
детерминированной немедленной проверки всего production lifecycle, чтобы
естественный рыночный сигнал не был первым end-to-end тестом.

Exact v2 owner decision recorded in Issue #308 at
`2026-11-01T10:05:57Z`. Diagnostic v2 имеет отдельную immutable version
`2.0-owner-full-contour-e2e-20261101` и выполняет:
`authenticated owner trigger -> Universal Entry -> real Entry/Execution ->
StrategyPosition + confirmed initial protection -> OWNER_FULL_CONTOUR_EXIT_TRIGGER
-> Universal Exit -> real MARKET close -> terminal reconciliation`.
Он не ждёт естественный P90 Entry и не ждёт достижения ±0.5% для проверки Exit.
Initial SL -0.5% остаётся Exchange-resident safety containment; 10 USDT, 1x,
MARKET, ONE_WAY сохраняются. P90 statistics/research diagnostic identity
исключают. Canon owner: TRADING_CONTOUR §4.8.2 / ARCH §7.1.

V2 также устраняет зависимость diagnostic от полного P90 OWNER ARM: exact parent
P90 StrategyActivation + `DEDICATED_STRATEGY` binding остаются owner/route
proof, но parent P90 execution permission и generic/account OWNER ARM должны
оставаться OFF. Diagnostic создаёт только собственный scoped Entry permission /
generic+account arm, открывает global NEW-Entry gate LAST и закрывает его после
Entry dispatch/terminal failure. Universal Exit продолжает lifecycle при
закрытом Entry gate.

Current implementation changeset additionally preserves immutable v1 history:
v1 StrategyCard/EntryPlan/ExitPlan are not rewritten; installer retires exact v1
activation/binding and installs new v2 activation/binding atomically while fully
DISARMED. Production-like PostgreSQL regression covers this transition.

Текущий status split для v2 после merge changeset:
```text
FULL_CONTOUR_DIAGNOSTIC_V2_CANON       = YES
FULL_CONTOUR_DIAGNOSTIC_V2_IMPLEMENTED = YES
FULL_CONTOUR_DIAGNOSTIC_V2_DEPLOYED    = RUNTIME_EVIDENCE_REQUIRED
FULL_CONTOUR_DIAGNOSTIC_V2_REAL_E2E    = NOT CHECKED HERE
```
OWNER DECISION 2026-11-01: v3 supersedes v2 for new diagnostic runs without
rewriting v1/v2 history. Current target identity:
`3.0-owner-full-contour-e2e-20261101`.
V3 changes bounded diagnostic thresholds to initial Exchange stop `-0.2%` and
ordinary diagnostic TP/SL `+0.2% / -0.2%`, disables automatic immediate
post-OPEN forced Exit, and requires fresh signed account-mode proof
(`ISOLATED_MARGIN`, allowed unified status) **before** gate-open. Exact
owner-control may clear only a prior diagnostic pre-mutation account safety
latch after fresh flat/account-mode/fault proof; runtime actor retains no
generic DELETE right.

```text
FULL_CONTOUR_DIAGNOSTIC_V3_CANON       = YES
FULL_CONTOUR_DIAGNOSTIC_V3_IMPLEMENTED = YES
FULL_CONTOUR_DIAGNOSTIC_V3_DEPLOYED    = NO
FULL_CONTOUR_DIAGNOSTIC_V3_REAL_E2E    = NOT CHECKED HERE
```

Historical v1/subordinate deployment on `e221a5ea...` remains evidence, not v2
runtime proof. Production readiness finding from the same date: MAIN contains
historical LTC `ENTRY_EXECUTION_AMBIGUOUS` /
`EXCHANGE_POSITION_OWNERSHIP_INVARIANT_BROKEN` with an unresolved
`RECONCILIATION_REQUIRED` slot, while SUB was independently clean. V2 permits
an exact SUB diagnostic to proceed when selected-account/global gates pass;
unrelated MAIN account-scoped fault does not become a SUB blocker.

`DEPLOYED` и real E2E PASS нельзя выводить из этого документа: authoritative
status задаётся only exact release identity + runtime/Exchange evidence по §10
project status model.

IMPLEMENTED / DEPLOYED 2026-09-21:
- durable `runtime.position_mode_states`;
- exclusive `runtime.exchange_position_slot_claims`;
- slot claim до `EntryDecision=ACCEPTED`;
- slot claim + capital reservation как один admission contract;
- `EXCHANGE_POSITION_OWNERSHIP_CONFLICT` как штатный EntryDecision outcome;
- `EXCHANGE_POSITION_OWNERSHIP_INVARIANT_BROKEN` как отдельный lifecycle fault;
- `EXCHANGE_POSITION_MODE_MISMATCH` как fail-closed lifecycle/operational fault;
- separate request-state lifecycle;
- StrategyPosition binding/release exact slot + reservation lineage.

Controlled PostgreSQL scenarios проверили:
- два concurrent attempt не могут владеть одним physical slot;
- capital failure не оставляет durable slot claim;
- stale/incompatible position mode не создаёт claim/reservation;
- unknown/post-ack state не приводит к blind release;
- confirmed fill связывает exact StrategyPosition;
- final confirmed close освобождает reservation/slot;
- reconciliation state удерживает ownership до доказанного разрешения.

Production runtime сейчас не содержит fresh `position_mode_state`, потому что
private runtime выключен. Поэтому этот реализованный contract не является
доказательством текущей real account freshness.

# 12. Lifecycle / Position / Analytics

Каноническая lifecycle-chain определяется только ARCH §9.1. TC/OBS её не
дублируют.

Runtime evidence разделяется на:
- RUNTIME LIVENESS VERIFIED;
- RUNTIME BEHAVIOR VERIFIED.

Разделы §12.1, §12.2, §14, §15 и §20 ниже сохраняются как точное historical evidence
checkpoint 2026-09-21 и не должны читаться как current service-state snapshot.
Текущий проверенный operational delta находится в §1.2.

## 12.1 Status matrix — checkpoint 2026-09-21

| Компонент / contract | CANON | IMPLEMENTED | DEPLOYED | LIVENESS | BEHAVIOR | Evidence / режим |
| --- | --- | --- | --- | --- | --- | --- |
| StrategyCard authoring/materializer | YES | YES | YES | N/A | N/A | source/tests; runtime behavior dimension не применяется |
| Universal Entry observer / plan ACK | YES | YES | YES | YES | PARTIAL | service running, exact release loaded, facts advance; текущий observer после restart в WARMUP, post-restart evaluation ещё не наблюдался |
| Capital reservation admission | YES | YES | YES | N/A | YES (CONTROLLED) | concurrent/rollback/reconciliation PostgreSQL scenarios PASS; real consumer inactive |
| Durable physical slot claim + fresh mode contract | YES | YES | YES | N/A | YES (CONTROLLED) | atomic claim/reservation, conflict, stale/mismatch scenarios PASS; production fresh mode state сейчас отсутствует |
| Universal Exit Engine decision-only | YES | YES | YES | YES | YES (CONTROLLED) | service running; controlled ownership/restart/decision scenarios PASS; production open position sample=0 |
| Typed Exit execution bridge/consumer | YES | YES | YES | NO | YES (CONTROLLED) | execution path tested; real execution arm disabled |
| Lifecycle Supervisor full current contract | YES | YES | YES | YES | YES (CONTROLLED) | heartbeat advances; ownership/reconciliation/protection fault scenarios PASS |
| Critical fault durable delivery contract | YES | YES | YES | N/A | YES (CONTROLLED) | retry/ack/escalation and protection-fault delivery PASS; production owner channel currently not configured |
| Analyst counterfactual path | YES | YES | YES | N/A | YES (CONTROLLED) | capital + slot-conflict isolation/tests PASS |
| LIVE-arm evidence/session gate | YES | YES | YES | N/A | YES (CONTROLLED) | missing/stale/wrong-release fail-closed; active exact-release session required |
| Current private runtime source | YES | YES | YES | NO | NO | source/live exact; service inactive/disabled |

`YES (CONTROLLED)` означает специально проведённый воспроизводимый scenario на
disposable PostgreSQL/source exact текущего release. Это не означает, что такой
сценарий уже возникал на real Exchange.

## 12.2 Exact release identity — checkpoint 2026-09-21

Полностью проверенный historical implementation/runtime checkpoint
2026-09-21:

```text
REMOTE_HEAD      = 5a3ea5aba545d5fb97cef108562eac41d35bc47c
SOURCE_HEAD      = 5a3ea5aba545d5fb97cef108562eac41d35bc47c
INSTALLED_COMMIT = 5a3ea5aba545d5fb97cef108562eac41d35bc47c
LOADED_COMMIT    = 5a3ea5aba545d5fb97cef108562eac41d35bc47c
```

Ключевые live/source hashes совпали. После документационной ревизии Git SHA
может измениться только из-за документации; implementation evidence относится
к тем же исполняемым bytes до следующего implementation changeset.

# 13. ChatGPT Project Instructions

Каноническая схема Project Instructions — тонкий bootstrap по
`CHATGPT_INTERACTION_RULES_RU*.md`, с семействами имён через `*`.

Фактический текст Project Instructions в UI является отдельным ChatGPT-project
state и не подтверждается одним только GitHub.

# 14. Граница documentation/runtime revision — checkpoint 2026-09-21

Эта ревизия checkpoint 2026-09-21:
- синхронизирует карту с фактически проверенным code/DB/runtime checkpoint;
- не меняет production trading logic;
- не меняет Strategy records;
- не активирует real Execution;
- не включает mainnet;
- не создаёт fresh position-mode state;
- не создаёт LIVE-arm evidence/session;
- не назначает новые Strategy trading parameters;
- не переводит SHADOW в MICRO_LIVE/LIVE.

Research/исторические H3/H9/TP/SL/trailing результаты не становятся каноном из-за
этого обновления.

# 15. Проверенный runtime checkpoint 2026-09-21

Проверенные service states:

```text
cripta-universal-entry-observer.service = active/running
cripta-lifecycle-supervisor.service      = active/running
cripta-universal-exit-shadow.service     = active/running

cripta-universal-entry-consumer.service = inactive
cripta-private-runtime.service           = inactive
cripta-dashboard.service                 = inactive
```

Safety snapshot:

```text
mainnet execution gate = 0
shadow gate = 1
real Strategy execution permissions = 0
open/reconciliation StrategyPosition = 0
active physical slot claims = 0
active capital reservations = 0
queued/running trade_commands = 0
pending Exchange orders = 0
open lifecycle faults = 0
```

Двухсрезная runtime-проверка показала:
- heartbeat Entry observer / Lifecycle Supervisor / Universal Exit движется;
- PID трёх активных сервисов стабилен;
- Entry observer продолжает принимать market facts;
- за 4 секунды `facts_received` вырос с 105284 до 105649;
- `trading_effect=NONE`;
- faults/claims отсутствуют.

Entry observer после restart находится в штатном `WARMUP`:
- `observer_ready=true`;
- `state=WARMUP`;
- `evaluations=0`;
- `signals=0`;
- причина — ожидание plan-owned pre-start influence/sensor completeness.

Следовательно RUNTIME LIVENESS VERIFIED=YES, но фактический post-restart Entry
evaluation ещё не наблюдался.

# 16. Capital allocation / physical-slot admission

CANON и implementation теперь совпадают:

```text
Strategy attempt
-> required account / position-mode validation
-> physical slot claim
-> atomic capital reservation
-> EntryDecision
-> EntryExecutionRequest only for ACCEPTED
```

Фактически реализованы durable:
- `exchange_position_slot_claim_id`;
- `position_mode_state_ref`;
- `capital_reservation_id`;
- request-state events;
- StrategyPosition binding;
- reconciliation-aware release.

`EXCHANGE_POSITION_OWNERSHIP_CONFLICT` не является lifecycle fault.
Post-admission divergence классифицируется отдельно как
`EXCHANGE_POSITION_OWNERSHIP_INVARIANT_BROKEN`.

# 17. Real protection / Lifecycle Supervisor / owner notification

IMPLEMENTED / DEPLOYED:
- StrategyPosition хранит exact ExitPlan/protection/emergency lineage;
- Supervisor выявляет `POSITION_WITHOUT_EXIT_OWNER`;
- Supervisor выявляет `CAPITAL_RESERVATION_STUCK`;
- Supervisor выявляет
  `POSITION_WITHOUT_CONFIRMED_INITIAL_PROTECTION`;
- Supervisor выявляет `EXCHANGE_POSITION_MODE_MISMATCH`;
- Supervisor выявляет
  `EXCHANGE_POSITION_OWNERSHIP_INVARIANT_BROKEN`;
- critical fault создаёт durable delivery;
- delivery поддерживает retry, separate owner acknowledgement и escalation;
- fault/recovery lifecycle restart-idempotent.

Отдельный controlled scenario 2026-09-21 подтвердил:

```text
POSITION_WITHOUT_CONFIRMED_INITIAL_PROTECTION
-> severity=CRITICAL
-> state=OPEN
-> durable delivery state=PENDING
-> channel=OWNER_WEBHOOK
```

При этом production owner delivery channel сейчас не настроен
(`critical_delivery.configured=false`). Исторически это блокировало real arm.

OWNER DECISION 2026-10-04: для exact текущего R1 MICRO_LIVE
(`r1_aptusdt / r1_injusdt / r1_dotusdt / r1_ltcusdt / r1_arbusdt`,
по 10 USDT, 1x) owner разрешил запуск без owner webhook. В этом scope
`CRITICAL_FAULT_DELIVERY` фиксируется как
`OWNER_WAIVED_FOR_R1_MICRO_LIVE`, а не как `PASS`. Durable
fault/delivery/retry/ack/escalation contract остаётся включённым. Для других
Strategy, иного cohort/лимитов или полного LIVE waiver не действует.

OWNER DECISION 2026-10-30: для exact текущего P90 REAL v3 MICRO_LIVE владелец
выбрал работу и наблюдение через authenticated Dashboard portal, а внешний
`OWNER_WEBHOOK` отложил до момента, когда real trading contour заработает.
Exact scope принадлежит `TRADING_CONTOUR §4.7`:

```text
version = 2.0-p90l90-real-main-sub-20261028
MAIN    = p90l90_legacy_main_ltc_inj / LTCUSDT,INJUSDT
SUB     = p90l90_legacy_sub_dot_arb_apt / DOTUSDT,ARBUSDT,APTUSDT
Entry   = 10 USDT, isolated 1x
caps    = MAIN 20 USDT / SUB 30 USDT
```

Для этого scope допустим отдельный evidence status
`OWNER_WAIVED_FOR_P90_PORTAL_MICRO_LIVE` вместо ложного
`CRITICAL_FAULT_DELIVERY=PASS`, только если Dashboard active, active lifecycle
faults отсутствуют и `pending_or_unacknowledged=0`. Dashboard уже читает
открытые `runtime.lifecycle_faults` severity `CRITICAL`; это operator
visibility, а не доказательство внешней доставки. Durable delivery contract
остаётся включённым. Любое расширение scope/risk либо inactive Dashboard/
active-or-pending critical state отменяет waiver и возвращает обычный blocking
`CRITICAL_FAULT_DELIVERY=PASS`.

Уточнение OWNER DECISION 2026-11-04: этот абзац сохраняет прежний
implementation contract/dated evidence. Текущий canonical target — TC §4.13:
raw pending/fault counts заменяются доказанной scoped Entry-impact
классификацией. См. новый checkpoint Scoped Entry admission в конце документа;
replacement пока не IMPLEMENTED/DEPLOYED, historical записи не переписаны.

# 18. LIVE / MICRO_LIVE readiness — CHECKED HERE 2026-09-28

Канонический checklist находится в TRADING_CONTOUR §4.7.

Current readiness checkpoint:

```text
CANON_CURRENT                         = PASS
REMOTE_COMMIT_VERIFIED                = PASS
SOURCE_LIVE_IDENTITY                  = NOT READY FOR ARM (operational deltas outside full release)
TESTS                                 = PASS
LIVE_EQUIVALENCE                      = NOT YET DECLARED PASS

EXCHANGE_ACCOUNT_IDENTITY             = NOT CURRENTLY PROVED FOR ARM
POSITION_MODE_FRESH                   = NOT READY
POSITION_IDX_EXPECTED                 = NOT READY
PHYSICAL_SLOT_CLAIM_CONTRACT          = PASS (CONTROLLED)
CAPITAL_RESERVATION_CONTRACT          = PASS (CONTROLLED)

EXACT_STRATEGY_ACTIVATION             = NOT READY FOR ARM
ENTRY_PLAN_EXECUTABLE                 = NOT READY FOR ARM
EXIT_PLAN_EXECUTABLE                  = NOT READY
INITIAL_PROTECTION_EXECUTABLE         = NOT READY
TERMINAL_LOSS_CONTAINMENT_PATH        = NOT CHECKED HERE
EMERGENCY_POLICY_SUPPORTED            = NOT CHECKED HERE

LIFECYCLE_SUPERVISOR_BEHAVIOR         = PASS (CONTROLLED)
CRITICAL_FAULT_DELIVERY               = NOT READY
RECONCILIATION_PATH                   = PASS (CONTROLLED)

MAINNET_GATE_EXPLICIT_OWNER_APPROVAL  = NOT GIVEN
MICRO_LIVE_LIMITS                     = NOT APPROVED
ROLLBACK_OR_KILL_PATH                 = NOT CHECKED HERE
```

Current repository gate for this revision:

```text
full pytest = 1454 passed / 64 skipped / 0 failed
```

Current Strategy activation DB check:

```text
enabled strategy_activations = 0
entry_v1_monitor_long  1.0 = disabled since 2026-09-21
entry_v1_monitor_short 1.0 = disabled since 2026-09-21
```

Experimental StrategyCard records существуют для research, но наличие
StrategyCard не является StrategyActivation и не даёт Entry/Execution rights.
Entry observer сейчас `state=IDLE`,
`reason=no enabled StrategyActivation`, `active_strategies=0`.
Поэтому `EXACT_STRATEGY_ACTIVATION` и `ENTRY_PLAN_EXECUTABLE` остаются
`NOT READY FOR ARM`.

В `runtime.position_mode_states` сейчас 0 rows.
В `control.live_arm_evidence` сейчас 0 rows.
В `control.live_arm_sessions` сейчас 0 rows.

## 18.1 R1 MICRO_LIVE readiness — CHECKED HERE 2026-10-04

Fresh runtime evidence перед arm:

```text
SOURCE_HEAD / INSTALLED_COMMIT / LOADED_COMMIT = 6e4deef20da7bcd1755456fd5139b965de7c6421
R1 StrategyActivation = 5 enabled, exact cohort only
other StrategyActivation = 0
private runtime = connected
trade websocket = authenticated-locked
fresh reconciliation = PASS, positions=0, orders=0
wallet account type = UNIFIED
wallet equity ≈ 58.17 USDT
position mode = ONE_WAY, positionIdx=0 on all 5 R1 symbols
Entry consumer = ENABLED / UNIVERSAL_ENTRY
Exit consumer = ENABLED
R1 reverse worker = ENABLED
R1 loaded-plan equivalence preflight = PASS 5/5
mainnet gate = DISARMED before final arm
execution permissions = 0 before final arm
critical_delivery.configured = false
CRITICAL_FAULT_DELIVERY = OWNER_WAIVED_FOR_R1_MICRO_LIVE
```

Owner approval for the exact R1 MICRO_LIVE scope is explicit in the current
conversation and mirrored into TRADING_CONTOUR §4.7. This checkpoint does not
itself claim that final gate/permissions have already been armed; those remain
runtime evidence after the corresponding mutation.

Следовательно:

```text
READY_FOR_LIVE = NO
READY_FOR_MICRO_LIVE = NO
MAINNET = DISARMED
```

Это fail-closed состояние является ожидаемым и не считается дефектом.

## 18.2 R1 MICRO_LIVE current runtime — CHECKED HERE 2026-10-05

This section supersedes §18.1 **for current runtime status only**. §18.1 is
retained as historical pre-arm evidence from 2026-10-04 and must not be read as
the current gate state.

CHECKED HERE against PostgreSQL/runtime after the owner-approved bugfix deploy
and exact R1 re-arm:

```text
SOURCE_HEAD / REMOTE_HEAD                  = 49a86e5996452ee79d17569ee24749f0eba9a8be
INSTALLED_COMMIT / LOADED_COMMIT           = 49a86e5996452ee79d17569ee24749f0eba9a8be
mainnet gate                               = ARMED / enabled=1
gate reason                                = R1 MICRO_LIVE explicitly armed by owner
enabled R1 execution permissions           = 5
active exact R1 LIVE-arm sessions          = 5
enabled exact R1 StrategyActivation        = 5
open real positions                        = 0
hot/pending exchange orders                = 0
```

Current exact R1 cohort remains:

```text
APTUSDT
INJUSDT
DOTUSDT
LTCUSDT
ARBUSDT
```

This is `MICRO_LIVE`, not unrestricted `LIVE`.

```text
READY_FOR_LIVE       = NO
READY_FOR_MICRO_LIVE = YES [current exact owner-approved R1 scope]
MAINNET              = ARMED [R1 MICRO_LIVE exact cohort only]
```

The MarketRegime prospective validator/research contour has no
Strategy/Entry/Exit/Execution mutation path and does not change this state.
Research observations must report this runtime truth but must not mutate gate,
execution permissions or LIVE-arm.

# 19. Repository / security checkpoint

CHECKED HERE 2026-09-21:
- GitHub repository `PH1119057/cripta` имеет visibility=public;
- full Git-history scan выполнен `gitleaks 8.30.1`;
- найдено 2 `generic-api-key` findings;
- оба вручную классифицированы как старые synthetic test fixtures:
  - `tests/test_dashboard_password_hash.py`;
  - `tests/test_mayak_component_resource_smoke.py`;
- findings принадлежат историческим commits `770a380...` и `7b366ea...`;
- actionable secret findings текущей implementation revision = 0.

Большое количество historical Pxx/EO/SE/ENTRY_BOT/PATCH artifacts в корне
repository остаётся отдельным cleanup finding. Их перенос в `archive/**`
должен быть отдельным exact repository-cleanup changeset после dependency
classification; текущая документационная синхронизация их не перемещает.

## 19.1 Repository root topology cleanup — CHECKED HERE 2026-11-15

GitHub main after single-source consolidation:
`3dfd46032b89c0bc128e1f92e725dfd9ea76d054`.

Target repository roots по DEV §50.0: `.github/` (system), `docs/`,
`engine/`, `research/`, `archive/`. Physical `engine/` ещё НЕ завершён:
current source CORE временно остаётся в `src/`, `operations/`, `scripts/`,
`tests/`, `config/`.

Completed protected cleanup:
- PR #721 / `14a7637e25e72c65018ef7eb5cb7b45475c86370`: 73 legacy
  Pxx/EO/SE/ENTRY/ZS/GUI directories + `patches/`, `patch_backups/`,
  `research_tools/` moved byte-preserving into `archive/**`; old PR #716
  closed superseded;
- PR #722 / `3dfd46032b89c0bc128e1f92e725dfd9ea76d054`: separate
  `production/` source root retired; current `dispatcher_v2` moved to the
  single `src/bybit_workbench/**` package root, retired profile-based
  `strategy_dispatcher` preserved only under
  `archive/legacy_strategy_dispatcher_source/**`; installer/unit/replay/tests
  updated and full CI PASS. Git merge did NOT deploy the new source/runtime.

Current root-file active allowlist:
`.gitattributes`, `.gitignore`, `.python-version`, `README.md`, `AGENTS.md`,
`pyproject.toml`, `uv.lock`, `bybit_workbench.spec`.
`bybit_workbench.spec` is retained because current Windows release packaging
hashes it as an input.

Final root-file cleanup completed in the protected 2026-11-15 repository cleanup:
17 historical root files — old patch/readme notes, patch PowerShell, two Windows
launchers and standalone dashboard HTML — moved byte-preserving to
`archive/legacy_root_files_pre_2026-09-15/**`.

Tracked root files now equal the exact active allowlist:
`.gitattributes`, `.gitignore`, `.python-version`, `README.md`, `AGENTS.md`,
`pyproject.toml`, `uv.lock`, `bybit_workbench.spec`.
A regression test checks both exact tracked root directories and files.
Runtime/DB/Exchange/LIVE are unchanged by this repository cleanup.

# 20. Verification results — checkpoint 2026-09-21

CHECKED HERE 2026-09-21:

```text
full pytest:
1430 passed
62 skipped
0 failed

controlled PostgreSQL lifecycle/admission/fault suite:
54 passed
0 failed

Ruff targeted current-release changes:
PASS
```

Дополнительно доказаны:
- exact remote/source/installed/loaded release identity;
- source/live equality ключевых исполняемых модулей;
- runtime-role ACL новых lifecycle tables;
- Git-first release identity/installer rail;
- exclusive installer lock;
- runtime heartbeat progression;
- no real Exchange mutation during verification;
- mainnet remained disarmed.

Старый documentation-first test debt из checkpoint 2026-09-19 закрыт и больше
не является текущим finding.

# 21. Current unresolved operational items

До real arm остаются именно operational/readiness задачи, а не недоказанная
реализация slot/lifecycle foundation:

1. current Entry observer находится `IDLE` с
   `reason=no enabled StrategyActivation`; до real arm требуется exact
   owner-approved StrategyActivation и post-activation runtime behavior evidence;
2. activated Strategy должна иметь executable EntryPlan + ExitPlan + required
   protection/lifecycle policy;
3. private account state поднимать только отдельным разрешённым readiness step:
   сначала совместить runtime schema contract, затем получить fresh
   `position_mode_state` / `positionIdx=0`; dependency crash-loop уже устранён;
4. настроить реальный durable owner-notification channel для critical faults;
5. сформировать canonical LIVE-arm evidence для exact Strategy/symbol/release;
6. owner-approved MICRO_LIVE limits;
7. отдельное explicit owner approval на real arm;
8. только после этого MICRO_LIVE; full LIVE не следует из MICRO_LIVE автоматически.
# 22. Observation contour completion — OWNER DECISION / CHECKED HERE 2026-10-02

OWNER DECISION 2026-10-02:

~~~text
DOCUMENTATION FIRST
-> IMPLEMENTATION IN SEPARATE STAGES
-> NO SILENT LIVE/TRADING EFFECT
~~~

Canonical target:
- MAYAK remains strategy-agnostic external-market observer;
- MAYAK distinguishes instant movement from persistent multi-horizon
  MarketRegime/MarketRegimeEpisode;
- observation continuity/coverage is an explicit quality dimension;
- significant regime/data-quality transitions can produce durable
  MarketObservationAlert without trading rights;
- Dispatcher remains strategy-agnostic but provides useful structured
  global/per-coin context rather than Strategy suitability;
- CoinMarketRating is objective-only and requires separate approved formula;
- trading interpretation belongs only to exact Strategy Context Policy;
- Strategy explicitly declares context usage per ENTRY/POSITION/EXIT phase;
- architecture changes use capability-conservation Hard Stop before old
  capability decommission.

CHECKED HERE against GitHub/source/runtime 2026-10-02:

~~~text
SOURCE_HEAD at audit        = cddf7e7449b449652a8ac1dd97807ae534ce2081
MAYAK primary MarketState   = current 5m-return panel classifier
MAYAK 15m/60m evidence      = exists, not primary persistent regime owner
snapshot persistence        = minute write depends on now.second < 2
observed DB snapshot gaps   = up to ~65 minutes in checked recent window
dispatcher_v2 rating status = NOT_IMPLEMENTED
current compatibility card  = mayak_context_policy []
                              dispatcher_context_policy []
current exact raw archive   = available research tree through 2026-08-16;
                              Sep/Oct equivalent public_trades archive
                              NOT FOUND in checked raw contour
~~~

Recent DB coverage audit for retained MAYAK coin contexts
2026-09-21 07:43 UTC -> 2026-10-02 16:50 UTC:

~~~text
OI                         ~99.21%
funding                    ~99.21%
spot 5m flow               ~99.04%
spot/derivatives books     ~99.21%
derivatives 5m flow        ~67.44%
liquidations VALID         ~45.16%
liquidations WARMUP        ~54.84%
~~~

These are FINDING / CHECKED HERE, not new trading policy.

Implementation status at publication of this documentation decision:

~~~text
persistent MarketRegime        = NOT IMPLEMENTED
MarketRegimeEpisode            = NOT IMPLEMENTED
durable MarketObservationAlert = NOT IMPLEMENTED
snapshot cadence repair        = NOT IMPLEMENTED
liquidation continuity repair  = NOT IMPLEMENTED
CoinMarketRating formula       = NOT IMPLEMENTED
Strategy phase context usage   = CANON UPDATED / IMPLEMENTATION PENDING
modern exact replay contour    = GAP / IMPLEMENTATION PENDING
~~~

No Strategy behavior, LIVE gate, Entry/Exit decision or Exchange mutation is
changed by this documentation revision.

## 22.1 MarketRegime multi-window research — OWNER DECISION / RESEARCH RESULT 2026-10-03

OWNER DECISION 2026-10-03:

~~~text
KEEP 1w / 2w / 4w EVIDENCE SEPARATELY
UTILITY_NOT_CONFIRMED
NO WINNER / NO CONSENSUS POLICY
NO TRADING EFFECT
CONTINUE OBSERVATION-CONTOUR ROADMAP
~~~

Research run:

~~~text
/data/cripta/research/runs/market_regime_multihorizon_focus15_20261003
~~~

CHECKED HERE research evidence:
- focus universe = 15 symbols, directionally separated UP/DOWN research
  populations corresponding to LONG/SHORT path analysis;
- horizons checked = 5m / 15m / 30m / 60m / 120m / 180m;
- adaptive trailing windows checked = 1w / 2w / 4w;
- fixed debounce checked = 0/1/2/3m;
- adaptive gap quantiles checked = P25/P50/P75;
- 495/495 Bybit daily public-trade gap archives for 2026-08-16..2026-09-17
  were causally streamed to minute data with 0 missing / 0 errors;
- exact source bytes checked = 5,330,890,143;
- long-horizon evidence was more persistent than short-only impulse across all
  checked 30 symbol×direction populations for Q60/Q70/Q80 on train and holdout;
- no single 1w/2w/4w window, no C1/C2/C3 consensus rule and no tested debounce
  value was strong enough to become canonical policy.

Current status after this owner decision:

~~~text
MarketRegimeEvidence 1w/2w/4w  = RESEARCH COMPLETE / KEEP AS EVIDENCE
evidence utility                  = UTILITY_NOT_CONFIRMED
persistent MarketRegime           = IMPLEMENTATION PENDING
MarketRegimeEpisode               = IMPLEMENTATION PENDING
debounce/hysteresis policy        = NOT APPROVED
automatic Strategy use            = FORBIDDEN
automatic CoinMarketRating use    = FORBIDDEN
automatic alert/regime promotion  = FORBIDDEN
~~~

This decision permits neutral evidence storage/transport only. It does not
promote the research result into Strategy policy, MarketRegime classification,
MarketRegimeEpisode boundaries or LIVE behavior.

## 22.2 Durable MarketObservationAlert infrastructure — CHECKED HERE 2026-10-03

Pre-publication implementation/deploy checkpoint, CHECKED HERE 2026-10-03:

~~~text
REMOTE_HEAD      = 458ebb173d729ef328149c2464166047c4dd32f3
SOURCE_HEAD      = 458ebb173d729ef328149c2464166047c4dd32f3
INSTALLED_COMMIT = 458ebb173d729ef328149c2464166047c4dd32f3
LOADED_COMMIT    = 458ebb173d729ef328149c2464166047c4dd32f3
MAINNET_GATE     = DISARMED
~~~

Implemented/deployed:
- immutable `mayak_v2.market_observation_alerts`;
- mutable `mayak_v2.market_observation_alert_deliveries`;
- canonical alert classes:
  `REGIME_CHANGE`, `MARKET_WIDE_STRESS`, `SYNCHRONIZATION_SPIKE`,
  `LIQUIDATION_CASCADE`, `DATA_QUALITY_DEGRADATION`, `SOURCE_OUTAGE`;
- delivery lifecycle:
  `PENDING -> DELIVERED -> ACKNOWLEDGED` with retry and
  `ESCALATION_REQUIRED`;
- `owner_notifiable=false` by default;
- provenance requires `trading_command=false`;
- alert facts are immutable; delivery rows have no DELETE privilege for
  runtime actor `cripta`.

Controlled DB behavior, CHECKED HERE:
- runtime actor / DB current_user = `cripta`;
- controlled `SOURCE_OUTAGE` alert completed
  `PENDING -> DELIVERED -> ACKNOWLEDGED`;
- scenario ran in one transaction and was rolled back;
- post-rollback production alert rows = 0;
- post-rollback production delivery rows = 0.

Runtime/liveness after deploy:
- MAYAK, Dispatcher V2 and Lifecycle Supervisor active;
- checked service restart counts = 0;
- execution permissions/open positions/hot positions/pending commands/
  pending orders = 0;
- no automatic market alert trigger was enabled.

Current observation-contour status:

~~~text
MarketRegimeEvidence 1w/2w/4w     = KEEP / UTILITY_NOT_CONFIRMED
persistent MarketRegime             = IMPLEMENTATION PENDING
MarketRegimeEpisode                 = IMPLEMENTATION PENDING
durable MarketObservationAlert infra= IMPLEMENTED / DEPLOYED / CONTROLLED VERIFIED
automatic alert generation          = NOT IMPLEMENTED / POLICY NOT APPROVED
Dispatcher persistent-regime enrich = BLOCKED BY UTILITY_NOT_CONFIRMED
CoinMarketRating formula             = OWNER DECISION REQUIRED
Strategy use of this regime evidence = FORBIDDEN BY CURRENT OWNER DECISION
modern exact replay contour          = TERM/BOUNDARY NOT CANONICALLY DEFINED
~~~

No trading behavior or Exchange state was changed.

## 22.3 Observation Replay Contour boundary — OWNER DECISION 2026-10-03

OWNER DECISION:

~~~text
MODERN EXACT REPLAY = FULL OBSERVATION CONTOUR
MAYAK
-> DISPATCHER
-> QUALITY / CONTINUITY
-> MarketObservationAlert STAGE
-> STOP BEFORE STRATEGY / TRADING
~~~

Exact boundary:
- production `LiveMayakEngine` semantics are reused by replay;
- production Dispatcher V2 builders are reused by replay;
- quality/continuity remain explicit causal evidence;
- alert stage is part of replay;
- current automatic alert-generation policy = `NO_POLICY`;
- no alert threshold, severity threshold, regime winner, CoinMarketRating,
  Strategy suitability or Strategy context policy is inferred;
- explicit historical MarketObservationAlert facts may be replayed;
- account/trading-capacity state is outside the mandatory market replay unless
  supplied as a separate causal technical input;
- Strategy/Entry/Exit/Execution/Exchange mutation are outside this contour.

Current implementation status at this owner decision:

~~~text
CausalMayakReplay / same LiveMayakEngine = IMPLEMENTED
Dispatcher V2 production builders        = IMPLEMENTED
quality/continuity in MAYAK/Dispatcher    = IMPLEMENTED
durable MarketObservationAlert infra      = IMPLEMENTED / DEPLOYED
full composed Observation Replay Contour  = IMPLEMENTATION PENDING
automatic alert generation                = NO_POLICY / NOT APPROVED
~~~

## 22.4 Observation Replay Contour implementation — CHECKED HERE 2026-10-03

Pre-publication implementation/runtime checkpoint:

~~~text
REMOTE_HEAD      = dd0416bb7844dfc1de26f1fc88ab749ca4f26bd4
SOURCE_HEAD      = dd0416bb7844dfc1de26f1fc88ab749ca4f26bd4
INSTALLED_COMMIT = dd0416bb7844dfc1de26f1fc88ab749ca4f26bd4
LOADED_COMMIT    = dd0416bb7844dfc1de26f1fc88ab749ca4f26bd4
MAINNET_GATE     = DISARMED
~~~

IMPLEMENTED / DEPLOYED:
- `ObservationContourReplay` composes the complete strategy-agnostic replay
  boundary selected in §22.3;
- MAYAK uses existing `CausalMayakReplay` and the same `LiveMayakEngine`;
- MAYAK live persistence and replay share exact pure source-record builders for
  `shared_market_contexts` / `coin_market_contexts`;
- minute continuity uses one shared `MinuteContinuityTracker` in live Collector
  and replay;
- replay loads the exact production `dispatcher_v2` package from the installed
  release and calls its production builders/serialization instead of copying
  formulas;
- quality/coverage/freshness and `trading_effect=NONE` are preserved;
- alert stage is always present with `NO_POLICY`; automatic generated alerts
  remain empty until a separate owner-approved alert-generation policy exists;
- explicit causal historical MarketObservationAlert facts use the same pure
  alert builder/content hash as durable live alert creation;
- Strategy/Entry/Exit/Execution/Exchange mutation are absent from replay.

TEST / RUNTIME EVIDENCE:

~~~text
targeted observation/replay suite = 24 passed
full pytest                        = 1499 passed / 64 skipped / 0 failed
Ruff changed code                  = PASS
mypy new/shared modules            = PASS
runtime ObservationReplay E2E      = PASS
runtime dispatcher package         = exact installed production package
alert policy                       = NO_POLICY
automatic generated alerts         = 0
3-minute replay continuity gap     = 2 missing snapshots [expected]
~~~

Post-deploy liveness:
- `cripta-mayak-v2.service` active, `NRestarts=0`;
- `cripta-dispatcher-v2.service` active, `NRestarts=0`;
- `cripta-lifecycle-supervisor.service` active, `NRestarts=0`;
- latest live MAYAK continuity retained `last_gap_minutes=1` after deploy;
- execution permissions/open positions/hot positions/pending commands/
  pending orders = 0;
- mainnet remained disarmed.

Observation-contour roadmap after this checkpoint:

~~~text
R10 multi-horizon evidence           = DONE / UTILITY_NOT_CONFIRMED
R11 durable alert infrastructure     = DONE / DEPLOYED / CONTROLLED VERIFIED
R12 Dispatcher persistent-regime use = BLOCKED BY UTILITY_NOT_CONFIRMED
R13 CoinMarketRating                  = OWNER DECISION REQUIRED / FORMULA ABSENT
R14 Strategy regime-context use       = FORBIDDEN BY CURRENT OWNER DECISION
R15 Observation Replay Contour        = DONE / DEPLOYED / RUNTIME BEHAVIOR VERIFIED
~~~

No trading behavior or Exchange state was changed by R15.


# 24. Dashboard UI release separation — owner decision 2026-10-05

OWNER DECISION:

```text
presentation-only Dashboard UI
!= trading/application runtime
```

Target physical/release identity:

```text
DASHBOARD_UI_ROOT   = /srv/cripta/dashboard-ui
DASHBOARD_UI_COMMIT = exact verified Git commit for current presentation asset
```

Presentation-only HTML/CSS/read-model rendering may be deployed while
`mainnet gate=OPEN` and Strategy `Execution ON`, provided the UI-only verifier
proves that API/auth/control/mutation and decision/execution-affecting semantics
did not change.

Such deploy:
- must not stop/restart Entry, Exit, private runtime, observer, lifecycle or
  other trading services;
- must not modify StrategyActivation, execution permissions or LIVE-arm;
- should not restart Dashboard itself when the static asset is read per request;
- records independent UI commit/hash evidence.

OWNER DECISION 2026-11-03 / Issue #381: Dashboard-only deployment must no longer
depend on a SentinelX command containing each new commit SHA. The permanent
no-argument `cripta-release-controller.service` is extended with bounded
`DASHBOARD_PRESENTATION_RELEASE` requests. For that purpose it validates owner
approval/current GitHub main/CI/current `DASHBOARD_UI_COMMIT`, then invokes the
existing canonical Dashboard verifier/deployer. Full runtime purpose remains
separate. The controller never infers Dashboard approval from source HEAD alone
and never opens gate/permissions/LIVE-arm.

Current implementation migration from runtime-owned
`operations/dashboard/index.html` to the separate UI rail is part of the same
owner-approved change.

CHECKED HERE 2026-10-05 after first UI-only deploy:

```text
pre-publication SOURCE/REMOTE snapshot = 45e38252c786c093ebcb41ccce4091018ff20bb0
INSTALLED_COMMIT                       = ee7bf29cb5249151a90fc3ee8eeb1fdf2684a8b0
LOADED_COMMIT                          = ee7bf29cb5249151a90fc3ee8eeb1fdf2684a8b0
DASHBOARD_UI_COMMIT                    = 45e38252c786c093ebcb41ccce4091018ff20bb0
DASHBOARD_UI_ROOT                      = /srv/cripta/dashboard-ui
OPERATIONAL_DELTA_COMMIT               = 45e38252c786c093ebcb41ccce4091018ff20bb0
AFFECTED_OPERATIONAL_PATH              = /usr/local/sbin/cripta-deploy-dashboard-ui
```

Runtime evidence:
- presentation-only verifier: `PASS`;
- UI source/live SHA256 equal:
  `152cdd213a3ea1c32e865d930c87d6fa9dceb4d3fd854565c017ee94aa1fae61`;
- `mainnet gate` remained `1`;
- enabled execution permissions remained `5`;
- enabled StrategyActivation count remained `5`;
- active exact LIVE-arm sessions remained `5`;
- Universal Entry observer/consumer, private runtime, Universal Exit consumer,
  Lifecycle Supervisor and Dashboard kept the same PIDs with `NRestarts=0`;
- no trading service and no Dashboard service was restarted.

Status:

```text
CANON                         = YES
IMPLEMENTED                   = YES
DEPLOYED                      = YES
RUNTIME LIVENESS VERIFIED     = YES
RUNTIME BEHAVIOR VERIFIED     = YES [UI hot-swap + gate/permission invariance]
TRADING BEHAVIOR CHANGED      = NO
```

## 24.1 OWNER DECISION 2026-11-20 (#871): permanent Dashboard-only release, implementation tracked separately

**Current GitHub authority at decision:** `3236ac75e85410b1aab0d9b55ec145bd3c1776e7`.
Owner made the earlier one-off direct canonical Dashboard installation
(#869, merged PR #870) a **permanent requirement for the authorized
no-argument release workflow**, not permanent use of arbitrary root scripts.

**Verified physical baseline after #869 (2026-11-20T04:31:56Z):**
`DASHBOARD_UI_COMMIT=3236ac75e85410b1aab0d9b55ec145bd3c1776e7`,
GitHub/SOURCE_HEAD same, `INSTALLED_COMMIT` trading runtime
`dd9f081511782d25fff9ee55908288252ace2d66`.
Dashboard HTML source/live sha256
`96e5155da69420301d40331d17a7567b4e0bbe648bb12e485cb26be7a5c75ae7`.
Canonical standalone UI verifier/deployer returned PASS,
`DASHBOARD_RESTARTED=0`, trading restarts=0,
`mainnet gate=1` unchanged, execution permissions=2 unchanged.
This is evidence for that **one UI release**, not evidence the permanent
controller classifier has already been changed.

**Known implementation gap / exact owner:** installed
`/usr/local/libexec/cripta-release-controller/cripta-release-controller`
still matches global runtime baseline; its
`_select_scoped_purpose()` tests raw changed paths since last
`DASHBOARD_UI_COMMIT` and treats accompanying `tests/test_*.py`
as cause for `FULL`. DEV §8.1.1/§50.5 now require a verified
UI+non-executable docs/tests classification without trading deploy,
and fail-closed mixed/unknown path handling. This must be
implemented/tested and **independently installed with proof**; source
merge alone is not a runtime release.

**Separate future stage:** ARCH §50.1 / DEV §50.6 (#849) require
isolating the Dashboard PostgreSQL SELECT-only projection owner from
authenticated financial/control API and from shared runtime dependencies.
Current combined Dashboard backend is still transitional; do not claim
three-process resource isolation just because static UI hot-swap works.

STATUS at decision:
`OWNER_DECISION=APPROVED`,
`CANON_UPDATE=IN_PROGRESS` until protected GitHub main merge,
`UI_STATIC_INDEPENDENCE=DEPLOYED`,
`PERMANENT_CONTROLLER_CLASSIFIER=NOT_IMPLEMENTED`,
`DASHBOARD_BACKEND_ISOLATION=NOT_IMPLEMENTED`.
No owner ARM, Exchange or trading runtime mutation is implied.

# 25. Real Entry account-state generation repair — OWNER DECISION 2026-10-06

OWNER DECISION:
- current R1 MICRO_LIVE scope не расширять;
- исправить non-deferrable slot-claim -> strategy_attempt FK, который ломал
  единый outer admission transaction до записи StrategyAttempt;
- заменить независимые real-entry wall-clock freshness gates
  reconciliation/wallet/capacity на current COMPLETE AccountStateGeneration;
- exact position-mode proof real Entry брать из того же generation;
- StrategySignal / EntryExecutionRequest expiry оставить без изменения.

SOURCE STATUS этого changeset до production deploy:
IMPLEMENTATION IN PROGRESS / DEPLOYED NOT CLAIMED HERE.
Runtime checkpoint после exact verified release обязан отдельно доказать
generation progression, deferred FK, automatic StrategySignal ->
EntryDecision -> EntryExecutionRequest path, gate/session identity и отсутствие
scope expansion.


BEFORE / AFTER CAPABILITY MATRIX:

| CAPABILITY | BEFORE_OWNER | BEFORE_STATUS | AFTER_OWNER | AFTER_STATUS | REPLACEMENT_IMPLEMENTED | MIGRATION_REQUIRED | TEST_EVIDENCE |
|---|---|---|---|---|---|---|---|
| private account truth for real Entry | private runtime + Entry readiness | fragmented wallet/reconciliation/capacity clocks | private runtime AccountStateGeneration + Entry admission | one COMPLETE/FAILED generation contract | YES | YES | generation/reconciliation tests |
| physical slot + capital admission | Entry admission | intended atomic transaction, broken by non-deferrable attempt FK | Entry admission | deferred FK validated at outer COMMIT, same referential integrity | YES | YES | migration + PostgreSQL integration gate |
| StrategySignal/ExecutionRequest expiry | Strategy/Entry | 30s Strategy-owned request validity | Strategy/Entry | unchanged | N/A | NO | architecture regression tests |
| position-mode proof for real Entry | private runtime + Entry admission | separate fresh_until clock | AccountStateGeneration + Entry admission | exact mode ref bound to current generation | YES | YES | generation/admission tests |

No capability loses an owner; no trading-policy owner moves between top-level layers.
# 26. PAPER / REAL execution-mode parity — OWNER DECISION / CHECKED HERE 2026-10-07

OWNER DECISION:
- `StrategyActivation` остаётся единым включателем Strategy;
- при выключенном real execution Strategy продолжает работать через PAPER;
- включение real execution выбирает REAL environment, а не другую
  Strategy/Entry/Exit implementation;
- для одного `strategy_attempt` запрещено одновременное PAPER + REAL execution;
- PAPER и REAL должны совпадать по Strategy/Entry/Exit policy и lifecycle;
- различаться разрешено только real-only admission/account/Exchange truth и
  фактическим execution result;
- real admission failure не даёт права silent fallback в PAPER.

## 26.1 Historical checkpoint — CHECKED HERE 2026-10-06

Historical source/loaded release:
`7a37b1976749d7d68c0be4d91b5167a6538ba0c1`.

На этом checkpoint target ещё не был реализован полностью:
- mode-neutral Entry payload ещё оставался физически привязан к PAPER naming;
- PAPER и REAL routing ещё не были доказаны как XOR;
- PAPER dynamic Exit и REAL ExitDecision физически расходились по decision path;
- restart-cold-history уже был исправлен, но full execution-mode parity ещё не
  была доказана.

Historical status:

```text
CANON                         = YES
OWNER_DECISION                = YES
IMPLEMENTED                   = NO
DEPLOYED                      = NO [Stage 4 target]
PAPER_REAL_DECISION_PARITY    = NOT YET PROVED
REAL_REARM                    = HARD_STOP
```

Этот блок сохраняется как historical evidence и не описывает current runtime.

## 26.2 Current parity checkpoint — CHECKED HERE 2026-10-07

Pre-publication source/runtime checkpoint:
`d6769ea574385dd4c1c7cbdd9e813b2509a2f44f`.

По INDEX §17.5 этот SHA является dated pre-publication snapshot: сам
documentation commit неизбежно изменит `REMOTE_HEAD/SOURCE_HEAD`, поэтому после
публикации exact release identity проверяется отдельно operational evidence.

Stage 4B / Stage 7B evidence:

- Entry:
  - `EntryExecutionIntent` является mode-neutral payload;
  - PAPER и REAL получают один exact Strategy/attempt/signal/EntryPlan/ExitPlan
    lineage;
  - REAL `ExecutionRequest` копирует payload `EntryExecutionIntent` без
    result-affecting policy rewrite;
  - observer выбирает PAPER XOR REAL; real admission failure не создаёт PAPER
    fallback.
- Exit:
  - PAPER `PaperTradeRuntime` вызывает тот же `UniversalExitEngine`, что и
    REAL path;
  - requested mutation проходит тот же `validate_exit_mutation`;
  - live PAPER `DYNAMIC_TP_MOVED` events несут exact
    `exit_decision_id / rule_id / action_kind / requested_mutation`.
- Reverse:
  - PAPER adapter и REAL observer/worker используют общий immutable
    `ReverseTransitionIntent`;
  - current R1 contract:
    `OPPOSITE_ENTRY_FORCED_FLIP -> MARKET close + MARKET open -> ONE_WAY /
    positionIdx=0 -> OPPOSITE_FLIP_TAKER`;
  - live opposite-entry flip во время Stage 7B soak не случился, поэтому
    рыночное occurrence не объявляется; parity доказана deterministic
    production-function evidence + adapter tests.
- Restart / causal continuity:
  - controlled restart PAPER Entry observer + Exit shadow сохранил три exact
    `paper_position_id`, direction и dynamic target state;
  - post-restart observer вернулся в `observer_ready=true`, history-ready
    state и продолжил causal market stream;
  - на следующей закрытой 5m свече ARB/DOT/INJ получили новые
    `DYNAMIC_TP_MOVED` с новыми ExitDecision IDs и тем же validated mutation
    contract;
  - unresolved `UNIVERSAL_ENTRY_OBSERVER_RUNTIME_ERROR` = 0.
- Tests:
  - exact current production parity gate: `113 PASS`;
  - full current repository suite: `1598 PASS / 65 SKIP`;
  - remaining 9 failures — тот же pre-existing Dashboard/U6 baseline, новых
    Stage 7 parity failures нет.
- Identity:
  - relevant Entry/Exit/reverse production modules byte-for-byte совпадали между
    source и loaded runtime на pre-publication checkpoint.

Current capability matrix:

| CAPABILITY | CURRENT OWNER/PATH | STATUS |
|---|---|---|
| Strategy/Entry trading meaning | StrategyCard + EntryPlan + UniversalEntryEngine | CONSERVED / VERIFIED |
| mode-neutral Entry execution semantics | `EntryExecutionIntent` before adapter selection | IMPLEMENTED / VERIFIED |
| real admission / slot / capital safety | REAL-only admission barrier | CONSERVED / VERIFIED CONTRACT |
| PAPER execution | PAPER adapter only when real execution permission OFF | IMPLEMENTED / VERIFIED |
| REAL execution | REAL adapter only when permission ON + admission/gates PASS | IMPLEMENTED / VERIFIED CONTRACT |
| Exit decision | one ExitPlan + UniversalExitEngine semantics for PAPER/REAL | IMPLEMENTED / RUNTIME VERIFIED |
| Reverse decision | common `ReverseTransitionIntent`, separate execution adapters | IMPLEMENTED / VERIFIED |
| Exchange mutation | private runtime / REAL consumers only | CONSERVED; not exercised by Stage 7B |

Current parity status at this checkpoint:

```text
CANON                         = YES
OWNER_DECISION                = YES
IMPLEMENTED                   = YES
DEPLOYED                      = YES
RUNTIME_LIVENESS_VERIFIED     = YES
RUNTIME_BEHAVIOR_VERIFIED     = YES
PAPER_REAL_DECISION_PARITY    = PASS

mainnet gate                  = 0
real execution permissions    = 0
real Entry/Exit/reverse/private services = intentionally inactive
PAPER observer                = active
PAPER Exit shadow             = active
```

`PAPER_REAL_DECISION_PARITY=PASS` закрывает только decision/policy parity gate.
Он **не** означает автоматический LIVE/MICRO_LIVE re-arm. Перед real arm
обязателен новый fresh check полного `TRADING_CONTOUR §4.7` checklist,
включая Exchange/account/mode/slot/capital/protection/reconciliation gates и
explicit owner approval. Любой `UNKNOWN/STALE/FAIL` остаётся fail-closed.

## 26.3 Stage 7D post-arm consumer stabilization — CHECKED HERE 2026-10-07

Этот раздел supersedes §26.2 **только для current R1 MICRO_LIVE runtime status**.
§26.2 сохраняется как historical parity/pre-rearm checkpoint.

После owner-approved Stage 7C re-arm был обнаружен production finding: post-arm
Universal Entry consumer повторно вызывал `evaluate_live_arm()` для каждого
REAL `EntryExecutionRequest`. Pre-arm TTL evidence имел
`valid_until = arm time + 90s`, а exact release-bound LIVE-arm session
продолжала оставаться ACTIVE. После TTL три `APTUSDT SHORT` REAL attempts на
release `e7f86a815569d872107b56b5802434572377cbc3` создали три
`EntryExecutionRequest`, но consumer завершил их `REQUEST_CANCELLED` с
`LIVE_ARM_NOT_READY` до Exchange mutation. PAPER fallback, trade command,
fill, position, pending order и open lifecycle fault не возникли; admission
resources были fail-closed освобождены.

Root cause: observer уже исполнял current contract — short-lived durable
LIVE-arm evidence использовался как pre-arm authorization, а после arm REAL
selection требовал exact active release-bound `live_arm_session` и текущую
per-entry technical readiness. Entry consumer дополнительно переоценивал тот же
expiring pre-arm evidence, поэтому корректная ACTIVE session становилась
unusable через 90 секунд.

Stage 7D repair:

~~~text
commit = bf3e31fdbb9a3b930518ee62dfa612454284d851
scope  = operations/connectivity/universal_entry_consumer.py
       + tests/test_r1_post_arm_admission.py
~~~

Consumer после repair:
- exact `LiveArmContext` всё ещё обязан соответствовать loaded release;
- exact ACTIVE release-bound LIVE-arm session обязательна;
- `_admission_pre_dispatch_status()` выполняется **до** session check и
  продолжает fail-closed проверять reservation/slot lineage, request-bound
  position-mode state/freshness, `ONE_WAY / positionIdx=0`, newer incompatible
  mode, ownership, hot position, pending Entry command и pending Exchange order;
- expired pre-arm evidence после уже успешного arm больше не является post-arm
  request gate;
- отсутствие ACTIVE session остаётся blocking.

Test evidence:

~~~text
py_compile changed files                           = PASS
Ruff changed files                                 = PASS
scoped release suite                               = 107 passed / 12 skipped
full pytest                                        = 1605 passed / 67 skipped
known pre-existing Dashboard/U6 baseline failures = 9
NEW_TEST_FAILURES                                  = 0
mypy baseline diagnostics                          = 6
NEW_MYPY_DIAGNOSTICS                               = 0
~~~

Exact application deploy checkpoint before this documentation publication:

~~~text
REMOTE_HEAD         = bf3e31fdbb9a3b930518ee62dfa612454284d851
SOURCE_HEAD         = bf3e31fdbb9a3b930518ee62dfa612454284d851
INSTALLED_COMMIT    = bf3e31fdbb9a3b930518ee62dfa612454284d851
LOADED_COMMIT       = bf3e31fdbb9a3b930518ee62dfa612454284d851
RESEARCH_TOOLING    = bf3e31fdbb9a3b930518ee62dfa612454284d851
DASHBOARD_UI_COMMIT = ed39c77b8985bdabd5552d37ebf0b5e2964118c2
~~~

Canonical installer verified exact GitHub release/tree/payload, created a
quiesced PostgreSQL rollback backup, replayed migrations/schema validation and
proved source/live consumer SHA256 equality. Critical restarted services were
stable with `NRestarts=0`. Installer left `GATE=DISARMED`, execution
permissions=0 and active LIVE-arm sessions=0 before explicit re-arm.

Explicit owner-approved R1 re-arm on the same application release then passed:

~~~text
pre-arm readiness                      = PASS
R1 StrategyActivation                  = 5/5 enabled
mainnet gate                           = ON
REAL execution permissions             = 5/5
ACTIVE release-bound LIVE-arm sessions = 5/5
requested_amount                       = 10 USDT per Strategy
leverage                               = 1x
cohort                                 = APT / INJ / DOT / LTC / ARB
open lifecycle faults                  = 0
hot positions / hot orders             = 0 / 0
~~~

Post-TTL runtime behavior verification:
- re-arm occurred at `2026-10-07 08:39:15 UTC`;
- last TTL-bound pre-arm evidence expired at `08:40:45 UTC`;
- after expiry all 20 TTL-bound evidence rows were expired;
- loaded Stage 7D Entry consumer returned post-arm readiness `TRUE` for all
  5/5 exact R1 contexts using their ACTIVE release-bound sessions;
- observer independently returned `REAL_SELECTED=5 / REAL_READY=5 / MATCH=True`;
- private runtime remained connected, trade runtime `authenticated-locked`,
  current AccountStateGeneration continued producing COMPLETE flat-account
  generations.

Status boundary:

~~~text
STAGE7D_POST_ARM_SESSION_CONTRACT         = RUNTIME BEHAVIOR VERIFIED
R1_MICRO_LIVE                             = ARMED
RUNTIME_LIVENESS                          = VERIFIED
FIRST_POST_FIX_STRATEGY_ATTEMPT           = NOT YET OCCURRED at this checkpoint
FIRST_POST_FIX_EXCHANGE_MUTATION          = NOT YET OCCURRED
FULL REAL ENTRY/FILL/PROTECTION/EXIT CYCLE = NOT YET RUNTIME BEHAVIOR VERIFIED
~~~

Отсутствие post-fix StrategySignal/attempt на этом checkpoint не является
ошибкой и не заменяется искусственным replay старых отменённых attempts.
Следующий естественный R1 signal должен проверяться causal end-to-end:
`StrategySignal -> attempt -> EntryExecutionRequest -> dispatch -> trade_command
-> Exchange order/fill -> initial protection -> ExitDecision/close ->
final economics`.

После публикации именно этой documentation revision `REMOTE_HEAD/SOURCE_HEAD`
неизбежно изменятся на documentation commit, тогда как application
`INSTALLED_COMMIT/LOADED_COMMIT` останутся `bf3e31f...` до следующего
application deploy. Это ожидаемая INDEX §17.5 time semantics и не должно
маскироваться под новый loaded release.

# 27. R1 Entry-time protection clarification / repair — OWNER DECISION 2026-10-07

OWNER DECISION:
- preserve catastrophic initial SL `-10.0%`;
- restore mandatory Entry-time TP as exact price of the causal opposite current
  5m L5-3 inner boundary (`LONG -> resistance_bottom`,
  `SHORT -> support_top`);
- initial TP is not a fixed percentage;
- both protection levels must be submitted to Bybit with the opening order;
- subsequent dynamic TP replacement remains Universal Exit-owned;
- immutable `1.0-micro-live` cards are not edited in place; corrected
  immutable version = `1.1-micro-live`.

FINDING before repair:
- current `1.0-micro-live` cards carried `take_profit_enabled=false`;
- market watch nevertheless produced `r1_opposite_inner_target`;
- REAL execution bridge already supported a price reference, but the active R1
  card did not request it;
- private runtime assumed `take_profit_pct` during opening-order protection and
  raised `TypeError: '<=' not supported between instances of 'NoneType' and
  'int'` before `/v5/order/create`;
- five post-Stage-7D REAL attempts reached private runtime and terminated
  pre-order with this same error; no real fill/position resulted.

Safety action:
- R1 MICRO_LIVE was explicitly DISARMED before repair work;
- re-arm is not part of patch/deploy and requires a separate explicit owner
  approval after exact release/readiness evidence.

Implementation/deploy/runtime evidence is recorded only after the corresponding
Git/release/runtime steps complete.


# 28. R1 1.1 post-arm first REAL order + cancellation-audit repair — CHECKED HERE 2026-10-07

After the `c4c0a8ed8515699991215bcd91c7725941423273` Stage 7E deployment,
owner-approved fresh pre-arm evidence initially failed closed because the
independent Dashboard read-model bundle still carried the previous
`PAPER_REAL_DECISION_PARITY` attestation. The canonical Dashboard scope verifier
accepted only `_u6_prepare_r1_prearm_evidence` plus
`R1_PARITY_ATTESTED_MODULE_SHA256`; the Dashboard bundle was then switched to
the same exact `c4c0a8ed...` source while trading-service PIDs/restarts, gate and
execution permissions remained unchanged.

Fresh R1 `1.1-micro-live` pre-arm then returned `PREARM_READY` for all five
owner-approved Strategy versions and owner re-arm created exactly five active
release-bound LIVE-arm sessions. The first natural REAL attempt occurred on
`DOTUSDT LONG` and proved:

```text
StrategyAttempt -> ACCEPTED
-> physical slot claim + capital reservation
-> REAL EntryExecutionRequest
-> private trade command
-> Bybit /v5/order/create retCode=0
-> Exchange order acknowledgement
```

The opening command carried the corrected Exchange-side protection:
- `stop_loss_enabled=true`, `stop_loss_pct=10.0`;
- `take_profit_enabled=true`;
- exact price-based `take_profit_price`;
- `take_profit_reference_path=fact.r1_opposite_inner_target`.

No fill occurred. While the PostOnly order was resting, causal L5-3 Entry
geometry changed and runtime cancelled it under the actual
`R1_EXACT_ENTRY_LEVEL_CHANGED` `SIGNAL_VALIDITY` reason. Reconciliation proved
`Cancelled + zero fill`; capital reservation and physical slot claim were
released, no real position remained and no lifecycle fault opened.

FINDING:
historical lifecycle release evidence mislabeled every confirmed zero-fill
Entry cancellation as `LIMIT_TTL_CANCEL_CONFIRMED_ZERO_FILL`, even when the
actual Strategy lifetime mode was `SIGNAL_VALIDITY` and
`entry_limit_ttl_seconds=null`. Trading behavior was correct; only causal audit
classification was misleading.

OWNER-APPROVED stabilization repair:
- propagate the exact cancellation cause from private runtime into the
  reservation lifecycle resolver;
- use `ENTRY_CANCEL_CONFIRMED_ZERO_FILL:<actual cause>` for reservation state
  reason, slot release reason and `REQUEST_CANCELLED` event;
- historical rows are not rewritten;
- this changes audit truth only and does not change R1 Entry/Exit policy.

Safety state before this repair/deploy:

```text
mainnet gate             = OFF
R1 execution permissions = 0
ACTIVE LIVE-arm sessions = 0
real positions           = 0
active Exchange orders   = 0
```

A new deploy requires a separate exact Git/runtime identity. Re-arm after that
deploy is a separate owner action. Full `Entry -> fill -> protected position ->
dynamic Exit -> close -> economics after fees` remains NOT YET RUNTIME BEHAVIOR
VERIFIED.


# 29. R1 causal cancellation repair deployed — pre-publication CHECKED HERE 2026-10-07

The stabilization repair described in §28 was published and deployed as exact
application release:

```text
APPLICATION_RELEASE = cb364c2944a13dffc68067c0a3c13c5f58999efc
SOURCE_HEAD         = cb364c2944a13dffc68067c0a3c13c5f58999efc
INSTALLED_COMMIT    = cb364c2944a13dffc68067c0a3c13c5f58999efc
LOADED_COMMIT       = cb364c2944a13dffc68067c0a3c13c5f58999efc
TOOLING_COMMIT      = cb364c2944a13dffc68067c0a3c13c5f58999efc
```

Installer/package identity, exact release payload, runtime/schema preflights and
`DEPLOY_EXACT_VERIFIED_COMMIT` all passed. Loaded code now propagates the actual
Strategy cancellation cause into
`ENTRY_CANCEL_CONFIRMED_ZERO_FILL:<actual cause>`. Historical evidence is not
rewritten. The new value has implementation/test/deploy evidence; a natural
post-deploy zero-fill event carrying it has not yet occurred.

Post-deploy safety snapshot:

```text
mainnet gate             = OFF
R1 execution permissions = 0
ACTIVE LIVE-arm sessions = 0
real positions           = 0
active Exchange orders   = 0
open lifecycle faults    = 0
```

The earlier R1 `1.1-micro-live` evidence remains valid: the first natural REAL
order reached Bybit with initial SL `-10%` and price-based opposite-inner TP,
then was cancelled under `R1_EXACT_ENTRY_LEVEL_CHANGED` before fill.

Current status:
```text
R1 1.1 implementation                  = IMPLEMENTED
causal zero-fill audit repair           = DEPLOYED
runtime liveness after repair            = VERIFIED
new audit reason natural runtime event   = NOT YET OBSERVED
full REAL fill/protection/Exit cycle      = NOT YET RUNTIME BEHAVIOR VERIFIED
LIVE                                     = DISARMED
```

This is explicitly a pre-publication checkpoint. Publishing this documentation
revision necessarily advances GitHub/source identity beyond `cb364c...`.
Before any subsequent real-arm, the final documentation commit must itself be
synchronized/deployed so REMOTE/SOURCE/INSTALLED/LOADED identity is exact; that
final equality is verified externally rather than self-referenced by an SHA in
this document.


# 30. Bybit time-calibration recurrence + operator alarm — CHECKED HERE 2026-10-07

Incident evidence before repair:

```text
host NTP                  = enabled / synchronized
mainnet gate              = OFF
gate reason               = restart: owner re-arm required
real positions            = 0
active Exchange orders    = 0
open CRITICAL fault       = ENTRY_EXECUTION_AMBIGUOUS
private runtime restart   = 1
```

The triggering Entry attempt was blocked before any Exchange mutation because
a single fresh midpoint observation reported approximately `502.5 ms` host
vs Bybit offset while the old mutation limit was `500 ms`. The old
`UnsafeBybitClock` class inherited `ExchangeMutationBarrier`, therefore a
pre-send clock refusal was incorrectly classified as ambiguous, disarmed Entry
and terminated the private runtime.

A separate earlier Bybit mutation was rejected with explicit `retCode=10002`
because the signed request timestamp drifted outside the Exchange receive
window. This exposed the class-wide defect: the old V32 implementation checked
Bybit offset before POST but then still signed the POST with uncorrected host
wall-clock time.

OWNER DECISION / canonical repair:
- authenticated mutation timestamp derives from fresh Bybit Time Calibration;
- local wall-clock offset is diagnostic, not the signed mutation authority;
- current 500 ms safety intent is preserved as midpoint uncertainty: accepted
  time-probe RTT must be <= 1000 ms;
- up to three read-only time probes may be used to obtain a sufficiently sharp
  calibration before any POST;
- POST itself is never automatically retried;
- timestamp-rejected signed GET may perform its existing safe retry using fresh
  calibration;
- private WebSocket authentication also uses Bybit-calibrated time;
- a failed pre-mutation calibration follows
  `PRE_MUTATION_SAFETY_BLOCK`, disarms Entry and does not create an ambiguous
  mutation or force process restart;
- only true post-send uncertainty uses `EXCHANGE_MUTATION_BARRIER`.

Operator UX repair in the same changeset:
- routine accepted/unfilled Entry orders remain in `Лог Bybit`;
- gate `OPEN -> OFF` and new open `CRITICAL` lifecycle fault queue one alarm
  sound if Dashboard audio is enabled;
- alerting works independently of which trading subpage is selected.

This changes transport safety and operator visibility only. Trading policy,
R1 Strategy version, Entry/Exit geometry, initial SL/TP, stake and leverage are
unchanged.

At authoring time LIVE remains DISARMED and the existing
`ENTRY_EXECUTION_AMBIGUOUS` fault remains open. Patch/deploy must not re-arm
LIVE as a side effect.

# 31. Bybit time-calibration deployment + safety-observer import repair — CHECKED HERE 2026-10-07

The canonical time-calibration changeset was published and deployed after exact
tests. Targeted clock/alarm/governance gate: `60/60 PASS`. Full pytest:
`1622 PASS / 65 SKIP / 7 exact baseline FAIL / NEW_FAILURES=0`.

Deployment finding:
the first `7b2eebc...` runtime cutover exposed a packaging/import defect in
`cripta-safety-observer.service`. The service executes
`research/server/connectivity/safety_observer.py` directly and does not receive
the application `PYTHONPATH`; therefore the newly shared
`bybit_workbench.exchange.bybit.time_calibration` module was not importable.
The repair makes the observer derive its own exact release root from
`__file__` and prepend only that release's `src/` directory before importing
the shared calibration module. A regression test executes the observer script
without `PYTHONPATH`, matching systemd import semantics.

Post-repair verified state before any new real-arm:

```text
GitHub/source/runtime/tooling/state/dashboard = exact release composition
mainnet gate                                = OFF
R1 execution permissions                    = 0
ACTIVE LIVE-arm sessions                    = 0
real positions                              = 0
active Exchange orders                      = 0
open lifecycle faults                       = 0
private runtime                             = connected / authenticated-locked
universal observer                          = RUNNING / observer_ready=true
```

The old clock incident's `ENTRY_EXECUTION_AMBIGUOUS` was reclassified only
after exact evidence proved that no Exchange mutation had been sent:
the command had no Exchange result/order id, no execution/order-history record,
and Exchange was flat. Its CapitalReservation and physical slot claim were
transitioned from `RECONCILIATION_REQUIRED` to `RELEASED` with reason
`PRE_MUTATION_CLOCK_BLOCK_RECLASSIFIED_NO_EXCHANGE_MUTATION:<release>`;
Lifecycle Supervisor then resolved the CRITICAL fault.

Five read-only post-deploy Bybit Time Calibration samples succeeded with
acceptable probe RTT and produced Exchange-calibrated timestamps even while the
diagnostic host-vs-Bybit offset varied materially. No new clock/timestamp error
was observed in private-runtime journal during this checkpoint.

Dashboard operational alert contract is loaded in the same exact release:
- one alarm on mainnet gate transition `OPEN -> OFF`;
- one alarm for each newly observed open CRITICAL lifecycle fault;
- routine accepted/unfilled Entry orders remain only in `Лог Bybit`;
- browser audio must already be enabled/unlocked by the operator.

LIVE remains deliberately DISARMED. Re-arm requires a fresh exact-release
readiness cycle and separate owner approval. Full
`Entry -> fill -> Exchange protection -> dynamic Exit -> close -> economics
after fees` behavior is still NOT YET VERIFIED.

# 32. R1 terminal Entry cancellation lifecycle repair — CHECKED HERE 2026-10-08

Pre-publication production finding on exact loaded release
`c5f3fc99fc894c5eddb40a53f87e8ea3ac6e999a`: after owner-approved R1 re-arm,
an `ARBUSDT LONG` PostOnly Entry was acknowledged by Bybit and then reached
`orderStatus=Cancelled` with `rejectReason=EC_PostOnlyWillTakeLiquidity`,
`cumExecQty=0` and no execution/position. Exchange was therefore flat, but the
Universal Entry CapitalReservation remained `PENDING_EXCHANGE_REFLECTION` and
the physical slot claim remained `CLAIMED`.

The stale claim caused subsequent ARBUSDT attempts to receive the canonical
`EXCHANGE_POSITION_OWNERSHIP_CONFLICT` EntryDecision. A second implementation
defect then converted that normal fail-closed outcome into an observer runtime
error: `NotificationKind` still exposed
`EXCHANGE_POSITION_OWNERSHIP_CONFLICT`, while the current
`strategy_entry.notifications.kind` storage CHECK intentionally does not allow
that token. Repeated attempts therefore produced durable
`UNIVERSAL_ENTRY_OBSERVER_RUNTIME_ERROR / CheckViolation` faults.

Canonical classification was already correct and is unchanged:
`EXCHANGE_POSITION_OWNERSHIP_CONFLICT` is an EntryDecision outcome, not a
lifecycle fault or operational notification kind. Analyst counterfactual
capture remains allowed for that decision.

Implementation repair prepared in an isolated worktree:
- terminal private Bybit order events are persisted to
  `runtime.exchange_order_history` before removal from `runtime.hot_orders`;
- `Cancelled / Rejected / Deactivated` Universal Entry terminal events are fed
  through the existing reservation reconciliation helper;
- exact `Cancelled + cumExecQty=0 + no execution` releases both reservation and
  slot with `ENTRY_CANCEL_CONFIRMED_ZERO_FILL:<actual Exchange cause>`;
- partial/uncertain terminal outcomes remain fail-closed in reconciliation;
- `EXCHANGE_POSITION_OWNERSHIP_CONFLICT` is removed from `NotificationKind` and
  is no longer written to `strategy_entry.notifications`;
- Analyst counterfactual for ownership conflict is built directly from the
  canonical EntryDecision and exact Strategy/plan lineage;
- PAPER/REAL parity attestation is re-bound only after the updated deterministic
  Entry/Exit/reverse contour passed.

Pre-publication test evidence:
```text
targeted ownership/counterfactual/lifecycle/schema = 92 PASS
R1 Entry/Exit/reverse parity contour               = 161 PASS
post-attestation targeted gate                     = 50 PASS
disposable PostgreSQL exact zero-fill/partial gate = 3 PASS
full pytest                                        = 1623 PASS / 67 SKIP
pre-existing Dashboard/U6 baseline failures        = 7
NEW_TEST_FAILURES                                   = 0
Ruff NEW_DIAGNOSTICS                               = 0
mypy baseline diagnostics                          = patch diagnostics
```

Safety state during authoring:
```text
mainnet gate              = OFF
R1 execution permissions  = 0
ACTIVE LIVE-arm sessions  = 0
real positions            = 0
active Exchange orders    = 0
stale ARBUSDT slot        = still present pending post-deploy cleanup
observer CheckViolation faults = still open pending post-deploy cleanup
```

`DEPLOYED` and post-repair `RUNTIME BEHAVIOR VERIFIED` are NOT claimed by this
pre-publication checkpoint. The approved completion path is exact GitHub
publication -> verified deploy while DISARMED -> deterministic stale-slot/fault
cleanup using Exchange-flat evidence -> fresh readiness -> explicit owner-
approved re-arm.


# 33. R1 pending Entry ATR parity / causal cancel-intent repair — CHECKED HERE 2026-10-08

FINDING on exact production release `5448939da34d1219abd938043b2601e8296bc560`:
- natural INJUSDT SHORT signal at `2026-10-08 07:22:58.945 UTC` was ACCEPTED, dispatched and acknowledged by Bybit (retCode=0);
- zero-fill Entry was cancelled at `07:23:16 UTC` without a 5m closed-candle structural transition;
- observer's rolling R1 history had 207 closed 5m bars and ATR200
  `0.03140903399481686819609375`; private REST validity used up to 239 closed
  bars from a 240-kline response and got another ATR200 seed;
- both computations preserved `range_low=7.227` and `range_high=7.45`,
  but exact inner Entry differed and caused false `R1_EXACT_ENTRY_LEVEL_CHANGED`;
- the terminal WebSocket event resolved the reservation/slot as
  `ENTRY_CANCEL_CONFIRMED_ZERO_FILL:BYBIT:EC_PerCancelRequest`, losing
  the originating Strategy cause because of the async cancel/reconcile race.

Prepared in isolated GitHub branch
`fix/r1-entry-atr-cancel-20261008` (not current `main`):

1. Entry command now carries the exact observer-derived closed-candle
   `history_limit` from the immutable R1 watch policy (207 for current R1);
   private validity computes Wilder ATR on that same trailing history window,
   and fails closed if required history is absent.
2. `runtime.entry_cancel_intents` records exact Strategy cancel intent and
   commits it before the Bybit cancel request. Terminal private WS resolution
   uses that durable reason if present, otherwise the actual `BYBIT:*` cause.
3. New idempotent `20261008_r1_entry_cancel_intents.sql` migration is
   registered in the canonical exact-release installer.
4. R1 Entry/Exit/initial protection/offset/SL/TP/ping-pong Strategy policy
   and immutable StrategyCards are unchanged.

Isolated test evidence:
- causal ATR REST/observer regression and fail-closed tests PASS;
- direct cancel-intent-before-Exchange mutation test PASS;
- targeted R1/bridge/private-runtime suite: `51 PASS`;
- full suite: `1629 PASS / 68 SKIP / 7 existing Dashboard/U6 baseline FAIL`;
- Ruff `src tests`: `25` diagnostics, equal to current `main`;
- patched legacy operations/tests Ruff diagnostics: `94`, equal to `main`;
- mypy 1.19.1: `46` diagnostics, equal to `main` in isolated reduced dependency environment;
- standalone disposable PostgreSQL migration parse/create/grant PASS;
  disposable test DB cleaned afterward;
- exact production deployment, full PostgreSQL lifecycle behavior,
  post-deploy loaded runtime and natural new order: NOT CHECKED HERE.

Safety/deployment status at this checkpoint:

```text
BRANCH_PATCH_IMPLEMENTED      = YES
PATCH_TESTED_IN_ISOLATION     = YES (with baseline caveats)
REMOTE_MAIN_UPDATED           = NO
INSTALLED_COMMIT_UPDATED      = NO
LOADED_COMMIT_UPDATED         = NO
RUNTIME_BEHAVIOR_VERIFIED     = NO
MAINNET_GATE                  = ON [read-only check]
EXCHANGE_HOT_POSITIONS        = 0  [read-only check]
EXCHANGE_HOT_ORDERS           = 0  [read-only check]
OPEN_LIFECYCLE_FAULTS         = 0  [read-only check]
DEPLOY                         = BLOCKED while armed
RE_ARM                         = FORBIDDEN without separate owner approval
```

The owner requested stabilization; no new trading Strategy version is
authorized, and no code is promoted to `main` or deployed while the live
gate remains armed. Complete release only under the canonical disarm ->
exact commit/test/package/backup/deploy/runtime evidence chain, with no
automatic real re-arm.


## 33.1 R1 Observer timestamp / Entry structural-lifetime repair (2026-10-08)

OWNER DECISION: восстановить исходный структурный критерий valid resting R1 Entry;
ATR200 отвечает за ширину зоны, но не является отдельным условием отмены.
В отдельной ветке `fix/r1-observer-capture-structural-entry-20261008`
исправлено время counterfactual capture и сравнение frozen L5-3 structural extrema.
Первичные регрессионные tests: 28 PASS в изолированном checkout;
production runtime по этому changeset **NOT DEPLOYED**.
При проверке серверного preflight наблюдались биржевая позиция (1),
условные ордера (2), queued commands (3), execution permissions ON (5),
mainnet gate OFF. Это blocker штатного installer; все pending operational
объекты должны быть сверены независимо от заявления о ручном управлении.


## 33.2 Prepared release-rail independence (2026-10-08)

Isolated PR #50 branch prepares an installer that does not require flat Bybit,
zero pending commands, disabled Strategy execution permissions, or disarmed
mainnet gate. Installer does not close active live-arm sessions and observes
post-start private runtime reconciliation (Exchange -> DB). Full production
installation remains **NOT DEPLOYED** pending exact release verification.

## 33.3 Release-bound LIVE-arm mismatch and missing operator banner — OWNER DECISION 2026-10-09

CHECKED HERE (pre-implementation forensic): production checkpoint showed loaded
application release `78ac93a1fa67c5ab6842cd6552ae1547c5ba2aea` but five
ACTIVE LIVE-arm sessions bound to
`1c78c722f38c78d27b16822480daa48839853e39`, while mainnet gate
was OPEN. R1 Entry decisions repeatedly returned
`REAL_EXECUTION_SELECTED_BUT_NOT_ARM_READY`. Systemd services were active,
but this was not real Entry readiness. The existing Dashboard alarm was wired
to gate OPEN->OFF and newly opened CRITICAL lifecycle faults, not to
release-bound consumer admission mismatch; therefore neither visual persistent
release CRITICAL nor an audible gate-transition alarm was generated.

Owner-approved repair semantics: see DEVELOPMENT_RELEASE §46. Inhibit new REAL
Entry during application release switch, without denying deployment for any
positions/orders/queued commands; preserve Exit and Bybit-to-DB reconciliation.
After release change, reject stale-session Entry until fresh owner-approved
exact-release arm. Add durable independent admission-health CRITICAL and
persistent red portal banner, not sound-only and not dependent on new signals.

This is a dated decision/evidence checkpoint, **not** proof of implementation,
Git publication to main, deployment or successful runtime behavior.

# 34. Per-symbol self-normalized CoinMarketContext — OWNER DECISION 2026-10-15 / CHECKED HERE 2026-10-16

OWNER DECISION:
- состояние монеты оценивается относительно причинной истории **этой же монеты**;
- absolute USD liquidation/price thresholds не являются универсальным
  cross-symbol критерием;
- MAYAK сохраняет objective physical facts, Dispatcher публикует структурированный
  per-symbol context, а торговая интерпретация остаётся только в exact Strategy
  Context Policy;
- vector dimensions имеют приоритет; scalar `CoinMarketRating` до отдельного
  research/formula approval отсутствует;
- первая цель — observation/replay/research. Эта ревизия не меняет R1 Entry/Exit,
  H9, capital/leverage, protection, LIVE-arm или Exchange mutation.

Pre-publication baseline, CHECKED HERE 2026-10-16:

~~~text
GitHub main / SOURCE_HEAD    = 0125f7119569e59331c85ec01644f55337239858
source checkout              = clean main, same SHA
INSTALLED_COMMIT             = 4a9795be8fa67e18e79cedd81190e7db422e43ac
runtime/current target       = /srv/cripta/runtime/releases/4a9795be8fa67e18e79cedd81190e7db422e43ac
LOADED_COMMIT                = NOT CHECKED HERE
DASHBOARD_UI_COMMIT          = 0125f7119569e59331c85ec01644f55337239858
integration worktree branch  = feature/per-symbol-coin-market-context-integration-20261016
production deploy            = NOT PERFORMED
~~~

The integration branch is based directly on current `0125f711...` main, so all
current Dashboard changes are inherited unchanged. `operations/dashboard/**`
has zero diff in this changeset.

Implementation findings/evidence:
- `LiveMayakEngine` already emitted per-symbol price, flow, OI/funding/mark/index,
  order-book and exact-liquidation facts where source was available;
- existing per-symbol liquidation context already had a narrow current
  60-minute nonzero self-baseline for total liquidation intensity
  (`p50/p90/p99` + normalization to p50), but it was not a general versioned
  multi-dimension `CoinSelfBaselineEvidence` contract;
- this changeset adds scale-aware per-symbol `stress_inputs` while preserving
  raw facts: liquidation/OI ratios, liquidation/derivatives-turnover ratios,
  directional price response, OI clearance and side-specific liquidation
  speed/acceleration;
- exact Bybit `allLiquidation.S` semantics were rechecked against the official
  provider contract: current `Buy -> LONG_LIQUIDATED`,
  `Sell -> SHORT_LIQUIDATED`; collector passes the raw provider side into MAYAK;
- MAYAK coin context schema advances to `coin-market-context-v2`,
  engine/feature versions to `mayak-v2.3` / `objective-coin-context-v3`;
- Dispatcher preserves the new objective vector and advances only its per-coin
  context version to `dispatcher-coin-context-v2.2`; scalar
  `CoinMarketRating` remains `NOT_IMPLEMENTED`;
- current implementation intentionally leaves `self_baseline` as
  `RESEARCH_NOT_APPROVED` and multi-venue confirmation as `NO_DATA` until
  exact research/source support exists;
- prior remote feature commit `cd1427ed1877e9bf014f3f0d35bf48f5659a2b31`
  is **SUPERSEDED / NOT A RELEASE BASELINE** because its published
  `live.py` was truncated after pre-publication tests. The current integration
  was reconstructed from exact `0125f711...` main and revalidated.

Capability-conservation matrix:

| CAPABILITY | BEFORE OWNER/STATUS | AFTER OWNER/STATUS | MIGRATION |
| --- | --- | --- | --- |
| objective market observation | MAYAK / IMPLEMENTED | MAYAK / CONSERVED + enriched | additive |
| per-symbol structured context | Dispatcher / IMPLEMENTED | Dispatcher / CONSERVED + enriched | schema/versioned |
| Strategy-specific interpretation | Strategy Context Policy / CANON | unchanged | none |
| Entry/Exit mutation rights | Strategy/Engines/Execution | unchanged | none |
| scalar CoinMarketRating | no approved formula | still NOT APPROVED | research required |

Changeset status before GitHub publication:

~~~text
CURRENT MAIN BASELINE               = PASS / 0125f711...
DASHBOARD DELTA IN CHANGESET        = NONE
CANON UPDATE                        = PREPARED IN CHANGESET
MAYAK OBJECTIVE ENRICHMENT          = IMPLEMENTED IN CHANGESET
DISPATCHER CONTEXT ENRICHMENT       = IMPLEMENTED IN CHANGESET
OBSERVATION REPLAY PARITY           = TARGETED TEST PASS
TARGETED MAYAK/DISPATCHER TESTS     = 44 passed
TARGETED + GOVERNANCE FINAL GATE    = 73 passed
RUFF CHANGED CODE                   = PASS
MYPY CHANGED SOURCE                 = PASS / 0 issues
FULL ISOLATED TEST SUITE            = 1794 passed / 70 skipped / 0 failed
SELF-BASELINE RESEARCH              = NOT YET RUN
COINMARKETRATING FORMULA            = NOT APPROVED
STRATEGY CONTEXT POLICY TRADING USE = NOT AUTHORIZED
DEPLOY / RUNTIME CHANGE             = NONE
~~~

Publication of this changeset may advance GitHub/source identity. Per INDEX
§17.5 the final commit SHA is verified externally and is not self-referenced
inside this document. No deploy or LIVE/re-arm follows from source publication.

# 37. Multi-account / multi-venue identity gap — OWNER DECISION / CHECKED HERE 2026-10-16

Pre-publication source authority checked against GitHub main:
f3a84de0682c2902463b230e057ea4e02fab3877.

Owner-approved target model is now documented by ARCH §49, TRADING_CONTOUR §7,
OBSERVATION_ANALYTICS §7 and GLOSSARY §33.

## 37.1 Current production/source findings — READ-ONLY forensic 2026-10-16

Current implementation remains single-account oriented and is **not**
multi-account ready.

Verified PostgreSQL/source findings:

- runtime AccountStateGeneration currently uses account_ref BYBIT:UNIFIED;
- runtime.position_mode_states likewise scopes current mode rows to
  exchange=BYBIT, account_ref=BYBIT:UNIFIED;
- dispatcher_v2.trading_capacity_snapshots currently reports one
  source_account_ref runtime.wallet_latest:1;
- current position-key builder emits
  BYBIT:UNIFIED:LINEAR:USDT:<symbol>:<positionIdx>;
- universal Entry consumer explicitly rejects an account_ref different from the
  single CURRENT_ACCOUNT_REF;
- runtime.hot_positions primary identity is symbol + position_idx and contains
  no explicit account identity;
- runtime.hot_orders primary identity is order_id and current rows contain no
  explicit trading_account_id;
- runtime.executions primary identity is exec_id and current rows contain no
  explicit trading_account_id;
- runtime.position_ownership has account_ref for newer lifecycle rows, but
  historical rows may be NULL and must not be silently assigned to a future
  subaccount;
- no durable StrategyExecutionBinding object currently maps a
  StrategyActivation to an exact TradingAccount before admission.

These are FINDING / CURRENT LIMITATION, not permission to change schema.

## 37.2 Current market/account separation finding

MAYAK/Dispatcher public market context is already conceptually
strategy-agnostic and must not be multiplied by future subaccounts. Current
large market tables and research links have real FK/consumer dependencies, so
they cannot be purged before replacement analytics/replay consumers are proven.

Private/account tables form a separate admission/recovery chain including
AccountStateGeneration, position-mode evidence, capital reservations, physical
slot claims, position ownership, private orders/executions and protection.

## 37.3 Implementation status after this documentation cycle

~~~text
IDENTITY_MODEL_CANON              = YES
MULTI_ACCOUNT_IMPLEMENTED         = NO
MULTI_VENUE_EXECUTION_IMPLEMENTED = NO
STRATEGY_ACCOUNT_BINDING          = NOT IMPLEMENTED
DB_SCHEMA_MIGRATION               = NOT STARTED
DATA_RETENTION_CUTOVER            = NOT STARTED
DATA_DELETE                       = NO
LIVE_BEHAVIOR_CHANGED             = NO
~~~

Implementation must follow DEVELOPMENT_RELEASE §48. No legacy identity is
rewritten by this documentation revision.

## 37.4 Historical R1 deployed / R2-R4 source-prepared checkpoint — CHECKED HERE 2026-10-16

Pre-publication source/runtime snapshot:

~~~text
REMOTE_HEAD                     = c4a4f1bbf2ff4bef3ab1ed93edf0b8d1ce05d677
SOURCE_HEAD                     = c4a4f1bbf2ff4bef3ab1ed93edf0b8d1ce05d677
INSTALLED_COMMIT                = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
LOADED_COMMIT                   = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
OPERATIONAL_DELTA_COMMIT(S)     = NONE
~~~

`LOADED_COMMIT` is evidenced by active service process paths under
`/srv/cripta/runtime/current` resolving to release `88216254...`, together with
successful post-restart reconciliation and runtime schema validation.

R1 exact status:

~~~text
IDENTITY_REGISTRY_SCHEMA        = DEPLOYED
RUNTIME_SCHEMA_CONTRACT         = PASS / runtime-schema-2026-10-16-identity-r1
identity.venues                 = PRESENT / EMPTY
identity.market_sources         = PRESENT / EMPTY
identity.instruments            = PRESENT / EMPTY
identity.trading_accounts       = PRESENT / EMPTY
identity.account_connectors     = PRESENT / EMPTY
R1 BRIDGE COLUMNS               = PRESENT / ALL NULL
HISTORICAL BACKFILL             = NONE
DATA DELETE                     = NONE
~~~

The R1 release was installed through the exact verified release installer with
a major-structure CONTROL_CHECKPOINT. The rollback backup is recorded by
`/var/lib/cripta/release/LAST_BACKUP`. Runtime services recovered and the latest
Exchange-to-DB reconciliation was successful.

Release-bound trading safety after deployment:

~~~text
MAINNET_GATE                    = 0
GATE_REASON                     = RELEASE_BOUND_LIVE_ARM_NOT_READY
OWNER RE-ARM                    = NOT PERFORMED
~~~

Two stale old-release sessions (`DOTUSDT`, `LTCUSDT`) were automatically retired
with reason `EXACT_SCOPE_FLAT_AFTER_RELEASE_CHANGE`. Three old-release sessions
for currently non-flat scopes (`APTUSDT`, `ARBUSDT`, `INJUSDT`) remained ACTIVE
for lifecycle/Exit continuity while the global mainnet gate stayed closed.
This is fail-closed release behavior, not a new LIVE approval.

Source-only follow-up status:

~~~text
R2 CURRENT IDENTITY SEEDS       = IMPLEMENTED IN SOURCE / NOT DEPLOYED
R3 PROVEN NEW TELEMETRY IDS     = IMPLEMENTED IN SOURCE / NOT DEPLOYED
R4 LEGACY_UNKNOWN BOUNDARY      = IMPLEMENTED IN SOURCE / NOT DEPLOYED
R5 ACCOUNT-SCOPED CURRENT STATE = NOT IMPLEMENTED
R6 STRATEGY EXECUTION BINDING   = NOT IMPLEMENTED
R7 MARKET/INSTRUMENT CUTOVER    = NOT IMPLEMENTED
R8 COMPACT ANALYTICS CUTOVER    = NOT IMPLEMENTED
RETENTION / DELETE              = NOT STARTED
~~~

R2 intentionally registers no InstrumentIdentity yet. Current MAYAK coin context
combines spot and linear evidence under one symbol, while private position truth
belongs to a concrete LINEAR product. Product/instrument semantics must be
resolved in R7 rather than collapsed into one incorrect identity.

R3/R4 source contract:
- exact current TradingAccount/AccountConnector IDs are injected by systemd;
- private runtime validates the pair against the registry before normal startup;
- new AccountStateGeneration and position-mode rows are written as `PROVEN`;
- Dispatcher capacity rows carry the same exact account/connector IDs;
- old rows become explicit `LEGACY_UNKNOWN` through additive metadata-default
  semantics; no historical UPDATE/backfill is performed.

Current source gate after R3/R4 preparation:

~~~text
IDENTITY CONTRACT ASSERTS       = 13 PASS
GOVERNANCE ASSERTS              = 24 PASS
TRADING ARCH ASSERTS            = 5 PASS
PYTHON COMPILE                  = PASS (private_runtime/dispatcher/runtime_schema)
INSTALLER BASH SYNTAX           = PASS
FULL PYTEST FOR R3/R4           = NOT RUN / pytest unavailable in server runtime toolchain
~~~

The current account model remains single-account in production until the
account-scoped wallet/hot-state/execution keys and StrategyExecutionBinding are
implemented and verified. Presence of identity registry tables alone is not
multi-account readiness.

## 37.5 Current identity/account migration source checkpoint — CHECKED HERE 2026-10-16

This section supersedes §37.4 only for **current source implementation status**.
§37.4 remains historical evidence of the earlier R1 deploy checkpoint.

Pre-publication identity verified immediately before this documentation update:

~~~text
REMOTE_HEAD                     = 9b089c4530c700c95ce5061739ef26c6f61e112a
SOURCE_HEAD                     = 9b089c4530c700c95ce5061739ef26c6f61e112a
SOURCE_WORKTREE                 = CLEAN
INSTALLED_COMMIT                = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
LOADED_COMMIT                   = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
OPERATIONAL_DELTA_COMMIT(S)     = NONE CHECKED FOR THIS SOURCE-ONLY CYCLE
~~~

The source mirror and GitHub `main` were equal at this checkpoint. Production
application runtime remains on the earlier R1 release `88216254...`; the
following R2-R6 work is **not deployed** and is not runtime-verified.

Current implementation status:

~~~text
R1 IDENTITY REGISTRY            = DEPLOYED / RUNTIME VERIFIED

R2 CURRENT IDENTITY SEEDS       = IMPLEMENTED IN SOURCE / NOT DEPLOYED
R3 PROVEN NEW TELEMETRY IDS     = IMPLEMENTED IN SOURCE / NOT DEPLOYED
R4 LEGACY_UNKNOWN BOUNDARY      = IMPLEMENTED IN SOURCE / NOT DEPLOYED

R5 ACCOUNT-SCOPED CURRENT STATE = PARTIALLY IMPLEMENTED IN SOURCE
  REAL ENTRY SLOT KEY           = DONE IN SOURCE
  CRITICAL PRIVATE READERS      = DONE IN SOURCE
  RESTART/READINESS SCOPE       = DONE IN SOURCE
  HOT PRIVATE PROJECTIONS       = DONE IN SOURCE
  OWNERSHIP/ORPHAN/WORKER SCOPE = NOT YET IMPLEMENTED

R6 STRATEGY EXECUTION BINDING   = IMPLEMENTED IN SOURCE THROUGH R6b2
  R6a BINDING GATE              = DONE IN SOURCE
  R6b1 ATOMIC ENTRY LINEAGE     = DONE IN SOURCE
  R6b2 COMMAND/POSITION LINEAGE = DONE IN SOURCE
  DEPLOYED                      = NO
  RUNTIME VERIFIED              = NO

R7 MARKET/INSTRUMENT CUTOVER    = NOT IMPLEMENTED
R8 COMPACT ANALYTICS CUTOVER    = NOT IMPLEMENTED
RETENTION / DELETE              = NOT STARTED
PHYSICAL RECLAIM                = NOT STARTED
MULTI_ACCOUNT LIVE READY        = NO
~~~

Source evidence already published before this checkpoint includes:

~~~text
0dd822d6  capture exact account identity in private current state
5ef88d8f  bind durable exchange evidence to account identity
b85298b5  require Strategy execution binding before real admission
7ceb0123  carry Strategy binding through atomic Entry admission
ccb1fe67  carry Strategy binding into command and position lineage
9844fbf9  scope real Entry slots to TradingAccount
5f12d4c8  scope critical private readers to TradingAccount
916ec24e  scope private restart evidence to TradingAccount
9b089c45  scope private projections to TradingAccount
~~~

R5 transition rule at this checkpoint:

- new `PROVEN` private/account state is scoped by exact `TradingAccount`;
- old `LEGACY_UNKNOWN` command/execution/ownership evidence is retained only
  as an explicit transition path where required to recover or accompany
  already-existing legacy trade cycles;
- `LEGACY_UNKNOWN` is not multi-account proof and must not be treated as a
  permanent shared-account fallback;
- before legacy fallback retirement, R10/parity must prove that no active
  lifecycle/recovery dependency still requires it;
- historical rows are not rewritten merely to make them appear `PROVEN`.

No PostgreSQL migration after the deployed R1 release, data backfill, retention
cutover, DELETE, physical reclaim, service restart, Exchange mutation or
LIVE re-arm is performed by this documentation update.

Documentation maintenance gate for this revision:

~~~text
ACTIVE DOCUMENT SET             = UNCHANGED
DOCUMENT PATHS                  = UNCHANGED
BASE PRE-READ                   = UNCHANGED
ROUTING                         = UNCHANGED
PROJECT SOURCE FILE COUNT       = 11 / UNCHANGED
README / AGENTS                 = NO TOPOLOGY CHANGE / NO UPDATE REQUIRED
PROJECT INSTRUCTIONS TEMPLATE   = NO BOOTSTRAP CHANGE / NO UPDATE REQUIRED
SECTION RENUMBER                = NONE
OPEN ARCHITECTURE DECISIONS     = NOT SILENTLY CLOSED
TRADING BEHAVIOR                = UNCHANGED
~~~

## 37.6 Current R5/R6 source progress checkpoint — CHECKED HERE 2026-10-16

This checkpoint supersedes §37.5 only for current source implementation status.
No production deploy, PostgreSQL mutation, cleanup, retention cutover or LIVE
re-arm is performed by this documentation update.

Verified identities immediately before this checkpoint:

~~~text
REMOTE_HEAD                     = 760070cc6e0454db3704531f221e6f482aa6418f
SOURCE_HEAD                     = 760070cc6e0454db3704531f221e6f482aa6418f
SOURCE_WORKTREE                 = CLEAN
INSTALLED_COMMIT                = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
LOADED_COMMIT                   = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
DB / FILESYSTEM MIGRATION       = NOT PERFORMED IN THIS SOURCE CYCLE
DEPLOY                          = NOT PERFORMED
~~~

Current source progress:

~~~text
R5 ACCOUNT-SCOPED CURRENT STATE = SOURCE IMPLEMENTED THROUGH KEY PREPARATION / NOT DEPLOYED

DONE IN SOURCE:
  REAL ENTRY SLOT SCOPE
  CRITICAL PRIVATE READERS
  PRIVATE RESTART / READINESS EVIDENCE
  HOT PRIVATE PROJECTIONS
  OWNERSHIP / ORPHAN / WORKER PRIVATE EVIDENCE
  ENTRY RECONCILIATION EVIDENCE
  LEGACY EXIT PRIVATE EVIDENCE
  LIFECYCLE SUPERVISOR PRIVATE FACT SCOPE
  PROTECTION SUPERVISOR PRIVATE EVIDENCE
  DASHBOARD CONTROL / PRE-ARM PRIVATE SCOPE
  DASHBOARD LIVE READ-MODEL PRIVATE SCOPE
  ACTIVE PRIVATE CONSUMER / WRITER PARITY AUDIT
  REPORT / ARCHIVE / REPLAY PRIVATE PROVENANCE
  PHYSICAL ACCOUNT-SCOPED PK / UNIQUE PREPARATION

DEFERRED / LATER GATES:
  INACTIVE LEGACY WRITER RETIREMENT PROOF = R10
  OLD PHYSICAL PK / UNIQUE RETIREMENT = NOT YET / AFTER R9 PARITY + R10 RETIREMENT
  WRITER ON CONFLICT COMPOSITE-KEY CUTOVER = NOT YET
  R9/R10 PARITY AND LEGACY PATH RETIREMENT GATES

R6 STRATEGY EXECUTION BINDING   = SOURCE IMPLEMENTED THROUGH R6d / NOT DEPLOYED
  R6a REAL BINDING GATE         = DONE IN SOURCE
  R6b1 ATOMIC ENTRY LINEAGE     = DONE IN SOURCE
  R6b2 COMMAND/POSITION LINEAGE = DONE IN SOURCE
  R6c UNIVERSAL EXIT LINEAGE    = DONE IN SOURCE
  R6d COMMAND ACCOUNT PROOF     = DONE IN SOURCE

R7 MARKET/INSTRUMENT CUTOVER    = SOURCE IMPLEMENTED THROUGH R7b / NOT DEPLOYED
  R7a EXACT CURRENT INSTRUMENT REGISTRY = DONE IN SOURCE
  R7a MAYAK/DISPATCHER IDENTITY LINEAGE = DONE IN SOURCE
  R7a POSITION-MODE INSTRUMENT LINEAGE  = DONE IN SOURCE
  R7b ACTIVE/SCHEDULED READER CUTOVER    = DONE IN SOURCE
  R7b PUBLIC ARCHIVE PROVENANCE          = DONE IN SOURCE
  HISTORICAL PUBLIC ID BACKFILL         = NOT PERFORMED
  INACTIVE LEGACY CORRELATOR RETIREMENT = DEFERRED TO R10
  DB NON-NULL / LEGACY FIELD RETIREMENT = NOT YET / AFTER R9-R10 GATES
R8 COMPACT ANALYTICS CUTOVER    = DEPLOYED / RUNTIME VERIFIED THROUGH R8c
  R8a EXACT INSTRUMENT-MINUTE TABLE = DEPLOYED
  R8a MAYAK COMPACT DUAL-WRITE      = DEPLOYED
  R8a ARCHIVE / SCHEMA CONTRACT     = DEPLOYED
  R8b FEATURE COVERAGE / PARITY     = RUNTIME VERIFIED
  R8b SCHEDULED REPORT COMPACT READ = RUNTIME VERIFIED
  R8c MISSING COMPACT PRIMITIVES    = DEPLOYED
  R8c ARCHIVE RESEARCH READER       = SOURCE TESTED / PROD PARITY VERIFIED
  R8c SIGNAL ANALYSIS COMPACT READ  = DEPLOYED
  KNOWN ANALYTICAL PATH COVERAGE    = 233 / 233
  COMPACT REPLACEMENT READY         = YES FOR KNOWN ANALYTICAL PATHS
  HOT CURRENT JSONB CONTEXTS        = RETAINED BY DESIGN
  OLD JSONB / COIN_MINUTES RETIREMENT = NOT AUTHORIZED / R10-R11 GATES
R9 DUAL-READ / PARITY / RESTART = PASS / DEPLOYED / RUNTIME VERIFIED
  R9a READ-ONLY MIGRATION VERIFIER   = DEPLOYED
  NEW WRITER PATH                    = PASS
  NEW READER PATH                    = PASS
  ACCOUNT SCOPE PARITY               = PASS
  MARKET SOURCE PARITY               = PASS
  COMPACT ANALYTICS PARITY           = PASS / 13,980 PATH CHECKS
  RESTART / RECOVERY                 = PASS
  REPORT / REPLAY / RESEARCH         = PASS
  BACKUP / ROLLBACK                  = PASS
  LEGACY REQUIRED READERS            = NOT YET / R10 GATE
  LIVE RE-ARM                        = NO
R10 CONSTRAINTS / LEGACY RETIRE = PARTIAL / R10a SOURCE IMPLEMENTED
  R10a NEW COIN_MINUTES WRITER       = RETIRED IN SOURCE / NOT DEPLOYED
  R10a REPORT LEGACY FALLBACK        = RETIRED IN SOURCE / NOT DEPLOYED
  R10a LEGACY_V1 ENTRY WRITER        = RETIRED IN SOURCE / NOT DEPLOYED
  R10a ACCOUNT-SCOPED CONFLICT KEYS  = CUT OVER IN SOURCE / NOT DEPLOYED
  OLD GLOBAL PRIMARY KEYS            = RETAINED
  LEGACY REQUIRED READERS            = >0 / R10b REQUIRED
R11 RETENTION / DELETE          = NOT STARTED
R12 PHYSICAL RECLAIM            = NOT STARTED
MULTI_ACCOUNT LIVE READY        = NO
~~~

Recent source commits represented by this checkpoint:

~~~text
34588f84  scope private ownership evidence to TradingAccount
e17a0a28  carry TradingAccount through Universal Exit lineage
b2f9b1a0  separate command account proof from Strategy binding
46848c8b  scope Entry reconciliation evidence to TradingAccount
558a8516  scope legacy Exit evidence to TradingAccount
3a99cb77  scope Lifecycle Supervisor facts to TradingAccount
4d54a226  scope protection evidence to TradingAccount
760070cc  scope Dashboard controls to TradingAccount
63679739  scope Dashboard live state to TradingAccount
bf065c95  scope active private consumers to TradingAccount
c34f4102  scope stale-arm retirement to TradingAccount
9e867593  scope report/replay private provenance
cb1423df  scope residual private report readers
99278812  finish active private reader account scope
bee199d7  prepare account-scoped physical keys
4ae7e138  add R7 market/instrument identity lineage
ae54cfec  cut active market readers to exact identity
8b7c6b93  add compact market analytics foundation
aab41e26  add compact analytics coverage parity
3a0a93b4  complete compact analytics primitives
f76743bf  add R9 migration verification gates
768620d6  recover R9b runtime services
c705ae43  restore R9b report runtime imports
f65ca9b6  begin R10 legacy path retirement
~~~

R9b is deployed and runtime verified. R10a is now implemented in source only:
the new duplicate coin-minute writer, scheduled-report fallback and inactive
LEGACY_V1 Entry writer are retired, and private writer conflict targets use the
already prepared account-scoped unique indexes. R10 is still incomplete because
residual LEGACY_UNKNOWN readers/fallbacks and archive/Dashboard historical
references remain. R10b must prove and reduce that inventory before old primary
keys or fallback paths can be retired. R9/R10a source publication does not
authorize R10 production mutation, R11 deletion or LIVE re-arm.

Documentation maintenance gate:

~~~text
ACTIVE DOCUMENT SET             = UNCHANGED
DOCUMENT PATHS                  = UNCHANGED
BASE PRE-READ                   = UNCHANGED
ROUTING                         = UNCHANGED
PROJECT SOURCE FILE COUNT       = 11 / UNCHANGED
README / AGENTS                 = NO TOPOLOGY CHANGE / NO UPDATE REQUIRED
PROJECT INSTRUCTIONS TEMPLATE   = NO BOOTSTRAP CHANGE / NO UPDATE REQUIRED
TRADING BEHAVIOR                = UNCHANGED
~~~

## 37.7 Residual R5 audit findings — CHECKED HERE 2026-10-16

Current source audit after `bf065c95...` confirms:

- production `private_runtime` is pinned by its systemd drop-in to
  `CRIPTA_ENTRY_COMMAND_SOURCE=UNIVERSAL_ENTRY`; the old `LEGACY_V1`
  writer code remains present but is not the active production Entry writer;
- future R10 must still prove and retire that inactive legacy writer before
  `LEGACY_UNKNOWN` fallback removal and multi-account readiness;
- Universal Entry consumer request selection and pre-dispatch expiry cleanup
  are now limited to exact `trading_account_id` with
  `identity_status='PROVEN'`;
- private-runtime and Dashboard execution-slippage evidence now read only
  exact current-account `runtime.private_events` with `PROVEN` identity;
- the residual audit still has separate stale-arm/control and
  report/archive/replay provenance work; therefore R5 is not complete.

Separate pre-existing implementation finding discovered by a broad SQL static
audit:

~~~text
FINDING:
operations/connectivity/universal_entry_consumer.py
entry_plans lookup contains four SQL placeholders with a two-value parameter tuple.
~~~

This mismatch predates the account-scope changes above and is not silently
repaired inside the R5 identity changeset. It requires a separate bounded
implementation fix/test.

No deploy, PostgreSQL migration, data rewrite/delete, Exchange mutation or LIVE
re-arm is performed by this documentation checkpoint.


## 37.8 Report/archive/replay provenance checkpoint — CHECKED HERE 2026-10-16

Pre-publication source/runtime identity checked for this documentation cycle:

~~~text
REMOTE_HEAD             = 9927881213d4a547de89378147a95446e5548f54
SOURCE_HEAD             = 9927881213d4a547de89378147a95446e5548f54
SOURCE_WORKTREE         = CLEAN
INSTALLED_COMMIT        = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
LOADED_COMMIT           = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
DB MIGRATION APPLY      = NO
DEPLOY                  = NO
DELETE                  = NO
LIVE RE-ARM             = NO
~~~

Current source evidence after `9e867593...`, `cb1423df...` and `99278812...`:

- report/archive/replay consumers preserve private account provenance instead
  of silently attributing historical rows to the current TradingAccount;
- derived `research_context.dispatcher_v2_event_links` receives additive
  `trading_account_id` / `identity_status` source schema only; existing rows
  remain `LEGACY_UNKNOWN`, with no invented account backfill;
- `archive_v2` exports the current identity-bearing private evidence and records
  provenance counts while rejecting inconsistent `PROVEN` /
  `LEGACY_UNKNOWN` rows;
- active M3 / Dispatcher correlation reads keep exact private identity scope;
- historical `live_v1_session_audit` is explicitly
  `LEGACY_UNKNOWN_ONLY`;
- exact-close read-only audit partitions/matches private execution evidence by
  `identity_status + trading_account_id` and therefore cannot join one proven
  account's fills into another account's position;
- Universal Entry observer capacity and Dispatcher status fallback read only
  exact `PROVEN` capacity for the configured TradingAccount;
- reverse-transition position lookup prefers the exact current
  `PROVEN` TradingAccount and preserves an explicit `LEGACY_UNKNOWN` fallback
  without assigning legacy history to that account.

Universal Exit shadow remains a decision-only position consumer, not a
single-account private-state adapter. Its current global position scan is not
reclassified as an account-scope defect solely because more than one
TradingAccount may exist: exact StrategyPosition / Exit lineage already carries
or resolves `trading_account_id` and `ExecutionLeg`; Exchange
mutation/reconciliation must remain exact-account scoped under
`TRADING_CONTOUR §7.4`.

Residual private references under `research/**` were re-scanned. The only
remaining legacy writer is
`research/server/connectivity/private_runtime.py`; it is historical/inactive
and remains deliberately deferred to R10 retirement proof. It is not treated as
current writer authority and is not modified by this R5 cycle.

Verification evidence for the implementation commits:

~~~text
PY_COMPILE                         = PASS
TARGETED R5 CONTRACTS              = PASS
LATEST TARGETED SET                = 67 / 67 PASS
FULL PYTEST                        = 1875 PASS / 70 SKIPPED / 12 FAIL
BASELINE SAME 12 FAILURES          = CONFIRMED
NEW TEST FAILURES                  = 0
DIFF CHECK                         = PASS
NEW DESTRUCTIVE SQL                = NONE
OLD PK / UNIQUE RETIREMENT         = NOT PERFORMED
~~~

The 12 full-suite failures are pre-existing source/baseline findings in
unrelated R6/pre-arm/source-assertion tests and are not converted to PASS by
this checkpoint.

Separate pre-existing finding remains open and unchanged:

~~~text
operations/connectivity/universal_entry_consumer.py
entry_plans lookup contains four SQL placeholders with a two-value parameter tuple.
~~~

That finding is not an identity-policy decision and is not silently repaired
inside this provenance changeset.

Status of this R5 sub-gate:

~~~text
REPORT / ARCHIVE / REPLAY PRIVATE PROVENANCE = DONE IN SOURCE
ACTIVE PRIVATE READER / WRITER SCOPE AUDIT    = DONE IN SOURCE
INACTIVE LEGACY WRITER RETIREMENT             = DEFERRED TO R10
PHYSICAL ACCOUNT-SCOPED KEY PREPARATION       = NEXT
DEPLOYED                                      = NO
RUNTIME BEHAVIOR VERIFIED FOR NEW SOURCE      = NO
~~~

No deploy, PostgreSQL mutation, data rewrite/delete, Exchange mutation or LIVE
re-arm is performed by this documentation checkpoint.


## 37.9 Physical account-scoped key preparation checkpoint — CHECKED HERE 2026-10-17

Recovery after delivery timeout confirmed that the implementation publication
completed before the interruption:

~~~text
REMOTE_HEAD             = bee199d7c3c38cdc9bbe0b9fccea7cdd5382cf74
SOURCE_HEAD             = bee199d7c3c38cdc9bbe0b9fccea7cdd5382cf74
SOURCE_WORKTREE         = CLEAN
INSTALLED_COMMIT        = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
LOADED_COMMIT           = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
DB MIGRATION APPLY      = NO
DEPLOY                  = NO
DELETE                  = NO
LIVE RE-ARM             = NO
~~~

Read-only production PostgreSQL inspection confirms that the installed database
still has the legacy physical keys and does not yet contain the R5 identity
columns on these five current private tables:

~~~text
runtime.wallet_latest          PRIMARY KEY (singleton)
runtime.hot_positions          PRIMARY KEY (symbol, position_idx)
runtime.hot_orders             PRIMARY KEY (order_id)
runtime.executions             PRIMARY KEY (exec_id)
runtime.exchange_order_history PRIMARY KEY (order_id)

trading_account_id / account_connector_id / identity_status on those tables:
NOT INSTALLED IN CURRENT PRODUCTION DB
~~~

Source commit `bee199d7...` prepares, but does not activate, the later
multi-account physical-key cutover:

- adds additive account-scoped UNIQUE indexes for
  `wallet_latest`, `hot_positions`, `hot_orders`, `executions` and
  `exchange_order_history`;
- uses PostgreSQL `NULLS NOT DISTINCT` so the unresolved
  `LEGACY_UNKNOWN` physical identity remains singular instead of being
  multiplied by nullable account scope;
- adds fail-closed identity-consistency checks for new rows:
  `PROVEN` requires both TradingAccount and AccountConnector, while
  `LEGACY_UNKNOWN` requires both to remain null;
- keeps every legacy PRIMARY KEY intact;
- deliberately keeps current writers on the legacy
  `ON CONFLICT(singleton|symbol,position_idx|order_id|exec_id)` targets;
- extends runtime schema validation so the prepared account-scoped indexes must
  exist with the exact unique/null semantics before the new schema contract can
  validate;
- adds the preparation migration to the installer after R5 identity columns are
  introduced and before later StrategyExecutionBinding migrations.

Therefore this checkpoint does **not** claim that production is multi-account
physical-write ready. The old keys remain the final collision blocker until
R9 parity/restart/recovery evidence and R10 legacy-path retirement allow the
writer conflict-target and physical-key cutover.

Verification evidence for `bee199d7...`:

~~~text
TARGETED CONTRACT TESTS           = 34 / 34 PASS
PY_COMPILE                        = PASS
RUFF                              = PASS
INSTALLER BASH SYNTAX             = PASS
DIFF CHECK                        = PASS
FULL PYTEST                       = 1881 PASS / 70 SKIPPED / 12 FAIL
BASELINE SAME 12 FAILURES         = CONFIRMED
NEW TEST FAILURES                 = 0
MYPY                              = 6 PRE-EXISTING ERRORS / 0 NEW
DESTRUCTIVE SQL                   = NONE
OLD PK / UNIQUE RETIREMENT        = NOT PERFORMED
WRITER COMPOSITE CONFLICT CUTOVER = NOT PERFORMED
~~~

The separate pre-existing `universal_entry_consumer.py` SQL placeholder finding
remains open and unchanged; it was not mixed into this R5 physical-key
preparation.

Status after this checkpoint:

~~~text
R5 ACTIVE PRIVATE ACCOUNT SCOPE           = DONE IN SOURCE
R5 REPORT / REPLAY PROVENANCE             = DONE IN SOURCE
R5 PHYSICAL KEY PREPARATION               = DONE IN SOURCE
R5 PRODUCTION DB APPLY                    = NO
R6 STRATEGY EXECUTION BINDING             = SOURCE IMPLEMENTED THROUGH R6d
NEXT BOUNDED SOURCE STAGE                 = R7 MARKET/INSTRUMENT CUTOVER
MULTI_ACCOUNT LIVE READY                  = NO
~~~

No deploy, PostgreSQL mutation, data rewrite/delete, Exchange mutation or LIVE
re-arm is performed by this documentation checkpoint.


## 37.10 R7a MarketSource / InstrumentIdentity foundation — CHECKED HERE 2026-10-17

Pre-publication implementation/runtime identity for this checkpoint:

~~~text
REMOTE_HEAD             = 4ae7e138ade90247c2fb1d8e8d25a9aaf10c0f3e
SOURCE_HEAD             = 4ae7e138ade90247c2fb1d8e8d25a9aaf10c0f3e
SOURCE_WORKTREE         = CLEAN
INSTALLED_COMMIT        = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
LOADED_COMMIT           = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
DB MIGRATION APPLY      = NO
DEPLOY                  = NO
DELETE                  = NO
LIVE RE-ARM             = NO
~~~

Read-only current-source/runtime evidence used for R7a:

- current MAYAK consumes both Bybit public SPOT and LINEAR streams;
- all 20 currently configured MAYAK symbols were observed as supported on both
  SPOT and LINEAR;
- read-only Bybit instrument metadata reported the same 20 SPOT instruments as
  Trading and the same 20 LINEAR instruments as Trading / LinearPerpetual;
- current MAYAK CoinMarketContext intentionally combines SPOT and LINEAR facts,
  so R7a does not invent one singular InstrumentIdentity for that derived
  context.

Source commit `4ae7e138...` implements the bounded R7a foundation:

- preserves the owner-approved composite MarketSource
  `ms-bybit-mainnet-public-v1`; it is not silently split or redefined;
- registers 40 exact current InstrumentIdentity rows in source migration:
  20 SPOT + 20 LINEAR;
- stable current IDs distinguish product semantics, for example
  `inst-bybit-spot-btcusdt` and `inst-bybit-linear-btcusdt`;
- adds nullable additive MarketSource/InstrumentIdentity lineage to current
  MAYAK and Dispatcher public/derived tables;
- new MAYAK writes carry exact source identity and, for mixed coin contexts,
  explicit SPOT + LINEAR contributor identities;
- exact linear liquidations carry the LINEAR InstrumentIdentity;
- the canonical MAYAK -> Dispatcher handoff schema now requires
  `market_source_id` and contributor `instrument_lineage` for new source
  records;
- Dispatcher builders fail closed when the new source identity is absent and
  include it in immutable content identity/provenance;
- Dispatcher bootstrap consumes only new shared/coin source rows that actually
  carry the required identity lineage, while downstream symbol fields remain
  present for the staged cutover;
- new PROVEN `runtime.position_mode_states` source rows carry the exact
  LINEAR `instrument_id` in addition to the legacy symbol/product fields;
- historical rows are not assigned invented identities and receive no UPDATE
  backfill.

Rollback/cutover safety is intentionally staged:

- R7a identity columns remain nullable in PostgreSQL;
- FOREIGN KEY constraints are additive / NOT VALID for historical rows;
- R7a does **not** add new-row NOT-NULL CHECK constraints, because even a
  `CHECK ... NOT VALID` would still reject writes from the previous runtime
  during rollback;
- current `symbol` columns and symbol-based downstream consumers are not
  retired in R7a;
- DB non-null enforcement, residual reader cutover and legacy-field retirement
  require later parity/restart/recovery evidence.

Verification evidence:

~~~text
TARGETED R7a CONTRACT SET        = 49 / 49 PASS
MAYAK CANONICAL SCHEMA SET       = 21 / 21 PASS
PY_COMPILE                       = PASS
RUFF TARGETED                    = PASS
PRIVATE_RUNTIME RUFF BASELINE    = 66 FINDINGS / SAME RULE COUNTS / 0 NEW
SQL PLACEHOLDER STATIC CHECK     = PASS
INSTALLER BASH SYNTAX            = PASS
DIFF CHECK                       = PASS
FULL PYTEST                      = 1889 PASS / 70 SKIPPED / 12 FAIL
BASELINE SAME 12 FAILURES        = CONFIRMED
NEW TEST FAILURES                = 0
HISTORICAL PUBLIC ID BACKFILL    = NONE
DESTRUCTIVE SQL                  = NONE
~~~

The same separate pre-existing `universal_entry_consumer.py` SQL placeholder
finding remains open and unchanged; it was not mixed into R7a.

Status after R7a:

~~~text
R7a IDENTITY FOUNDATION / DUAL-WRITE LINEAGE = DONE IN SOURCE
R7 PRODUCTION DB APPLY                       = NO
R7 RUNTIME BEHAVIOR VERIFIED FOR NEW SOURCE  = NO
R7b READER CUTOVER / RESIDUAL PUBLIC AUDIT   = NEXT
R8 COMPACT ANALYTICS                         = NOT IMPLEMENTED
MULTI_ACCOUNT / MULTI-VENUE LIVE READY       = NO
~~~

Documentation maintenance gate remains unchanged:

~~~text
ACTIVE DOCUMENT SET             = UNCHANGED
DOCUMENT PATHS                  = UNCHANGED
BASE PRE-READ                   = UNCHANGED
ROUTING                         = UNCHANGED
PROJECT SOURCE FILE COUNT       = 11 / UNCHANGED
README / AGENTS                 = NO TOPOLOGY CHANGE / NO UPDATE REQUIRED
PROJECT INSTRUCTIONS TEMPLATE   = NO BOOTSTRAP CHANGE / NO UPDATE REQUIRED
TRADING BEHAVIOR                = UNCHANGED
~~~

No deploy, PostgreSQL mutation, historical rewrite/delete, Exchange mutation or
LIVE re-arm is performed by this documentation checkpoint.


## 37.11 R7b active/scheduled reader cutover checkpoint — CHECKED HERE 2026-10-17

Pre-publication implementation/runtime identity for this checkpoint:

~~~text
REMOTE_HEAD             = ae54cfecb2f3fb345ed08880ffdddb07504e720f
SOURCE_HEAD             = ae54cfecb2f3fb345ed08880ffdddb07504e720f
SOURCE_WORKTREE         = CLEAN
INSTALLED_COMMIT        = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
LOADED_COMMIT           = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
DB MIGRATION APPLY      = NO
DEPLOY                  = NO
DELETE                  = NO
LIVE RE-ARM             = NO
~~~

Source commit `ae54cfec...` completes the bounded R7b source reader cutover:

- Universal Entry objective-context reads now require the exact current
  `MarketSource` and exact LINEAR `InstrumentIdentity`; returned mixed
  CoinMarketContext lineage is verified against both expected SPOT and LINEAR
  identities before use;
- Universal Entry source_refs now preserve MarketSource and InstrumentIdentity
  provenance instead of exposing only legacy context IDs;
- Dispatcher V2 context correlator creates new immutable event links only from
  exact R7 market-source rows and resolves SPOT/LINEAR identities through the
  registry with an ambiguity fail-closed `HAVING count(*)=1` condition;
- existing immutable historical event links are not rewritten;
- MAYAK restart recovery restores only liquidation rows whose
  `market_source_id + instrument_id` resolve to the exact active LINEAR
  instrument metadata; legacy/no-identity liquidation rows are not injected
  into a new runtime context;
- Dashboard current shared-market context and causal signal exports use exact
  MarketSource/InstrumentIdentity lineage; old rows without identity are not
  silently treated as current exact context;
- archive_v2 now exports the Venue/MarketSource/InstrumentIdentity registry and
  records public-market provenance counts; complete exact rows are recorded as
  PROVEN, all-null historical rows as LEGACY_UNKNOWN, while partial identity is
  rejected;
- the active daily and weekly MAYAK report timers remain enabled, and their
  source now separates PROVEN and LEGACY_UNKNOWN coin-minute rows instead of
  grouping them together under one raw symbol; partial public identity is
  fail-closed.

Runtime/residual audit:

~~~text
cripta-mayak-v2.service                       = ACTIVE
cripta-dispatcher-v2.service                  = ACTIVE
cripta-dispatcher-v2-context-correlator       = ACTIVE
cripta-universal-entry-observer               = ACTIVE
cripta-mayak-v2-report.timer                  = ACTIVE / ENABLED
cripta-mayak-v2-weekly-report.timer           = ACTIVE / ENABLED
cripta-causal-context-correlator.service      = INACTIVE
~~~

The inactive legacy `operations/monitoring/causal_context_correlator.py`
remains a historical path and is not converted into current R7 authority.
Its retirement proof is deferred to R10 together with other legacy-path
retirement. This does not authorize reactivation.

Historical public rows remain unchanged:

~~~text
HISTORICAL PUBLIC ID UPDATE/BACKFILL = NONE
LEGACY_UNKNOWN PRESERVED             = YES
OLD SYMBOL COLUMNS RETIRED           = NO
DB NON-NULL ENFORCEMENT              = NO
~~~

Verification evidence:

~~~text
TARGETED R7b SET                     = 81 / 81 PASS
PY_COMPILE                           = PASS
RUFF TARGETED                        = PASS
UNIVERSAL ENTRY RUFF BASELINE        = SAME 2 FINDINGS / 0 NEW
DASHBOARD RUFF BASELINE              = SAME 42 FINDINGS / 0 NEW
SQL PARAMETER STATIC CHECK           = PASS
DIFF CHECK                           = PASS
FULL PYTEST                          = 1897 PASS / 70 SKIPPED / 12 FAIL
BASELINE SAME 12 FAILURES            = CONFIRMED
NEW TEST FAILURES                    = 0
DESTRUCTIVE SQL                      = NONE
~~~

Status after R7b:

~~~text
R7 SOURCE IMPLEMENTATION             = DONE THROUGH R7b
R7 PRODUCTION DB APPLY               = NO
R7 DEPLOY                            = NO
R7 RUNTIME BEHAVIOR VERIFIED         = NO
R9 PARITY / RESTART / RECOVERY       = NOT STARTED
R10 LEGACY RETIREMENT / ENFORCEMENT  = NOT STARTED
NEXT BOUNDED SOURCE STAGE            = R8 COMPACT ANALYTICS
MULTI_ACCOUNT / MULTI-VENUE LIVE READY = NO
~~~

Documentation maintenance gate remains unchanged:

~~~text
ACTIVE DOCUMENT SET             = UNCHANGED
DOCUMENT PATHS                  = UNCHANGED
BASE PRE-READ                   = UNCHANGED
ROUTING                         = UNCHANGED
PROJECT SOURCE FILE COUNT       = 11 / UNCHANGED
README / AGENTS                 = NO TOPOLOGY CHANGE / NO UPDATE REQUIRED
PROJECT INSTRUCTIONS TEMPLATE   = NO BOOTSTRAP CHANGE / NO UPDATE REQUIRED
TRADING BEHAVIOR                = UNCHANGED
~~~

No deploy, PostgreSQL mutation, historical rewrite/delete, Exchange mutation or
LIVE re-arm is performed by this documentation checkpoint.


## 37.12 R8a compact analytical dual-write foundation — CHECKED HERE 2026-10-17

Pre-publication implementation/runtime identity:

~~~text
REMOTE_HEAD             = 8b7c6b934b38eb424b37f15489b8ae208df81f4f
SOURCE_HEAD             = 8b7c6b934b38eb424b37f15489b8ae208df81f4f
SOURCE_WORKTREE         = CLEAN
INSTALLED_COMMIT        = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
LOADED_COMMIT           = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
DB MIGRATION APPLY      = NO
DEPLOY                  = NO
DELETE                  = NO
LIVE RE-ARM             = NO
~~~

Read-only current PostgreSQL sizing used to bound R8:

~~~text
dispatcher_v2.coin_market_contexts  ~= 3624 MB
mayak_v2.snapshots                  ~= 3536 MB
mayak_v2.coin_market_contexts       ~= 3286 MB
mayak_v2.coin_minutes               ~=  915 MB
~~~

These current large tables are evidence for the storage problem; R8a does not
delete, rewrite or backfill them.

Source commit `8b7c6b93...` adds the first compact analytical path:

- new canonical candidate table `analytics.market_minutes`;
- physical grain is exactly
  `MarketSource + InstrumentIdentity + observed_minute`;
- one mixed symbol row is split into exact SPOT and LINEAR instrument rows;
- no TradingAccount or Strategy dimension is present in the compact market
  grain;
- SPOT rows carry only spot flow/book/return facts and cannot carry LINEAR-only
  OI/funding/mark/index/positioning fields;
- LINEAR rows carry derivatives flow/book/return plus available OI, funding,
  last/mark/index and long/short ratio facts;
- quality/freshness/availability plus exact source versions and
  `config_fingerprint` are persisted without full JSONB payload duplication;
- denormalized `product_category + external_symbol` are DB-constrained to the
  exact InstrumentIdentity, so they cannot silently disagree with the identity
  registry;
- MAYAK dual-writes the new compact rows after the existing
  `mayak_v2.coin_minutes` write;
- write identity is idempotent on
  `market_source_id + instrument_id + observed_minute`;
- existing exact `mayak_v2.liquidations` remains the compact exact
  liquidation event family and is not duplicated into another R8 table;
- archive export and runtime schema validation now know the compact table;
- installer ordering applies the R8a migration after the R7 identity registry
  bridge and before service start.

R8a deliberately does not claim full analytical replacement. Current
CoinMarketContext/flow_context exposes additional rolling-horizon and
book-dynamics features. Before old JSONB/coin-minute paths can be retired, R8b
must inventory the exact long-horizon feature set required for replay/research,
prove compact-reader equivalence, and identify what is recomputable from minute
facts versus what must be added to the canonical compact representation.

Verification evidence:

~~~text
TARGETED R8a SET                  = 72 / 72 PASS
PY_COMPILE                        = PASS
RUFF TARGETED                     = PASS
WRITER SQL/ROW KEY PARITY         = 41 / 41 PASS
INSTALLER BASH SYNTAX             = PASS
DIFF CHECK                        = PASS
DESTRUCTIVE R8 SQL                = NONE
FULL PYTEST                       = 1902 PASS / 70 SKIPPED / 12 FAIL
BASELINE SAME 12 FAILURES         = CONFIRMED
NEW TEST FAILURES                 = 0
~~~

Status after R8a:

~~~text
R8a COMPACT DUAL-WRITE FOUNDATION = DONE IN SOURCE
R8 PRODUCTION DB APPLY             = NO
R8 DEPLOY                          = NO
R8 RUNTIME BEHAVIOR VERIFIED       = NO
R8b FEATURE COVERAGE / EQUIVALENCE = NEXT
R9 PARITY / RESTART / RECOVERY     = NOT STARTED
R11 RETENTION / DELETE             = NOT STARTED
OLD JSONB / COIN_MINUTE DELETE     = NOT AUTHORIZED
~~~

Documentation topology is unchanged: active document set, paths, base pre-read,
routing, README/AGENTS bootstrap and Project Source count remain unchanged.

No deploy, PostgreSQL mutation, historical backfill/rewrite/delete, Exchange
mutation or LIVE re-arm is performed by this checkpoint.


## 37.13 R8b compact feature coverage / parity checkpoint — CHECKED HERE 2026-10-17

Pre-publication implementation/runtime identity:

~~~text
REMOTE_HEAD             = aab41e267fcfab9925768ad11994176a60335914
SOURCE_HEAD             = aab41e267fcfab9925768ad11994176a60335914
SOURCE_WORKTREE         = CLEAN
INSTALLED_COMMIT        = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
LOADED_COMMIT           = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
DB MIGRATION APPLY      = NO
DEPLOY                  = NO
DELETE                  = NO
LIVE RE-ARM             = NO
~~~

Source commit `aab41e26...` establishes a machine-readable fail-closed R8b
coverage/equivalence contract rather than claiming premature analytical
replacement.

Current research/replay feature inventory represented by that contract:

~~~text
REQUIRED ANALYTICAL PATHS = 233
DIRECTLY STORED IN R8a    = 33
RECOMPUTABLE FROM R8a     = 18
UNCOVERED                  = 182
COMPACT REPLACEMENT READY = NO
~~~

Uncovered path families are explicit:

~~~text
price / returns             = 4
money / flow                = 118
liquidity / order-book      = 38
positioning                 = 7
relative strength           = 15
~~~

Exact liquidations remain a separate compact exact-event family in
`mayak_v2.liquidations`; they are not counted as missing merely because they
are not duplicated into `analytics.market_minutes`.

R8b source behavior:

- compact minute rows are now materialized from the already frozen
  `coin_market_contexts[*].payload`, not from an earlier mutable
  `snapshot["coins"]` view; this removes an intra-snapshot race/equivalence
  ambiguity between the compact writer and the canonical CoinMarketContext;
- compact schema-version marker advances to `compact-market-minute-v2`;
- a pure compact reader reconstructs every currently provable R8a field and
  deterministic derived value, including 5m net share/speed/large-trade share,
  current book imbalance and mark/index/last premium ratios;
- parity comparison checks the compact projection against the exact frozen
  CoinMarketContext payload and reports both mismatches and uncovered fields;
- replacement readiness is fail-closed while any required analytical path
  remains uncovered;
- current scheduled daily/weekly MAYAK report uses
  `analytics.market_minutes` for PROVEN public-market rows;
- the old `mayak_v2.coin_minutes` reader remains only as explicit
  `LEGACY_UNKNOWN` fallback for pre-cutover rows with all identity columns
  null;
- scheduled-report source coverage and coin statistics therefore no longer
  double-read new PROVEN rows from the legacy mixed-symbol table.

R8b does not fill the 182 gaps by approximation. In particular, higher-horizon
flow windows, prior-window flow needed for acceleration/turnover ratios, deep
book/depth dynamics, long-horizon OI dynamics and non-5m relative-strength
inputs remain explicit next-stage requirements.

Verification evidence:

~~~text
TARGETED R8b SET                  = 47 / 47 PASS
RUFF TARGETED                     = PASS
PY_COMPILE                        = PASS
REPORT SQL PARAMETER STATIC       = PASS
DIFF CHECK                        = PASS
FULL PYTEST                       = 1907 PASS / 70 SKIPPED / 12 FAIL
BASELINE SAME 12 FAILURES         = CONFIRMED
NEW TEST FAILURES                 = 0
~~~

Status after R8b:

~~~text
R8a FOUNDATION                    = DONE IN SOURCE
R8b COVERAGE / PARITY             = DONE IN SOURCE
R8 SCHEDULED REPORT PROVEN READER = COMPACT IN SOURCE
R8 COMPACT REPLACEMENT READY      = NO
R8c MISSING PRIMITIVES            = NEXT
R8c RESEARCH / REPLAY READERS     = NEXT
R9 DUAL-READ / RESTART / RECOVERY = NOT STARTED
R11 RETENTION / DELETE            = NOT STARTED
OLD JSONB / COIN_MINUTE DELETE    = NOT AUTHORIZED
~~~

Documentation topology is unchanged: active document set, paths, base pre-read,
routing, README/AGENTS bootstrap and Project Source count remain unchanged.

No deploy, PostgreSQL mutation, historical backfill/rewrite/delete, Exchange
mutation or LIVE re-arm is performed by this checkpoint.


## 37.14 R8c compact primitive coverage / research-reader checkpoint — CHECKED HERE 2026-10-17

Pre-publication implementation/runtime identity:

~~~text
REMOTE_HEAD             = 3a0a93b4c61728186f40f73d4ec77cc616b61148
SOURCE_HEAD             = 3a0a93b4c61728186f40f73d4ec77cc616b61148
SOURCE_WORKTREE         = CLEAN
INSTALLED_COMMIT        = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
LOADED_COMMIT           = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
DB MIGRATION APPLY      = NO
DEPLOY                  = NO
DELETE                  = NO
LIVE RE-ARM             = NO
~~~

Source commit `3a0a93b4...` completes the bounded R8c source representation for
the **known current research/replay analytical path set** without expanding the
compact grain beyond `MarketSource + InstrumentIdentity + observed_minute`.

R8c adds 64 compact numeric primitives/features required because exact live
semantics cannot always be reconstructed from once-per-minute samples alone.
The added families cover:

- 1m / 15m / 30m / 60m executed-flow windows for SPOT and LINEAR;
- exact prior-turnover and acceleration evidence, including 5m;
- best bid/ask, 5/10/25/50 bps compact depth and 1m/5m/15m book dynamics;
- OI value, 15m/30m/60m OI change, 5m OI speed/acceleration and funding change.

Derived features are not physically duplicated when exact recomputation is
sufficient. The compact reader recomputes net share, speed, large-trade share,
turnover-to-prior ratios, book imbalance, mark/index/last premiums and
panel-relative strength. Exact liquidation events remain the separate
`mayak_v2.liquidations` event family.

Coverage after R8c:

~~~text
KNOWN REQUIRED ANALYTICAL PATHS = 233
DIRECT COMPACT PATHS            = 158
DETERMINISTICALLY RECOMPUTABLE  = 75
UNCOVERED                       = 0
SOURCE COMPACT REPLACEMENT      = READY FOR THIS KNOWN PATH SET
~~~

A source-level full-panel parity test reconstructs all 233 paths for each symbol
from the compact representation and compares them with the frozen
CoinMarketContext payload. The non-trivial test panel contains BTC/ETH/ADA and
therefore checks 699 path values, including 60m flow, depth/book dynamics,
long-horizon OI and relative-strength derivation.

The compact writer is also tightened:

- rows are sourced from the already frozen `coin_market_contexts[*]`, not an
  earlier mutable view;
- exact symbol, MarketSource, SPOT/LINEAR InstrumentIdentity and observed time
  are validated before row materialization;
- the compact schema marker advances to `compact-market-minute-v3`;
- writer SQL is generated from one static 105-column contract, and row/SQL key
  parity is tested exactly;
- the R8c migration is additive only and introduces no UPDATE/backfill, DELETE,
  DROP or TRUNCATE.

A canonical archive research reader now streams
`analytics/market_minutes.jsonl`, keeps MarketSource partitions separate,
fails closed on incompatible compact schema versions and rebuilds analytical
panel payloads from R8c rows.

Consumer boundary audit:

- daily/weekly MAYAK report PROVEN rows already use compact analytics from R8b;
- Dashboard signal-analysis causal context now reads exact paired SPOT+LINEAR
  `analytics.market_minutes` instead of the mixed
  `mayak_v2.coin_minutes` row;
- Dashboard raw-period/archive evidence may still include old tables during the
  staged migration;
- Dispatcher, Universal Entry and current-context Dashboard reads that consume
  MAYAK/Dispatcher JSON objects are HOT/current-runtime consumers and are not
  reclassified as long-horizon analytics solely to force an R8 migration;
- historical raw-source research jobs that rebuild older periods from external
  source files are not readers of the current PostgreSQL duplicate-history path
  and remain valid source-specific replay tools.

Static capacity envelope for the new R8c additions at the current 20-symbol,
two-product panel:

~~~text
NEW NUMERIC PRIMITIVES              = 64 FLOAT8 MAX / ROW
MAX NEW NUMERIC PAYLOAD             = 512 BYTES / ROW
ROWS / DAY AT 20 x SPOT+LINEAR      = 57,600
MAX NEW NUMERIC PAYLOAD / DAY       ~= 28.12 MiB
~~~

This is a source-level numeric payload bound only; it excludes PostgreSQL
row/index overhead and is **not** a measured production growth rate. R11/R12
still own retention and physical reclaim.

Verification evidence:

~~~text
TARGETED R8c + CONSUMER SET         = 61 / 61 PASS
FULL PANEL PARITY                   = 699 / 699 PATH CHECKS PASS
COMPACT INSERT COLUMNS              = 105
SQL / ROW KEY PARITY                = 105 / 105 PASS
DASHBOARD SQL PARAMETER STATIC      = PASS
DASHBOARD RUFF BASELINE             = 42 -> 42 / 0 NEW
RUFF TARGETED                       = PASS
PY_COMPILE                          = PASS
INSTALLER BASH SYNTAX               = PASS
DIFF CHECK                          = PASS
DESTRUCTIVE R8c SQL                 = NONE
FULL PYTEST                         = 1915 PASS / 70 SKIPPED / 12 FAIL
BASELINE SAME 12 FAILURES           = CONFIRMED
NEW TEST FAILURES                   = 0
~~~

Status after R8c:

~~~text
R8 SOURCE IMPLEMENTATION            = DONE THROUGH R8c
R8 PRODUCTION DB APPLY              = NO
R8 DEPLOY                           = NO
R8 RUNTIME BEHAVIOR VERIFIED        = NO
R8 KNOWN ANALYTICAL COVERAGE        = 233 / 233 IN SOURCE
R9 DUAL-READ / PARITY / RESTART     = NEXT
R10 LEGACY-PATH RETIREMENT          = NOT STARTED
R11 RETENTION / DELETE              = NOT STARTED
R12 PHYSICAL RECLAIM                = NOT STARTED
OLD JSONB / COIN_MINUTE DELETE      = NOT AUTHORIZED
~~~

Documentation topology is unchanged: active document set, paths, base pre-read,
routing, README/AGENTS bootstrap and Project Source count remain unchanged.

No deploy, PostgreSQL mutation, historical backfill/rewrite/delete, Exchange
mutation or LIVE re-arm is performed by this checkpoint.


## 37.15 R9a migration verifier / pre-deploy checkpoint — CHECKED HERE 2026-10-17

Source/runtime identity after publication of the bounded R9a verifier:

~~~text
REMOTE_HEAD             = f76743bfcaaff4518f64dd8080a82b2a016ae823
SOURCE_HEAD             = f76743bfcaaff4518f64dd8080a82b2a016ae823
SOURCE_WORKTREE         = CLEAN
INSTALLED_COMMIT        = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
RELEASE_ENV_COMMIT      = 88216254e5c0b1cca3c8edf3db9ee0f0ac11f101
DEPLOY                  = NO
DB MIGRATION APPLY      = NO
SERVICE RESTART         = NO
LIVE RE-ARM             = NO
~~~

Source commit `f76743bf...` adds two read-only R9 tools:

1. `operations/monitoring/r9_migration_verifier.py`
   - starts every DB check with `SET TRANSACTION READ ONLY`;
   - can capture restart watermarks without requiring the new schema;
   - verifies the R8c runtime schema contract after deploy;
   - verifies exact active TradingAccount / AccountConnector registry state;
   - checks current private-state account scope;
   - checks exact MarketSource / InstrumentIdentity lineage;
   - compares recent compact panels against frozen
     `mayak_v2.coin_market_contexts` through the existing 233-path compact
     parity contract;
   - with an explicit post-restart watermark, requires both public MAYAK/compact
     progress and new PROVEN private account-state/reconciliation evidence;
   - fails closed and performs no repair/backfill/mutation.

2. `operations/infrastructure/r9_backup_preflight.py`
   - is read-only;
   - resolves the exact release-backup filesystem rather than assuming that
     `/data` and `/data/cripta` share one device;
   - compares current free space with the size of the latest verified
     `cripta_before.dump`;
   - is a minimum headroom check only; PASS does not replace the required actual
     deploy backup creation/verification.

Read-only current production baseline from the new verifier:

~~~text
MAYAK_SNAPSHOT_ID                    = 36984
MAYAK_OBSERVED_AT                    = 2026-10-17T07:47:04.600948+00:00
ACCOUNT_GENERATION_STARTED_AT        = 2026-10-17T07:47:58.161000+00:00
RECONCILIATION_STARTED_AT            = 2026-10-17T07:47:51.260000+00:00
DATABASE_TIME                        = 2026-10-17T07:48:01.827537+00:00
~~~

The pre-deploy verifier intentionally fails on the currently installed old
release:

~~~text
SCHEMA_CONTRACT = FAIL
missing =
  strategy_entry.strategy_execution_bindings
  analytics.market_minutes
~~~

This is expected evidence that source sync did not silently become deployment.
It is not repaired in-place and is not relabelled as runtime parity.

Filesystem clarification from exact mount evidence:

~~~text
/data/cripta/release-backup filesystem = /dev/sdb1
release-backup free bytes              = 17,780,494,336
latest verified cripta_before.dump     = 4,450,675,555 bytes
R9 MINIMUM BACKUP HEADROOM PRECHECK    = PASS

/srv + PostgreSQL filesystem           = /dev/sda1
current free bytes                     ~= 357,318,656
current installed runtime release      ~= 58 MiB
~~~

An earlier coarse `df /data` observation referred to the parent/root
filesystem and is not used as evidence for release-backup headroom. The
separate root filesystem remains tight and must be rechecked before an approved
deploy, but no undocumented minimum-margin threshold is invented here.

Current R9 gate state:

~~~text
NEW_WRITER_PATH                 = IMPLEMENTED IN SOURCE / NOT RUNTIME VERIFIED
NEW_READER_PATH                 = IMPLEMENTED IN SOURCE / NOT RUNTIME VERIFIED
ACCOUNT_SCOPE_PARITY            = NOT CHECKED POST-DEPLOY
MARKET_SOURCE_PARITY            = NOT CHECKED POST-DEPLOY
RESTART_RECOVERY                = NOT CHECKED POST-DEPLOY
REPORT_REPLAY_RESEARCH          = SOURCE TESTED / NOT POST-DEPLOY VERIFIED
LEGACY_REQUIRED_READERS         = NOT YET R10 GATE
BACKUP_ROLLBACK                 = HEADROOM PRECHECK PASS / ACTUAL NEW BACKUP NOT RUN
~~~

Verification evidence for the R9a source changeset:

~~~text
TARGETED R9a SET                  = 24 / 24 PASS
READ-ONLY PRODUCTION BASELINE     = PASS
OLD-SCHEMA FAIL-CLOSED SMOKE      = PASS
BACKUP HEADROOM MINIMUM PRECHECK  = PASS
RUFF TARGETED                     = PASS
PY_COMPILE                        = PASS
DIFF CHECK                        = PASS
FULL PYTEST                       = 1925 PASS / 70 SKIPPED / 12 FAIL
BASELINE SAME 12 FAILURES         = CONFIRMED
NEW TEST FAILURES                 = 0
~~~

Production boundary after R9a:

~~~text
CANON_CONFLICT                  = NO
R9a SOURCE PREPARATION          = PASS
R9 RUNTIME VERIFICATION         = NOT PERFORMED
EXPLICIT DEPLOY APPROVAL        = REQUIRED BEFORE R9b
HARD_STOP_FOR_PRODUCTION_MUTATION = YES UNTIL THAT APPROVAL
R10 / R11 / R12                 = NOT AUTHORIZED
~~~

Documentation topology is unchanged: active document set, paths, base pre-read,
routing, README/AGENTS bootstrap and Project Source count remain unchanged.

No deploy, PostgreSQL mutation, service restart, historical backfill/rewrite/
delete, Exchange mutation or LIVE re-arm is performed by this checkpoint.


## 37.16 R9b deployed parity / restart / recovery checkpoint — CHECKED HERE 2026-10-17

Owner authorization for the production stage was explicit:

~~~text
OWNER APPROVAL                    = "Разрешаю deploy R9b"
LIVE RE-ARM APPROVAL              = NO
~~~

Final exact production identity:

~~~text
REMOTE_HEAD                       = c705ae435fd777e8836161e8fe8dd1a84f4d64a5
SOURCE_HEAD                       = c705ae435fd777e8836161e8fe8dd1a84f4d64a5
SOURCE_WORKTREE                   = CLEAN
INSTALLED_COMMIT                  = c705ae435fd777e8836161e8fe8dd1a84f4d64a5
RELEASE_ENV_COMMIT                = c705ae435fd777e8836161e8fe8dd1a84f4d64a5
DASHBOARD_UI_COMMIT               = c705ae435fd777e8836161e8fe8dd1a84f4d64a5
RUNTIME CURRENT                   = release c705ae435fd777e8836161e8fe8dd1a84f4d64a5
MAINNET GATE                      = 0
ACTIVE LIVE-ARM SESSIONS          = 0
LIVE RE-ARM                       = NO
~~~

The R9b rollout required two bounded recovery fixes discovered by real
post-deploy evidence rather than hidden by source-only tests.

1. Runtime-service recovery commit `768620d6...`
   - added the runtime source PYTHONPATH to the Dispatcher V2 context correlator;
   - corrected Lifecycle Supervisor PostgreSQL account-scope NULL typing and
     dispatch identity joins;
   - added regression coverage for those runtime failures.

2. Report-runtime recovery commit `c705ae43...`
   - real daily report smoke exposed
     `ModuleNotFoundError: No module named 'bybit_workbench'`;
   - both daily and weekly MAYAK report units now carry
     `PYTHONPATH=/srv/cripta/runtime/current/src`;
   - exact report actor/path/sandbox contract remains unchanged;
   - regression tests cover both units.

The final `c705ae43...` deploy used the canonical serialized installer. Its
post-deploy evidence includes:

~~~text
RUNTIME_SCHEMA_MIGRATION          = PASS
RUNTIME_SCHEMA_CONTRACT           = PASS
TRADING_CONTROL_UNCHANGED         = PASS
POST_DEPLOY_EXCHANGE_TO_DB_RECONCILIATION = PASS
DEPLOY_EXACT_VERIFIED_COMMIT      = PASS
GATE                              = 0
~~~

Final R9 verifier result on the loaded release, with a post-follow-up-deploy
watermark:

~~~text
SCHEMA_CONTRACT                   = PASS
IDENTITY_REGISTRY                 = PASS
ACCOUNT_SCOPE_PARITY              = PASS
MARKET_SOURCE_PARITY              = PASS
COMPACT_ANALYTICS_PARITY          = PASS
PARITY SNAPSHOTS                  = 3
PARITY SYMBOLS                    = 60
PARITY PATH CHECKS                = 13,980
PATHS PER SYMBOL                  = 233
RESTART_RECOVERY                  = PASS
OVERALL                           = PASS
~~~

Runtime writer evidence after cutover:

~~~text
analytics.market_minutes v3 rows  = 1,600 at checked snapshot
latest compact source_observed_at = 2026-10-17 09:03:00.199061+00
runtime.wallet_latest PROVEN      = 1
account_state_generations PROVEN  = 333
reconciliation_runs PROVEN        = 333
~~~

Scheduled report/read-path verification:

~~~text
DAILY MAYAK REPORT                = PASS / ExecMainStatus=0
WEEKLY MAYAK REPORT               = PASS / ExecMainStatus=0
PROVEN SOURCE                     = analytics.market_minutes
LEGACY FALLBACK SOURCE            = mayak_v2.coin_minutes
COMPACT REPLACEMENT READY         = true
REPORT UNIT SOURCE/LIVE           = PASS
~~~

The legacy table remains an explicit historical fallback; this R9 checkpoint
does not authorize its removal.

Exact source/live payload verification after the final deploy:

~~~text
RUNTIME TRACKED FILES CHECKED     = 437
RUNTIME TRACKED MISMATCHES        = 0
TOOLING TRACKED FILES CHECKED     = 12
TOOLING TRACKED MISMATCHES        = 0
SOURCE_LIVE_PAYLOAD               = PASS
~~~

Key runtime services were sampled twice six seconds apart after the final
cutover. Private runtime, MAYAK, Dispatcher, context correlator, Dashboard,
Lifecycle Supervisor and Universal Entry consumer/observer all remained active
with the same PIDs and `NRestarts=0`. No Traceback/ERROR/CRITICAL/Exception
was found in those key service journals after final cutover.

The only currently failed CRIPTA unit observed is
`cripta-u5-oi30s-source-soak.service`; its failure timestamp is
2026-10-09 14:50:58 UTC, so it predates R9b and is not classified as an R9b
regression.

Backup / rollback evidence:

~~~text
LATEST DEPLOY BACKUP
  768620d6... -> c705ae43...
  cripta_before.dump = 4,665,296,714 bytes
  pg_restore --list  = PASS

R9 CONTROL CHECKPOINT RETAINED
  99608ce2... -> 768620d6...
  cripta_before.dump = 4,663,675,617 bytes
  pg_restore --list  = PASS

PRE-R9 VERIFIED SYSTEM BACKUP
  generation         = 20261017T032535Z
  cripta-backup.service Result / status = success / 0
  current pg_restore --list             = PASS
~~~

The canonical system-backup script creates `SHA256SUMS` and does not publish
the generation until `sha256sum --check`, `pg_restore --list` and both tar
listing checks pass. A later ad-hoc full SHA256 re-read lost its management
channel result and is therefore **not** counted as new evidence; the canonical
backup-job success plus current restore-list check are the evidence used here.

Latest source verification for the final report-recovery changeset:

~~~text
TARGETED REPORT RECOVERY SET      = 20 / 20 PASS
SYSTEMD UNIT VERIFY               = PASS
RUFF TARGETED                     = PASS
DIFF CHECK                        = PASS
FULL PYTEST                       = 1931 PASS / 70 SKIPPED / 12 FAIL
BASELINE SAME 12 FAILURES         = CONFIRMED
NEW TEST FAILURES                 = 0
~~~

R9 completion gate:

~~~text
NEW_WRITER_PATH                   = PASS
NEW_READER_PATH                   = PASS
ACCOUNT_SCOPE_PARITY              = PASS
MARKET_SOURCE_PARITY              = PASS
RESTART_RECOVERY                  = PASS
REPORT_REPLAY_RESEARCH            = PASS
BACKUP_ROLLBACK                   = PASS
LEGACY_REQUIRED_READERS           = NOT YET / R10 GATE
~~~

`LEGACY_REQUIRED_READERS=0` is deliberately not fabricated by R9 completion.
It is the next R10 retirement proof before legacy constraints/path removal.

No data deletion, old JSONB/coin-minute retirement, physical PostgreSQL reclaim,
Exchange mutation or LIVE re-arm is authorized or performed by this R9b
checkpoint.


## 37.17 R10a legacy writer / fallback retirement source checkpoint — CHECKED HERE 2026-10-17

R10a is a bounded **source-only** cutover. No production deploy, PostgreSQL
mutation, service restart, data deletion or LIVE re-arm is performed by this
checkpoint.

Source/runtime separation at implementation publication:

~~~text
IMPLEMENTATION COMMIT            = f65ca9b6ecaccc50e1a7b05808cc4cb90b5f6878
REMOTE / SOURCE AFTER CODE SYNC  = f65ca9b6ecaccc50e1a7b05808cc4cb90b5f6878
SOURCE WORKTREE                  = CLEAN
INSTALLED / LOADED APPLICATION   = c705ae435fd777e8836161e8fe8dd1a84f4d64a5
DEPLOY                           = NO
DB MUTATION                      = NO
SERVICE RESTART                  = NO
LIVE RE-ARM                      = NO
~~~

R10a retires the first set of unambiguous legacy paths in source:

1. New duplicate public analytical writes to `mayak_v2.coin_minutes`
   are stopped. MAYAK continues to write the canonical
   `analytics.market_minutes` representation and current HOT context tables.
   Historical `coin_minutes` schema/data are deliberately retained for R11.

2. Daily/weekly MAYAK report source no longer reads
   `mayak_v2.coin_minutes`. Its public analytical rows are compact-only and
   the summary now reports:

~~~text
proven_source              = analytics.market_minutes
legacy_fallback_source     = null
compact_replacement_ready  = true
~~~

A source-smoke of that R10a report against the current production DB completed
successfully in the research run root and reported
`legacy_unknown_rows=0`.

3. The inactive `LEGACY_V1` Entry command-source path is retired from the
   active private runtime and Universal Entry consumer source. Both now default
   to `UNIVERSAL_ENTRY`; private runtime fails closed on any non-Universal
   source with `R10_LEGACY_ENTRY_COMMAND_SOURCE_RETIRED`. The Universal Entry
   consumer remains hard-disabled unless its separate mainnet consumer arm is
   explicitly enabled; R10a does not arm it.

4. The old private-runtime legacy signal-to-`runtime.trade_commands` Entry
   writer block is removed. Its operational cleanup for already existing
   pending Entry limits remains.

5. Current private upsert writers now target the account-scoped unique indexes
   prepared in R5:

~~~text
wallet_latest
  ON CONFLICT(trading_account_id,singleton)

hot_positions
  ON CONFLICT(trading_account_id,symbol,position_idx)

hot_orders
  ON CONFLICT(trading_account_id,order_id)

executions
  ON CONFLICT(trading_account_id,exec_id)

exchange_order_history
  ON CONFLICT(trading_account_id,order_id)
~~~

Read-only production inspection confirms all five corresponding
`NULLS NOT DISTINCT` unique indexes already exist. The old global primary keys
are **not** dropped in R10a.

The legacy Entry safety contracts were not discarded mechanically. Ten tests
that referenced the removed writer were moved to the replacement Universal
Entry authority only after source proof of the replacement invariants:

- `OBSERVE` context is linked but is not a decision mode;
- decision-affecting context is Strategy-owned through explicit
  `CONDITION` / `RANKING` policy;
- the execution request carries immutable causal `signal_fact`, source refs
  and attributes;
- execution reference paths are exact `fact.*` paths;
- real dispatch requires StrategyExecutionBinding, TradingAccount,
  exchange-position slot claim and position-mode lineage;
- mainnet execution gate remains an independent pre-dispatch gate.

Those ten replacement contract tests pass 10/10.

R10a source verification:

~~~text
PY_COMPILE MODIFIED RUNTIME FILES = PASS
R10a REPLACEMENT CONTRACTS        = 10 / 10 PASS
R10a TARGETED SET                 = 61 PASS / SAME 7 UE BASELINE FAILURES
COMPACT-ONLY REPORT SOURCE SMOKE  = PASS
ACCOUNT UNIQUE INDEX EVIDENCE     = 5 / 5 PRESENT
RUFF DELTA private_runtime        = 66 -> 55 / 0 NEW FINDINGS
RUFF DELTA other runtime files    = 0 NEW FINDINGS
DIFF CHECK                        = PASS
FULL PYTEST                       = 1937 PASS / 70 SKIPPED / 12 FAIL
BASELINE SAME 12 FAILURES         = CONFIRMED
NEW TEST FAILURES                 = 0
~~~

R10 is **not complete**. A residual source inventory still contains legacy
history/fallback references in runtime, Dashboard/archive and lifecycle/exit
components. Examples include:

- Dashboard raw-period and `archive_v2` export of historical
  `mayak_v2.coin_minutes`;
- private/runtime and lifecycle/exit `LEGACY_UNKNOWN` compatibility reads;
- Dispatcher context correlator historical compatibility;
- Universal Exit / protection / stale-arm historical compatibility.

The inventory also includes schema-preservation references such as the retained
`coin_minutes` table creation. A raw source-reference count is therefore not
equivalent to a required-reader count.

Current production evidence also proves why R11 cannot start yet:

~~~text
historical coin_minutes LEGACY_UNKNOWN rows = 730,760 at checked snapshot
historical private LEGACY_UNKNOWN evidence  = retained
current HOT private identity                = PROVEN
R10a historical rewrite/delete             = NONE
~~~

R10 gate after this checkpoint:

~~~text
NEW_WRITER_PATH                   = SOURCE CUTOVER PREPARED / NOT DEPLOYED
NEW_READER_PATH                   = R9 PASS
ACCOUNT_SCOPE_PARITY              = R9 PASS
MARKET_SOURCE_PARITY              = R9 PASS
RESTART_RECOVERY                  = R9 PASS
REPORT_REPLAY_RESEARCH            = R10a COMPACT-ONLY SOURCE SMOKE PASS
BACKUP_ROLLBACK                   = R9 PASS
LEGACY_REQUIRED_READERS           = NOT ZERO / R10b REQUIRED
OLD GLOBAL PK RETIREMENT          = NOT AUTHORIZED
R11 RETENTION / DELETE            = NOT AUTHORIZED
R12 PHYSICAL RECLAIM              = NOT AUTHORIZED
~~~

The next bounded stage is R10b: classify each remaining legacy reference as
active required reader, historical preservation/export, or dead compatibility;
migrate/remove only the active fallback dependencies; then prove
`LEGACY_REQUIRED_READERS=0` before any old physical key or historical-path
retirement.

Documentation topology is unchanged: active document set, paths, mandatory
pre-read/routing and Project Source count remain unchanged.

## 2026-10-18 PostgreSQL physical offload — OWNER DECISION, NOT IMPLEMENTED

ARCH §50.0 and DEVELOPMENT_RELEASE §49 govern the one-time exception. Last observed: production PostgreSQL 16 runs from /var/lib/postgresql/16/main on System SSD; isolated restored test cluster at /data/cripta/pg_restore_validation_20261018 is STOPPED, not a physical rollback. Verified logical dump is under /data/cripta/script_archive/postgresql_preclean_20261018. Data filesystem mount is /data/cripta; /data itself is System SSD. Last free space approx. 90–100 MB System and 13 GB Data; refresh before action. CRIPTA production services remain running; mainnet gate=0 and active LIVE arm=0; independent Bybit open position/order check NOT CHECKED HERE. Full physical rollback NOT VERIFIED. All owner/path, available space and consumer gates require current evidence.

MIGRATION PREPARED=NO; MIGRATION IMPLEMENTED=NO; CUTOVER=NO. R10b/R11/R12 remain open. LIVE UNCHANGED.


## 2026-10-20 ChatGPT scheduled CI control not executed — CHECKED HERE

Operator-reported absence of the 16:01 Asia/Almaty notification for GitHub
PR #115 (head `54e766d2be72d226c3c33bbab90f0cb40952fa50`).
ChatGPT automation `Проверка CI PR 115`, scheduled
`2026-10-20T11:01:45Z` (16:01:45 Asia/Almaty), was verified as
`is_enabled=true`, `last_run_time=null`, `notifications_enabled=false`,
`email_enabled=false` in its task state at the time of inspection.
This is evidence of **no recorded execution**, not proof of the underlying
scheduler failure or root cause; no cause has been confirmed.

Operational follow-up: scheduling success must NOT be reported as confirmed
notification delivery. Always inspect reminder task state, specifically
notification capability and actual `last_run_time`; if unavailable, report
`NOTIFICATION_NOT_CONFIRMED`. A missed scheduled check must be verified
independently against GitHub CI when the operator returns. Do not promise
push delivery when notifications are disabled. Exact job/check and terminal
state must be reported distinctly. Do not create unbounded polling tasks.

Follow-up checked: PR #115 `quality=success` and
`trade-lifecycle-postgres=success`; safely merged into GitHub main as
`fda12d5d99c5bba9aad7e8410567ac9a174da9ec`. No production deploy,
database mutation or LIVE-arm is claimed by this checkpoint.


## 2026-10-21 superseded LIVE-arm retirement dependency — SOURCE REPAIR PROPOSED, NOT DEPLOYED

Owner reiterated independent deploy and continued Exit for already opened
positions. Root cause in prior source: `retire_stale_release_arms()` incorrectly
required a current `StrategyExecutionBinding` and flat, complete authenticated
Exchange inventory to close an old-release Entry-only authorization record.
Observed checkpoint before change (2026-10-20): installed/loaded application
`3ef144ce58a058ba43d8d1cee23d89e33d8e6a15`, five historical ACTIVE
arms on `e238c71cbe19e2e89669c946e3b2117ef4ed7d54`, mainnet gate OFF,
zero effective execution bindings, two unresolved release-arm incidents.
These historical figures must NOT be represented as fresh current runtime
without verification. GitHub documentation-only/research HEAD can differ from
installed application identity under DEVELOPMENT_RELEASE §26.2 / INDEX §17.5.

Target repair: with mainnet new-entry gate already OFF, independent Lifecycle
retires only superseded Entry authorization by exact release identity and
durable event; no Exchange inventory, order, Exit, position ownership, or
historical binding is modified. Post-restart Execution/Lifecycle/Universal Exit
reconciliation remains independently required; OWNER ARM remains manual.
No production SQL, deploy, LIVE or Exchange mutation was performed in this
source-repair preparation. Release/runtime behavior after deployment remains
NOT VERIFIED until a later explicit checkpoint.


## 2026-10-21 R1 one-Strategy/five-instrument alignment — SOURCE ONLY

OWNER DECISION: R1 represents ONE Strategy for APTUSDT, ARBUSDT, DOTUSDT,
INJUSDT and LTCUSDT (LONG and SHORT), with ONE StrategyActivation and ONE
dedicated TradingAccount. The whole-plan EntryPlan yields ten causal
`EntryPlan × symbol × direction` monitoring lanes, not ten independent
Strategies or ten persisted EntryPlans.

CHECKED HERE at GitHub `6ae7a6982e78232aa433dfb3aaeefd60a1abdf3a`
and read-only production snapshot:
- installed application runtime remained `6d931baf1a8eeb323704df36cb765f0c67d477f9`;
- five enabled, separately named legacy R1 StrategyCards have exact
  single-symbol scope, identical result-affecting policy blocks and distinct
  per-symbol immutable identities;
- one ACTIVE TradingAccount and one account connector; no
  `strategy_execution_bindings` rows as inspected before this change;
- existing `paper_positions` and `paper_orders` records carry historical
  Strategy/Activation/EntryPlan/ExitPlan IDs; no historical rewrite is allowed;
- global mainnet new Entry gate remained OFF at last checked snapshot.

SOURCE-PREPARED: an explicitly gated one-time transactional monitoring cutover
`operations/implementation/transition_r1_five_symbols.py` is in source, with
`--apply` required, stopped-Observer proof, mainnet OFF, exact five legacy
fingerprints, fresh authenticated flat account, no unsettled PAPER/REAL
resources or pre-existing account binding. Its same transaction retires old
activations and five enabled legacy ExecutionPermissions and materializes
one new unified StrategyCard/EntryPlan/ExitPlan; it leaves new execution OFF.
Separate negative-path source tests cover its hard stops. No production
execution of this tool is implied.

SOURCE-PREPARED: new inert `build_r1_unified_card()` preserves all R1
result-affecting policy blocks while selecting all five symbols under one new
Strategy identity. Added immutable policy parity and ten-lane materialization
tests. Historic `build_r1_cards()` and original per-symbol records are retained.

NOT APPLIED / NOT DEPLOYED: transactional production transition of five
active activations to the one unified activation, exact account binding, R1
legacy owner-arm route replacement, application release and runtime continuity.
Do not claim one active production Strategy from this source-only step.
No automatic ExecutionPermission ON, mainnet opening, new LIVE-arm, Exchange
mutations, historical PAPERS/REAL rewrite or change to existing ExitPlan.
Pending PAPER and REAL Exit continuity is a mandatory gate before the eventual
production transition. Independent Observer continuity faults remain open and
are not auto-resolved by this configuration change.


## 2026-10-21 R1 one-Strategy/five-instrument production transition — RUNTIME VERIFIED

OWNER DECISION and applied result: one independent R1 Strategy over APTUSDT,
ARBUSDT, DOTUSDT, INJUSDT and LTCUSDT, both LONG/SHORT, one whole-plan
EntryPlan/ExitPlan and one dedicated ACTIVE TradingAccount binding. This section
supersedes the SOURCE-ONLY / NOT APPLIED status in the earlier dated checkpoint;
the historical individual Strategy/EntryPlan/ExitPlan lineage is unchanged.

CHECKED HERE 2026-10-21 approx 10:53–10:57 UTC on server robot:
- Verified installer job `job_b98d01e75f28` (release 10a61fb874adc032c2c4a371dd36bd54abee21fc)
  and follow-up installer job `job_f6e7e72d7fec` (release
  `cc52f0c2faa6fa342e6f40c64896971da63329d4`) both returned exit_code=0.
  The latter had exact-commit, runtime-schema, trading-control invariance, and
  Exchange-to-DB reconciliation PASS, with rollback backup checkpoint retained.
- Independent, quiesced-Observer, actor-scoped DB transaction applied from the
  verified cc52 runtime by actual DB role cripta:
  `activation-be482d99252b4055b020a84fef8e2054`, Strategy
  `r1_five_symbols`, version `1.0-five-symbols-20261021`.
  It disabled exactly five historical R1 activations and five legacy REAL
  ExecutionPermissions, then created one StrategyCard, one EntryPlan and one
  ExitPlan. Mainnet was OFF; no REAL execution or new OWNER ARM was triggered.
- The initial separate binding SQL invocation encountered an actual PostgreSQL
  schema-type mismatch (`control.execution_gates.enabled` is smallint,
  not boolean), rolled back its own transaction and left the successful
  Strategy cutover intact. GitHub PR #136 corrected the SQL to `enabled=0`,
  passed CI, and merged. The postgres-actor migration was run only after
  exact GitHub/main/source SQL blob agreement was proven
  (`d8b2bb308ec6884c669d2412c471ecda86aca189`); `BEGIN; DO; COMMIT`
  returned success.
- Production read-only PostgreSQL verification: ONE enabled StrategyActivation
  (`r1_five_symbols`), ONE `ACTIVE` StrategyExecutionBinding with
  execution_leg/role `PRIMARY` to the ONE ACTIVE MAINNET TradingAccount,
  five exact configured symbols, zero enabled ExecutionPermissions
  (10 historical permission records all OFF), global mainnet=0
  (reason `private WS reconnect: verification pending`).
- Universal Entry Observer fresh status:
  `RUNNING`, `observer_ready=true`, `active_strategies=1`,
  `active_entry_plans=1`, `strategy_monitors=10`,
  symbols APTUSDT/ARBUSDT/DOTUSDT/INJUSDT/LTCUSDT, loaded
  `cc52f0c2faa6fa342e6f40c64896971da63329d4`; observed_at
  2026-10-21T10:56:53.816516Z.
  Universal Exit, Lifecycle Supervisor and Private Runtime were `active`
  with `NRestarts=0` at checked service snapshot.
- Historical PAPER lineage parity before and after cutover:
  28 positions exact-ID/Strategy/activation/EntryPlan/ExitPlan MD5
  `10dc31b5b91ebcc6fa64a8f8cb41e00f`;
  48 orders same lineage MD5 `cb715d9c28a2bc77bf41b27be6b05cfb`.
  No legacy PAPER row was reparented; these are lineage checksum witnesses,
  not a full immutable financial-data checksum.
- No hot REAL positions/orders, pending PAPER orders/positions, unreleased
  capital reservations or slot claims at pre-cutover checked snapshot.
  Existing-position live Exit takeover is NOT VERIFIED by this flat-account
  cutover, and no Exchange order was issued.

Status distinction:
`R1_STRATEGY_MODEL_IMPLEMENTED=YES`;
`R1_MONITOR_RUNTIME_BEHAVIOR_VERIFIED=YES` (one whole-plan, ten causal lanes);
`R1_ACCOUNT_BINDING_DB_VERIFIED=YES`;
`R1_REAL_ARM_READY=NOT VERIFIED`;
`MAINNET_GATE=OFF`;
`OWNER_ARM=NOT PERFORMED`.
The later GitHub/source HEAD may include documentation/research and the binding
SQL-only commit, which differs from the application LOADED_COMMIT above.
Source synchronization is not application deployment; real-arm exact release
composition remains separately gated. This checkpoint does not close existing
independent OI30S/trade-continuity observer faults or solve all account-scoped
Entry/Exit architecture gaps.


## 2026-10-21 Observer publicTrade HTTP truncation recovery — DEPLOYED / SCOPED RUNTIME VERIFIED

CHECKED HERE, host `robot`, during the 2026-10-21 UTC release sequence.
A persistent fault record on 2026-10-21T10:19:48Z proved that an otherwise
bounded `/v5/market/recent-trade` audit encountered an `http.client.IncompleteRead`
for APTUSDT and failed immediately without using its existing second attempt.
Owner-requested repair preserved the 4-second per-symbol total budget and
two attempts, adding bounded retry for response-body `IncompleteRead`,
`RemoteDisconnected`, and `ConnectionResetError`. Persistent failures
still raise `ContinuityNotProvable`; no OHLC/volume/trade/OI data is imputed.

Implementation: GitHub PR #138 with dedicated read()-raised truncation,
persistent truncation and disconnected transport regression tests.
CI: quality Linux full, Windows 3.12, Windows 3.13 and Unix archive,
plus observer lifecycle race, inbox PostgreSQL and R1 parity checks PASS.
The initial deployment request for commit
`820df9f8571312fc2695c1ecd81c53694d6b7d90` returned
`NOT STARTED` with installer error `remote main differs from requested
release commit` after an unrelated research-only GitHub main update.
No runtime switch or migration occurred from this aborted request.
After source-sync and exact main/tree verification, successful standard
installer job `job_0a149834e6e2` loaded application release
`aef533b154945e0b2871571796a75848c3f77ebd` on top of
`cc52f0c2faa6fa342e6f40c64896971da63329d4`.
Confirmed from job output:
`exit_code=0`, `DEPLOY_EXACT_VERIFIED_COMMIT=PASS`,
`RUNTIME_SCHEMA_MIGRATION=PASS`, `RUNTIME_SCHEMA_CONTRACT=PASS`,
`TRADING_CONTROL_UNCHANGED=PASS`,
`POST_DEPLOY_EXCHANGE_TO_DB_RECONCILIATION=PASS`,
`GATE=0`. Rollback checkpoint retained at
`/data/cripta/script_archive/release_backups/20261021_130448_cc52f0c2faa6fa342e6f40c64896971da63329d4_to_aef533b154945e0b2871571796a75848c3f77ebd`.

RUNTIME LIVENESS VERIFIED: observer, Exit consumer, Lifecycle Supervisor,
private runtime all active with NRestarts=0 at checked snapshot;
`/proc/3810186/cwd`, `/proc/3810194/cwd` and `/proc/3810140/cwd`
all resolved to the exact new installed release.
RUNTIME BEHAVIOR VERIFIED (limited): fresh observer status
`RUNNING`, `observer_ready=true`, 1 active R1 Strategy
(`r1_five_symbols`), 1 EntryPlan, 10 symbol×direction monitor lanes,
`facts_received=1239`, loaded source commit `aef533b...`
at 2026-10-21T13:08:43Z.
Post-deploy DB: one PRIMARY ACTIVE StrategyExecutionBinding to the
single MAINNET TradingAccount, zero hot real positions/orders,
`mainnet=0`, and NO fault logged with source release `aef533b...`
at sampled read.

Historical durable Observer faults remain OPEN=5 (RESOLVED=74):
2 transient REST timeouts (old release), 1 REST IncompleteRead
(old release), 1 OI30S MISSED historical slot and 1 DOTUSDT mirror
recovery missing three exact execIds. These facts are NOT erased or
automatically resolved: OBS §4 requires exact operator/owner resolution
with reason/time/audit, and historic missing OI/trades cannot be
declared reconstructed without verified complete original source.
A healthy new epoch does not prove replay or repair the old gap.
Future retry performance and real open-position Exit takeover
are NOT CHECKED HERE, nor does the successful deploy authorize REAL Entry.
No new execution permission or OWNER ARM occurred. GitHub/source HEAD
may advance via other commits after this LOADED_COMMIT; such metadata
changes do not constitute installed trading runtime update.


## 2026-10-21 historical Observer fault resolution — APPLIED / RUNTIME CHECKED HERE

CHECKED HERE at 2026-10-21T14:12:14.632601Z on host `robot`,
before this documentation-only publication:
`REMOTE_HEAD=fe16d61717ecd3463291305d85d090e38b3bdc52`;
`SOURCE_HEAD=fe16d61717ecd3463291305d85d090e38b3bdc52`;
`INSTALLED_COMMIT=LOADED_COMMIT=aef533b154945e0b2871571796a75848c3f77ebd`;
`OPERATIONAL_DELTA_COMMIT(S)=NONE VERIFIED HERE` is **not asserted**,
because independent full-path live operational-delta scan was not performed.
Later GitHub/source documentary or research commits are not deployment.

Explicit owner continuation after a specific five-fault closure question
authorized historical resolution, not data reconstruction or any trading
authorization. One guarded transaction ran canonical
`resolve_observer_runtime_fault()` under actual Unix/DB actor `cripta`
through the approved SentinelX rail. It proved exact five OPEN IDs,
no new faults from loaded release, fresh `RUNNING` observer readiness,
one active Strategy / EntryPlan / ten directional lanes, mainnet=0,
and used `FOR UPDATE` plus all-or-nothing post-update assertions.
No filesystem mutation, root-run trading workflow or unauthorized
privilege change occurred.

Exact five resolved historical fault IDs:
- `observer-fault-2eaa63d221ec1109ef83b3a98bf74b3d`:
  OI30S slot `oi-slot-30s-59750730` MISSED, **NOT_RECOVERED**.
- `observer-fault-517218b0c40aadac71766cbd80fe159e`:
  LTCUSDT publicTrade REST timeout, historical epoch NOT_COMPARABLE.
- `observer-fault-f791a975814bfd3682d77022fe69a875`:
  DOTUSDT publicTrade REST timeout, historical epoch NOT_COMPARABLE.
- `observer-fault-4c5b1c619daa1e56bcd5819a8ee4bef7`:
  DOTUSDT missing exactly 3 REST-proven publicTrade execIds,
  **NOT_RECOVERED**, historical epoch NOT_COMPARABLE.
- `observer-fault-59e719946075f54a59045c2267664a57`:
  APTUSDT HTTP IncompleteRead, historical body NOT_RECOVERED;
  bounded retry fixed in deployed PR #138.

Original `detected_at`, `error_message`, `exact_ids`, source release and
historical detail were retained. Each row now has `state=RESOLVED`,
common `resolved_at=2026-10-21T14:12:14.632601Z`,
`last_resolved_by=owner-approved-chat-2026-10-21`, and a separate
`last_resolution_reason` explicitly preserving NOT_RECOVERED / old
NOT_COMPARABLE data. This is operator incident closure, NOT retroactive
continuity parity, replay or missing historical data backfill.

Independent SELECT after commit:
`runtime.lifecycle_faults` for the Observer fault code:
`OPEN=0; RESOLVED=79` (previously OPEN=5 / RESOLVED=74);
**zero OPEN all lifecycle fault codes**, **zero OPEN release-arm incidents**.
`r1_five_symbols` remained the sole active StrategyActivation with one
ACTIVE PRIMARY TradingAccount binding and zero enabled REAL permissions.
`control.execution_gates.mainnet=0`, reason
`private WS reconnect: verification pending`.
Observer readback at 2026-10-21T14:12:47.723019Z:
`RUNNING`, ready=true, one EntryPlan, ten monitoring rows,
`facts_received=88776`, exact loaded release `aef533b...`.
An additional `systemctl show` request was blocked by the **OpenAI
upstream tool-security gate**, so no additional service-liveness assertion
is made from that call; prior service liveness and current fresh Observer
behavior remain separately evidenced.

No execution permission, LIVE-arm, mainnet gate, Exchange order,
Strategy policy, historical PAPER trade row or account binding was
changed by incident closure. Current private-WS reconnection readiness,
real-order admission and open-position Exit takeover are independently
**NOT VERIFIED HERE**. Historical gaps remain excluded from claims of
proven continuous historical observation.


## 2026-10-21 R1 unified MICRO_LIVE financial envelope — OWNER DECISION / NOT ARMED

The owner explicitly confirmed 10 USDT per position for each of the five
configured APT/ARB/DOT/INJ/LTC coins, 1x leverage, an aggregate simultaneous
R1 position/reservation/pending-entry envelope of at most 50 USDT on the
one dedicated TradingAccount, and exchange-confirmed -10% catastrophic SL.
This is TC §7.5.1 financial-policy approval, **not** authorization to arm LIVE.

CHECKED HERE (read-only 2026-10-21 after owner decision):
`REMOTE_HEAD/SOURCE_HEAD=0a9523e411e756e862904a8d60a59e810a60f2b7`;
`INSTALLED_COMMIT/LOADED_COMMIT=aef533b154945e0b2871571796a75848c3f77ebd`.
Private WS `connected`, trade WS `authenticated-locked`, identity READY.
Current latest COMPLETE AccountStateGeneration is PROVEN, positions=0,
orders=0, all five mode refs ONE_WAY/positionIdx=0/fresh at sampled time.
One active `r1_five_symbols` StrategyActivation and one ACTIVE dedicated
PRIMARY StrategyExecutionBinding; `control.live_arm_sessions ACTIVE=0`,
new unified Strategy LIVE-arm evidence rows=0, `mainnet=0`.

FINDING: historical `operations/connectivity/private_runtime.py`
`restore_r1_gate_after_verified_reconnect()`, Dashboard
`_u6_prepare_r1_prearm_evidence()` and
`src/bybit_workbench/r1_micro_live_control.py` still identify the old
five separate immutable R1 Strategy cohort, each with independent 10 USDT
capital and LIVE-arm authorization. They are NOT a valid owner-arm rail
or a proof of aggregate 50 USDT protection for the newly unified Strategy.
The earlier scoped five-Strategy webhook waiver does not transfer.
A separate exact one-Strategy owner-arm / bounded aggregated-capital contract,
full technical evidence and explicit owner arm remain required.

GitHub draft PR #141 prepared a read-only preliminary readiness display.
A subsequent attempt to correct its five separate `strategies` rows
to the one-Strategy/five-instrument structure was blocked by the OpenAI
upstream tool-security gate; it was NOT bypassed. PR #141 remains DRAFT,
NOT MERGED, NOT DEPLOYED; passing CI on its earlier commit does not waive
the semantic incorrectness. The canonical financial parameters are
approved, but `R1_UNIFIED_REAL_ENTRY_READY=NO`; no mainnet gate,
execution permissions, LIVE-arm session or Exchange mutation was changed
as part of this decision.

## 2026-10-21 Coin research history registry / card — OWNER DECISION / NOT IMPLEMENTED

Canonical decision: DOCUMENTATION_INDEX §46, ARCH §51, RESEARCH_COMPUTE §23, GLOSSARY §35. Required future state: durable per-exact-instrument research records with readable numerical economics and versioned parameters; coin-card summary + chronological read-only research history, independent of raw archive purge.

Current evidence checked: GitHub main canonical docs and Dashboard source operations/dashboard/index.html and operations/dashboard/app.py inspected on 2026-10-21; operational coin list and research runs screen exist, but neither proves the requested durable InstrumentResearchRecord store, API or individual history in coin card. **IMPLEMENTED=NO; DEPLOYED=NO; RUNTIME BEHAVIOR VERIFIED=NO; DB/API/UI NOT CHECKED HERE.** Do not import research results into StrategyCard, create live mutations or claim prior existing per-symbol research history has been backfilled. Future implementation needs exact owner/writer/store, restore/retention/fee-schema/identity/QC, read-model and independent release tests. Historical runs require evidence-QC before ingestion.

## 2026-10-21 R1 unified 10/50 USDT atomic capital ceiling — DEPLOYED, SCOPED VERIFIED

OWNER DECISION: TC §7.5.1 approves a single R1 Strategy on APT/ARB/DOT/INJ/LTC
with 10 USDT per position, aggregate committed exposure <=50 USDT, leverage
1x and catastrophic exchange-resident SL -10%. This checkpoint verifies
the **capital reservation admission safeguard**, not a LIVE order.

IMPLEMENTED: GitHub PR #143 merged to main commit
`c17e0e2ee7ade8fc2a1fd4064cdaf0b8bd920a60`, with production
release code `src/bybit_workbench/capital_reservation.py`.
The exact unified R1 identity and version (`r1_five_symbols`,
`1.0-five-symbols-20261021`) receive a dedicated account- and
Strategy-transaction-scoped advisory lock. The port requires 10 USDT stake
and sums **all non-RELEASED reservations** of the same R1 Strategy,
including CONSUMED open positions, DISPATCHED/pending and
RECONCILIATION_REQUIRED states. It also rejects unproven identity/currency
or a reservation on an unexpected account, and additionally preserves
the existing account-available-capital/physical-slot admission.
Old/different Strategies are not reparented or granted permission.

TESTED: disposable PostgreSQL CI PASS (62 tests), including one test
with SIX concurrent R1 10-USDT admission requests and 100-USDT account
capacity; exactly FIVE admitted and sixth rejected. It verifies idempotence,
CONSUMED still counts against 50, RELEASED frees 10, invalid 11 USDT rejected.
All Linux/Windows quality tests PASS; initial Windows mypy objection was
fixed and the final exact PR head was fully green.

DEPLOYED / CHECKED HERE: Canonical installer job
`job_59273361c998` returned `exit_code=0`.
Exact loaded app release
`c17e0e2ee7ade8fc2a1fd4064cdaf0b8bd920a60`,
from baseline `aef533b154945e0b2871571796a75848c3f77ebd`.
Installer markers:
`DEPLOY_EXACT_VERIFIED_COMMIT=PASS`,
`RUNTIME_SCHEMA_MIGRATION=PASS`,
`RUNTIME_SCHEMA_CONTRACT=PASS`,
`TRADING_CONTROL_UNCHANGED=PASS`,
`POST_DEPLOY_EXCHANGE_TO_DB_RECONCILIATION=PASS`,
`GATE=0`. Rollback backup checkpoint at
`/data/cripta/script_archive/release_backups/20261021_172214_aef533b154945e0b2871571796a75848c3f77ebd_to_c17e0e2ee7ade8fc2a1fd4064cdaf0b8bd920a60`.

Observed systemd `active`, `NRestarts=0` for Private Runtime,
Universal Entry Observer, Universal Entry Consumer, Lifecycle Supervisor,
Universal Exit Consumer; the sampled five actual `/proc/PID/cwd`
all resolved to the new exact release. Fresh Observer status:
RUNNING, ready=true, `active_strategies=1`, `active_entry_plans=1`,
10 symbol/direction lanes, loaded source commit c17e0e2,
facts_received=581 at 2026-10-21T17:26:32.815514Z.
Production PostgreSQL: `mainnet=0`, reason
`private WS reconnect: verification pending`;
sole R1 StrategyActivation + one ACTIVE PRIMARY DEDICATED_STRATEGY
TradingAccount binding; zero enabled ExecutionPermissions, zero ACTIVE
LIVE-arm sessions and zero hot positions/orders.

RUNTIME BEHAVIOR VERIFIED: service liveness/loaded identity and Observer
monitor continuity, plus installer reconciliation. The 50 USDT limit
was verified under disposable PostgreSQL concurrency; with mainnet OFF and
no open REAL trades in production, **real Exchange order admission with
50 USDT saturation is NOT VERIFIED HERE**, and no order was sent.

IMPORTANT role note: `cripta` **must not** be a member of
`cripta_entry_binding_locker`, by design of
`operations/sql/20261018_strategy_execution_binding_lock_v1.sql`.
The installer emitted a role-grant warning, but read-only production
evidence confirms role membership=false and
`lock_strategy_execution_binding(text)` SECURITY DEFINER owned by
`cripta_entry_binding_locker`, EXECUTE privilege for `cripta`=true.
Do not turn this expected isolation into an unauthorized GRANT.

Current GitHub/source HEAD may advance beyond c17e0e2 with research/docs
commits after this release; record `REMOTE_HEAD`, `SOURCE_HEAD`,
`INSTALLED_COMMIT` and `LOADED_COMMIT` separately. No
`SOURCE_LIVE_IDENTITY=PASS` or READY_FOR_OWNER_ARM is implied by this
checkpoint; independently verify all operational deltas/equivalence.
Outstanding: draft PR #141 still models five per-symbol entries in its
read-only `strategies` projection; the attempt to repair that PR was
blocked upstream by OpenAI and was NOT bypassed, merged or deployed.
A correct one-Strategy owner-arm implementation, critical fault delivery
evidence and a separate explicit owner REAL arm remain REQUIRED.

## 2026-10-21 InstrumentResearchLedger Git JSON — OWNER STORAGE DECISION / PENDING RELEASE

Owner explicitly approved one Git-versioned JSON owner: `operations/dashboard/instrument_research_catalog.json` in GitHub `PH1119057/cripta:main` (ARCH §51, INDEX §48, RESEARCH_COMPUTE §23). PR #145 is **DRAFT / REVIEW IMPLEMENTATION** with 30 historical five-coin/six-scenario research candidate records, prototype read-only Dashboard card/API and tests; branch candidate is **NOT CANONICAL REGISTERED** until merge of exact reviewed release. Publication needs exact record QC/identity/provenance and audited append/corrections, independent durable backup/export/restore, and full dashboard release checks. **STORAGE DECISION=OWNER APPROVED; CODE IMPLEMENTED IN PR=YES; MERGED/DEPLOYED/RUNTIME VERIFIED=NOT CHECKED HERE / NOT CLAIMED**. No PostgreSQL migration, trading policy, LIVE arm or Exchange mutation is implied.

## 2026-10-21 Coin research history merge checkpoint — SOURCE VERIFIED / RUNTIME NOT VERIFIED

CANON owner decision: ARCH §51, RESEARCH_COMPUTE §23, INDEX §48, sole durable compact store: operations/dashboard/instrument_research_catalog.json at GitHub PH1119057/cripta:main.
PR #147 MERGED (squash commit e0058ef8bb758c531ad2afa929c4fc665dbde1ea), all seven PR CI workflows passed. 30 records (5 instruments × 6 medianband Entry/Exit scenarios), exact canonical Bybit LINEAR InstrumentIdentity, individual after-fee TP/protection/hard-stop counts, net USDT, trace hashes, OOS NOT VERIFIED and historical lookahead. Authenticated read-only Dashboard API/card source is in main; Draft PR #145 CLOSED without merge.

SOURCE REGISTERED=YES; TESTED=CI PASS; INSTALLED/LOADED/DASHBOARD API/UI/RESTORE VERIFIED=NO / NOT CHECKED HERE; no real-money equivalence. During post-merge server-service preflight, OpenAI upstream tool-security blocked a SentinelX request (BLOCKED_UPSTREAM_OPENAI) before deployment; no bypass or repeated rejected command. No installer job, deploy, restart or Exchange mutation was executed by this task. Runtime identity requires fresh permitted read-only evidence.

Archive purge remains prohibited until independent compact-catalog backup/export+restore and hash QC PASS; checkout sync alone is not backup. A future full authenticated Dashboard API release requires exact Git SHA, approved actor/path and sandbox preflight, rollback, full release gate, runtime/UI behavior evidence and no LIVE rearm. No trading policy changed.
# 38. Git workstream housekeeping / legacy worktree retention — CHECKED HERE 2026-10-22

Датированный операционный checkpoint, не торговая политика и не новый канон ownership. Единственный authority — GitHub `PH1119057/cripta:main`; Git/process owner — DEVELOPMENT_RELEASE §50, межчатовое продолжение — §50.4. Подтверждающие run IDs, SHA и exact inventory: [Issue #153](https://github.com/PH1119057/cripta/issues/153), вспомогательное evidence, не источник правил.

**GitHub CHECKED HERE:** `REMOTE_HEAD=2ebcd2572d15997cdc6607506c28ee0d0794fafe` — pre-publication snapshot до merge этого документа. Required ruleset `protect-main-workstreams` = Active, `OPEN_PR=0`; оставалась **41 remote branch**. Две owner-triggered Actions waves: [#39804384754](https://github.com/PH1119057/cripta/actions/runs/39804384754) удалила 91 ref, [#39810579920](https://github.com/PH1119057/cripta/actions/runs/39810579920) — 56; **147** удалений сверены с GitHub ref list. Две служебные полностью merged branch references PR #154/#155 ещё ожидают ручного удаления владельцем через GitHub UI. Количества являются только фактом на указанную дату, а не бессрочным «сейчас».

**Server CHECKED HERE:** ранее read-only подтверждён `SOURCE_HEAD=2ebcd2572d15997cdc6607506c28ee0d0794fafe`; source-sync не равен deploy. Зарегистрированы 110 `git worktrees`: 1 source checkout `main` и 109 сохранённых исторических. У 49 зафиксирован WIP (tracked/untracked), у 60 обычных Git-изменений не обнаружено; 42 из них выделены как кандидаты на будущую проверку. Git-ignored scan неполный (39/42 попыток с timeout), активные consumers/ignored outputs **NOT FULLY VERIFIED**. Ни один серверный worktree не удалялся.

**Backup CHECKED HERE:** `/data/cripta/github_cleanup_archive/20261022` содержит restore-tested копии 186 прежних GitHub HEAD, 110 локальных Git HEAD, 49 dirty worktree overlays (192 modified tracked paths, 50 ordinary untracked, 49 patches). Объекты, контрольные суммы и пробное восстановление проверены. Это **same data-disk**, не offsite disaster recovery; ignored files и внешние datasets не объявляются полностью сохранёнными. Не путать backup cleanup с target `ARCHIVE_ROOT=/data/cripta/script_archive` по INDEX §17.11.

**Owner operational decision:** незавершённая физическая уборка не блокирует новые scoped Research/Core/Docs задачи. При этом обязательно DEVELOPMENT_RELEASE §50.4 task discovery: нельзя присваивать неоднозначный worktree, reset/purge или повторно запускать неизвестный job. Issue #153 остаётся `OPEN` как **неблокирующий backlog**. `SERVER_WORKTREE_DELETE=NOT STARTED`; `INSTALLED_COMMIT/LOADED_COMMIT/RUNTIME BEHAVIOR=NOT CHECKED HERE`; trading runtime/DB/LIVE действия этой уборкой не производились.

## 2026-10-26 R1 retirement and MAIN/SUB onboarding — CHECKED HERE / PARTIAL BLOCKER

OWNER DECISION: R1 no longer qualifies as a current Strategy or target for Universal Entry tests; trading contract history remains historical evidence (TRADING_CONTOUR §1.10, INDEX §56). Checked on production `robot`: `StrategyDashboardStore.set_activation_enabled_cas` successfully set the sole `r1_five_symbols` activation `enabled=false`, `disabled_at` populated; subsequent Universal Entry Observer status `IDLE`, `active_strategies=0`, `active_entry_plans=0`. The R1-dedicated historical binding is not silently reassigned to a new Strategy. No new Strategy or REAL arm authorized.

**Source/runtime evidence before this documentation publication:** GitHub main, source checkout, runtime and research tooling loaded `978654f3e1e0a994a204dc2efd198088d7e00554` (SUB independent parent UID gate correction via PR #204, installation job `job_3397fe7c07b1` completed with exit 0, schema/reconciliation checks PASS). Mainnet=0, real execution permissions 0, active LIVE-arm sessions 0, and no live hot positions or orders. Source sync is not an additional deploy. This documentary merge will advance REMOTE_HEAD separately.

**SUB registration:** authenticated Bybit signed `/v5/user/query-api` proves independent Unified SUB, private credentials stored encrypted, unique internal TradingAccount and AccountConnector entered atomically, parent internal link NULL per ARCH §49.7, individual systemd instance environment root:cripta 0640 and runtime-state directory cripta:cripta 0750 prepared. Independent signed Bybit wallet/position/order reads confirmed total and available equity `21.971906 USDT`, zero open positions and zero active orders; response lists no withdrawal/transfer permissions. Provider UID/credentials not published here. Identity/schema status initially READY.

**New hard blocker (Issue #205):** the independent SUB private runtime crashes during `startup_live_safety → reconcile → upsert_wallet`, PostgreSQL `UniqueViolation wallet_latest_pkey (singleton=1)`. Runtime `wallet_latest` and hot positions/orders retain global legacy primary keys alongside account-scoped unique indexes, so account isolation is not proven for two concurrently running writers or account-scoped readers. SUB systemd unit transitioned to `failed` after 3 restarts; do not restart/retry or drop legacy PK until all affected writers/readers, migrations, legacy identities, backup/rollback and multi-account parity are repaired/reviewed. `SUB_REGISTRY=IMPLEMENTED`; `SUB_RUNTIME_LIVENESS=FAILED`; `TWO_ACCOUNT_ENTRY_BEHAVIOR=BLOCKED`.

**MAIN identity:** live MAIN private WS works; original MAIN registry `external_account_ref` is NULL and Lifecycle Supervisor reports `REGISTERED_BYBIT_UID_MISSING`. Fresh signed MAIN UID confirmation/registry repair remains NOT COMPLETED. Earlier combined credential diagnostic failed OpenAI upstream security twice; no repeated blocked call or workaround authorized. MAIN/SUB are not ready for two real Entry attempts; future full readiness and owner approval are independent of this checkpoint.

No Telegram/multi-user product implementation, destructive DB migration, Exchange mutation, new LIVE arm or server installation was performed in this documentation-only update.


## 2026-10-31 P90 recovery / runtime-release retention — OWNER DECISION / IMPLEMENTATION PENDING

CHECKED HERE on production host `robot` before implementation of this retention:
exact GitHub/source/installed/loaded runtime was
`09ac129b1c57e0994f48ad1abb2807a3d5a825a9`; mainnet gate=0,
enabled execution permissions=0, active generic/account LIVE-arm sessions=0.
Universal Entry Observer was `RUNNING / observer_ready=true`; MAIN and SUB
Universal Entry consumers reported fresh `READY` health on the exact release.
`P90_REAL_V3_PREARM_EVIDENCE=PASS` returned
`PREARM_TECHNICAL_READY` for 2 Strategies / 2 TradingAccounts / 5 symbols,
with `owner_arm_approval_recorded=false` and `exchange_mutation=false`.
No OWNER ARM or Exchange mutation is authorized by this checkpoint.

Storage finding:
- System SSD/root is physically 20 GiB and remained 100% used with only about
  53 MiB free after bounded APT-cache and stale pytest-temp cleanup;
- `/srv/cripta/runtime/releases` contained 83 direct-child immutable exact-SHA
  release directories, about 4.956 GiB total;
- current `09ac129b...` plus immediate previous `cab795e4...` consumed only
  about 125 MiB; the other 81 historical runtime artifacts consumed about
  4.831 GiB;
- all 83 direct children matched exact 40-hex directory naming and none was a
  symlink at the checked checkpoint;
- PostgreSQL `pg_wal` was small relative to the root pressure; an independent
  observer SQL temp-sort defect was repaired in release `09ac129b...`, and a
  sampled healthy epoch showed `PG_TMP_BYTES=0`.

OWNER DECISION 2026-10-31:
`/srv/cripta/runtime/releases` retains the current installed release plus
exactly one immediate previous deployed release. Older canonical runtime release
artifacts may be deleted only by the verified post-success retention pass
defined in DEVELOPMENT_RELEASE §14.1.1. The previous generation is the exact
`EXPECTED_BASELINE_COMMIT`, not a timestamp/mtime guess. Unexpected
noncanonical entries block prune fail-closed. This decision does not extend to
Research tooling, Dashboard UI bundles, rollback/system backups, Git worktrees
or PostgreSQL data.

Status at this documentation commit:
`CANON=UPDATED IN CHANGESET`;
`IMPLEMENTED=NO`;
`DEPLOYED=NO`;
`RUNTIME VERIFIED=NO`.
Implementation must follow Git-first cross-contour release with
`owner-approved-cross-contour`, tests, verified deploy, bounded prune audit,
disk verification and fresh P90 pre-arm evidence. LIVE remains OFF.

## 2026-11-02 Generic REAL gate readiness — OWNER DECISION / SOURCE WIP / NOT DEPLOYED

Issue #343; draft PR #344. Owner requires one friendly authenticated operation to recover ordinary inactive required services, verify the complete REAL contour and either reach READY_FOR_OWNER_ARM or show an actionable BLOCKED reason, without routine manual server administration. Architecture/release terms are ARCH §52, DEV §51, GLOSSARY §40.

CHECKED HERE before implementation: GitHub/main and production source baseline were `ba0df328c4fa52fa211af5e3ec22688476b1ae1f`; source checkout clean. SUB `cripta-lifecycle-account@ta-853ac5fcd58185697396d33cd57459fa.service` and `cripta-account-position@ta-853ac5fcd58185697396d33cd57459fa.service` were `inactive`, configured `User=cripta Group=cripta` with account-scoped `ReadWritePaths`. Read/write/traverse access to their existing state roots was separately checked as actor `cripta` and passed; SentinelX actor EACCES on those paths was not treated as service-user failure.

Source WIP branch `cross/generic-real-gate-readiness-343-20261102` first introduced a pure no-I/O generic service planner and tests. Initial GitHub `trade-lifecycle-postgres` succeeded; `quality` correctly rejected three new Ruff diagnostics and the branch fixed them in commit `635c2b94f45dc619975e85e82e497591472b0e44`. This checkpoint does not claim later CI or implementation completion.

Target privileged broker actor/path contract is now canonical in DEV §51 but **not yet installed/proven on production**. No service start/restart, DB migration, Exchange mutation, execution permission, OWNER ARM or mainnet gate change is authorized by this documentation checkpoint. `IMPLEMENTED=PARTIAL SOURCE WIP`; `DEPLOYED=NO`; `RUNTIME BEHAVIOR VERIFIED=NO`.

## 2026-11-04 Stable Control Core / Surgical Change Rule — OWNER DECISION / CANON UPDATE ONLY

Issue #413. Владелец зафиксировал новый обязательный development/architecture
принцип: работающий код не переписывается без доказанной необходимости; один
дефект исправляет только доказанный owner минимальной физической поверхностью.
Стратегии должны подключаться к универсальному движку как отдельные immutable
StrategyCard/Plan contracts и не менять Stable Control Core.

Canonical target:
- ARCH §53 — Stable Control Core как protected deterministic control-plane
  kernel, не новый торговый слой;
- DEV §52 — Surgical Change Rule, scope lock, запрет opportunistic refactor,
  mandatory diff audit и regression/preservation tests;
- GLOSSARY §41 — точные термины Stable Control Core / Protected Surface /
  CORE_CONTRACT_VERSION.

Эта документационная фаза не утверждает существующую реализацию Stable Core и
не переносит ownership молча. Следующий этап — read-only inventory всех
текущих writers/owners runtime-control state и mapping каждого writer к
canonical transition. Только после этого допускается bounded implementation
phase отдельными surgical changesets.

Статус:

```text
OWNER_DECISION=YES
CANON=UPDATED_IN_CHANGESET
IMPLEMENTED=NO
DEPLOYED=NO
RUNTIME_LIVENESS_VERIFIED=NO
RUNTIME_BEHAVIOR_VERIFIED=NO
OWNER_ARM_CHANGE=NO
MAINNET_GATE_CHANGE=NO
EXCHANGE_MUTATION=NO
```

## 2026-11-04 Runtime availability split / bounded self-recovery — OWNER DECISION / CANON UPDATE ONLY

Issue #415, продолжение #413.

Read-only Phase 1 inventory установил:
- current `mainnet gate` имеет несколько независимых writers/semantics;
- runtime guard при transient health fault может закрыть gate, сохранив P90
  permissions/generic/account arms ACTIVE;
- после восстановления health incident может RESOLVE, но P90 gate автоматически
  не возвращается; PREARM при этом требует zero permissions/arms;
- current Service Start Broker поддерживает только START inactive unit;
- current systemd restart policy реагирует на process failure, но нет
  behavior-level `WatchdogSec`/notify contract для active-but-unhealthy service.

Canonical target теперь определён ARCH §54, TC §4.12, DEV §53, GLOSSARY §42:
explicit OWNER authorization отделяется от machine-owned TECHNICAL_READY;
automatic technical resume допускается только для того же exact authorized
scope после полного recovery evidence; deploy/release change, owner DISARM,
ambiguous Exchange mutation/unknown exposure и другие hard-safety conditions
не auto-resume.

Existing StrategyPosition/Exit/reconciliation сохраняют ownership независимо
от NEW Entry technical block. Runtime Recovery Supervisor/Recovery Broker —
target capability, не current implementation.

Status:
```text
CONTROL_WRITER_INVENTORY=COMPLETE_CURRENT_P90_SCOPE
CANON=UPDATED_IN_CHANGESET
IMPLEMENTED=NO
DEPLOYED=NO
RUNTIME_LIVENESS_VERIFIED=NO
RUNTIME_BEHAVIOR_VERIFIED=NO
LIVE_CHANGE=NO
```

## 2026-11-04 Scoped Entry admission — OWNER DECISION / CANON UPDATE ONLY

Owner требует, чтобы соответствие Strategy/EntryPlan и текущая возможность
исполнения определяли новые Entry. Независимый historical defect/repair,
severity label, unread/delivery backlog не должен автоматически запрещать
unrelated входы. Exact contract: TC §4.13, ARCH §55, GLOSSARY §43,
OBS §7.6, DEV §54; навигация INDEX §64.

### Finding из проверенной попытки OWNER ARM

Installed runtime на момент finding:
`c4318bf35cace90136fc20b4188b4eb574091a5d` (PR #437, preparation fix).
Observer RUNNING/ready=true и текущие account/service health checks не
означают полного допуска ARM: текущий prearm producer отдельно требует
`critical_delivery.pending_or_unacknowledged=0`.

Попытка `p90-owner-arm-1793811964585-a0f87c0718c07` 2026-11-04
17:06:04–17:06:40 UTC завершилась BLOCKED:
`CRITICAL fault delivery has pending/unacknowledged items`.
Проверенный pending count1 относился к OWNER_WEBHOOK delivery
`fault-delivery-eccf3bb6bd5c4b0f1d9959248c18f09a`, state
`ESCALATION_REQUIRED`, last_error `OWNER_WEBHOOK_NOT_CONFIGURED`.
Underlying OPEN CRITICAL:
`EXCHANGE_POSITION_OWNERSHIP_INVARIANT_BROKEN`, LTC historical position
`POS-160b35fd93153dada2b1ceb79cf86eb5`, detected11:15:29UTC.
Это устанавливает **путь текущей блокировки**, но не доказывает автоматически
ни безопасность текущего LTC ресурса, ни необходимость общего запрета.

Новая canonical классификация должна независимо доказать current scope/risk;
неопределённая historical close attribution не равна текущей exposure.
Historical data/identity/ACK/incident resolution этим changeset не менялись.
Сам факт появления закрытой сделки в правой панели не является readiness proof.

Отдельный UI finding: beginTimedStatus пишет в ARM status каждую1s,
readiness poll — каждые750ms; два display writers перебивают текст. Требуется
один progress presentation owner и точный blocker, не generic сообщение.

### Implementation status

Документировано раздельное admission/incident решение, minimal affected scope,
полный checklist, preservation matrix и необходимые tests. Installed aggregate
predicate ещё не заменён. Нельзя объявлять новый admission contract работающим
по факту merge docs либо вручную снимать delivery/fault safety checks.

```text
OWNER_DECISION=YES
CANON=UPDATED_IN_CHANGESET
SCOPED_ADMISSION_IMPLEMENTED=NO
SCOPED_ADMISSION_DEPLOYED=NO
SCOPED_ADMISSION_RUNTIME_VERIFIED=NO
HISTORICAL_LTC_REPAIR=NOT_PERFORMED
FINANCIAL_CONTROLS_CHANGED=NO
```

## Trading-contour forensic checkpoint — 2026-11-05
Installed 768b2423. Two successful OWNER ARM gate openings later closed by
release-arm-runtime-guard with REAL_ENTRY_RUNTIME_NOT_READY. Current MAIN/SUB
Entry consumers READY, no positions OPEN. Exact repeated Observer fault:
P90_REAL_NATIVE_ACCOUNT_ADMISSION_NOT_VERIFIED; first 2026-11-04T21:15:23Z,
four occurrences through 22:04:58Z. _real_entry_account_state still queries raw
OPEN CRITICAL and blocks MAIN on historical LTC fault
lifecycle-fault-93d8bec6bc16516377d4e76b4cd5e589 / closed
POS-160b35fd93153dada2b1ceb79cf86eb5; SUB has no such raw veto.
Prearm did not consume that predicate: previous repair fixed notification and
SECOND48 paths but left this actual candidate veto. _on_candidate then raises
instead of recording a negative account decision, poisoning/restarting source;
runtime guard sees ERROR/PREPARING and closes global gate. ROOT CAUSE confirmed
in code and current DB, not a Bybit order rejection. No new trade in forensic.
Operational triple alarm is emitted by gate close/new CRITICAL handler; it is
not necessarily a trade event. Historical incidents remain unchanged.
Target correction TC §4.15 / ARCH §57; source/deploy status must be recorded
separately. Last observed gate CLOSED with retained active OWNER ARM sessions
(DEGRADED), not a verified trading-ready state.

## Gateway-ready release checkpoint — CHECKED HERE 2026-11-05

Baseline installed/source main 8c953d59de47dae58684ab8350eda442503ed2a9.
Approved five-step follow-up; scope ARCH §58 / TC §4.16 / DEV §56.
Read-only preflight: Unix/DB cripta, gate OFF, all93 StrategyPositions CLOSED,
queued/running commands0; readiness SELECT/INSERT/UPDATE granted. Actual postgres
read preflight proves SELECT original candles and CREATE analytics schema.
APTUSDT 5m close2026-11-04T22:05Z original C=.6393 V=16987.93 observed
22:05:00.172217Z; two later approved Bybit REST responses (server times
1793834968459 /1793834969978) agree C=.6394 V=17006.02, unchanged OHL.
No source row/checkpoint was changed by this preflight. Implementation/deployment
and technical readiness must be recorded separately; no OWNER ARM in this task.

## First-fill repair and residual latch checkpoint — CHECKED HERE 2026-11-05

PR447 merge ec4d50e2a498f2241fd669d8e219d389c868bb9f installed01:56:26Z;
independent10:12Z readback: Observer RUNNING/readytrue exact release, gateOFF,
permissions/arms0, MAIN consumerREADY, SUB ACCOUNT_ENTRY_SAFETY_BLOCKED.
The remaining latch is PRIVATE_ACCOUNT_MUTATION_SAFETY_BLOCKED from01:15:39Z.
Owner explicitly ordered market close of DOT. Canonical private executor command
web-clos-DOT-owner-20261105-0144 completed01:43:15.897Z, order
2894c3d0-950d-46d5-8538-c84409d6a553, two Sell executions totaling10.5@0.9562.
Original StrategyPosition POS-6f227934669119e073ee1cc56e7c93e2 is CLOSED;
original Entry order/execution IDs and initial SL/TP evidence retained. No
trailing was installed for that trade; its closure is not proof of fixed Exit.
Existing WS and diagnostic-only latch recovery do not cover this actual fill.
TC §4.17/ARCH §59/DEV §57 define the bounded implementation still required.

## Observer PostgreSQL-first / scoped recovery — OWNER DECISION 2026-11-07, CHECKED HERE 2026-11-07

Новый owner-approved target: ARCH §60, TC §4.18, OBS §7.10,
GLOSSARY §44, DEV §58, INDEX §69. Observer становится техническим
MarketSource/transport/data-repair provider, **не** самостоятельным
global trading authority; read canonical PostgreSQL first, bounded
Bybit Public REST only proven gaps, native exact event journal
for demonstrated Strategy/Exit requirements, signed Bybit Private
position/SL/TP reconciliation first and independent Universal Exit.
No new per-Strategy candle writer, Strategy rule or Exchange writer.

### Exact current evidence, 2026-11-07 06:07 UTC (read-only)

```text
REMOTE_HEAD_PRE_PUBLICATION=ef2ac6460bf5bd75f56fe7b6a112b3852fec271d
SOURCE_HEAD_PRE_PUBLICATION=ef2ac6460bf5bd75f56fe7b6a112b3852fec271d
INSTALLED_COMMIT=ef2ac6460bf5bd75f56fe7b6a112b3852fec271d
LOADED_OBSERVER_COMMIT=ef2ac6460bf5bd75f56fe7b6a112b3852fec271d
OBSERVER_LIVENESS=YES (status file renewed)
OBSERVER_STATE=ERROR
OBSERVER_READY=false
OBSERVER_REASON=P90_REAL_RESTART_SOURCE_LIVE_MIRROR_FIVE_SYMBOL_CURSORS_MISSING
CLOSED_CANDLES_MAX_CLOSED_AT=2026-11-07T06:05:00Z
MAINNET_GATE_ENABLED=0
ACCOUNT_ENTRY_SAFETY_LATCH_COUNT=1
CANON_PR_ONLY=YES
POSTGRESQL_OR_EXCHANGE_MUTATED_BY_CANON_TASK=NO
```

Показанный `REMOTE_HEAD` — датированный снимок ДО
публикации изменений документации, а не claim самоссылочного
SHA итогового changeset. Наличие свежих закрытых свечей
доказывает closed-bar producer liveness, **но не** восстановление
native P90 open-position causal `seq/execId`; состояние
Observer ERROR не означает, что PostgreSQL потерял рыночную историю.
Существующая блокировка TradingAccount и раздельный
Execution/Exit proof остаются видимыми; ничего не очищалось.

### BEFORE / AFTER implementation checkpoint

| Capability | BEFORE установленный release | AFTER owner target | CHECKED HERE |
|---|---|---|---|
| Required market history | Observer warmup, closed bars PostgreSQL, native mirror in memory | manifest → PG-first exact slice → only missing approved Bybit repair → verified common store | Canon target, NOT IMPLEMENTED |
| Native recovery | Old exact seq/execIds checked via newest REST <=1000 + old checkpoints | bounded durable PostgreSQL native event journal, causal atomic checkpoint, authentic gap validation and audit | Native store migration NOT IMPLEMENTED |
| Existing position | Open-P90 restart failure poisons Observer epoch | signed Bybit Private MAIN/SUB reconciliation, StrategyPosition/ExitPlan/MFE/Exit ownership independent of new Entry | NOT IMPLEMENTED |
| Entry admission | General Observer ERROR can close old global gate | only exact mandatory source/account/Execution/Exit proofs, minimal affected scope, existing owner ARM | NOT IMPLEMENTED |
| Runtime observability | Generic ERROR and repeated 2s epoch retries | typed per-data/per-symbol/per-account prepare/blocked/incident, failed scope isolated; durable fault retained | NOT IMPLEMENTED |
| Existing work | Scoped old PRs #471–#483, open PR #484 IPC diagnostics | continue Issue #470/#466/#469 with reviewed compatible branches and tests | #484 NOT MERGED/NOT INSTALLED as of this checkpoint |

**Implementation order:** CANON UPDATE → native/PG migration and
consumer parity → CI/shadow → GitHub exact release → observed runtime
behavior; independent OWNER financial ARM **not requested**. The
source writer, old checkpoint and account safety-capability cannot
be removed until proof of equivalent new consumer path.
```text
OWNER_DECISION=YES
CANON=AFTER MERGE
IMPLEMENTED=NO
DEPLOYED=NO
RUNTIME_LIVENESS_VERIFIED=YES (Observer process/status only)
RUNTIME_BEHAVIOR_VERIFIED=NO (P90 source recovery)
LIVE_CHANGE=NO
```

## Единая витрина MarketSource: план переделки действующих сервисов — OWNER DECISION / PLAN 2026-11-10 (#470)

**Статус:** owner утверждает единый публичный acquisition→PostgreSQL publication→all internal market consumers. Это проект **поэтапной замены**, не runtime evidence. Canon: ARCH §60.5; decision: TC §4.19; producer: OBS §7.10.5; implementation/release gate: DEV §59; GLOSSARY §45; INDEX §72. Точное текущее code/instance status не считать эквивалентом LIVE-ready.

**READ-ONLY evidence 2026-11-10 (GitHub/server):**
- `REMOTE_HEAD=SOURCE_HEAD=a2ddf8cf3866d7ff5b286616970da81f9a28d8cd` (unrelated research change after `9c226c07`); clean source mirror; `INSTALLED_COMMIT=f666dfc16d0a70b12cb371edbaad8826606dee27`. Source sync не deploy.
- Source service `cripta-native-public-trade-source.service`, Observer, Universal Entry/Exit Consumers, Universal Exit Shadow, Private MAIN/SUB, MAYAK, Dispatcher, Position, Lifecycle, Safety — `active/running` по systemd. Liveness не доказывает правильную торговую доставку.
- Recent source delivery status Observer `SOURCE_REPAIR_ONLY`, `observer_ready=false`, native PostgreSQL delivery `CAUGHT_UP` в отдельной read-only проверке. Исторический P90 OPEN-position MFE/Exit и native GAP НЕ VERIFED.
- Issue #470 — один существующий task tracker с семью исходными пунктами; #470/1 native source WS→PG→Observer уже частично исправлен (#552/#553), но не завершена вся parity. Документационный plan **не создаёт** конкурирующий live/source job и не отменяет existing owner priority.

### Service-by-service BEFORE → AFTER

| Service / physical owner | BEFORE (проверенный путь) | AFTER: точная обязанность | Действие и критерий удаления |
|---|---|---|---|
| **`cripta-native-public-trade-source.service` (№9)** | Самостоятельно читает Bybit linear `publicTrade` по WS, пишет original native PG journal/session/cursor; только пять configured P90 symbols | **Общий единственный public MarketSource capture service**: обслуживает union mandatory symbols/topics/instruments, включая native trades без потери, closed candles и другие exact required facts через разрешённые внутренние adapters, пишет canonical typed PG + publication watermark | **РАСШИРИТЬ / переписать** в пределах одного producer owner. Не удалять и не менять ABI работающего writer без §50.5.1 cutover, provider audit и rollback |
| **`cripta-universal-entry-observer.service` (№4)** | Own public WS и in-memory `PublicTradeMirrorBuffer`, REST candle warmup/OI/ticker, уже отдельный native PG delivery в SOURCE_REPAIR_ONLY; Entry Engine + стратегии | **Рыночный PG consumer и Entry-decision processor**: читает только один `MarketPublication` и original referenced rows, own durable consumer checkpoint; сохраняет Engine/Strategy decision ownership и paper/research parity | **ПЕРЕПИСАТЬ входные adapters**. Затем retire только собственный duplicate public WS-mirror, REST market writer/OI fetch и `require_committed` dual-socket race, когда native parity, warmup, OPEN Exit/MFE/restart доказаны. Сам Entry Observer не удалять |
| **`cripta-universal-entry-consumer.service` MAIN + `@ta-...service` SUB (№5–6)** | PG strategy_entry requests, gates/capital/slot/permissions → runtime commands, без собственного Bybit market socket | **СОХРАНИТЬ**, обязать source publication/ref identity и scoped freshness, когда это требуется admission; финансовые права и command ledger прежние | **АДАПТИРОВАТЬ validation**, не сливать с producer и не удалять |
| **`cripta-universal-exit-shadow.service` (№7)** | На L5-3 самостоятельно тянет Bybit Public REST 5m kline; для диагностического mark отдельный ticker; PG position/ExitPlan | **Только PG market publication** с теми же подтверждёнными closed candles/geometry, что и Entry; сохраняет independent ExitDecision ownership | **ПЕРЕПИСАТЬ market reader**, отключить direct public REST лишь после L5-3 parity exact close, 240-bar seed, last boundary/TTL и негативных тестов; сам Exit Engine не удалять |
| **`cripta-universal-exit-consumer.service` (№8)** | PG exit decisions/requests; embedded independent P90 first-fill path: Observer IPC source window либо fallback native PG + Bybit recent-trade REST, отдельно private signed evidence IPC | **Единый PG native source + signed account/position evidence**, P90 postfill/MFE/exact ExitPlan/SET_TRAILING remain fully independent of Entry ARM; complete PG checkpoint | **ПЕРЕПИСАТЬ P90 market-evidence reader** и убрать альтернативный public-price IPC/REST only after OPEN-position first-fill/restart proof. **Private signed IPC оставить**; сам Exit Consumer не удалять |
| **`cripta-private-runtime.service` MAIN + `@ta-...service` SUB (№1–3)** | Signed Bybit Private WS/REST и Exchange REST mutations; PG commands + positions/orders/fills; **параллельные публичные REST** R1 `market/kline` revalidation, P90 `market/tickers` pre-mutation and other public market checks | **СОХРАНИТЬ Execution/account Exchange owner**. Strategy market price/geometry validity из того же MarketPublication/PG с TTL/source identity; подписанный current Bybit account/position/order/SL/TP/fill/venue mutation readback остаётся прямым и независимым | **ТОЧЕЧНО ПЕРЕПИСАТЬ публичные market reads** с обязательным safety parity; ни один private account mutation owner/credential/security gate не переносить и не отключать |
| **`cripta-mayak-v2.service` (№10)** | Собственные spot/linear Bybit publicTrade, orderbook, tickers/OI/funding, allLiquidation WS и public REST; пишет `mayak_v2.*` и `analytics.market_minutes` | **Consumer общей PG market publication + analytical feature producer**; сохранение spot/perp provenance, granular trade flow, orderbook state, OI/funding, ликвидаций и versioned market contexts | **ПЕРЕПИСАТЬ входные collector adapters**, оставить MAYAK analytics owner. Удаление его дублирующих публичных sockets допустимо лишь после полного producer union coverage и feature parity. Не удалять MAYAK как сервис без отдельного capability transfer |
| **`cripta-dispatcher-v2.service` (№11)** | PG from `mayak_v2.*` plus `runtime.wallet_latest/hot_*`; пишет `dispatcher_v2.*` | **СОХРАНИТЬ**: нормализует context / account capacity, связывает с approved source/publication IDs и точными upstream producer commits | **АДАПТИРОВАТЬ lineage/ref**; своего публичного WS нет и удалять нечего |
| **`cripta-dispatcher-v2-context-correlator.service` (№12)** | Passive correlated contexts from PG | **СОХРАНИТЬ** со ссылкой на публикацию; без собственного public feed | Небольшая адаптация provenance / parity, **не кандидат на удаление** |
| **`cripta-position-supervisor.service` (№13)** | PG actual hot positions, MAYAK context и отдельные Bybit Public REST 1m kline/ticker/orderbook | **PG consumer** единой публикации с 1m, ticker/bid/ask, глубиной и freshness; информационное shadow supervision без торговых прав | **ПЕРЕПИСАТЬ public market reader**; убрать собственные REST запросы при доказанной feature quality/TTL; не удалять supervisor monitoring/position state |
| **`cripta-account-position@ta-...service` (№14)** | PG account-state generations + hot positions; sample partial MFE | **СОХРАНИТЬ** как account-local PG consumer, чётко не путать его sampled MFE с доказанным P90 native MFE | Без удаления/рынка; проверить новый publication ref только если он действительно обязателен |
| **`cripta-lifecycle-supervisor.service` и `cripta-lifecycle-account@ta-...service` (№15–16)** | PG ownership + independent signed Bybit Private snapshots and account safety | **СОХРАНИТЬ** независимое доказательство фактических Exchange positions/SL/TP/pending, account-scoped lifecycle health | Прямой **private signed** Bybit не переводить на public MarketSource, это иной authority; проверять status/protection |
| **`cripta-safety-observer.service` (№17)** | Independent authenticated Bybit positions/wallet/orders/time + PG evidence | **СОХРАНИТЬ** независимый signed Exchange truth / safety | Не удалять и не делать PG cache единственным доказательством текущего Exchange состояния |
| **`cripta-m3-trade-analyst.service` (№19) + `cripta-opportunity-tracker.service` (№20)** | Аналитика post-trade/контрфактических возможностей из PG | **СОХРАНИТЬ** как non-trading/read-model consumers с точными publication/lineage ссылками там, где это нужно | Нет доказанной причины удалять; проверить per-capability на стадии read-only inventory |
| **`cripta-dashboard.service`** | Read-only UI/read-model для торгового состояния и аналитики | **СОХРАНИТЬ**, показывать точный per-source/publication lag, missing/stale, native cursor, Exit/Entry readiness | Адаптация интерфейса после PG schema и runtime, без превращения UI в market/Exchange writer |

**Сервисы вне scope этой миграции:** backup/monitoring/jobs/source-sync/release controller/PostgreSQL/nginx и `cripta-bybit-latency.service` как independent telemetry. Они не должны терять функциональность, но не обязаны становиться торговым decision producer. Это не разрешение их выключить.

### Фазы изменения по порядку (и критерии приёмки)

| Этап | Что конкретно меняется | PASS / STOP |
|---|---|---|
| **0. Безопасный baseline / завершение #470/1** | Verify Issue/PR/worktree/job/locks; native five-symbol PG→Observer delivery genuinely caught up, no lost rows; отдельно OPEN-P90 signed protection | Без доказательства старых обязательств не переводить open Exit и не запускать финансовый ARM |
| **1. Полный manifest внешних данных** | Union required symbols/topics по EntryPlan, ExitPlan, live MFE, MAYAK/Dispatcher, Position Supervisor, R1 execution validity; latency/retention/field TTL, exact upstream protocol/owner | Ни один producer или physical reader не выключать при неопределённом capability |
| **2. MarketSource capture/PG schema** | Extend one public producer with registered spot+linear topics, verified 1m/5m/15m/etc closed OHLC, trade/orderbook/ticker/OI/funding/liquidation inputs по manifest; immutable canonical facts and bounded history | PG16 isolated migration+rollback, single-writer proof, original seq/execId/same-seq, no gap/fake events |
| **3. Общая версия витрины** | Transactional `MarketPublication` as-of with source epochs, per-symbol watermarks, field TTL/coverage, referenced immutable rows; committed-event wakeup and durable consumer cursors | Every consumer pins **one publication ID** and reads correct interval; no 1Hz dropped ticks or cross-source mixed unknown state |
| **4. Entry cutover** | Observer Entry geometry and trigger from PG publication only; old own public mirrors no longer decide; consumers read same decision refs | Identical Strategy signals/geometry vs validated frozen facts, 0 double dispatch, restart/catchup parity, per-scope blocks |
| **5. Exit cutover** | Exit Shadow L5-3 REST→PG; P90 postfill native IPC/REST→PG, retain private signed position proof; covered MFE for OPEN | First-fill TRAIL035 command chain + actual signed Bybit protection, negative missing original gap, partial fills, persistence restart |
| **6. Execution market check cutover** | R1 geometry recheck and P90 public ticker check from same PG source at exact clock/TTL; private signed REST continues | Safety equivalence for valid/stale/changed market; no unsafe order/admission bypass |
| **7. MAYAK/Position market adapters** | Replace duplicate spot/linear/REST feeds with common published PG features; Dispatcher/analytics retain derived processing | OI/funding/liquidation/orderbook/flow/quality and consumer history parity over real observation windows |
| **8. Remove only redundant capture paths** | After proven data owner/consumer parity, disable/remove Observer duplicate WS mirror/OI collector, direct public kline/ticker readers in Exit/Position/Execution, MAYAK duplicate capture sockets | No removal of Strategy/Entry/Exit/Execution/Lifecycle/Safety service; no double active public feed owners; release/rollback safe |
| **9. Full release/behavior validation** | CI and isolated PG + code review → protected GitHub main → controlled installer → actual PG readback and service behavior | Exact remote/source/installed/loaded commits; event→PG→publication→decision p50/p95/p99; no stale READY; OPEN Exit and protections independent; LIVE remains owner-DISARM |

**Требуемое окно задержек** нельзя назначать произвольно. Сначала измерить реальные `exchange_event_at`, `ws_received_at`, `pg_committed_at`, `published_at`, `consumer_read_at`, `decision_at`, `execution_request_at` с p50/p95/p99 и типичными/пиковыми трафиками. Если невыполнимо, отдельный owner-approved пересмотр target, а не скрытый in-memory bypass.

**Potential redundancy:** redundant **collector functions** нескольких сервисов, не сами независимые Strategy/Exit/Execution/position-monitoring owners. MAYAK и Observer не «лишние» как вычислители, хотя у них могут быть лишние market ingestion sockets. Full service retirement допускается только при BEFORE→AFTER owner, consumer, persistence, restart/audit, alerts и tests, плюс явное owner decision.

**Next action:** после канонической documentation merge и восстановления точной #470 task continuity — read-only service-by-service manifest и минимальный producer→PG publication implementation patch (отдельный core scope), без parallel source writer, ARM и Exchange mutation. `OWNER_DECISION=YES`; `PLAN_DOCUMENTED=YES_AFTER_MERGE`; `IMPLEMENTED=NO`; `DEPLOYED=NO`; `RUNTIME_BEHAVIOR_VERIFIED=NO`.

### Roadmap R00–R14: единая витрина и поэтапная готовность компонентов — 2026-11-10 (#470 / PR #557)

**Назначение:** это постоянная поимённая матрица управления миграцией для последующих owner-запросов «статус», «чек-лист», «что готово». Её нельзя считать утверждением, что будущие этапы уже запущены. Предыдущий BEFORE→AFTER перечень сервисов остаётся полной capability-картой; ниже — **короткие стабильные идентификаторы и проверяемые gates**, которые сохраняются в следующих сообщениях. Сервис = компонент; миграция отдельной функции ≠ удаление всего сервиса.

**Глобальная зависимость:** исходные семь задач Issue #470 сохраняются; #470/1 Native WS→PG→Observer должен иметь отдельное объективное convergence/continuity evidence. Полноценное восстановление уже открытого P90 Exit/MFE/Bybit protection обязательно **до** разрешения новых Entry, даже если Entry data consumer перешёл на новую витрину. Стабильные ID ниже не меняют priority/ownership других задач #470.

#### Постоянный checklist по компонентам

| ID | Компонент / затронутые службы | Target/изменение | Gate PASS — обязательно доказать | Первичная готовность на дату roadmap |
|---|---|---|---|---|
| **R00** | Канон / owner decision, 7 current docs | Утвердить one-source, PG-first, MarketPublication, сервисную матрицу и этот checklist | Exact protected GitHub main содержит ARCH §60.5, TC §4.19, OBS §7.10.5, GLOSSARY §45, DEV §59, MAP и INDEX §72; CI scope+quality | **PR_IN_REVIEW**: PR #557 создан, 7 docs, GitHub PR quality SUCCESS на head `31e171a5`; `main` ещё не обновлён на этот docs changeset |
| **R01** | Inventory + Required Data Manifest по активным EntryPlan/ExitPlan и analytical consumers | Один полный union перечень MarketSource/Instrument/spot+linear/symbol/topic/interval/ATR seed/MFE/TTL/history/retention/permissions и exact existing writer/reader | Каждому consumer соответствует точный source, таблица, lookback и граница качества; без неучтённых WS/REST paths; required vs optional отдельно | **NOT VERIFIED** |
| **R02** | №9 `cripta-native-public-trade-source.service` | Сохранить независимый одно-владельческий безключевой native WS producer; полный durable `publicTrade` без 1Hz drop, проверенный reader checkpoint | Пять текущих P90 и последующие required symbols, original seq/execId, same-seq, journal-before-ACK, no double writers; actual steady-state catch-up/reconnect/gap evidence | **PARTIAL**: physical writer и PG source→Observer repair работают; полный OPEN Exit/source-gap continuity не доказан |
| **R03** | Общие закрытые свечи / market-data adapter внутри Observer → общий producer №9 | Закрытые 1m/5m/15m/required timeframes пишет только canonical MarketSource adapter в `analytics.closed_candles` | Единый verified closed-only OHLCV и ATR seed, UTC/identity/effective correction, bounded gap REST только producer, coverage at restart, no second writer | **NOT VERIFIED** для нового единого capture ownership |
| **R04** | Дополнительные public feeds №9 ← бывшие MAYAK/Position/Observer collectors | Union зарегистрированных spot/linear trades, ticker/OI/funding, стакан, ликвидации и required context raw inputs | Proven per-topic provenance, lifecycle, cadence/TTL, event/interval continuity, data-quality parity с существующими аналитическими потребителями; отсутствие несогласованного duplicate writer | **NOT VERIFIED** |
| **R05** | PostgreSQL shared `MarketPublication` | Версионированный transaction-consistent source/instrument/as-of/read-model с ссылками на immutable rows, field freshness/coverage/epoch/watermarks | One exact publication ID, atomic commit, no mixed epoch/partial false READY; event-driven wakeup, durable consumer resume, 1s target без потери tick; PG16/migration/storage/rollback QC | **NOT IMPLEMENTED** |
| **R06** | №4 `cripta-universal-entry-observer.service` + Entry Engine | Market read только `MarketPublication`, geometry+ATR+native Entry trigger, durable read checkpoint; убрать own public WS/REST market decision path только после parity | Frozen candidate/geometry/positive+negative exact parity, native identity, restart/lag, no late Entry, scoped fail-closed, old obligations preserved | **NOT IMPLEMENTED** для полной миграции; технический source-only PG reader частично имеется |
| **R07** | №5–6 Universal Entry Consumers MAIN/SUB | Сохранить PG decision→command, проверить source publication proof, capital/slot/authorization and Exit dependency | Same account-scoped Entry/Execution gates, no duplicated order, MAIN/SUB correctness, denied unrelated entry does not block Exit | **NOT VERIFIED** для новой витрины |
| **R08** | №7 `cripta-universal-exit-shadow.service` | Заменить самостоятельный Bybit REST kline/ticker на те же closed candles и publication, что использует Entry | Exact L5-3 opposite geometry and dynamically revised TP, 240-bar/ATR/closed-boundary semantics, no independent public data calls, negative coverage tests | **NOT IMPLEMENTED** |
| **R09** | №8 `cripta-universal-exit-consumer.service`, P90 independent postfill source | P90 original native/MFE на одном PG source, first-fill position handoff и TRAIL035 независимо от Entry gate; оставить only private signed account proof | For actual OPEN, signed position/fill/SL/TP, original native coverage and durable MFE/ExitDecision/request/Bybit trailing readback; crash/partial-fill/restart/gap negative parity; never silent false READY | **BLOCKED**: actual P90 OPEN postfill/MFE/trailing runtime equivalence не доказана |
| **R10** | №1–3 `cripta-private-runtime.service` MAIN/SUB | R1 kline validity и P90 public market/ticker recheck читают shared publication с проверкой freshness; private signed Bybit actual state и mutation остаются | Before/after safety negative tests: stale/changed market, forbidden new order, current account/SL/TP, actual exchange confirmation, no Strategy re-geometry from independent REST | **NOT IMPLEMENTED** для public market reader switch; private boundary MUST KEEP |
| **R11** | №10 MAYAK + №11–12 Dispatcher | MAYAK остаётся владельцем analytical features, но получает public facts из PG, не из самостоятельных spot/linear WS. Dispatcher сохраняет derived PG context | Feature equivalence: OI/funding/flow/book/liquidations, market-state, source lineage, freshness, schemas, spot/perp identity, independent context/consumer parity | **NOT IMPLEMENTED** для public feed switch |
| **R12** | №13 Position Supervisor; №14 Account Position | Position market kline/ticker/orderbook из общей PG publication; account-local samples сохраняются, не подменяют exact MFE | Price/book/mark freshness parity, snapshots, shadow-only rights, account isolation, explicit sampled MFE vs native P90 MFE | **NOT IMPLEMENTED** для Position public REST removal |
| **R13** | №15–17 Lifecycle / Safety + №19–20 Analyst/Opportunity + Dashboard | Сохранить independent signed Bybit Private safety and existing audit; downstream analytics/UI показывают actual publication quality | Independent real position/SL/TP/orders/fills owner verified, account safety still fail-closed, Dashboard source age/gap/producer and consumer state, no read-model trading rights | **NOT VERIFIED** for new lineage/UI; private safety capability preserved |
| **R14** | Финальный cutover / old market collectors / релиз | Отключить только доказанно заменённые duplicate public WS/REST capture functions; single live market owner, все потребители читают PG | No duplicate market fact writer or independent trading public reader; full source+Entry+Exit+Execution+MAYAK+Position parity, measured event→decision p50/p95/p99, signed OPEN Exit protection, exact CI+deployment rollback, `LOADED_COMMIT`/runtime behavior evidence | **NOT STARTED** |

#### Шесть проверок для каждого компонента, без смешения статусов

Каждый ID имеет независимые доказательства: **C** = owner-approved CANON в GitHub main; **M** = exact required-data manifest+BEFORE/AFTER capability; **I** = код реализован/PR merged; **T** = RED/GREEN CI и disposable PG tests PASS; **D** = exact установленный/загруженный релиз; **R** = RUNTIME BEHAVIOR VERIFIED по действительному producer/consumer и негативным кейсам. Для каждой колонки разрешены только `PASS`, `PARTIAL`, `BLOCKED`, `NOT_STARTED`, `NOT_CHECKED_HERE`, `N/A`; `PASS` — только по конкретному времени, source/SQL/log/Bybit-signed-proof. `service active` не является `R=PASS`. Итоговая `READY` только когда все обязательные для данного компонента gates PASS и его upstream dependencies READY.

Для всех последующих owner-отчётов указывать: `CHECKED_AT_UTC`, `REMOTE_HEAD`, `SOURCE_HEAD`, `INSTALLED_COMMIT`, `LOADED_COMMIT` если проверен, текущее состояние Issue #470/PR #557, затем **все R00–R14**, для каждого короткие C/M/I/T/D/R и главный blocker/next action. Можно свернуть неизменившиеся детали, но не пропускать компонент. Изменения факта фиксировать в существующем Issue #470 и dated MAP checkpoint только при проверенных подтверждениях, а не по памяти или старой карте. Не назначать проценты готовности без согласованных весов.

#### Milestones / запреты продвижения

**MS0** — documentation PR merged to `main`; **MS1** — R01 manifest + original #470/1 source PG→Observer/continuity evidence; **MS2** — R02–R05 shared capture/store/publication proved; **MS3** — R09 protected OPEN Exit first-fill/MFE recovery plus R08 geometry (до новых финансовых Entry); **MS4** — R06/R07 Entry and R10 Execution source parity; **MS5** — R11–R13 all other consumers; **MS6** — R14 no duplicate reads / controlled release / runtime behavior verified.

Нет возможности закрывать MS3 только тем, что биржевой SL/TP существует; если Universal Exit обязателен, first-fill/Exit подтверждается независимо. Более поздняя публикация `main` сама по себе не означает installed/deployed. До полного consumer replacement нельзя disable прежний REST/WS и лишить незавершённую OPEN-позицию выхода; нельзя включать LIVE/ARM документацией. Job status и status уведомлений отдельно по DEV §50.4 / §59; автоматически отправляемых ChatGPT-сообщений эта матрица не обещает.

`ROADMAP_ID=UNIFIED_MARKET_PUBLICATION_20261110`; `OWNER_DECISION=YES`;
`DOCS_PR=557`; `ORIGINAL_TASK=470`; `COMPONENT_IDS=R00..R14`;
`LAST_REVIEW=2026-11-10`; `IMPLEMENTATION_REWRITE_STARTED=NO`;
`FINANCIAL_LIVE_CHANGE=NO`.

### R01 read-only inventory checkpoint — 2026-11-10 03:19 UTC, Issue #470

**Purpose:** first bounded evidence pass for R01, NOT a complete active-consumer data manifest and NOT an authorization for R02–R14 mutation. Core implementation remains gated by ARCH §60.5 / DEV §59 / DEV §50.4. Source provenance is current GitHub main plus production CRIPTA PostgreSQL **READ ONLY**, not historical Project Source.

**Identity at check:** `REMOTE_HEAD=SOURCE_HEAD=54f0c3862c157a64269633b0140a39c6af8e75d2` (docs PR #557 merged), `INSTALLED_COMMIT=f666dfc16d0a70b12cb371edbaad8826606dee27`, no runtime code deployed by documentation merge. Source mirror clean. Exact `LOADED_COMMIT` of every process not rechecked here. All PG inspection used `sudo -u cripta python3` with psycopg `default_transaction_read_only=on`, bounded statement timeout; no production write/Exchange requests.

| Data domain / requesting decision center | BEFORE actual producer/path (verified in source) | Current PG evidence (2026-11-10) | Target required for single publication / remaining gap |
|---|---|---|---|
| Original publicTrade price/time/seq/execId for P90 Entry/MFE/Exit | Independent `cripta-native-public-trade-source` Bybit linear publicTrade WS; Observer still has separate WS mirror; P90 Exit historically uses IPC mirror or PG+REST bounded fallback | `analytics.native_public_trade_source_events`, `native_public_trade_events`, `native_public_trade_source_cursors` populated for APT/ARB/DOT/INJ/LTC; source session `0edb1cac3f1d42849de672237f34004e` ACTIVE. 03:17:04Z reader/source frame `366268/366268`, same after 2s without new trade: `CAUGHT_UP` sampled **only**. | One producer and exact durable publicTrade event interval per consumer; preserve native same-seq siblings, original Exchange identifiers, source gap/epoch and position-first Exit causal proof. No 1Hz thinning. Existing 34h historical native gap not reconstructed by current cursor. |
| P90 Entry geometry and Exit L5-3 | Observer WS kline + direct approved REST warmup; `Universal Exit Shadow` own Bybit REST 5m limit 240 | `analytics.closed_candles` only five symbols; `timeframe=5`: 29,025 rows; `timeframe=15`: 10,340 rows. Latest closed UTC `2026-11-10 03:15` at query. No `1m` or `60m` rows. | One approved producer/closed-only OHLCV and effective correction view, original history/ATR seed, publication same source identity to Entry+Exit. Explicitly preserve original exact P90 5m/15m, ATR200, 5m H9=108 bars, 15m H9=36 bars, 5m L5-3=36 bars, PREV7D completed UTC. |
| R1 Execution-side signal revalidation / P90 pre-mutation public price | `private_runtime.py` independently calls Bybit Public REST `market/kline` 5m limit 240 with 205–240 closed bars and ticker `lastPrice`; P90 pre-mutation ticker | No dedicated shared decision-publication ID readback or validated current-price TTL for these consumers proven. R1 strategy activations are disabled in queried activation rows, but pending historical lifecycle cannot be inferred from activation alone. | Execution-side public Strategy geometry/price must use same publication as Entry (specified TTL/source ID), while signed Bybit current orders/positions/protection/actual mutation remains independent external truth. Need negative parity for stale market/failed safety and preserving R1 order semantics. |
| Owner full-contour diagnostic Exit | `universal_exit_shadow_runtime.py` independently queries Bybit REST `market/tickers`, combines current price and actual fill | Owner diagnostic MAIN/SUB V3 entries show `enabled=true` in `strategy_entry.strategy_activations`; this **does not** imply financial ARM/Strategy runtime READY. | Same current approved PG ticker/price publication and signed actual-fill/account truth, with exact feature freshness and diagnostic trigger identity. |
| MAYAK 20-coin market features | `cripta-mayak-v2` has separate Bybit public WS `spot` and `linear`, topics `publicTrade`, `orderbook.50`, `tickers` linear, `allLiquidation`; direct Public REST `account-ratio` and `instruments-info`. | Recent `mayak_v2.coin_market_contexts` present for **20 symbols**: AAVE, ADA, APT, ARB, AVAX, BCH, BNB, BTC, DOT, ETH, HBAR, INJ, LINK, LTC, OP, SOL, SUI, TRX, UNI, XRP (all USDT). NOT equivalent to a raw 20-coin canonical source tape. | Producer's subscribed source union must cover all required spot/linear facts with provenance, orderbook update/partial state semantics, OI/funding, mark/index/flow/liquidations and approved REST-sampled features; MAYAK remains feature consumer/producer and its calculation/audit capability may not be retired. Per-field cadence and TTL must be documented, not forced to 1Hz. |
| Position Supervisor live market feature | `cripta-position-supervisor` direct Public REST `market/kline?interval=1&limit=6` cached 8s; `market/tickers` cache 2s; `market/orderbook?limit=25` cache 3s. | `analytics.closed_candles` has **zero 1m closed bars**; MAYAK's minute context is not equivalent to raw kline or 2–3s market bid/ask and book depth. | Need typed shared 1m and bid/ask/orderbook provider with exact freshness; preserve current potentially *forming* 1m bar semantics distinctly from verified fully closed canonical OHLCV (no silent replacement). Shadow-only decision rights unchanged. |
| Dispatcher/M3/Opportunity/Account Position | `dispatcher_v2.py` reads `mayak_v2.*` and `runtime.hot_*`; `account_position_runtime.py` reads PG account generations/hot positions. | Existing PG consumers identified; M3/Opportunity per-physical read-model proof not exhaustively checked here. | Preserve derived context/permissions and add exact source publication provenance; do not remove consumer service solely for lack of direct Bybit feed. |
| Authenticated Exchange/Execution safety | `private_runtime.py`, Lifecycle, Safety via signed Bybit Private WS/REST for real positions/fills/wallet/orders/SL/TP | NOT queried on this checkpoint. Not a public-market source; do not mix with native Bybit publicTrade. | **MUST KEEP independent Exchange truth** for account-side reconciliation and mutation. The unified public PG publication may not replace signed fresh protection and execution evidence. |

**R01 scope evidence:** P90 MAIN two symbols (INJ,LTC), SUB three (APT,ARB,DOT), active-plan `strategy_entry.strategy_activations.enabled` rows; historical R1 activations disabled; diagnostic MAIN/SUB V3 rows enabled; enabled does not certify LIVE ARM. All 20 MAYAK symbols proven by *recent context rows*, not assumed from code default. Native WS source cursor and Observer PG delivery were caught up at two close read-only samples; no reconnect simulation, OPEN-position exact source continuity or signed Bybit account check performed.

**Unresolved R01 gates:** (a) complete per-Strategy/Exit/other consumer exact required-data/TTL/retention manifest and effective runtime configs; (b) reconcile 20-coin spot/linear provider union with five-symbol native producer and per-topic source ownership; (c) live/closed 1m distinction; (d) actual original OPEN P90 position/Exit source/protection proof and restart; (e) end-to-end p50/p95/p99 Event→WS→PG commit→publication→Entry/Exit decision measurement, currently unavailable because publication not implemented; (f) actor/PG16 disk/WAL/backup/rollback before any producer schema/ABI change.

**Objective status:** `R00.C=PASS` (canon on protected GitHub main), `R01.M=PARTIAL`, `R02.R=PARTIAL` source-only, `R03/R04/R05=NOT_VERIFIED/NOT_IMPLEMENTED`, `R09.R=BLOCKED` for historical OPEN Exit. This checkpoint is **FINDING + PREPARATION**, not source/policy/strategy mutation. Until exact manifest and position-first gates PASS: `PHYSICAL_CUTOVER_PREPARED=NO`, `HARD_STOP=YES` for removing/restarting existing producer/consumer/protection paths or entering real trading; `LIVE_CHANGE=NO`. The next permitted action remains read-only completion of R01 and reviewed inert core design/tests, respecting #470's existing original seven-item priority.

#### R01 storage gate — production PostgreSQL READ ONLY, 2026-11-10 03:28 UTC

- `pg_database_size('cripta')=9,156,852,759 bytes` (~8,733 MiB).
- `analytics.native_public_trade_events=1,256,390,656 bytes` (~1,198 MiB incl indexes), `analytics.native_public_trade_source_events=794,681,344 bytes` (~758 MiB); together ~1.91 GiB for currently five-symbol native capture, including active and earlier explicitly GAP session. This is **size**, not a measured 24-hour growth rate or a safe 20-symbol extrapolation.
- `analytics.closed_candles=20,848,640 bytes` (~20 MiB), `mayak_v2.coin_market_contexts=586,842,112 bytes` (~560 MiB), `mayak_v2.snapshots=622,018,560 bytes` (~593 MiB), each incl indexes.
- `df -h /var/lib/postgresql`: system filesystem `/dev/sda1` 20G total, 12G used, **7.1G available**; `df -h /data/cripta`: data filesystem `/dev/sdb1` 196G total, 165G used, **22G available (89% used)**. Location and Unix actor rights of exact PostgreSQL data/WAL writer remain a distinct physical verification gate before any write/relocation.
- **HARD_STOP for physical producer expansion and schema writes until** required event rate, 20-symbol spot+linear union, row/index/WAL amplification, target retention for OPEN Exit and audit, partitioning/capacity, backups, restoration and actual data-directory/filesystem permissions are explicitly proven under DEV §5.1/§19/§59. `ReadWritePaths` alone is not Unix write authorization. Never delete source history, truncate journals, or move live PGDATA to make room without a separately reviewed owner-approved migration.

#### R01 storage forensic: verified duplication versus irreplaceable evidence — 2026-11-10 ~04:05 UTC

Read-only production PostgreSQL statistics and bounded sample comparisons revise the earlier capacity finding: **8.7 GiB current DB size is not proof that this amount is irreducible or that immediate new hardware is required.** First complete existing ARCH §48 storage/retention program, without deleting actual trading evidence.

| Family | Physical size (incl indexes, approximate) | Verified classification / finding |
|---|---:|---|
| `analytics.market_minutes` | 1,516 MiB / ~1.236m rows | Canonical compact minute analytical form (R8c). ~1.180m rows older than 24h; compact research retention is **not** the same as full HOT JSON 24h cap; cold archive only after bounded research/manifest proof. |
| `mayak_v2.snapshots` + `mayak_v2.coin_market_contexts` + `dispatcher_v2.coin_market_contexts` | 598 + 564 + 623 MiB = ~1.74 GiB | **Three materializations of identical objective market facts**. Dispatcher `payload.objective_facts == MAYAK coin payload` exact 1,200/1,200 recent and 500/500 >48h old; MAYAK snapshot `payload.coin_market_contexts[symbol].payload == MAYAK coin payload` exact 1,800/1,800 sampled. Snapshots also carry own unique scalar/context records; not entirely redundant as rows. |
| `dispatcher_v2.trading_capacity_snapshots` | ~350 MiB | ~275,284/289,853 rows older than 24h; private-derived account capacity, linked audit/consumer ownership must be proven before TTL/cold relocation. Not covered by the current #482 four-context DELETE list. |
| `runtime.account_state_generations` + `runtime.position_mode_states` | 946 + 833 MiB | Account/private reconciliation and position-mode source, **not redundant public market data**. Account generations ~539,613/573,694 older than 24h, but exact signed evidence/event-linked proofs may be irreplaceable; no blanket deletion. Position-mode count-age query was refused by OpenAI upstream tool-security and was not repeated/bypassed; only metadata size/index evidence exists. |
| `analytics.native_public_trade_events` + `analytics.native_public_trade_source_events` | 1,206 + 766 MiB | Same native trade identity is referenced by two physically materialized journals; session/order journal has real FK and ordering duties. Native indexes occupy ~795 MiB + ~543 MiB respectively; potential optimization requires full native `seq/execId`/consumer/OPEN MFE parity, no blind index drop or raw TTL. |
| `runtime.entry_decision_events` | ~279 MiB | 439,484 actual historical records, time span 2026-08-31 13:29Z–2026-09-10 14:07Z; all >7 days old. Candidate **verified cold archival** after real Entry/audit reader and exact restore checks, not immediate purge. |
| `*_cold_20261107` six tables | ~370 MiB (387,883,008 bytes at original snapshot) | Historical cold SQL copies remain physically *inside* production PG. Offload may save hot storage only after verified checksum/restore and no active reader, not just because table name says cold. |

**Current eligibility from PR #482 read-only SQL:** ~56,740 `dispatcher_v2.coin_market_contexts` rows are >24h; **56,434 are initially unpinned** by `research_context.dispatcher_v2_event_links` and are eligible at the first child step. `mayak_v2.coin_market_contexts` initially has zero independently unreferenced rows because the Dispatcher FK still pins them; correct SQL must delete children first, then MAYAK rows, then compact non-event-linked snapshot/journal payloads while retaining exact event/position/audit pins. 24h row-age fractions are NOT measured on-disk bytes reclaim.

**Existing implementation must be resumed, not cloned:** Issue #454, draft/open PR #482 `core/mayak-dispatcher-24h-retention-20261107`, 8 core/test/workflow paths, verified CI on its exact prior head; 24h UTC cutoff, 1,000 row bounded batches, 10-minute inert-by-default timer, transaction/advisory lock, immutable triggers restored, FKs enforced and event-linked exceptions preserved. Its systemd timer/service are **not installed** (`systemctl list-unit-files` returned 0); this is not active retention. PR #482 is not mergeable at present and must be reconciled to current main with exact DEV §50.4 producer/actor/job/capability gates, not force updated. Source branch is historical staging, no runtime claim.

**Historical proof:** Issue #454 reported one-time owner-approved emergency truncate 2026-11-07: DB 16,573,840,407 B → 4,637,490,199 B, system free ~317 MiB → ~12 GiB. This was not automatic retention. Re-growth in the new three-day MAYAK/Dispatcher full-JSON tables is directly consistent with the current unbounded producer behavior. Original backup/restore evidence and previous owner waiver remain historical, NOT permission for new destructive work.

**Revised conclusion:** `R01.STORAGE_BLOAT_CONFIRMED=YES`; `TRIPLE_JSON_DUPLICATION_SAMPLE=PASS`; `24H_RETENTION_EXISTS_IN_SOURCE_PR=YES`; `24H_RETENTION_DEPLOYED=NO`; `REAL_RECLAIMED_BYTES_THIS_REVIEW=0`; `CANON_ARCH_48=EXISTING`; `CAPACITY_EXPANSION_PREPARED=NO`. Before new 5→20 native producer rollout, prioritize existing #454/#482 retention + compact consumer parity, then measure steady-state WAL/heap/index growth and required P90 Exit raw retention. Current 7.1 GiB free is a *budget gate*, not a proof that more storage is intrinsically needed. Do NOT attempt PG cleanup/actor change on this read-only finding.


### R01–R05 owner scope correction — CHECKED HERE 2026-11-10, Issue #470

**OWNER DECISION:** текущий новый единый MarketSource собирает только пять реально торгуемых `APTUSDT / ARBUSDT / DOTUSDT / INJUSDT / LTCUSDT`. Ни 15, ни 20, ни все биржевые instruments не становятся производственным source universe без нового прямого указания владельца. Предыдущие датированные инвентаризации 20 MAYAK symbols остаются достоверными *историческими evidence существовавшего широкого наблюдения*, но не заказом расширить новый MarketSource. R01 exact manifest и R02–R05 current implementation scope теперь ограничены этими пятью; перечень необходимых SPOT/LINEAR topic/REST facts и cadence/TTL внутри пяти обязан быть проверен по real consumers, без пропусков.

**READ-ONLY VERIFIED at correction checkpoint:** protected GitHub main and clean source mirror both `204f4039374ccfacb2be238c904f4c15b35ff7b5`; server runtime/current symlink points to release `f666dfc16d0a70b12cb371edbaad8826606dee27`. `cripta-native-public-trade-source.service` active PID 1221814, NRestarts=0; `cripta-universal-entry-observer.service` active PID 1641004, NRestarts=0. Process liveness is not source gap/Exit behavior proof. PR #571 closed-candle source code in GitHub main; the new source module/publication/PG migration are **NOT DEPLOYED**. Actual signed Exchange state, per-PID loaded file hashes, runtime market feed coverage, retention writer and full dataset QC NOT CHECKED HERE. No code/server/Exchange mutation at this checkpoint.

**CAPABILITY GAP / HANDOFF:** Earlier R01 found active MAYAK context for 20 symbols. Its physical old capture/feature path cannot be silently stopped or treated as fully replaced by the newly bounded five-symbol producer; this is not R11/R14 readiness. Migration/retirement of that broad observational capability requires explicit owner-level resolution and audited BEFORE→AFTER owner/consumer/replacement evidence under ARCH §13 and DEV §59. Until then `MIGRATION_COMPLETE=NO`, `OLD_CAPABILITY_DECOMMISSION_ALLOWED=NO`. No new future symbols added. The original five-symbol native journal, independent signed account/Execution protection and already OPEN positions stay protected by existing fail-closed gates.

**Roadmap delta:** R00 canon updated via this scoped documentation changeset after its protected merge; R01 manifest PARTIAL (five-symbol focus; broader old MAYAK separately inventoried), R02–R05 code portions merged/tested but not deployed and not fully quality verified; R06–R14 no new publication consumer cutover. Next allowed task: five-symbol exact required feeds/quality-gap/TTL and physical footprint READ ONLY, then bounded source-only code/PG16 tests, with no production producer restart or LIVE change.


#### R01 approved five-symbol manifest, Git-first source checkpoint — 2026-11-11 (#470)

Владелец разрешил самостоятельную верифицированную разработку per-consumer
`freshness_seconds`, required/optional и cadence и их каноническое
утверждение **до** production установки; см. OBS §7.10.5.1,
DEV §59.2, INDEX §74 и machine-readable
`operations/monitoring/required_public_feeds.json`.
120 exact requirements / 5 symbols / 45 unique WS topics /
15 REST symbol+category+dataset inputs. Context TTL не является
новым торговым параметром Strategy, native original trade
retention не меняется. Active MAYAK 20-symbol feeds остаются.

**Before code work CHECKED HERE (2026-11-11 ~02:30 Asia/Almaty):**
`REMOTE_HEAD=SOURCE_HEAD=e528338d1d5868888596a8ddaa2822162c6d9e6d`,
clean server source mirror; exact native PID 1221814 active with
old deleted release cwd `2e31ca84a67bc1b161af04a8f86d91e48a026b90`;
`INSTALLED_COMMIT=f666dfc16d0a70b12cb371edbaad8826606dee27`.
Actual `cripta` actor `os.stat` confirmed
`/etc/cripta/market-source/required_public_feeds.json`
`ENOENT`; parent directory likewise absent.
Active P90 v2 MAIN `INJ,LTC` and SUB `APT,ARB,DOT` were
read from real strategy entry plans, not inferred from source defaults.
No new server service/DB/Exchange mutations from this R01 review.

**RELEASE STATUS:** source branch
`core/market-source-r01-approved-feed-contract-470-20261111`
contains approved manifest, source parser negative/identity tests and
canonical OBS/DEV/INDEX integration, subject to protected PR/CI.
`R00=CLOSED`, `R01` current; `R01.M=SOURCE_PREPARED`,
`R01.D=NOT_STARTED`, `R01.R=NOT_CHECKED_HERE` pending real
operator config installation/actor readback. `R02–R14` not
advanced. R01 RUNTIME check means inert operator config
readback, not live producer union. Finances/ARM unchanged.

#### R04 owner-approved optional source isolation — documentation checkpoint 2026-11-11 (#470)

**OWNER DECISION:** после завершённого R03 продолжить R04 по OBS §7.10.5.2; один физический native producer/writer, но optional SPOT/topic/REST failure не может GAP-ить исправную LINEAR original/candle source. Durable scoped quality/epoch/recovery и storage capacity gate обязательны. Не торговая Strategy/Exit/Execution policy.

**CHECKED HERE (GitHub/server read-only, 2026-11-11):** GitHub main и фактический cripta source checkout HEAD равны b8959e9a2f01c5b4d5243e1be4bea59e055108ba; source checkout clean. Среди 113 зарегистрированных git worktrees нет R04/#470; четыре remote R04 branch расходятся с main. Release Controller inactive, Result=success, ExecMainStatus=0. /data/cripta 196G total, 168G used, 19G free (91%). Issue #470 ранее доказал global optional-SPOT-to-LINEAR-fatal current code path и inert R04 flag; его R03 signed runtime evidence не подменяется этим read-only source check.

**NOT CHECKED HERE:** R04 failure isolation implementation tests, per-topic durable quality storage, measured PG/WAL/backup amplification, R04 rollback and new runtime behavior. R04.C=OWNER_APPROVED; R04.M=EXISTING_R01_PLUS_CANON; R04.I=PARTIAL_SOURCE; R04.T=PARTIAL; R04.D=NOT_STARTED; R04.R=NOT_CHECKED_HERE. Physical R04 activation remains HARD_STOP until gates PASS. Existing MAYAK 20, LIVE and Exchange unchanged. Exact next step: scoped R04 RED tests and implementation from verified main; no flag enable.

#### R04 owner-approved MAYAK seven-symbol reduction — 2026-11-11 (#470)

**OWNER DECISION / BEFORE→AFTER:** current/previous independent `cripta-mayak-v2.service` source code defaults to 20: AAVE,ADA,APT,ARB,AVAX,BCH,BNB,DOT,HBAR,INJ,LINK,LTC,OP,SOL,SUI,TRX,UNI,XRP,BTC,ETH (all USDT). New owner-approved MAYAK observation AFTER = **APT/ARB/DOT/INJ/LTC/BTC/ETH** (7). Excluded 13: AAVE/ADA/AVAX/BCH/BNB/HBAR/LINK/OP/SOL/SUI/TRX/UNI/XRP; old rows and audit/history retained. Existing Dispatcher analytical consumer keeps its owner role; breadth and panel-relative features now explicitly cover seven, not silently 20. `BTC/ETH` are independent market anchors, not additional native/trading scope. R01–R05 new source publication remains exact five.

**CHECKED HERE (2026-11-11):** GitHub main and server cripta source checkout SHA `ee22af3edfb74c95a698c6e04cfaa4e8d622ed37`, clean source; 113 server registered worktrees inspected, none matching #470/R04; open PR listing has no active MAYAK-7 task. `operations/monitoring/mayak_v2.py`: `DEFAULT_SYMBOLS` = above 20; `Collector` reads `MAYAK_V2_SYMBOLS` if specified. Current `systemctl show cripta-mayak-v2.service`: active PID 2229558, User=cripta, NRestarts=0, no explicit `MAYAK_V2_SYMBOLS` shown in Environment/EnvironmentFiles, restart not requested. Native producer active PID 2229442, five exact symbols with closed 1m/5m/15m, NRestarts=0. `/data/cripta` 196G total, 168G used, 19G free (91%); PGDATA size scoped sample 12G, latest two system backups 5.7G. Current running MAYAK status file and systemd unit content returned Unix Permission denied to SentinelX actor — therefore actual loaded `MAYAK_V2_SYMBOLS` / effective 20-symbol runtime **not independently read back** in this checkpoint. Approved `sudo -u cripta psql ...` read attempt returned SentinelX command_not_allowed; no retry or bypass was performed. Full installed/loaded release and signed Bybit private positions/SL/TP not freshly checked here.

**Release gate:** current MAYAK-only change must not be conflated with mandatory native R04 producer ABI cutover already merged at `ee22...`. Do not silently combine releases without exact changed scope/one-writer/GAP/rollback and protection proof. Before physical scope cutover: consumer/Dispatcher coverage and health, BTC/ETH anchors/WARMUP, scoped quality, per-source source epoch, no stale 13-coin READY and no data deletion. Capacity and financial LIVE changes remain separately gated. `OWNER_DECISION=YES`; `CANON_PENDING_MERGE=YES`; `MAYAK7_CODE=NOT_STARTED`; `MAYAK7_DEPLOY=NO`; `LIVE_CHANGE=NO`.

#### R04 physical-source activation preparation / storage owner exception — 2026-11-11 (#470)

**OWNER DECISION:** завершить R04 с full native SPOT+LINEAR topics/REST для ровно APT/ARB/DOT/INJ/LTC; существующий MAYAK 7 = пять + BTC/ETH, R05 publication/LIVE не менять. OBS §7.10.5.4 разрешает ограниченное начальное измерение фактического PG/WAL/backup после activation при signed flat/protection, verified rollback и 10 GiB free post-backup reserve, но не unlimited filesystem consumption или data purge.

**CHECKED HERE (pre-merge source/unit and read-only server, 2026-11-11):** GitHub protected main/source `06ea8f606ccc3d9d5f6e4f437e009862365e1938`; installed runtime/tooling/state baseline `f59d88fef7a3b95cd7a56fe2eced550f4e6878e8`; old native R03 process PID 2229442, ACTIVE session `9c1ea5dafaa8453eb051b72bb2d872f3`, loaded source `b8959e9a2f01c5b4d5243e1be4bea59e055108ba`. Observer `RUNNING`, `observer_ready=true`, `native_pg_delivery=TECHNICAL_CAUGHT_UP` with same old session. Seven-coin MAYAK source process active, signed MAIN safety healthy 0 positions / 0 orders; independently connected MAIN+SUB private status hot_positions=0, hot_orders=0, commands_sent=0; this does not prove future Exchange protection after cutover. Native actor permission preflight PASS. /data/cripta capacity 196G/169G/19G free (91%); total PGDATA ~12G, retained release backups ~2.1G. PG/WAL growth and after-cutover 15/15 candles/five cursors/new Observer ACK not checked yet. No new remote publication/live financial mutation performed.

**PENDING:** protected CI/merge PR #595, Controller native cutover and rollback gate, signed pre/post release, physical 45 WS/15 REST product scope, durable quality event/epoch, 15 R03 candles, producer/Observer ACK and first 20-min storage measurement. Prior source-only R04 tests were green; new unit flag requires native code cutover and old session GAP; source sync alone is not deployment. R04 CLOSED=NO until end-to-end proof.

#### R04 owner storage scope correction / R05 initiation — 2026-11-11 (#470)

**OWNER DECISION:** владелец повторно подтвердил прежнее решение: ресурсный риск хранения для фактически включённого R04 не является самостоятельным поручением ChatGPT и не должен останавливать последовательный переход к R05 после доказательной приёмки. OBS §7.10.5.5 уточняет R04 acceptance; DEV §59.2 сохраняет C/M/I/T/D/R и отдельную фиксацию закрытия. Этот checkpoint — запись намерения/состояния, не подмена финального milestone status.

**EVIDENCE CHECKED HERE (16:11–16:18 UTC):** protected GitHub `main` = `8acc64eeff871aee83ab3460190716215823222e` (последний research-only advance после source релиза); реально установленный/native-loaded R04 = `7e91923e6a0142dc2ac71ba9ab0a5c3563f974f0`, active native PID 2358579, original 5/5 source cursors and same-session Observer PG ACK, 15/15 closed candle windows, 5/5 LINEAR and 5/5 SPOT current books, 15/15 REST identities, forming facts ongoing with scoped `PUBLIC_FORMING_ROW_INVALID` warnings. No new LINEAR `PUBLIC_BOOK_RESUBSCRIBE_TIMEOUT` in the current epoch. MAIN/SUB private status snapshots connected/flat 0/0 with trade authenticated-locked; no fresh independent signed Exchange query. MAYAK seven-symbol observed status includes BTC/ETH and Dispatcher handoff. R05 `analytics.market_publications` schema/code present from protected PR #568 but current R04 producer `publication_enabled=false` and R05 physical publication not activated; LIVE unchanged.

**PENDING:** docs-only owner-scope protected merge, R04 final objective closure note in #470, then separately scoped R05 publication acceptance and controlled deployment. No manual filesystem action/PG purge/automatic financial ARM.

#### R06 fresh-boundary owner decision and one-pass execution — 2026-11-12 (#470)

**OWNER DECISION:** вместо полного replay старой native-сессии новый Entry reader должен использовать только новую общую `MarketPublication`, её immutable original refs и current verified causal 5m/15m history, а старт собственного решения выполнять с новой будущей 5m publication boundary, после остановки прежнего самостоятельного public-market Entry read и independent MAIN/SUB flat/pending safety. Bootstrap в существующем decision checkpoint, а не technical Observer ACK; до публикации границы прежние Entry events не повторять и не исполнять. Независимый Exit и все signed/execution gates сохраняются. Authoritative canon: OBS §7.10.5.6; physical release order: DEV §59.4. Этот документ не означает фактическое изменение production или R06 READY.


## 2026-11-14 R07 source-epoch serialization authoring — GitHub source-only checkpoint / runtime NOT CHECKED HERE

CHECKED HERE, GitHub: previously merged PR #659 proved final-SELECT vs independent GAP race, PR #666 tested separate market-scoped transaction SHARED/EXCLUSIVE fence only inside disposable PostgreSQL16; protected main after #666 was `51ba4fcf1191b363e7b6ee436033f91334530abf` with postmerge 7/7 CI PASS. New R07 canon/implementation authoring began from protected GitHub main `904f067c0d3cc31cf950da0b207c4a971c89d1fe` in scoped branch `core/r07-epoch-serialization-canon-impl-20261114`. Only staged GitHub source changes are evidence until exact PR-head CI/merge. Current owner work on production PostgreSQL/storage is independent; no production R07 migration, service restart or financial ARM authorized here.

Current source code after last verified main: source transition helper `operations/monitoring/native_public_trade_source.py:_session_start/_session_gap`, Consumer `operations/connectivity/universal_entry_consumer.py:_publish_command_after_r07_recheck`, exact R06 source proof `src/bybit_workbench/universal_entry/r07_publication_provenance.py`. Proposed AFTER: transaction source-epoch trigger installed by `postgres`, shared Consumer lock + last R07 provenance + R06 checkpoint row shared protection in command transaction, independent OPEN Exit. The actual production grants must be read: SQL baseline already grants `SELECT,INSERT,UPDATE` on original source sessions to `cripta`, while isolated R07 PG fixture grants source SELECT only. Test privilege differences do not represent production ACL defects. Never substitute root/SentinelX for actual SQL role.

Source checkout read-only `git status --porcelain` returned clean (no output) and worktree inventory 113, no matching R07 worktree. SentinelX subsequently reported one **orphaned tool execution** `job_23ab99f07bdd` with unknown result: it is NOT a proven active R07 job and must be forensically identified before any matching server-side mutation. No R07 server job launched in this authoring. Actual `SOURCE_HEAD`, `INSTALLED_COMMIT`, `LOADED_COMMIT`, `OPERATIONAL_DELTA_COMMITS`, live account/Exit and production PostgreSQL ACL state **NOT CHECKED HERE**. R07 `C=PASS, M/I/T=PARTIAL, D/R=NOT_STARTED`; R08–R14 do not advance before R07 full acceptance per DEV §59.2. No source sync/deploy, PostgreSQL DDL, Exchange mutation or LIVE.



## 2026-11-14 R11 seven-symbol observation-source owner decision — GitHub source-only checkpoint

**OWNER APPROVED:** добавление BTCUSDT и ETHUSDT в один Native MarketSource/MarketPublication только для MAYAK analytical reference anchors, без изменения P90 five-symbol Strategy/Entry/Exit/Execution и без LIVE. ARCH §60.5.1.1 / OBS §7.10.5.8 / DEV §59.6; single roadmap Issue #470. Это owner authorization, NOT claim of installed code/physical runtime. Исторические PR #693–#702 — incremental code/CI evidence, не семь-symbol provider continuity и не switched MAYAK WS. Путь R11 source/consumer quality/REST/BTC/ETH/Dispatcher WARMUP и replay остается gated; before/after snapshot и signed flat/protected check нужны перед deploy. `REMOTE_HEAD_PRE_CHANGESET=58afd1a23884e362858cd581bb2c0bd83d1fd539` (checked GitHub 2026-11-14); `SOURCE_HEAD/INSTALLED_COMMIT/LOADED_COMMIT=NOT_CHECKED_HERE` в этом docs-only checkpoint; `CANON_CONFLICT=RESOLVED_AFTER_MERGE`, `R11_C=OWNER_APPROVED`, `R11_M/I/T=PARTIAL`, `R11_D/R=NOT_STARTED`. Ни production PostgreSQL, ни server/native/MAYAK, ни LIVE/Exchange не меняются документационной публикацией.


# 39. R06 financial promotion / gateway failure repair — CHECKED HERE 2026-11-16 (Issue #642)

**Authority baseline:** GitHub main and clean production source mirror were verified at `7eaf2d71673676ed28f336d0bd8b8d78a921169b` before this changeset. The previous Issue #642 checkpoint had technical production contour recovered with R06 `SOURCE_ONLY/NO-ORDER`, MAIN/SUB Entry Consumers READY, private runtimes active and financial gates closed.

**Failure reproduced from current host evidence after the owner's gateway attempt:** `/var/lib/cripta/universal_entry_observer/status.json` changed to `state=BLOCKED`, reason `R06_PG_ONLY_BLOCKED:RuntimeError:R06_UNCLASSIFIED_RUNTIME_EXCEPTION`, updated_at `2026-11-16T08:18:33.228355+00:00`. The base prearm control still proved `mainnet=0`, `execution_permissions=0`, no active global/account LIVE-arm sessions and both P90 Strategy bindings active after rollback. Static/source forensic found R06 was re-running its original cutover-only `no exposure / no execution permissions / no pending requests` guard permanently, so the gateway staging state could make the source observer exit even though R06 itself still created no order.

**Production runtime ACL checked as exact runtime actor `cripta`:** current production grants already allow the ordinary Entry path to INSERT `strategy_signals`, `strategy_attempts`, `entry_decisions`, `execution_requests` and INSERT/UPDATE slot-claim/capital-reservation state; no DELETE and no DDL were added. Therefore the missing financial producer is an ownership/implementation gap, not a need to broaden runtime DB privilege. DDL for the new additive promotion checkpoint remains migration-actor work (`postgres`) through the canonical installer.

**This source changeset target:** ARCH §60.5.3 / TC §4.19.2 / OBS §7.10.5.9. It adds immutable R06 candidate payload for future observations, a per-account durable promotion checkpoint, account-scoped Universal Entry promotion using the existing atomic admission path, R07 provenance proof before financial persistence/dispatch, and prearm baseline proof. R06's no-exposure/no-permission check is retained for bootstrap/cutover only; after the source checkpoint it may coexist with downstream finance while retaining `trading_effect=NONE`.

**Future-only safety:** while disarmed, each Consumer tails its promotion checkpoint to the current R06 boundary and creates no financial object. Only newer exact candidates may be promoted after account arm. Candidate older than the 5-second Strategy request window is skipped to the current verified R06 checkpoint; historical rows without candidate payload are never promoted.

**Current source status at documentation checkpoint:** isolated overlay
`/data/cripta/research/worktrees/p90_financial_producer_642_20261116`,
branch `core/r06-financial-producer-642-20261116`, based on
`7eaf2d71673676ed28f336d0bd8b8d78a921169b`.
Implementation is present in the overlay. Exact-actor local validation passes: all edited Python modules compile under `cripta`, installer `bash -n` passes, production effective ACLs for the existing financial path were verified, and a direct R06 candidate -> R07 provenance smoke returned `R06_R07_FINANCIAL_SMOKE=PASS`. The host environment does not contain pytest, so protected GitHub CI remains the required full test/ruff/mypy gate. Protected merge, production migration/deploy and runtime behavior are **NOT YET CLAIMED** by this MAP entry.

```text
CANON_CONFLICT=RESOLVED_BY_OWNER_DECISION_AND_THIS_CHANGESET_AFTER_MERGE
ARCHITECTURE_CAPABILITY_GAP=TARGETED_CLOSED
IMPLEMENTED=PREPARED_IN_ISOLATED_OVERLAY
TESTED=LOCAL_STATIC_AND_DIRECT_SMOKE_PASS_GITHUB_CI_PENDING
DEPLOYED=NO
RUNTIME_BEHAVIOR_VERIFIED=NO
LIVE_CHANGE=NO
```


# 40. P90 development-delegated OWNER ARM rail — CHECKED HERE 2026-11-16 (Issue #642)

**Owner decision / authority:** owner explicitly delegated repeated P90 REAL v3
ARM/DISARM to ChatGPT for the current stabilization cycle. Pre-change protected
GitHub/source/installed release was `f77a074aaf2982dfed881a0efcc80567d449d336`.
At the decision checkpoint, native source PID 806824/session
`665d34849d9846339ca42419719be542` and R06 SOURCE_ONLY observer were healthy,
technical readiness was `READY_FOR_OWNER_ARM`, while mainnet gate, enabled
execution permissions and generic/account arm sessions remained zero.

**Prepared implementation:** one shared Dashboard/delegated owner-arm
orchestrator plus exact static systemd ARM/DISARM units. Browser same-origin/
session checks remain on the Dashboard handler; delegated units require exact
systemd cgroup, current installed release and owner-decision marker and accept no
trading parameters. Installer installs them inert and does not manage/enable
them. The same changeset adds the missing disarmed release dependency barrier:
all previously-active MAIN/SUB private runtimes must produce new post-start
COMPLETE/PROVEN flat generations and both signed IPC proofs before observer
start. Read-only production smoke on installed 22af6687 proved this barrier
against live MAIN/SUB providers: PASS for 2 strategies / 2 accounts in 3 polls;
no gate/permission/ARM/Exchange mutation.

    CANON_CONFLICT=RESOLVED_AFTER_PROTECTED_MERGE
    OWNER_DECISION=YES
    IMPLEMENTED=SOURCE_PREPARED
    TESTED=LOCAL_COMPILE_NEGATIVE_CGROUP_AND_RELEASE_BARRIER_SMOKE_PASS_CI_PENDING
    DEPLOYED=NO
    DELEGATED_ARM_USED=NO
    LIVE_CHANGE=NO

Runtime deployment/ARM/soak evidence must be recorded separately after protected
CI/merge and exact verified release; this source checkpoint does not itself
authorize a broader Strategy/account/risk scope.

# 41. Bybit-current account inventory versus local Strategy lineage — OWNER DECISION / CHECKED HERE 2026-11-17 (#511)

Authority at this checkpoint: GitHub main `fe03b8d247ae0186b224b1c65e09091150b8049c`, source and installed equal; current owner decision requests Exchange-current truth, separate Strategy ID attribution, normal manual close/open reconciliation and typed pre-send denial, never automatic ARM.

READ-ONLY evidence before docs mutation: mainnet gate CLOSED, SUB has durable `PRIVATE_ACCOUNT_MUTATION_SAFETY_BLOCKED` latch. Earlier exact `PRE_MUTATION_SAFETY_BLOCK` command evidence is preserved in Issue #511; historical account `OPEN` rows are **not** independent Exchange exposure proof. This snapshot does not assert that new reconciler or recovery exists. Existing SUB recovery routines do not match an independently proven pre-send denial case. No local position/command/latch SQL mutation, no Exchange mutation, no permission change performed.

Decision route: ARCH §59.1, TC §4.17.1; implementation task Issue #511. `CANON_UPDATE=PREPARED`, `IMPLEMENTED=NO`, `DEPLOYED=NO`, `RUNTIME_BEHAVIOR_VERIFIED=NO`, `LIVE_CHANGE=NO`.


# 42. Directed component compatibility registry — OWNER DECISION / CHECKED HERE 2026-12-04 (#865)

**Source checkpoint:** GitHub protected `main` and this documentation branch
base were checked at
`b3b9289b8cea115a4b1b69384fdd5b27ef186dbb`. No existing open PR for the same
directed-registry architecture was found before this changeset.

**Current physical implementation observed in source:**

- `strategy_entry.p90l90_real_source_release_compatibility` remains the current
  compatibility table;
- `p90l90_real_source_compatibility.py` contains broad
  `consumer_contract_digest()` and `_REVIEWED_HISTORICAL_CONSUMERS` mapping;
- Gateway compatibility includes static
  `src/bybit_workbench/gateway_compatibility_865.json`;
- component release scripts still read/write/verify these legacy artifacts.

This is a proven source-level transitional implementation, not evidence of the
new directed registry. Current installed/loaded production bytes, PostgreSQL
rows/ACL, active resolutions and runtime failure behavior were **not checked**
by this DOCS changeset.

**Approved target:** ARCH §50.1.1 and DEV §50.6.1. Release Controller becomes
the only registry writer; runtime consumers verify only their declared
upstream contracts; providers do not validate downstream versions; unrelated
rows cannot block a component; incompatible input becomes local
`BLOCKED_INPUT_CONTRACT` with no new dependent financial action, while safe
health/alert/retry and unrelated lanes remain alive.

```text
OWNER_DECISION                         = YES
CANON                                  = AFTER_PROTECTED_MERGE
DIRECTED_REGISTRY_IMPLEMENTED          = NO
LEGACY_COHORT_RUNTIME                  = PRESENT_IN_SOURCE
POSTGRESQL_MIGRATED                    = NO
COMPONENTS_DEPLOYED                    = NO
RUNTIME_BEHAVIOR_VERIFIED              = NO
PRODUCTION_MUTATION_BY_THIS_CHANGESET  = NONE
LIVE_CHANGE                            = NO
```

Next implementation is one causal #865 migration with maximum two cohesive
PRs: expand/backfill/shadow/migrate through the generic component rail, then
legacy enforcement cleanup only after exact runtime acceptance. It must not
grow incident-specific controllers or expand the common dispatcher/global
digest to release Observer.

## PostgreSQL maintenance lifecycle — OWNER DECISION 2026-12-11 (#642)

Policy authority: ARCH §61.7; DEV §48.3.1; TC §4.19.4; OBS §7.10.6.
Existing MAINTENANCE disk-housekeeping, PostgreSQL diagnostic/readiness,
system backup and storage-retention owners remain; no new architecture
layer or filesystem root. Target: native partition lifecycle/autovacuum,
bounded current generations, independent routine retention, exceptional
targeted FULL with automatic safe-window/manual owner modes.

Pre-publication GitHub snapshot 2026-12-11: main
`5afe080a12a39e7cb060e20ed61aa560fe83ed2c`; existing draft PR #1086 head
`f648df36cb66083d2621b34cd20558672c271236`, source candidate only.
Four CI terminal PASS observed for that exact head. Native tests include
systemd start barrier and natural oneshot drain; no production coordinator,
DDL or physical reduction inferred from CI. Current host state is NOT
CHECKED HERE in this documentary revision; earlier measured host receipts
remain dated evidence in Issue #642. Implementation of new policy,
partition migrations, installed actuation, production physical reclaim,
recovery behavior and seven-day stability all NOT VERIFIED here.
No new current service, actor privilege or release identity is claimed.
