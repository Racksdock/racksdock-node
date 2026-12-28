# RacksDock Node

Software that runs on a RacksDock miner's server: the host agent, the in-instance node agent and the image tooling.

[![CI](https://github.com/Racksdock/racksdock-node/actions/workflows/ci.yml/badge.svg)](https://github.com/Racksdock/racksdock-node/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

[Console](https://racksdock.com) · [Miner guide](https://github.com/Racksdock/racksdock-subnet/blob/main/docs/miner.md) · [Host agent](docs/host-agent.md) · [Images](docs/images.md)

## Contents

- [Overview](#overview)
- [Deployment tiers](#deployment-tiers)
- [Requirements](#requirements)
- [Quick start](#quick-start)
- [Operating a node](#operating-a-node)
- [What happens during a rental](#what-happens-during-a-rental)
- [Safety properties](#safety-properties)
- [Repository layout](#repository-layout)
- [Development](#development)
- [Documentation](#documentation)
- [Contributing](#contributing)
- [License](#license)

## Overview

A RacksDock node is one physical 8× NVIDIA B300 server operated by a miner. RacksDock rents the whole server to one tenant at a time, and this repository holds everything that runs on it.

| Component | Where it runs | What it does |
|---|---|---|
| **Host agent** (`racksdock-host-agent`) | On the server, as a systemd service | Connects out to the platform, starts and removes rentals, relays attestation challenges, cleans up between tenants, keeps a signed action log on the server |
| **Node agent** (`racksdock-node-agent`) | Inside every rental | Creates the SSH host key, binds it into the NVIDIA GPU attestation, reports status, answers a fixed set of health challenges, erases the key of a VM's data disk at teardown |
| **Image tooling** (`racksdock-images`) | On build hosts and nodes | Builds, signs, verifies and syncs the catalog of rental images |
| **Host setup** (`host-image/`) | On the server, once | Turns an Ubuntu server into a node |

The server accepts no inbound control connection. The host agent dials out to the platform over an encrypted WebSocket and signs every message with the host's own Ed25519 key. Validators and the platform treat it as untrusted: what decides about a node is checked from inside the rental.

RacksDock is a Bittensor subnet. The protocol, the verifier and the miner and validator commands are in [racksdock-subnet](https://github.com/Racksdock/racksdock-subnet).

## Deployment tiers

A node offers one of three tiers. You choose it with `DEPLOYMENT` when you set up the host.

| Tier | `DEPLOYMENT` | The renter gets | The host needs | Score |
|---|---|---|---|---|
| VM | `vm` (default) | A KVM virtual machine with all eight GPUs passed through | Bare metal with IOMMU, one reboot | Full |
| Container | `container` | A root Docker container with all eight GPUs, nested Docker and an encrypted `/data` volume | The NVIDIA driver; cloud machines without nested virtualization work | Half |
| Dual | `dual` | A VM or a container, chosen by the renter at launch | Bare metal with IOMMU, one reboot | Full |

## Requirements

- **GPUs:** 8× NVIDIA B300 in one server. The exact SKU and performance requirements are in the [subnet README](https://github.com/Racksdock/racksdock-subnet#hardware-requirements).
- **Operating system:** Ubuntu 22.04 or 24.04, with root access.
- **Network:** a public IP address on which all inbound ports reach the server. Rentals use TCP 20022 for SSH by default. Every other port, except the host's own SSH port (TCP 22), is forwarded to the renter.
- **Outbound access:** HTTPS to the platform. The setup also downloads packages from Ubuntu, NVIDIA, GitHub and PyPI.

## Quick start

Run this on the GPU server as root. It prepares the host and starts the host agent. The script is idempotent: fix a reported problem and run it again.

```bash
mkdir -p /root/racksdock && cd /root/racksdock
git clone https://github.com/Racksdock/racksdock-subnet
git clone https://github.com/Racksdock/racksdock-node

DEPLOYMENT=container PLATFORM_URL=https://api.racksdock.com PROFILE=b300x8 MINER_HOTKEY=<ss58> \
  REPOS=/root/racksdock bash racksdock-node/host-image/scripts/setup-host.sh
```

The script ends by printing the host's key:

```
Host key: <key>
```

Then register the node with that key, as described in the [miner guide](https://github.com/Racksdock/racksdock-subnet/blob/main/docs/miner.md). The host agent downloads the signed image catalog from the platform by itself, so you build no images.

For `vm` and `dual`:

- Turn on virtualization and IOMMU in the BIOS first. The script stops and says what to add if they are off.
- Add `PCI_MMIO64_MB=2048000`. A VM needs this larger address window for eight B300 GPUs.
- Add `HUGEPAGES_GB=<memory of the VM + 1>` to reserve 1 GiB hugepages (recommended).
- Reboot once after the script.

All inputs of the script, such as `REGION`, `NET_MODE`, `PUBLIC_IP` and `PASSTHROUGH_NVME`, are listed at the top of [`setup-host.sh`](host-image/scripts/setup-host.sh).

## Operating a node

| Task | Command or file |
|---|---|
| Service status | `systemctl status racksdock-host-agent` |
| Logs | `journalctl -u racksdock-host-agent -f` |
| Settings | `/etc/racksdock/host-agent.env` |
| Discovered hardware | `/etc/racksdock/resources.json` |
| Print the host key again | `set -a; . /etc/racksdock/host-agent.env; set +a; racksdock-host-agent --show-key` |
| Images present on the node | `/opt/racksdock/venv/bin/racksdock-images present` |

Restarting or upgrading the host agent under a running rental is safe: the rental is recorded on disk and adopted again at start.

## What happens during a rental

1. **Launch.** The platform sends a launch command. The host agent starts the VM or container from a catalog image and passes in the renter's SSH keys and launch configuration.
2. **Boot evidence.** The node agent inside creates the SSH host key and collects NVIDIA GPU attestation evidence for a nonce that binds the renter's nonce, the host key and the hash of the user data. The platform verifies this evidence before the instance is reported as active.
3. **Challenges.** While the rental runs, the host agent relays signed challenges to the node agent: fresh attestation and a [fixed health report](docs/node-agent.md#the-health-report) with error counters, versions, uptime and the status of the launch configuration. GPU utilization, memory use and processes are not in it.
4. **Teardown.** The key of the data volume is erased, by the node agent in a VM and by the host agent for a container. The host agent removes the VM or container with its disks and resets the GPUs.

## Safety properties

- **Signed images only.** An image is used only when it matches the catalog manifest signed with the catalog key.
- **No leftovers.** At start the host agent removes every `racksdock-*` VM and container, and every forwarding rule, that it has no record of.
- **No power control inside a rental.** The node agent has no shutdown, reboot or power command, and a test checks the source for them.
- **Data erased between tenants.** The data volume is encrypted with a new key for every rental, and the key is destroyed at teardown.

> [!WARNING]
> With `PASSTHROUGH_NVME=1`, free non-root NVMe drives are passed to the VM and crypto-erased after every rental. Do not enable it on a server whose extra drives hold data you need.

## Repository layout

```
src/racksdock_node/
  host_agent/    platform link, VM and container backends, NAT port forwarding, recovery, signed action log, identity bootstrap
  node_agent/    SSH host key, nonce-bound attestation, status, health allowlist, data-disk key erase, container init
  images/        catalog manifest tooling and catalog sync
host-image/      setup-host.sh for an existing Ubuntu server; an mkosi configuration to start a host image from
image-build/     VM image build script, package lists and the tools placed inside every image
container-image/ container image build (Dockerfile and build script)
tests/           one directory per subpackage
docs/            one guide per component
```

Command-line entry points: `racksdock-host-agent`, `racksdock-node-agent`, `racksdock-container-init`, `racksdock-images`.

## Development

The package depends on the sibling repository `racksdock-subnet`. Python 3.11 or newer is required.

```bash
git clone https://github.com/Racksdock/racksdock-subnet
git clone https://github.com/Racksdock/racksdock-node
pip install -e racksdock-subnet -e "racksdock-node[test,dev]"

cd racksdock-node
ruff check src tests
pytest
```

> [!NOTE]
> Run the tests on a development machine or in CI, not on a production node. Some tests drive host-level tools such as a real SSH server.

Image builds need a Linux build host and are not part of CI. See [docs/images.md](docs/images.md).

## Documentation

| Guide | Covers |
|---|---|
| [docs/host-agent.md](docs/host-agent.md) | Modes, networking, ports, container and dual tiers, catalog sync, maintenance, restarts |
| [docs/node-agent.md](docs/node-agent.md) | What the node agent does, in order, and the health report |
| [docs/node-agent-privileges.md](docs/node-agent-privileges.md) | Why the node agent runs as root and what limits it |
| [docs/images.md](docs/images.md) | Building, signing and publishing catalog images |
| [host-image/README.md](host-image/README.md) | Host setup, and the host image configuration |
| [CHANGELOG.md](CHANGELOG.md) | What changed, and what providers have to do |

## Contributing

Bug reports and pull requests are welcome through GitHub issues and pull requests. Before you open a pull request, make sure `ruff check src tests` and `pytest` pass.

## License

[MIT](LICENSE) © 2026 RacksDock
