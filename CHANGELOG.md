# Changelog

Changes to the RacksDock node software, newest first. Changes before 25 December 2026 are in the commit history.

## Unreleased

### Added

- **Maintenance ends by itself.** The host agent stores the announced maintenance on disk and reports it again after a restart. When the end time has passed, it stops reporting it. Before, a restart lost the announcement, and without a restart it never ended. See [Maintenance](docs/host-agent.md#maintenance).

### Changed

- The host agent refuses a maintenance end that is not a time, or that has no time zone. Write it like `2027-01-31T18:00:00Z`.

### What providers have to do

Update the host agent and restart it. A running rental is not affected by the restart.
