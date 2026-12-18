# CRIPTA — текущая карта проекта

**Версия:** 12.59
**Дата:** 2026-12-18
**Статус:** текущая карта реализации; не заменяет архитектурный контракт

**TARGET / CHECKED HERE 2026-12-18 — SM-01, NOT IMPLEMENTED/DEPLOYED:** OWNER DECISION #865 comment 7842721222 задаёт пять целевых runtime ролей в ARCH §62, не фактический inventory. Verified remote/source mirror 4b1fd8614737e010750e0fe8b2c46de5e5c9b113, clean status; robot 0.11.14, 527 commands/24 services per capability summary, 153 registered worktrees, no named Strategy Monitor match. Existing CORE draft #1256 head bfe964e7ff4cb85bc2105c4e2ca05ebd13f89a9c preserved; job d95cd71501f74ab2e7ea523b9ae46af6546101a90514878788ab325f619d3338 HANDOFF_CLAIMED freshly observed. Prior SM-01 service readback Observer FAILED exit 44, runtime read-only DB role cripta verified; actual strategy rows, position/ACL/behavior and claimed job terminal outcome NOT VERIFIED. No production stop/restart, DDL, financial mutation or new runner. Old service inventory below remains existing/historical evidence, not target dependency list.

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

## 1.2 Historical operational identity registry — 2026-09-28

Exact release hashes, unit deltas and flat-state receipts from this dated
checkpoint remain in Git history. They do not establish current runtime state.
Current identity rules belong to DEVELOPMENT_RELEASE §§26–27 and MAP §1.4.

The preserved conclusion is fail-closed: an operational delta is not a full
installed/loaded release and cannot make SOURCE_LIVE_IDENTITY pass.
## 1.2.1 Historical T3 release checkpoint — 2026-09-30

T3 exact hashes, services and backup path are preserved in Git history.
The lasting result was an exact verified release with runtime and research
tooling separated; it grants no current MICRO_LIVE/LIVE rights.

Required historical marker retained for governance:
Entry shadow scanner RETIRED by owner decision 2026-10-01.
## 1.2.2 Historical T4 runtime/legacy cleanup checkpoint — 2026-09-30

Detailed PID, archive hashes and service observations remain in Git history.
The durable result is that legacy runtime roots were archived and removed only
after zero-reference and restore verification. Current filesystem boundaries
belong to §1.5 and DEVELOPMENT_RELEASE §42.
## 1.2.3 Historical health/backup repair checkpoint — 2026-09-30

Detailed release hashes and timer receipts remain in Git history. Current
backup retention, actor and recovery contracts belong to DEVELOPMENT_RELEASE
§§14–19; historical success is not current backup or runtime proof.
## 1.3 Historical permission-hardening checkpoint — 2026-09-28

The dated chmod/chown/ACL commands and smoke receipts remain in Git history.
Current operations must select the operation-specific actor and run fresh
read-only actor/path preflight under DEVELOPMENT_RELEASE §§13.1, 19.1–19.6.
Historical success grants no current mutation authority.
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

### SentinelX capability summary — CHECKED HERE 2026-12-15

Read-only `sentinel_capabilities(detail=summary)` on `robot`, agent 0.11.14,
returned 527 allowed commands, 24 services and 7 file-operation paths (one writable).
Full detail was truncated by the connector. Exact new inventory, equivalence,
invocation frequency and change provenance are NOT_CHECKED_HERE. The 525-entry
classification below is a dated 2026-12-14 snapshot, not a current allowlist
classification or authorization to delete/change entries. No policy mutation
was performed by this documentation audit.

### SentinelX capability snapshot — CHECKED HERE 2026-12-14

Fresh `sentinel_capabilities(detail=summary)` on host `robot` returned agent
`0.11.14`. The current policy summary after the bounded maintenance cleanup is:

```text
allowed_commands = 525
services          = 22
file_ops_paths    = 6
writable_paths    = 1
playbooks         = 13
trusted_fetch_hosts = 2
```

This snapshot records one narrow administrative maintenance change. The
SentinelX editor replaced ten current `recover`/`rollback` entries containing a
specific SHA with SHA-independent prefixes for `storage_retention`,
`rolling_state_retention`, `disk_housekeeping`, `disk_reclaim` and
`disk_reclaim_pg_diagnostics`. It then removed 29 obsolete entries: 22 older
entries strictly shadowed by those prefixes (16 `rolling-controller-v2` lines
and six `controller-v4` lines), three legacy PostgreSQL diagnostics whose
hard-coded OIDs no longer exist and are covered by the dynamic diagnostics
rail, and four `pg_restore --list` entries for backup generations that no
longer exist. The ACL/`GRANT` PostgreSQL command, `install`, `activate`,
`deactivate`, `apply-canary`, all current `system_backup` entries, older
controller paths and unrelated command families were not changed.

The structured editor validated YAML after each edit and retained the
pre-deletion backup at
`/etc/sentinelx/config.yaml.bak.20261214-111321-560400`; the earlier checkpoint
backup remains available. SentinelX was
restarted through its reviewed service route and returned `active (running)`;
the agent reconnected successfully. The post-cleanup invalid-SHA smoke tests
were accepted by the new prefixes and rejected by the controllers before any
journal operation or mutation.

This does not claim that typed capability families from SECURITY v1.6 are
implemented. `detail=summary` was used, so the exact execution mode remains a
separate live fact. Positive recovery/rollback execution, full capability
payload, old-generation obligation mapping and runtime behavior were not
performed here. No DB, trading, runtime or production service was changed.

Operation and actor selection: DEVELOPMENT_RELEASE §13.1; tool procedure:
§19.5–19.6; capability schema: SECURITY; exact tokens: GLOSSARY §15.

```text
CAPABILITY_FAMILY_CANON=YES
SENTINEL_CAPABILITY_FAMILY_IMPLEMENTED=NO
CURRENT_SENTINEL_CAPABILITY_INVENTORY=CHECKED_HERE
CURRENT_SENTINEL_DETAIL=SUMMARY
CURRENT_ALLOWED_COMMANDS=525
SENTINEL_MAINTENANCE_PREFIX_PATCH=APPLIED
SENTINEL_REDUNDANT_LINES_REMOVED=29
SENTINEL_LEGACY_POSTGRES_REMOVED=7
SENTINEL_RESTART_VERIFIED=YES
PRODUCTION_POLICY_CHANGED_BY_THIS_DOCS_CHANGESET=NO
```

### Research worktree allowlist provenance — CHECKED HERE 2026-12-14

Read-only inventory found 189 SentinelX allowlist entries for
`/data/cripta/research/worktrees/`, covering 23 unique worktree names. Twenty-two
directories currently exist. The only absent directory is
`microstructure_joint_4f_20261023`.

The absent directory is **not** a stale-entry deletion candidate. The canonical
source checkout contains
`research/microstructure/FIRSTMONTH_JOINT_4F_RUN_CONTRACT_2026-10-23.md`, which
explicitly reserves that isolated worktree and the corresponding research run
root. The run root exists and contains 11 result/source-snapshot subtrees. The
contract and snapshots keep the work research-only and state that
`RESEARCH-READY` is not implied; this is an obligation to preserve a controlled
research route, not permission for LIVE, DB or production use.

The worktree directory may be recreated under the documented actor/path
contract. Therefore the current disposition is:

```text
MICROSTRUCTURE_JOINT_4F_WORKTREE=ABSENT
MICROSTRUCTURE_JOINT_4F_ALLOWLIST=KEEP
RESEARCH_ALLOWLIST_SAFE_DELETE_CANDIDATES=0
```

No allowlist edit, research-file change or job execution was performed during
this provenance check.

### Full SentinelX allowlist classification — CHECKED HERE 2026-12-14

The owner-supplied read-only snapshot of `/etc/sentinelx/config.yaml` contains
exactly `525` `allowed_commands`. Snapshot SHA-256:
`c89e88644cadd07ec9a15547ac7cc58ab738049e8996a832481070d0d95e5c46`.

The refreshed source-level classification is:

| Disposition | Count | Meaning |
| --- | ---: | --- |
| `KEEP` | 227 | established read-only, research, or SHA-independent rails with a current obligation |
| `REVIEW` | 298 | not proven removable; includes current lifecycle, actor, backup and administrative routes |
| `CONSOLIDATE` | 0 | no new consolidation proven by this snapshot |
| `DELETE` | 0 | no new deletion proven by this snapshot |

Family breakdown:

```text
RESEARCH                         189 KEEP
READ_ONLY_GENERIC                 27 KEEP
MAINTENANCE                       11 KEEP / 138 REVIEW
BACKUP                            28 REVIEW
POSTGRES                           8 REVIEW
PYTHON                             34 REVIEW
SERVICE                            20 REVIEW
GIT                                 7 REVIEW
DASHBOARD                           4 REVIEW
NETWORK_PACKAGE                    15 REVIEW
OTHER                              44 REVIEW
```

`REVIEW` does not mean that a command is unnecessary. It means that its
obligation was not proven equivalent to another route during this inventory;
the current lifecycle/actor/backup safety rails therefore remain intact. The
29 deletions recorded above are the only proven removals in the current
maintenance scope. This classification is a read-only audit of the supplied
snapshot and did not edit SentinelX or execute any newly introduced command.

### Maintenance REVIEW obligation map — CHECKED HERE 2026-12-14

The 149 maintenance-family entries split into 11 already proven
SHA-independent/ACL rails and 138 `REVIEW` entries. The 138 are not a deletion
queue: their obligations remain tied to release identity, lifecycle state,
backup/recovery or PostgreSQL safety.

```text
install                         40
recover                         22
rollback                        22
activate                        18
deactivate                      18
apply-canary                     8
review                           4
review-backup                    1
authorize-backup                 1
start-backup                     1
cancel-backup                    1
system_backup_job proof routes   2
TOTAL REVIEW                   138
```

No equivalence proof currently exists that would allow removing a whole
controller generation or replacing lifecycle/backup actions with the five
SHA-independent rails. In particular, `install`, `activate`, `deactivate` and
`apply-canary` are distinct from recovery; the backup authorization/start/
cancel/proof routes are distinct from ordinary system-backup retention; and
the PostgreSQL ACL route remains an independent administrative obligation.
Therefore this stage produces **DELETE=0** and **CONSOLIDATE=0** for the 138
maintenance entries. Any later mutation requires, per entry family, the loaded
release identity, rollback predecessor, current job references and a
reversible backup/negative smoke proof.

### Backup REVIEW obligation map — CHECKED HERE 2026-12-14

The 28 `BACKUP`-family entries remain `REVIEW`. They cover four different
obligations and therefore cannot be collapsed into one generic backup prefix:

```text
artifact/hash/manifest/archive verification   = 14
backup root/size/inventory diagnostics        =  8
backup service state control                  =  2
backup/recovery coordination                  =  4
TOTAL REVIEW                                 = 28
```

The supplied config snapshot does not prove that any dated path is absent on
the host, nor that a backup-generation command has no rollback or retention
consumer. `start`/`reset-failed` routes are state-changing controls, while
hash/manifest/archive checks are evidence routes; they have different actors
and failure consequences. No backup entry is therefore a safe deletion or
consolidation candidate from this snapshot alone.

### PostgreSQL REVIEW obligation map — CHECKED HERE 2026-12-14

The eight `POSTGRES`-family entries remain `REVIEW` because they represent
different actors and effects:

```text
runtime read audit (`cripta`)                    = 1
administrative read audit (`postgres`)           = 1
read-only table/index diagnostics (`postgres`)   = 4
explicit ACL/grant contract (`postgres`)         = 1
PostgreSQL data-directory capacity check         = 1
TOTAL REVIEW                                    = 8
```

The four diagnostics are bounded read-only queries with explicit database
identity and transaction-read-only guards. The ACL route is deliberately a
separate administrative operation and cannot be replaced by a diagnostic
query; the runtime and administrative audit routes also cannot be merged
because their Unix/DB actors differ. The snapshot therefore proves no safe
`DELETE` or `CONSOLIDATE` candidate in this family.

### Python REVIEW obligation map — CHECKED HERE 2026-12-14

The 34 `PYTHON`-family entries remain `REVIEW`; the interpreter token alone is
not a safe grouping key. The snapshot contains distinct obligations for:

```text
generic interpreter / actor probes
check/apply/rollback migration helpers
P90 compaction and maintenance helpers
paper/real preparation and prearm controls
account/position recovery controls
release-controller and closure gates
source/archive verification helpers
```

These routes differ in Unix actor (`cripta`, `postgres`, `root`), interpreter
environment, mutation capability and financial/recovery scope. In particular,
the presence of `python3` does not imply permission to replace a bounded
runtime or release route with a generic interpreter prefix. No obligation
equivalence is proven from the config snapshot, so this family yields
`DELETE=0` and `CONSOLIDATE=0`.

### Service REVIEW obligation map — CHECKED HERE 2026-12-14

The 20 `SERVICE`-family entries remain `REVIEW` and split by effect:

```text
unit/service and journal diagnostics          = 11
exact unit-file/source hash evidence          =  2
start/stop/reset-failed controls              =  5
release-controller/source-sync routes         =  2
TOTAL REVIEW                                  = 20
```

Diagnostics and hash checks are evidence routes; start, stop and reset-failed
are operational mutations. Release-controller and source-sync controls have
their own single-writer and loaded-identity obligations. They cannot be safely
represented by one generic `systemctl`/`journalctl` prefix, so this family
produces no proven `DELETE` or `CONSOLIDATE` candidate.

### SERVICE source-contract audit — CHECKED HERE 2026-12-14

The source and unit files were read through the existing read-only source
route. They confirm that the 20 entries are not interchangeable aliases:

* `cripta-disk-reclaim.service` is a manual-only, root-owned, one-shot repair
  unit with an execution fence, protected write paths and a bounded timeout.
* `cripta-disk-reclaim-pg-diagnostics.service` is a separate read-only
  PostgreSQL diagnostic unit running as `postgres`, with its own credentials,
  timer, execution fence and actor contract. Its binding explicitly declares
  `no write executor`.
* The release controller is a root-owned single-writer boundary with loaded
  identity, protected source/runtime/release paths and a six-hour bound; its
  static tests cover controller identity, installer separation and the
  source-sync transition.
* `cripta-source-sync.service` is a distinct `cripta`-owned fast-forward
  source-checkout route. It cannot be substituted by a release-controller
  start or by a generic service prefix.

The maintenance unit status tool is not evidence that these exact routes are
interchangeable: the maintenance services are governed by their allowlisted
command strings and their source-level contracts. A short journal tail can
prove only the observed tail, not historical invocation frequency; no trusted
bounded invocation ledger was available here.

```text
SERVICE_CONTRACT_STATUS=KEEP
SERVICE_SAFE_DELETE_CANDIDATES=0
SERVICE_SAFE_CONSOLIDATE_CANDIDATES=0
SERVICE_INVOCATION_FREQUENCY=NOT_CHECKED_HERE
SERVICE_CONFIG_CHANGED=NO
SERVICE_RUNTIME_DB_PRODUCTION_CHANGED=NO
```

This closes the SERVICE read-only pass. Any future reduction requires a
trusted invocation/job manifest plus a capability-preserving replacement
matrix for the exact unit, actor and effect. No SentinelX configuration,
service state, runtime, database or production data was changed by this pass.

### Git REVIEW obligation map — CHECKED HERE 2026-12-14

The seven `GIT`-family entries remain `REVIEW`:

```text
source-checkout worktree/status/HEAD forensic  = 3
remote ref/fetch provenance                    = 2
generic Git/GitHub CLI placeholders            = 2
TOTAL REVIEW                                  = 7
```

The source-checkout routes are read-only but actor- and path-specific
(`cripta`, `/srv/cripta/source_checkout`). Remote fetch/refs routes have
network and provenance effects, while generic `git`/`gh` entries are not proof
that arbitrary Git operations are intended. These obligations are not
equivalent, so no safe `DELETE` or `CONSOLIDATE` candidate is proven.

### GIT source-contract audit — CHECKED HERE 2026-12-14

The seven entries were compared with the current route contracts rather than
with the generic tokens `git`, `gh` and `sudo gh`:

* the three source-checkout probes are bounded forensic reads under the
  `cripta` actor and fixed roots; they report worktree membership, `HEAD` and
  porcelain status, but do not form a general Git writer;
* the two remote-ref/fetch routes have network and provenance effects and are
  tied to an exact remote/ref or a named research worktree; a fetch is not
  equivalent to a local status or `rev-parse` read;
* the two generic CLI placeholders do not establish a safe command family:
  they have no fixed path, actor, subcommand or output bound and therefore
  cannot replace any of the typed routes.

The source and bootstrap contracts separately require the authoritative
GitHub `main`, isolated worktrees, exact actor selection and discovery of
existing branches/jobs before resuming a task. A generic prefix would weaken
those controls. No trusted invocation ledger or bounded job manifest was
available here, so historical frequency remains unverified.

```text
GIT_CONTRACT_STATUS=KEEP
GIT_SAFE_DELETE_CANDIDATES=0
GIT_SAFE_CONSOLIDATE_CANDIDATES=0
GIT_INVOCATION_FREQUENCY=NOT_CHECKED_HERE
GIT_CONFIG_CHANGED=NO
GIT_RUNTIME_DB_PRODUCTION_CHANGED=NO
```

This closes the GIT read-only pass. Any future reduction requires an exact
route-by-route replacement matrix that preserves actor, root, remote/ref
provenance and output bounds. No SentinelX configuration, repository state,
runtime, database or production data was changed by this pass.

### Dashboard REVIEW obligation map — CHECKED HERE 2026-12-14

The four `DASHBOARD`-family entries split into two distinct routes:

```text
nginx configuration syntax checks             = 2
commit-bound dashboard UI deployment          = 2
TOTAL REVIEW                                  = 4
```

`nginx -t` is a read-only configuration check. The UI deployment entries carry
an exact commit and are a deployment mutation with their own backup, loaded
identity and rollback gates. They cannot be collapsed into a generic dashboard
command; no safe `DELETE` or `CONSOLIDATE` candidate is proven.

### Network/package and OTHER REVIEW obligation map — CHECKED HERE 2026-12-14

The final two families complete the snapshot-wide review pass:

```text
NETWORK_PACKAGE REVIEW                         = 15
OTHER REVIEW                                   = 44
```

`NETWORK_PACKAGE` combines network inspection/transfer, package-manager and
container-related routes. Read-only probes are not equivalent to package or
container mutations, and a generic network command does not prove a safe
replacement for an actor- or host-specific route.

`OTHER` contains generic filesystem, process, text, archive and utility
commands. Several are potentially mutating (`cp`, `mv`, `rm`, `chmod`,
`chown`, `sed`, `tee`, `mkdir`, `ln`), while the inspection commands have
different paths and actors. Their broad names are therefore insufficient for
safe prefix consolidation. Both families produce `DELETE=0` and
`CONSOLIDATE=0` from this snapshot.

### Dashboard source-contract audit — CHECKED HERE 2026-12-14

The four Dashboard entries have two different safety classes. `nginx -t` (and
its `sudo` form) is a bounded syntax check; it does not deploy or reload the
Dashboard. The two deployment routes are commit-bound mutations: the release
installer compares Dashboard bytes with the exact Git commit, maintains the
independent `DASHBOARD_UI_COMMIT` identity, preserves the current UI across a
runtime deploy and uses the separate Dashboard deployer/controller path.

The source tests also keep Dashboard presentation/read-model deployment
separate from trading runtime restart and preserve a previous UI release for
rollback. Therefore the syntax checks cannot replace deployment controls, and
the deployment controls cannot be reduced to a generic `nginx` or dashboard
prefix.

```text
DASHBOARD_CONTRACT_STATUS=KEEP
DASHBOARD_SAFE_DELETE_CANDIDATES=0
DASHBOARD_SAFE_CONSOLIDATE_CANDIDATES=0
DASHBOARD_INVOCATION_FREQUENCY=NOT_CHECKED_HERE
DASHBOARD_CONFIG_CHANGED=NO
DASHBOARD_RUNTIME_DB_PRODUCTION_CHANGED=NO
```

### NETWORK_PACKAGE and OTHER source-contract audit — CHECKED HERE 2026-12-14

The remaining 59 entries were checked by effect class, not by executable name:

* `NETWORK_PACKAGE` contains network transfer/inspection, package-manager and
  container-related obligations. `curl`/`wget` reads or transfers data;
  `apt update` and `apt install` have different package-cache and installed
  dependency effects. They require different actors, roots, network bounds
  and recovery evidence, so no common prefix is safe.
* `OTHER` contains path-specific filesystem, process, text, archive and
  utility routes. Inspection commands and mutations (`cp`, `mv`, `rm`,
  `chmod`, `chown`, `sed`, `tee`, `mkdir`, `ln`) have materially different
  effects and rollback obligations. A generic utility token cannot preserve
  those boundaries.

No trusted invocation ledger or bounded job manifest was available for either
family. The snapshot therefore proves neither historical irrelevance nor
capability equivalence:

```text
NETWORK_PACKAGE_CONTRACT_STATUS=KEEP
NETWORK_PACKAGE_SAFE_DELETE_CANDIDATES=0
NETWORK_PACKAGE_SAFE_CONSOLIDATE_CANDIDATES=0
NETWORK_PACKAGE_INVOCATION_FREQUENCY=NOT_CHECKED_HERE
OTHER_CONTRACT_STATUS=KEEP
OTHER_SAFE_DELETE_CANDIDATES=0
OTHER_SAFE_CONSOLIDATE_CANDIDATES=0
OTHER_INVOCATION_FREQUENCY=NOT_CHECKED_HERE
NETWORK_OTHER_CONFIG_CHANGED=NO
NETWORK_OTHER_RUNTIME_DB_PRODUCTION_CHANGED=NO
```

This closes the final three read-only family passes. Any future cleanup must
start from a named route, trusted invocation evidence and a capability-
preserving replacement matrix; no SentinelX configuration, service state,
repository state, runtime, database or production data was changed.

### Snapshot-wide disposition closure — CHECKED HERE 2026-12-14

All 525 entries are now accounted for exactly once:

```text
KEEP          227
REVIEW        298
CONSOLIDATE     0
DELETE          0
TOTAL         525
```

The 298 `REVIEW` entries are retained because their obligation, actor, path,
release identity, rollback dependency or mutation effect was not proven
equivalent to another route. This closes the classification pass; it does not
authorize a new SentinelX mutation. Any future cleanup must start from a
separate, bounded equivalence proof for a named family.

### REVIEW evidence audit — CHECKED HERE 2026-12-14

The live read-only checks used host `robot`, agent `0.11.14`, policy summary
`allowed_commands=525`, and source checkout HEAD
`883025cf8763c0e9b7a93ed326b8e3e91e2494ee`, which matched GitHub `main` when
the audit started. GitHub `main` subsequently advanced to
`da3a28ab5a2a89a30c20203ea1505cc4437065f2`; no SentinelX state changed, and
any future mutation must rediscover/rebase against that newer head.
The exposed file-operation paths are read-only `/etc`, `/var/log`, `/var/www`,
`/opt`, `/srv` plus read/write Research; no new path or allowlist entry was
added.

The source contracts prove distinct obligations: maintenance entrypoints
perform commit identity, installed-generation, lock and rollback checks;
`system_backup` has a separate `execution_guard` and root-owned backup service;
market retention runs as `postgres`; state retention runs as `root`. These are
not interchangeable generic command prefixes.

Actual invocation frequency for the 298 `REVIEW` entries is
`NOT_CHECKED_HERE`: the exposed SentinelX read routes provide no bounded
per-command execution ledger, the host's `/var/log/sentinelx/mutations.log`
contains only four historical file-operation records (latest 2026-10-05), and
searches of exposed text logs found no current maintenance invocation ledger.
This is an evidence gap, not proof that the commands are unused. Therefore no
additional `DELETE` or `CONSOLIDATE` is authorized by this audit.

To reduce `REVIEW`, a future bounded audit must supply a trusted invocation
export or job/rollback manifest for a named family, then prove capability
equivalence and preserve actor/path/backup/recovery obligations. Adding a new
server audit path or allowlist command is a separate owner-approved
configuration change and was not attempted here.

### PostgreSQL REVIEW bounded audit — CHECKED HERE 2026-12-14

The eight `POSTGRES` entries were audited as one bounded family without
executing any new database command. The snapshot contains exactly:

```text
runtime wrapper (`cripta`, cripta-postgres-audit runtime)       = 1
admin wrapper (`postgres`, cripta-postgres-audit admin)         = 1
read-only table diagnostics (`postgres`, fixed Python routes)   = 2
read-only index diagnostics (`postgres`, fixed Python routes)   = 2
explicit ACL/grant contract (`postgres`, fixed psql)            = 1
PostgreSQL data-directory capacity check                        = 1
TOTAL                                                           = 8
```

The source capability catalog marks the two wrapper routes
`SOURCE_IMPLEMENTED`, fixes the executable and database, restricts `query_id`
to enums, requires the canonical Unix actor, and enforces a read-only
transaction with 15-second/131072-byte bounds. The fixed diagnostics and ACL
routes have distinct SQL, actor and failure obligations; none is a generic
`psql` permission.

The available read-only evidence did not provide historical invocation
frequency. Searches of exposed text logs found no
`cripta-postgres-audit-*`, `pgstattuple_approx`, `pgstatindex` or equivalent
invocation records. PostgreSQL log files are present under `/var/log/postgresql`
but are unreadable by the current SentinelX Unix user (`EACCES`); no privileged
read route, ACL, or allowlist entry was added. Running one of the audit
commands now would prove only a new invocation, not historical use, so it was
not done.

```text
POSTGRES_INVOCATION_FREQUENCY=NOT_CHECKED_HERE
POSTGRES_CONTRACT_STATUS=KEEP
POSTGRES_SAFE_DELETE_CANDIDATES=0
POSTGRES_SAFE_CONSOLIDATE_CANDIDATES=0
```

To continue this family, provide a trusted privileged read-only export of the
PostgreSQL/auth/service audit history (or a bounded job manifest) covering the
retention and rollback horizon. Only then can a per-entry capability matrix be
completed. Until that evidence exists, all eight remain `REVIEW`.

### Backup REVIEW bounded audit — CHECKED HERE 2026-12-14

The existing exact backup-path inventory was checked through already allowed
read-only routes. The live root `/data/cripta/backups/system` currently contains
the two canonical dated generations `20261209T181854Z` and
`20261210T032035Z`, plus candidate/heap-proof evidence directories; the
release-backup archive remains populated and is independently inventoried.

Twenty `BACKUP` entries in the supplied snapshot point to dated paths that are
absent from the live root:

```text
BACKUP_STALE_DATED_PATH_ENTRIES=20
BACKUP_STALE_PATHS_CONFIRMED=YES
BACKUP_SOURCE_LITERAL_REFERENCES=NONE_FOUND
```

This is a real stale-path finding, not proof that the entries can already be
deleted. The current source contract is dynamic: `system_backup_job.py` requires
exactly two canonical generations, root-owned sealed files, an execution guard,
timer-window checks, and independently recorded restore proofs. The backup
service is root-owned and the timer/recovery controls remain separate. The
older `sha256sum`/`cat`/`tar -tzf`/`du`/`ls` commands are historical evidence
routes and are not the same capability as the sealed `review-backup` contract.

The source checkout contains no literal references to the twenty old dated
paths, but no bounded historical invocation ledger or rollback manifest was
available to prove that an owner still relies on those exact forensic commands.
Therefore the disposition is deliberately intermediate:

```text
BACKUP_STALE_PATH_DISPOSITION=REVIEW_CANDIDATE
BACKUP_DELETE_AUTHORIZATION=NO
BACKUP_CONSOLIDATE_AUTHORIZATION=NO
```

To promote these 20 entries to `DELETE`, the sealed backup review route must be
shown to cover the same artifact/hash/archive evidence and the historical
rollback horizon must be closed. Until that equivalence proof exists, the
entries remain in `REVIEW`; no SentinelX configuration or backup data was
changed by this audit.

### Backup capability-equivalence audit — CHECKED HERE 2026-12-14

The 20 stale-path entries were compared with the actual sealed controller
route. The result is **partial equivalence**, not a blanket replacement:

```text
stale inventory routes (du/ls)                         =  5
stale artifact/hash/archive routes (sha256/cat/tar)   = 15
TOTAL                                                  = 20
```

`review-backup` enters `backup_control`, proves the installed release identity,
acquires the maintenance interlocks, and calls the sealed job's `review()`.
That review returns `ADMISSION_CHECK` and verifies exactly two canonical
generations, root-owned sealed files, configuration inventory, database size,
previous-archive size, free-space budget and timer window. It does **not** by
itself produce a full archive hash/readback or restore receipt.

The stronger evidence route is separate: `start-backup`/the file-restore
worker records `ARCHIVE_FILE_RESTORE_VERIFIED`, validates project and
configuration readback, checks cleanup, preserves the two protected
generations, and records `rotation_authorized=false` and
`full_server_restore=false`. Rollback consumes these receipts through the
separate rollback-proof contract.

Therefore:

```text
BACKUP_REVIEW_EQUIVALENCE=PARTIAL
BACKUP_INVENTORY_REPLACEMENT=PROVISIONAL
BACKUP_HASH_ARCHIVE_REPLACEMENT=NOT_PROVEN_BY_REVIEW_ONLY
BACKUP_20_ENTRY_DELETE_AUTHORIZATION=NO
```

The five stale inventory routes may eventually be replaced by the generic
current-root inventory plus sealed admission evidence. The fifteen hash/
manifest/archive routes require an explicit proof that the authorized restore
receipt is the canonical replacement for their historical forensic purpose.
No `DELETE` or `CONSOLIDATE` was applied; SentinelX configuration, backup data,
runtime, DB and production remain unchanged.

### Backup full-proof implementation boundary — CHECKED HERE 2026-12-14

Source and maintenance tests prove the stronger replacement contract exists:

```text
SOURCE_FULL_RESTORE_PROOF=IMPLEMENTED
SOURCE_FULL_RESTORE_TESTS=PASS_IN_SOURCE_SUITE
LIVE_FULL_RESTORE_RECEIPT=NOT_CHECKED_HERE
```

The source/test path records a receipt SHA, verifies archive/file readback,
checks configuration and project extraction, cleans the isolated scratch area,
rechecks the two protected generations, and records
`rotation_authorized=false`, `full_server_restore=false` and
`restored_code_executed=false`. The rollback/readiness tests also consume the
database and file receipts without treating them as permission to publish or
rotate.

The live backup root exposes receipt filenames, but the current SentinelX
read-only actor has no approved route to read their contents. No restore job
was started merely to manufacture a new receipt. Consequently source/test
proof is insufficient to delete the fifteen historical hash/manifest/archive
entries from the live allowlist:

```text
BACKUP_15_ARTIFACT_ROUTES=REVIEW
BACKUP_LIVE_RECEIPT_EQUIVALENCE=NOT_CHECKED_HERE
BACKUP_NEXT_MUTATION=BLOCKED_FOR_EVIDENCE
```

The required evidence is an existing trusted receipt/job manifest for the
current rollback horizon, read through an already authorized privileged
read-only route. Until then, the capability-preserving decision remains
`DELETE=0`, `CONSOLIDATE=0` for these routes.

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



### Read-only access route — current navigation

Для каждой диагностики заново выбрать operation/canonical actor/capability по
DEVELOPMENT_RELEASE §13.1, затем проверить live tool policy, effective Unix/DB
actor и project authorization по §19.5. Успех старого вызова или другой роли не
доказывает current access. PostgreSQL forensic обязательно фиксирует
`current_user` и exact grant scope; runtime audit, admin/schema audit и
migration — разные routes. Этот MAP не хранит reusable literal commands.

Fresh read-only preflight обязателен перед выводом `ACTOR_MISMATCH`,
`UNIX_PERMISSION_GAP`, `DB_GRANT_GAP` или `SENTINEL_POLICY_GAP`. Никаких новых
sudo/Unix/DB/SentinelX прав данным documentation changeset не выдаётся.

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

Название раздела и gate tokens сохранены как governance compatibility anchors.
Значения ниже являются dated 2026-09-28 evidence, а не current host proof;
current authorization boundary задаёт §21.

Current readiness checkpoint:

```text
CANON_CURRENT                         = PASS
REMOTE_COMMIT_VERIFIED                = PASS
SOURCE_LIVE_IDENTITY                  = NOT READY FOR ARM (operational deltas outside full release)
TESTS                                 = PASS
LIVE_EQUIVALENCE                      = NOT YET DECLARED PASS
PAPER_REAL_DECISION_PARITY            = NOT CHECKED HERE
OPERATIONAL_DELTA_COMMIT              = HISTORICAL REGISTRY ONLY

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

## 18.2 Historical R1 MICRO_LIVE runtime registry — 2026-10-05

The exact R1 cohort, release hashes and arm-state snapshot were removed from
active MAP and remain in Git history. R1 is retired (TRADING_CONTOUR §1.10;
INDEX §56); this checkpoint cannot describe current runtime or authorize arm.
Current authorization boundary is recorded in §21.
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

# 21. Current blocker matrix — consolidated 2026-12-12

Матрица содержит только незакрытые current obligations. Dated evidence в других
разделах MAP не отменяет fresh verification; `NOT_CHECKED_HERE` не означает
failure и не разрешает выводить runtime status из source/CI.

| OBLIGATION | CANONICAL OWNER | CURRENT STATUS | REMOVAL GATE |
|---|---|---|---|
| exact actor/path/capabilities before server or DB mutation | DEV §§13.1, 19.1–19.6; MAP §§1.4–1.5 | required; current host evidence `NOT_CHECKED_HERE` | operation-specific preflight + receipt |
| R10b classification and retirement of residual legacy identity readers | ARCH §49; DEV §48 | `R10b REQUIRED`; completion not proved here | required readers migrated, parity/rollback proof, protected release acceptance |
| MAIN/SUB account-scoped private-state isolation and Exchange-current reconciliation | ARCH §59.1; TC §4.17.1; Issues #205/#511 | unresolved obligations retained; runtime `NOT_CHECKED_HERE` | signed per-account inventory, writer/reader isolation, recovery behavior proof |
| MarketSource/consumer staged migration | ARCH §60.5.1.1; OBS §7.10.5.8; Issue #470 | active staged roadmap | declared consumers migrated and terminal acceptance recorded |
| directed component compatibility and generic release rail | ARCH §50.1.1; DEV §§50.6.1, 50.7; Issues #849/#865 | source mechanisms exist; production/runtime acceptance `NOT_CHECKED_HERE` | directed registry migration + exact installed/loaded/runtime acceptance |
| PostgreSQL maintenance lifecycle / retention | ARCH §61.7; DEV §48.3.1; Issue #642 | canon/source evidence exists; current production result `NOT_CHECKED_HERE` | installed identity, behavior/recovery proof and required stability window |

Любой REAL/LIVE допуск остаётся отдельным gate TRADING_CONTOUR и не следует из
закрытия отдельной строки этой матрицы.

```text
READY_FOR_LIVE = NO
READY_FOR_MICRO_LIVE = NO
```

Это общий current authorization boundary, а не перенос исторического R1
runtime snapshot и не утверждение о состоянии production host.
# 22. Observation contour completion registry — 2026-10-02..2026-10-03

The former implementation narrative for MarketRegime, durable alerts and replay
is retained in Git history. Current capability and ownership contracts belong
to OBSERVATION_ANALYTICS, ARCH and RESEARCH_COMPUTE. MAYAK/Dispatcher remain
strategy-agnostic; observation/replay artifacts have no trading or Exchange
mutation rights. Any capability retirement still requires the BEFORE/AFTER
matrix and owner gate.
# 24. Dashboard UI release separation — current pointer

Dashboard UI release separation remains active. Presentation HTML/CSS and
strictly read-only projections may deploy independently under
DEVELOPMENT_RELEASE §8.1; auth/control/mutation or trading-decision changes stay
full runtime changes. Detailed dated deployment evidence is in Git history.
# 25. Real Entry account-state generation — historical repair registry

The 2026-10-06 repair evidence remains in Git history. Current account-state,
signed inventory, reconciliation and recovery obligations belong to ARCH §59.1,
TRADING_CONTOUR §4.17.1 and blocker matrix §21; no runtime status is inferred.
# 26. PAPER / REAL execution-mode parity — current contract pointer

PAPER/REAL must share Strategy/Entry/Exit semantics and choose exactly one
execution environment per attempt. Current owner: ARCH §7.2,
TRADING_CONTOUR §4.9 and GLOSSARY §11. The former R1 Stage 7B/7D hashes, test
counts and runtime snapshots are preserved only in Git history; they are not
current runtime proof or arm authorization.
# 27. R1 Entry-time protection — historical registry

R1 protection decisions and repair receipts are historical after R1 retirement.
The trading-history owner is TRADING_CONTOUR §1.10; details remain in Git history.
# 28. R1 order/cancellation audit — historical registry

The first-order and cancellation audit snapshot is retained in Git history and
must not be used as current Exchange, runtime or release evidence.
# 29. R1 causal cancellation repair — historical registry

Dated deploy hashes and runtime receipts are retained in Git history. R1 is
retired; current cancellation semantics come from the active routed canon.
# 30. Bybit time calibration / operator alarm — historical registry

The dated incident, alarm and repair evidence remains in Git history. Current
clock/admission/notification requirements belong to the routed owner docs.
# 31. Time-calibration and safety-observer repair — historical registry

Exact package and service receipts remain in Git history and are not current
installed/loaded/runtime evidence.
# 32. R1 terminal Entry cancellation lifecycle — historical registry

The former implementation checkpoint remains in Git history. Current generic
lifecycle and terminal-state contracts belong to ARCH, TC and GLOSSARY.
# 33. R1 pending Entry / structural lifetime — historical registry

ATR parity, timestamp, release-bound arm and operator-banner repair checkpoints
are retained in Git history. They grant no current R1 or LIVE authority; R1 is
retired under TRADING_CONTOUR §1.10 and INDEX §56.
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

## 37.4 R1/R2–R4 stage registry — historical

Detailed release, schema and test evidence remains in Git history. This stage is
not current runtime proof.
## 37.5 Identity/account migration stage registry — historical

The additive migration and compatibility checkpoint remains in Git history.
Later stages supersede its status; active obligations are consolidated in §21.
## 37.6 R5/R6 stage registry — historical

Writer/reader progress, exact hashes and test counts remain in Git history.
They do not prove completion of residual legacy-reader retirement.
## 37.7 Residual R5 audit registry — historical

Residual findings were inputs to later stages. Current unresolved classification
and retirement are represented by the R10b row in §21.
## 37.8 Report/archive/replay provenance registry — historical

Dated provenance inventory remains in Git history. Current reports/replays must
retain exact account/instrument provenance under ARCH §49 and DEV §48.
## 37.9 Account-scoped key preparation registry — historical

The expand-only key preparation checkpoint remains in Git history. It did not
by itself authorize cutover or legacy-key removal.
## 37.10 R7a MarketSource / InstrumentIdentity registry — historical

Foundation-stage evidence remains in Git history. Current MarketSource scope and
consumer contracts belong to ARCH §60.5.1.1 and OBS §7.10.5.8.
## 37.11 R7b reader-cutover registry — historical

The dated reader inventory remains in Git history. No remaining reader may be
silently classified or retired; R10b removal gate applies.
## 37.12 R8a analytical dual-write registry — historical

Dual-write foundation evidence remains in Git history and is not current parity
or production acceptance proof.
## 37.13 R8b feature coverage/parity registry — historical

Coverage counts and test receipts remain in Git history. Later migration gates
supersede this stage status.
## 37.14 R8c primitive/research-reader registry — historical

Primitive coverage and research-reader evidence remains in Git history; it does
not close legacy production-reader retirement.
## 37.15 R9a migration-verifier registry — historical

Pre-deploy verifier details remain in Git history. Current migrations require a
fresh exact-base verifier and rollback evidence.
## 37.16 R9b parity/restart/recovery registry — historical

Dated deployment and recovery receipts remain in Git history. They do not prove
current account isolation, reconciliation or runtime acceptance.
## 37.17 R10a/R10b legacy retirement registry — current boundary

R10a historical writer/fallback retirement evidence remains in Git history.
R10 is not complete:

```text
LEGACY_REQUIRED_READERS = NOT ZERO / R10b REQUIRED
MIGRATION_PREPARED = NO
CUTOVER = NO
```

R10b must classify every remaining reference as an active required reader,
historical preservation/export or dead compatibility. Removal requires migrated
owners, parity/restart/recovery and rollback evidence; see §21, ARCH §49 and
DEVELOPMENT_RELEASE §48. No legacy path may be removed merely to reduce text.
# 38. Current operational registry / historical checkpoint index

This section replaces the long 2026-10-22..2026-11-15 sequence of dated
worktree, R1 retirement, MAIN/SUB onboarding, retention, root-topology and
MarketSource checkpoints. Exact inventories, hashes, job IDs and runtime receipts
remain in Git history and linked Issues; they are not current authority or
runtime proof.

| AREA | CURRENT OWNER / STATUS |
|---|---|
| Git worktree housekeeping | DEVELOPMENT_RELEASE §50.4; Issue #153 is nonblocking backlog, but discovery remains mandatory; `SERVER_WORKTREE_DELETE=NOT STARTED` is historical, not a current inventory |
| repository root topology | DEVELOPMENT_RELEASE §50.0; physical status §19.1 |
| R1 | retired; TRADING_CONTOUR §1.10 and INDEX §56 |
| MAIN/SUB identity, private state and Exchange-current reconciliation | ARCH §59.1; TC §4.17.1; unresolved gates in §21 and Issues #205/#511 |
| runtime-release and PostgreSQL retention | ARCH §61; DEV §§14.1–14.2, 48.3.1; current acceptance gate in §21 / Issue #642 |
| MarketSource/consumer migration | ARCH §60.5.1.1; OBS §7.10.5.8; current staged gate in §21 / Issue #470 |
| component release/compatibility | ARCH §50.1.1; DEV §§50.6.1, 50.7; §21 / Issues #849/#865 |

No row authorizes production mutation, source sync, deploy, ARM or LIVE.
Fresh current host/DB/Exchange evidence remains operation-specific.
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
