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
  rental at a restart (it is kept). New: the full list of the health report. A test now checks links, file names, settings and commands in the docs.

### Fixed

These concern VMs (`DEPLOYMENT=vm` and `dual`). Container nodes are not affected.

- **`DEPLOYMENT=dual` works.** The setup stopped with an error on every dual server.
- **CPU sockets are right inside a VM.** On servers with two or more CPU sockets the VM was told a wrong layout, which could make it
  slower. Now each socket of the VM gets its CPUs and its memory from one socket of the server.
- **The setup calculates the address window for the GPUs** (`PCI_MMIO64_MB`) from the GPUs of the server. Before, nothing was set, and a VM on
  Ubuntu 22.04 could not use large GPUs. For a short time on 28 December the documentation named the value `2048000` for 8× B300. Do not use
  it: it can be too small. The setup now refuses a value that is too small.
- **`NET_MODE=bridge` gives the VM a gateway.** Before, the VM had no route to the internet. When the bridge does not exist, or when
  `PUBLIC_IP` is the address of the server itself, the setup now stops and the host agent starts no VM.

### What providers have to do

Update the host agent and restart it. A running rental is not affected by the restart.

VM and dual servers: also run `setup-host.sh` again while nothing is rented, with the same inputs and without `PCI_MMIO64_MB`.
