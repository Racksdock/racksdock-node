# Changelog

Changes to the RacksDock node software, newest first. Changes before 25 December 2026 are in the commit history.

## Unreleased

### Added

- **Maintenance ends by itself.** The host agent stores the announced maintenance on disk and reports it again after a restart. When the end time has passed, it stops reporting it. Before, a restart lost the announcement, and without a restart it never ended. See [Maintenance](docs/host-agent.md#maintenance).

### Changed

- The host agent refuses a maintenance end that is not a time, or that has no time zone. Write it like `2027-01-31T18:00:00Z`.

- **Maintenance has limits from 4 January 2027 on:** 4 hours at a time, 8 hours in 30 days, announced 24 hours before. The server stays on the list until the maintenance starts. Before, it was hidden from the announcement on. See [Maintenance](docs/host-agent.md#maintenance). The platform checks this; the host agent itself did not change.

- **The documentation was checked against the code and corrected.** It said wrong things about the connection to the platform (TLS and
  signed messages, no client certificate), the user the node agent runs as (root), the action log (a local file) and what happens to a
  rental at a restart (it is kept). New: the full list of the health report, and the setup input `PCI_MMIO64_MB=2048000`, which VMs with
  8× B300 need. A test now checks links, file names, settings and commands in the docs.

### What providers have to do

Update the host agent and restart it. A running rental is not affected by the restart.
