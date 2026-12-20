# Changelog

## Boot diagnostics and recovery

- Added optional strict first-attempt checks, regression tests and tracked rollback.
- Changed the example guard from ExecStartPre to ExecCondition. Failed prerequisites now skip startup before application initialization. Check service state explicitly.
- Limited retry service starts and documented manual recovery for missing backing storage.
- The mount ordering drop-in and fstab example are unchanged. Updating a checkout does not alter installed units.

## Initial reference

- Documented FUSE prerequisites, the SSHFS fstab entry, network ordering, service guards and optional retries.
