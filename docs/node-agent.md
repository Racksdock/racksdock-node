# node-agent (`racksdock_node.node_agent`)

Runs inside every rental and is part of every catalog image. In a VM it is the systemd unit `racksdock-node-agent.service`. In a container
`racksdock-container-init` starts it and keeps it running.

What it does, in order:

1. Makes sure the SSH host key exists, connects to the host agent (vsock in a VM, TCP in a container) and says hello.
2. Receives the metadata: instance id, the renter's nonce, mode. Reads the user-data this machine really booted with: cloud-init's copy in
   a VM, `/etc/racksdock/user-data` in a container.
3. Computes `boot_nonce = SHA256(tenant_nonce || host_key || SHA256(user_data))`, collects the GPUs' NVIDIA attestation evidence for that
   nonce and sends it, signed with a key it creates at every start.
4. Prepares `/data`. In a VM it encrypts the data disk (LUKS2) with a random key and mounts it. In a container the host agent has already
   mounted an encrypted volume there.
5. Reports `pending`, waits for cloud-init, then reports `active` with the status of the launch configuration.
6. Answers challenges that the host agent passes on. A challenge without a valid signature or for another instance gets no data. An
   answer holds fresh attestation evidence, the health report, or both.
7. If the renter turned metrics on, serves them on `127.0.0.1:9100`, inside the rental only. Open an SSH tunnel to read them.
8. At teardown: in a VM it overwrites its copy of the disk key and erases the LUKS header; in a container the host agent erases the
   volume. Then it confirms and exits. It never powers off or restarts the machine; the host agent removes the rental.

## The health report

`src/racksdock_node/node_agent/health.py` is the whole list:

- a hash of the GPU ids, the versions of the image and the node agent, the mode, the uptime
- for each GPU: power limit, clock throttle reasons, uncorrectable ECC errors, NVLink errors
- the number of Xid errors by type, from the kernel log
- the status of the launch configuration, for example `started` or `exited:0`
- if the challenge asks for it, a benchmark of about 1.5 seconds: memory copy and one CPU loop

GPU utilization, memory use, power draw, temperatures, processes and network traffic are not in it. The metrics of step 7 do show the
renter GPU utilization, memory, power and temperature, and they are never sent anywhere.

The node agent runs as root; [node-agent-privileges.md](node-agent-privileges.md) says why and what limits it. The renter is root too and
may stop it. The node is then scored on heartbeat and reachability only.
