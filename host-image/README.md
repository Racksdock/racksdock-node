# Host setup

There are two ways to prepare a server. Use the first one.

## `scripts/setup-host.sh`: an existing Ubuntu server

Prepares an installed Ubuntu 22.04 or 24.04 server for all three tiers. Its inputs are listed at the top of the script. The steps for miners
are in the [README](../README.md#quick-start), the details in [docs/host-agent.md](../docs/host-agent.md#host-preparation-and-resources).

## `mkosi.conf`: a ready-made host image

A starting point for a bootable Ubuntu 24.04 image for the VM tier, built with [mkosi](https://github.com/systemd/mkosi). RacksDock does not
publish such an image, and the configuration is not complete by itself (see below).

- `mkosi.conf`: distribution, packages (QEMU, libvirt, OVMF, nvme-cli, pciutils, dmidecode, chrony, Python) and the kernel command line:
  Intel IOMMU and 1850 hugepages of 1 GiB, for a server with 2 TB of memory. Change both to fit your server.
- `mkosi.extra/`: files copied into the image. The systemd units, the module blacklist and the commands `bind-vfio.sh`,
  `bind-host-driver.sh` and `racksdock-discover-resources`; `setup-host.sh` installs the same files.
- `scripts/postinstall.sh`: runs during the build, installs the host agent into `/opt/racksdock/venv` and enables the services.
- `scripts/firstboot.sh`: run it once on the server, as root. It asks for the miner hotkey, the platform address, a region and the public
  IP address, writes `/etc/racksdock/resources.json` and `/etc/racksdock/host-agent.env` and starts the agent. It passes free NVMe drives
  through, and those are crypto-erased after every rental.

`bind-vfio.sh` runs at every boot. It binds the devices in `resources.json` to `vfio-pci`, or every NVIDIA GPU and NVSwitch when that file does
not exist yet.

What you add before a build:

1. Wheels of `racksdock-subnet`, `racksdock-node` and all their dependencies in `mkosi.extra/opt/racksdock/wheels/`. The build installs from
   there and not from the internet.
2. A copy of `scripts/firstboot.sh` in `mkosi.extra/usr/local/bin/`, and a way to log in.

`mkosi --image-version=<release> build` then writes a raw disk image. There is no installer: write the image to the server's disk.
