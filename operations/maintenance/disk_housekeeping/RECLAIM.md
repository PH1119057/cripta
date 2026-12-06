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
one-time authorization. Actual execution and persistent privileged scheduling
are not provided by this increment.
