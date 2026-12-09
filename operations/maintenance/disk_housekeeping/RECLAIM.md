# Physical diagnostics and reclaim screening

This independent read-only diagnostic runs as the exact postgres Unix/database
actor. It reads only eight fixed catalog targets in two bounded groups, with
35-second market and 45-second native_private group budgets, the unchanged
12-second individual statement cap, bounded lock timeouts, a protected
maintenance_diagnostics pgstattuple extension and no state writes. It emits
JSON to stdout; never grant the monitor generic postgres or extension access.

The planner is a pure function. Its minimum unused-byte/percentage thresholds
and growth margin are explicit caller-supplied parameters, not hardcoded
operational settings. It distinguishes heap internal free space from index
unused pages; neither is guaranteed filesystem reclaim. Volatile or invalid
indexes, custom tablespaces, TOAST indexes and exclusion indexes are not
automatic candidates. Even a candidate with adequate screening headroom
has authorized=false. A current tested recovery path, exact signed account
safety and consumer/lock proof, verified peak scratch/WAL budget and a separate
approved execution job remain mandatory. No blanket VACUUM FULL or inherited
one-time authorization. A single-index execution primitive is included and exercised on isolated
PostgreSQL 16. It checks catalog/physical identity, bounded session settings,
exact SQL identifiers, all neighboring indexes and constraints before/after,
and requires a trusted gate provider and durable intent. On an attempted DDL
failure or post-check failure, it returns OUTCOME_UNKNOWN for reconciliation,
never automatically retries or drops an index. No production gate provider,
CLI or persistent privileged scheduling is supplied by this increment.

## Readiness companion

The generic first-install controller v3 supports the fixed disk monitor and
disk_reclaim_readiness and disk_reclaim_pg_diagnostics bindings, retaining the older installed controller
unchanged. The separate read-only service runs as root solely to read the
managed config, protected backup metadata and the native postgres service's
bounded snapshot. The postgres diagnostics service is started by systemd
as User=postgres with read-only credentials; no UID switch in a sandbox. It cannot import or run the write
executor: that file is not in its immutable payload. Its only writable
state is /var/lib/cripta-reclaim-readiness/latest.json (root:root 0600).
It consumes the monitor sample as an advisory signal, independently measures
the filesystem, and never returns authorization. The native postgres
service schedules diagnostics every configured 900 seconds or on its
independently observed maintenance transition. Both snapshots are bounded. Screening
parameters are in /etc/cripta/disk-reclaim-readiness.json (root:cripta 0640).
The previous disk monitor and its settings are preserved.

A backup filename, manifest or available bytes is not an independent restore.
The production readiness status explicitly identifies missing restore,
signed account, consumer, peak scratch/WAL and exact execution authorization
proof. The installed readiness component must not be advertised as a working
production compactor. A trusted future actuation binding must implement
all those independent gates and a durable reconciliation journal before
calling execute_selected; only the isolated test may exercise the write path.
