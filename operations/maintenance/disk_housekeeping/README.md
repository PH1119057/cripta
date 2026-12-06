# Disk housekeeping monitor

Independent MAINTENANCE component, not a trading runtime owner.

- The timer schedules the next tick one minute after the previous service
  finishes, avoiding overlapping jobs and sub-minute timestamp jitter. Actual
  sampling and full audit intervals come from settings.json; a longer interval
  is rounded to the next tick. Every invocation validates the configuration before any state write.
- Full diagnostics run at the configured interval (initially 900 seconds) and
  on transition into maintenance. The last successful detailed report survives
  diagnostic failures. Only two bounded snapshots are retained, no history
  archive. The previous lightweight sample preserves the maintenance latch.
- The installed source payload must be immutable, with the existing execution
  fence. Provision a separately managed /etc/cripta/disk-housekeeping.json
  from the reviewed initial settings as root:cripta 0640, not writable by
  the runtime actor. Do not overwrite existing operator settings at upgrade.
- The systemd service actor is cripta:cripta. StateDirectory creates the exact
  /var/lib/cripta/disk_housekeeping leaf (0750), whose parent must already be
  verified cripta:cripta. The monitor writes only latest.json, diagnostics.json
  and their own atomic temporary files, each limited to 2 MiB. State-directory
  flock prevents overlapping invocations. It cannot create arbitrary directories.
- The unit deliberately sees host /tmp and /var/tmp (PrivateTmp=false), while
  ProtectSystem=strict prevents writes outside the designated state directory.
- The service does not authorize a compaction, change DB grants, delete data,
  pause retention, or manipulate other services. All reported requests are
  authorized=false. A future execution component must consume fresh evidence
  and enforce the operation-specific gates independently.
- Installation and timer activation are separate operations. The new fixed
  binding uses the shared Rail and NewTimerAdapter. Installation leaves the
  timer disabled; explicit activate/deactivate operations control it. The
  initial rollback removes only exact component unit files, retaining config
  and snapshots. Deactivate and naturally drain before an executable switch.
  The sealed first-install controller is separate from the already sealed
  retention binding. No installation or activation is implied by this source.
