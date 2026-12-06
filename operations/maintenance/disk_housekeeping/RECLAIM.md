# Physical diagnostics and reclaim screening

This independent read-only diagnostic runs as the exact postgres Unix/database
actor. It reads only eight fixed catalog targets in two bounded groups, with
a 35-second query budget, bounded lock/statement timeouts, a protected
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
