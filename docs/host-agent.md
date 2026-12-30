# host-agent (`racksdock_node.host_agent`)

Runs on the miner's 8× B300 server as the systemd service `racksdock-host-agent`. `host-image/scripts/setup-host.sh` installs it on an
existing Ubuntu server. Validators and the platform treat it as untrusted: what decides about a node is checked from inside the rental.

What it does

- Connects out to the platform over a WebSocket (`RACKSDOCK_PLATFORM_WS`). With a `wss://` address the connection is encrypted with TLS
  and the platform's certificate is checked. The host has no client certificate: it proves who it is by signing every message it sends
  with its own Ed25519 key (`<state_dir>/host.seed`). Commands come back over the same connection, so the server needs no open port for
  control.
- `launch`, for a VM: writes the cloud-init seed (the renter's user-data, plus instance metadata as vendor-data), creates a qcow2
  overlay on the signed catalog image, writes the libvirt domain and starts it. The domain has OVMF firmware, 1 GiB hugepages when they are
  configured, a vsock device, and the GPUs, NVSwitches, data NVMe drives and NIC function from
  `resources.json` as passed-through PCI devices. For a container see [Container tier](#container-tier-racksdock_host_agent_modedocker).
- Every vCPU is pinned to a host CPU. On a server with several CPU sockets the VM gets the same number of sockets, and each of them gets
  its vCPUs and its memory from one socket of the server, so programs inside can place their work well.
- After the start it passes the node agent's evidence and status on to the platform. A rental that is not active after 15 minutes is
  removed.
- `challenge`: checks the signature of a challenge, passes it to the node agent (vsock for a VM, TCP for a container) and returns the
  signed answer.
- `teardown`: asks the node agent to erase its disk key and waits up to 60 seconds for the answer. Then, with or without an answer, it
  removes the VM or container with its disks, resets the GPUs and crypto-erases passed-through data NVMe drives.
- `restart`, `gpu_reset` (only while nothing is rented) and `announce_maintenance`.
- `bootstrap_identity`: starts a `verify` instance, reads the eight GPU identities from its evidence and writes the registration that
  the miner signs.
- Sends a heartbeat every 30 seconds, and an inventory of the server when it connects.
- Keeps an action log: every command and every start and removal of a rental, each entry signed with the host key and linked to the one
  before it. The log is the local file `<state_dir>/actions.log`; it is not sent to the platform.

`<state_dir>` is `/var/lib/racksdock-host-agent` unless `RACKSDOCK_STATE_DIR` says otherwise.

Modes: `RACKSDOCK_HOST_AGENT_MODE=real` (VMs with libvirt/QEMU), `docker` (container tier), `dual` (both) or `static` (the machine
itself; lab workflow tests only). `setup-host.sh` writes the mode that belongs to `DEPLOYMENT`.

## Networking modes (`RACKSDOCK_NET_MODE`)

`setup-host.sh` writes `nat` unless you set `NET_MODE`. The other network variables are read only when `RACKSDOCK_NET_MODE` is set;
without it the agent uses `bridge` with its default values.

- `nat`: for servers with one public IP address, the usual case. The VM sits on the libvirt network `RACKSDOCK_NAT_NETWORK`
  (default `default`) and the host forwards ports to it. SSH is `RACKSDOCK_NAT_SSH_PORT` (default 20022) on the host.
  `RACKSDOCK_PUBLIC_IP` is the address renters connect to (taken from the default route when unset). See [Ports](#ports).
- `bridge`: only for the VM tier. The VM gets an address of its own, `RACKSDOCK_PUBLIC_IP`, on the host bridge `RACKSDOCK_NET_BRIDGE`
  (default `br0`). It must be a second address and not the one of the server, and the bridge must exist already. The VM uses the gateway and
  the prefix length of the server on that bridge; `RACKSDOCK_NET_GATEWAY` and `RACKSDOCK_NET_PREFIX` set others. In `setup-host.sh` these are
  `PUBLIC_IP`, `BRIDGE`, `NET_GATEWAY` and `NET_PREFIX`.
- A NIC function in `resources.json` (`nic_vf_pci`) replaces the virtual network card in both modes.

Containers always use Docker's bridge and the port forwarding described under [Ports](#ports).

## Host preparation and resources

`host-image/scripts/setup-host.sh` prepares an existing Ubuntu 22.04/24.04 server without reinstalling it: packages, kernel modules,
libvirt network, resource discovery, binding of the GPUs, the software in `/opt/racksdock/venv`, and `/etc/racksdock/host-agent.env`.
`racksdock-discover-resources` writes `/etc/racksdock/resources.json`:

| Field | Meaning |
|---|---|
| `gpu_pci`, `nvswitch_pci` | every NVIDIA GPU and NVSwitch |
| `extra_pci` | other functions in a GPU's IOMMU group; VFIO needs the whole group |
| `nvme_pci` | free NVMe drives that are not the root disk, only with `PASSTHROUGH_NVME=1`: they are crypto-erased after every rental |
| `vcpus`, `memory_gb` | what the rental gets: all of the server minus the reserve (8 CPUs and 64 GB by default) |
| `data_disk_gb` | size of the data disk when no NVMe drive is passed through |
| `hugepage_kib` | `1048576` for 1 GiB hugepages, `0` for none; set `HUGEPAGES_GB` to reserve them at boot |
| `pci_mmio64_mb` | the address window in which the firmware of a VM places the memory of the GPUs. The setup calculates it from the GPUs of the server; too small a window hides GPUs from the VM |

`bind-vfio.sh` binds these PCI functions to `vfio-pci` at boot (VM and dual tiers).

At start the agent logs a `preflight:` line for everything that would make a launch fail: missing tools or firmware, `/dev/kvm`,
vhost_vsock, the libvirt network or the bridge, devices not bound to `vfio-pci`, too few hugepages; on container hosts Docker, the NVIDIA runtime and
the signed manifest.

## Container tier (`RACKSDOCK_HOST_AGENT_MODE=docker`)

The rental is a root Docker container on the host's kernel. Set it up with `DEPLOYMENT=container`; VFIO, libvirt and hugepages are not
used.

- It gets all GPUs (`--gpus all`, NVIDIA container toolkit), the CPUs and memory from `resources.json`, 64 GB of `/dev/shm`, SSH on
  `RACKSDOCK_NAT_SSH_PORT` and its own Docker inside.
- It runs with `--privileged`. `RACKSDOCK_DOCKER_PRIVILEGED=0` starts it with the `SYS_ADMIN` capability and without an AppArmor profile
  instead.
- It is pinned to the first `vcpus` CPUs of the host, so `nproc` inside shows the rented number. `free` shows the memory of the host;
  the limit is still enforced.
- `/data` is an encrypted volume that the **host agent** creates for each rental (LUKS2 on a file). The key is in `/run` while the rental
  lasts. At teardown the host agent erases the LUKS header, deletes the file and overwrites the key.
- The node agent talks to the host over TCP on the Docker bridge instead of vsock.
- PID 1 is `racksdock-container-init`. It applies the renter's cloud-config (users, keys, `write_files`, `runcmd`), starts sshd, Docker,
  DCGM (`verify` image) and the launch configuration, and keeps the node agent running.
- Images are Docker images named `racksdock/<os>:<release>` and are checked against the signed manifest before every start.

`restart` is `docker restart`.

## Dual mode (`RACKSDOCK_HOST_AGENT_MODE=dual`)

One bare-metal server offers both tiers and the renter picks one at launch. Set it up with `DEPLOYMENT=dual`, which installs the packages
of both tiers, the NVIDIA open driver (`HOST_DRIVER`, default 580) and both bind scripts.

- Before a launch the agent looks at the driver the GPUs are on (`vfio-pci` for VMs, `nvidia` for containers). Only if the renter picked
  the other tier does it run `bind-vfio.sh` or `bind-host-driver.sh`. While idle, the GPUs stay where they were.
- `nvidia-persistenced` is masked on dual hosts. It keeps the GPUs open, which blocks the way back to `vfio-pci`, and a restart of it can
  make container starts fail.
- A container start that fails with a container runtime error is tried once more.
- Hugepages reserved for VMs are released for a container. The agent reserves them again in the background when the container is removed,
  and checks them before the next VM: up to 3 attempts, freeing caches and compacting memory in between. If too few come back, that VM
  runs on ordinary pages.
- The agent listens for the node agent on vsock (VMs) and on TCP at the Docker bridge (containers), on the same port number.
- The data volume of a container is on the host's disk. Its size is `RACKSDOCK_DOCKER_DATA_GB`, else `data_disk_gb`, else 200 GiB.
  Passed-through NVMe drives are for VMs only.

To change a VM node into a dual node, run `setup-host.sh` again with the same inputs and `DEPLOYMENT=dual` while nothing is rented,
restart the host agent and register the new tier with `racksdock-miner bootstrap --host-pubkey <host key> --reuse-identity`.

## Catalog sync

The host downloads its images by itself; you build none. `RACKSDOCK_CATALOG_URL` is the address of the catalog. By default it is
`/catalog/current` on the platform's host, over `https` when the platform address is `wss://`. An empty value turns the sync off. It runs
at start and every `RACKSDOCK_CATALOG_SYNC_S` seconds (default 600):

1. Download the signed manifest and check its signature against the key in `/etc/racksdock/catalog.pub`. That file is written at the first
   contact. A different key later is refused.
2. Download the missing images for the tiers of this node and check their hashes. Container archives are loaded with `docker load`.
3. Write `manifest.signed.json` and `catalog.pub` into the image directory (`/var/lib/racksdock/images`).

The manifest names the file of each VM image; the name can carry an older release than the version it belongs to. Docker can give a
verified archive another image id than the build machine did. The id on this host is then written to `<version>.container.loaded` and
accepted too.

The agent reports the images it has, and the platform offers only those. By hand:

```
/opt/racksdock/venv/bin/racksdock-images present
/opt/racksdock/venv/bin/racksdock-images fetch <catalog url> --dest /var/lib/racksdock/images --kinds vm,container
```

## Ports

This is for `nat` mode and for containers. `RACKSDOCK_NAT_EXPOSE=all` (default) gives the renter the whole public IP address:

- `<public ip>:<RACKSDOCK_NAT_SSH_PORT>` goes to port 22 of the rental.
- Every other TCP port goes to the same port of the rental, except `RACKSDOCK_NAT_RESERVED_PORTS` (default `22`, the host's own sshd).
- Every UDP port goes to the same port of the rental.

`RACKSDOCK_NAT_EXPOSE=ssh` forwards only SSH. The iptables rules carry the comment `racksdock-nat-<instance id>`. A VM gets them once it
has its address, a container right after its start. They are removed at teardown.

## Maintenance

`racksdock-miner maintenance --starts ... --ends ...` announces planned downtime. Run it on this server as root: it signs with the host
agent's key and reads the node id and the platform's address from the host agent's files. It needs no wallet. The node can be rented until the maintenance starts.
The platform takes it off the list at the start time and lists it again once the end time has passed. Nothing has to be restarted
for that.

Maintenance that ends on or after 4 January 2027 has limits: at most 4 hours at a time and 8 hours in 30 days, announced at least
24 hours before the start, and not while a customer rents the server. Only the minutes the server is offline in that time are excused in the score
([the rules](https://github.com/Racksdock/racksdock-subnet#maintenance)).

- The host agent keeps the end time in `<state_dir>/maintenance.json` and reports it in every heartbeat, also after a restart, until it is over.
- A new announcement replaces one that has not started yet.
- `racksdock-miner maintenance --cancel` takes back a maintenance that has not started, or ends a running one at once. The platform then
  tells the host agent, which drops the stored end time. `racksdock-miner maintenance` without options shows what is announced.
- Times need a time zone, for example `2027-01-31T18:00:00Z`.

## Restarts

You can restart or upgrade the host agent while the server is rented. The running rental is recorded in `<state_dir>/current.json`. At
start the agent takes it over again if it is still running, and leaves its files alone. A rental that was still booting gets a new
15-minute limit. Every other `racksdock-*` VM or container, with its files and forwarding rules, is a leftover without a record and is
removed, because it would hold the GPUs for nobody.
