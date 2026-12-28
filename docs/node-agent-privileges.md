# node-agent privileges

The node agent runs **as root inside the rental**, in a VM and in a container. Its work needs that: it encrypts and mounts the data disk
of a VM, reads cloud-init's copy of the user-data (readable by root only) to bind its hash into the attestation nonce, and reads the GPUs.
The renter is root there too, can read the agent's source (it is part of the image) and can stop it. The node is then scored on heartbeat
and reachability only.

What limits the agent is its protocol, not its user id:

- it acts only on messages from the host agent (vsock in a VM, TCP in a container), and only on four kinds: `metadata` (boot),
  `challenge`, `teardown` and `ping`; everything else is ignored;
- a `challenge` must carry a valid signature and can ask for three things only: attestation evidence, the
  [health report](node-agent.md#the-health-report) and a short benchmark;
- it has **no shutdown, reboot or power command** (a test searches the source for them); after `teardown` it erases the disk key,
  confirms and exits, and the host agent removes the rental;
- it opens no listening socket except the renter's optional metrics on `127.0.0.1`;
- it erases only a data disk that it set up itself (`DataDisk.opened`). In a container that is never the case: the host agent creates and
  erases that volume.

The systemd unit in the VM images uses no sandboxing such as `ProtectSystem`, `ProtectHome` or `PrivateTmp`. Those options give the agent
its own view of the mounts, and the renter would not see `/data`. An earlier draft with a separate user and `sudo` failed for a similar
reason: `NoNewPrivileges` blocks `sudo`.
