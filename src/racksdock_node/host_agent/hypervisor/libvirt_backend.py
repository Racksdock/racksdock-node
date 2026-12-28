"""Real backend: QEMU/KVM through virsh. Uses subprocess so no python-libvirt binding is required.

Networking modes:
  bridge  the VM gets `public_ip`, an address of its own, on a host bridge; cloud-init network-config sets the address and the
          gateway.
  nat     the VM sits on a libvirt NAT network and the host forwards host:`nat_ssh_port` -> VM:22 with iptables (single-IP
          hosts, lab boxes). Tenants and validators connect to the host address; everything else (attestation, host key pinning,
          user-data hash) is unchanged.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import shutil
import subprocess
from pathlib import Path

from racksdock_subnet.core.schemas import VmResources

from ..cloudinit import build_seed_iso, network_config
from .base import VmHandle, VmSpec
from .libvirt_xml import OVMF_CODE, OVMF_VARS, build_domain_xml, passthrough_addresses
from .nat import NAT_TAG, apply_rules, clear_rules, detect_ext_iface, forward_rules, parse_tagged_rules  # noqa: F401 (re-exported)

log = logging.getLogger("racksdock.host-agent.libvirt")
VM_FILES = ("os.qcow2", "data.qcow2", "seed.iso", "nvram.fd", "domain.xml")  # console.log is kept for diagnostics


async def _run(*cmd: str, check: bool = True, timeout: float = 120) -> subprocess.CompletedProcess:
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    cp = subprocess.CompletedProcess(cmd, proc.returncode, out.decode(), err.decode())
    if check and proc.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed ({proc.returncode}): {cp.stderr.strip()}")
    return cp


def nat_rules(host_ip: str, port: int, vm_ip: str, tag: str) -> list[tuple[str, list[str]]]:
    """SSH-only forward (kept for callers/tests); forward_rules() is the full policy."""
    return forward_rules(host_ip, vm_ip, port, tag, expose="ssh")


def host_network(public_ip: str, dev: str | None, addrs: list[dict], routes: list[dict]) -> tuple[str | None, int]:
    """(gateway, prefix length) for a VM address next to the host's own, from `ip -j -4 addr` and `ip -j -4 route show default`.
    `dev` is the bridge the VM shares with the host (None: any device). The gateway is the host's own on that device. The prefix is
    that of the host network the address belongs to; 32 when it belongs to none (a single address routed to this server)."""
    default = sorted((r for r in routes if r.get("gateway") and (dev is None or r.get("dev") == dev)), key=lambda r: r.get("metric", 0))
    own = [a for i in addrs if dev is None or i.get("ifname") == dev for a in i.get("addr_info", []) if a.get("family") == "inet"]
    prefixes = [a["prefixlen"] for a in own if ipaddress.ip_address(public_ip) in ipaddress.ip_interface(f"{a['local']}/{a['prefixlen']}").network]
    return (default[0]["gateway"] if default else None), max(prefixes, default=32)


class LibvirtBackend:
    name = "libvirt"

    def __init__(self, bridge: str = "br0", host_cores: dict[int, list[int]] | None = None, public_ip: str | None = None, gateway: str | None = None,
                 prefix: int | None = None, net_mode: str = "bridge", nat_network: str = "default", nat_ssh_port: int = 20022, guest_files: dict[str, str] | None = None, expose: str = "all", reserved_ports: list[int] | None = None):
        self.bridge = bridge
        self.host_cores = host_cores or self._discover_host_cores()
        self.public_ip = public_ip
        self.gateway = gateway
        self.prefix = prefix
        self.net_mode = net_mode
        self.nat_network = nat_network
        self.nat_ssh_port = nat_ssh_port
        self.expose = expose
        self.reserved_ports = list(reserved_ports or [22])
        self.guest_files = guest_files or {}
        self._nat_tasks: dict[str, asyncio.Task] = {}

    @property
    def nat(self) -> bool:
        return self.net_mode == "nat"

    @staticmethod
    def _discover_host_cores(reserve: int = 8, base: Path = Path("/sys/devices/system/node")) -> dict[int, list[int]]:
        """Host NUMA node -> its CPUs, without the ones kept for the host."""
        nodes: dict[int, list[int]] = {}
        for n in sorted(base.glob("node[0-9]*"), key=lambda p: int(p.name[4:])):
            cpulist = (n / "cpulist").read_text().strip()
            cpus: list[int] = []
            for part in cpulist.split(","):
                if "-" in part:
                    a, b = part.split("-")
                    cpus.extend(range(int(a), int(b) + 1))
                elif part:
                    cpus.append(int(part))
            if cpus:
                nodes[int(n.name[4:])] = cpus
        if not nodes:
            return {}
        # reserve the first `reserve` cpus spread over nodes for the host
        per = max(1, reserve // len(nodes))
        return {n: cpus[per:] for n, cpus in nodes.items()}

    # ---- preflight -------------------------------------------------------------
    async def preflight(self, resources: VmResources) -> list[str]:
        """Human-readable problems that would make a launch fail. Empty list = ready."""
        problems = []
        for tool in ("virsh", "qemu-img", "qemu-system-x86_64", "iptables"):
            if shutil.which(tool) is None:
                problems.append(f"{tool} not installed")
        for f in (OVMF_CODE, OVMF_VARS):
            if not Path(f).exists():
                problems.append(f"{f} missing (apt-get install ovmf)")
        if not Path("/dev/kvm").exists():
            problems.append("/dev/kvm missing (KVM not enabled in BIOS or kernel)")
        if not Path("/dev/vhost-vsock").exists():
            problems.append("/dev/vhost-vsock missing (modprobe vhost_vsock)")
        if shutil.which("virsh"):
            cp = await _run("virsh", "version", check=False)
            if cp.returncode != 0:
                problems.append(f"libvirtd not reachable: {cp.stderr.strip()[:200]}")
            elif self.nat:
                cp = await _run("virsh", "net-info", self.nat_network, check=False)
                if cp.returncode != 0 or not re.search(r"Active:\s+yes", cp.stdout):
                    problems.append(f"libvirt network {self.nat_network!r} not active (virsh net-start {self.nat_network})")
        if not self.nat:
            problems += await self._bridge_problems(resources)
        for addr in passthrough_addresses(resources):
            drv = Path(f"/sys/bus/pci/devices/{addr}/driver")
            if not Path(f"/sys/bus/pci/devices/{addr}").exists():
                problems.append(f"PCI device {addr} not present")
            elif drv.exists() and drv.resolve().name != "vfio-pci":
                problems.append(f"PCI device {addr} bound to {drv.resolve().name}, not vfio-pci (run bind-vfio.sh)")
        if resources.hugepage_kib:
            p = Path(f"/sys/kernel/mm/hugepages/hugepages-{resources.hugepage_kib}kB/free_hugepages")
            free_gib = int(p.read_text()) * resources.hugepage_kib // (1024 * 1024) if p.exists() else 0
            if free_gib < resources.memory_gb:
                problems.append(f"{free_gib} GiB of {resources.hugepage_kib} KiB hugepages free, VM needs {resources.memory_gb} GiB (set hugepage_kib 0 or reserve pages)")
        return problems

    async def vm_network(self, resources: VmResources) -> tuple[str | None, int]:
        """Bridge mode: (gateway, prefix length) of the VM's address. What is configured counts, else the host's own network."""
        if self.gateway and self.prefix:
            return self.gateway, self.prefix
        gateway, prefix = host_network(self.public_ip or "0.0.0.0", None if resources.nic_vf_pci else self.bridge,
                                       await self._ip("addr", "show"), await self._ip("route", "show", "default"))
        return self.gateway or gateway, self.prefix or prefix

    async def _ip(self, *args: str) -> list[dict]:
        cp = await _run("ip", "-j", "-4", *args, check=False)
        try:
            return json.loads(cp.stdout or "[]")
        except json.JSONDecodeError:
            return []

    async def _bridge_problems(self, resources: VmResources) -> list[str]:
        """What would leave a VM with an address of its own unreachable, or take the host's address away from it."""
        problems = []
        if not resources.nic_vf_pci and not Path(f"/sys/class/net/{self.bridge}/bridge").exists():
            problems.append(f"{self.bridge} is not a network bridge on this host (RACKSDOCK_NET_BRIDGE)")
        if not self.public_ip:
            return [*problems, "RACKSDOCK_PUBLIC_IP not set: in bridge mode the VM needs an address of its own"]
        if any(a.get("local") == self.public_ip for i in await self._ip("addr", "show") for a in i.get("addr_info", [])):
            problems.append(f"RACKSDOCK_PUBLIC_IP {self.public_ip} is the address of this server; in bridge mode the VM needs another one")
        if not (await self.vm_network(resources))[0]:
            problems.append(f"no gateway for the VM: this server has no default route on {self.bridge} (set RACKSDOCK_NET_GATEWAY)")
        return problems

    # ---- lifecycle -------------------------------------------------------------
    async def launch(self, spec: VmSpec) -> VmHandle:
        name = f"racksdock-{spec.instance_id}"
        problems = await self.preflight(spec.resources)
        if problems:
            raise RuntimeError("host not ready: " + "; ".join(problems))
        self._verify_image(spec)
        spec.vm_dir.mkdir(parents=True, exist_ok=True)
        overlay = spec.vm_dir / "os.qcow2"
        nvram = spec.vm_dir / "nvram.fd"
        seed = spec.vm_dir / "seed.iso"
        await _run("qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", str(spec.image_path), str(overlay), f"{spec.resources.os_disk_gb}G")
        data_disk = None
        if spec.resources.data_disk_gb and not spec.resources.nvme_pci:
            data_disk = spec.vm_dir / "data.qcow2"
            await _run("qemu-img", "create", "-q", "-f", "qcow2", str(data_disk), f"{spec.resources.data_disk_gb}G")
        net_cfg = None if self.nat else network_config(spec.public_ip, *await self.vm_network(spec.resources))
        extra = dict(self.guest_files)
        if spec.operator_keys:
            extra["__ssh_authorized_keys__"] = spec.operator_keys
        build_seed_iso(seed, spec.user_data, spec.metadata, spec.hostname, net_cfg, extra_files=extra or None)
        xml = build_domain_xml(name, spec.resources, overlay, seed, nvram, self.host_cores, bridge=None if self.nat else self.bridge,
                               nat_network=self.nat_network if self.nat else None, data_disk=data_disk, console_log=spec.vm_dir / "console.log")
        (spec.vm_dir / "domain.xml").write_text(xml)
        log.info("defining %s: %d vcpus, %d GiB, %d PCI functions, net=%s", name, spec.resources.vcpus, spec.resources.memory_gb,
                 len(passthrough_addresses(spec.resources)), self.net_mode)
        await _run("virsh", "define", str(spec.vm_dir / "domain.xml"))
        try:
            await _run("virsh", "start", name, timeout=900)  # pinning hundreds of GiB for VFIO takes a while
        except Exception:
            await _run("virsh", "undefine", "--nvram", name, check=False)
            raise
        handle = VmHandle(instance_id=spec.instance_id, name=name, ip=spec.public_ip, ssh_port=spec.ssh_port, extra={"vm_dir": str(spec.vm_dir)})
        if self.nat:
            handle.ip = self.public_ip or await self.detect_host_ip()
            handle.ssh_port = self.nat_ssh_port
            # the VM's address is only known once it has a DHCP lease; the forward is installed in the background so the
            # node-agent's first messages (which arrive over vsock as soon as it boots) are not delayed
            self._nat_tasks[spec.instance_id] = asyncio.create_task(self._setup_nat(handle))
        log.info("%s running; tenants connect to %s:%s", name, handle.ip, handle.ssh_port)
        return handle

    async def _setup_nat(self, handle: VmHandle) -> None:
        try:
            vm_ip = await self._wait_lease(handle.name, timeout=300)
            handle.extra["vm_ip"] = vm_ip
            await self._nat_clear(f"{NAT_TAG}-{handle.instance_id}")
            await apply_rules(_run, forward_rules(handle.ip or "", vm_ip, handle.ssh_port, f"{NAT_TAG}-{handle.instance_id}", expose=self.expose, reserved_ports=self.reserved_ports, ext_iface=await detect_ext_iface(_run)))
            log.info("%s: forwarding %s:%d -> %s:22%s", handle.name, handle.ip, handle.ssh_port, vm_ip,
                     f" and every other port (except {','.join(str(p) for p in self.reserved_ports)}) 1:1" if self.expose == "all" else "")
        except Exception as e:
            log.error("%s: NAT setup failed: %s", handle.name, e)
            handle.extra["nat_error"] = str(e)

    async def refresh_forwarding(self, handle: VmHandle) -> None:
        """Re-install this rental's forwarding rules under the current exposure policy (used when a restarted host-agent adopts
        a running VM). The VM's address comes from the handle or from its current lease."""
        if not self.nat:
            return
        vm_ip = handle.extra.get("vm_ip") or await self._wait_lease(handle.name, timeout=30)
        handle.extra["vm_ip"] = vm_ip
        tag = f"{NAT_TAG}-{handle.instance_id}"
        await self._nat_clear(tag)
        await apply_rules(_run, forward_rules(handle.ip or "", vm_ip, handle.ssh_port, tag, expose=self.expose, reserved_ports=self.reserved_ports, ext_iface=await detect_ext_iface(_run)))
        log.info("%s: forwarding refreshed (%s) -> %s", handle.name, self.expose, vm_ip)

    async def _wait_lease(self, name: str, timeout: float) -> str:
        for _ in range(int(timeout / 2)):
            cp = await _run("virsh", "domifaddr", name, "--source", "lease", check=False)
            m = re.search(r"(\d+\.\d+\.\d+\.\d+)/\d+", cp.stdout)
            if m:
                return m.group(1)
            await asyncio.sleep(2)
        raise TimeoutError(f"no DHCP lease for {name} within {timeout:.0f}s (is the guest's NIC up? virsh console {name})")

    async def _nat_clear(self, tag_prefix: str, exclude_prefix: str | None = None) -> None:
        await clear_rules(_run, shutil.which, tag_prefix, exclude_prefix)

    async def detect_host_ip(self) -> str:
        cp = await _run("ip", "-j", "route", "get", "1.1.1.1", check=False)
        try:
            src = json.loads(cp.stdout or "[]")[0].get("prefsrc")
            if src:
                return src
        except (json.JSONDecodeError, IndexError, AttributeError):
            pass
        cp = await _run("hostname", "-I", check=False)
        return (cp.stdout.split() or ["127.0.0.1"])[0]

    def _verify_image(self, spec: VmSpec) -> None:
        """Refuse images that are not in the signed catalog manifest. Manifest and key live next to the images."""
        from racksdock_subnet.core.manifest import load_signed_manifest, verify_image_file

        if not spec.image_path.exists():
            raise RuntimeError(f"image {spec.image_path} not found (build it with image-build/build.sh and sign the manifest)")
        manifest = spec.image_path.parent / "manifest.signed.json"
        pub = spec.image_path.parent / "catalog.pub"
        if not manifest.exists() or not pub.exists():
            raise RuntimeError("signed catalog manifest or catalog.pub missing from image dir")
        m = load_signed_manifest(manifest, pub.read_text().strip())
        verify_image_file(m, spec.image_path, spec.image, spec.image_version)

    async def destroy(self, handle: VmHandle, graceful_timeout_s: float = 30.0) -> None:
        task = self._nat_tasks.pop(handle.instance_id, None)
        if task and not task.done():
            task.cancel()
        # graceful ACPI shutdown of the VM (by libvirt domain name; cannot affect the host), then hard destroy
        await _run("virsh", "shutdown", handle.name, check=False)
        for _ in range(int(graceful_timeout_s)):
            if await self.state(handle) in ("shut off", "unknown"):
                break
            await asyncio.sleep(1)
        await _run("virsh", "destroy", handle.name, check=False)
        await _run("virsh", "undefine", "--nvram", handle.name, check=False)
        if self.nat:
            await self._nat_clear(f"{NAT_TAG}-{handle.instance_id}")
        vm_dir = Path(handle.extra.get("vm_dir", ""))
        if vm_dir.exists():
            for f in VM_FILES:
                try:
                    (vm_dir / f).unlink()
                except OSError:
                    pass

    async def cleanup_stale(self, vm_root: Path, keep: VmHandle | None = None) -> list[str]:
        """On host-agent start: a racksdock VM the agent has no record of holds the GPUs for nobody, so every `racksdock-*`
        domain except the adopted one (`keep`, re-read from the agent's state) is destroyed, its NAT rules dropped and its
        files removed. The adopted VM, its port forward and its files are left alone."""
        cp = await _run("virsh", "list", "--all", "--name", check=False)
        names = [n for n in cp.stdout.split() if n.startswith("racksdock-") and (keep is None or n != keep.name)]
        for n in names:
            log.warning("destroying stale VM %s", n)
            await _run("virsh", "destroy", n, check=False)
            await _run("virsh", "undefine", "--nvram", n, check=False)
        await self._nat_clear(NAT_TAG, exclude_prefix=f"{NAT_TAG}-{keep.instance_id}" if keep else None)
        if vm_root.exists():
            for d in vm_root.iterdir():
                if d.is_dir() and not (keep is not None and d.name == keep.instance_id):
                    for f in VM_FILES:
                        try:
                            (d / f).unlink()
                        except OSError:
                            pass
                    try:
                        d.rmdir()
                    except OSError:
                        pass
        return names

    async def reboot(self, handle: VmHandle, hard: bool = False) -> None:
        if hard:
            await _run("virsh", "reset", handle.name)
            return
        await _run("virsh", "reboot", handle.name, check=False)
        for _ in range(60):
            await asyncio.sleep(1)
            if await self.state(handle) == "running":
                return
        await _run("virsh", "reset", handle.name, check=False)

    async def state(self, handle: VmHandle) -> str:
        cp = await _run("virsh", "domstate", handle.name, check=False)
        return cp.stdout.strip() or "unknown"

    async def discover_ip(self, handle: VmHandle) -> str | None:
        if handle.ip:
            return handle.ip
        cp = await _run("virsh", "domifaddr", handle.name, "--source", "agent", check=False)
        m = re.search(r"(\d+\.\d+\.\d+\.\d+)/\d+", cp.stdout)
        if not m:
            cp = await _run("virsh", "domifaddr", handle.name, "--source", "lease", check=False)
            m = re.search(r"(\d+\.\d+\.\d+\.\d+)/\d+", cp.stdout)
        return m.group(1) if m else None

    async def reset_devices(self, resources: VmResources) -> list[str]:
        done = []
        for addr in list(resources.gpu_pci) + list(resources.extra_pci) + list(resources.nvswitch_pci):
            p = Path(f"/sys/bus/pci/devices/{addr}/reset")
            try:
                p.write_text("1")
                done.append(addr)
            except OSError:
                pass
        return done

    async def sanitize_nvme(self, resources: VmResources) -> list[str]:
        if shutil.which("nvme") is None or not resources.nvme_pci:
            return []
        cp = await _run("nvme", "list", "-o", "json", check=False)
        try:
            devices = json.loads(cp.stdout or "{}").get("Devices", [])
        except json.JSONDecodeError:
            devices = []
        done = []
        for d in devices:
            dev = d.get("DevicePath")
            # only sanitize controllers that are passed through (data NVMe), never the host OS disk
            if not dev:
                continue
            ctrl = re.sub(r"n\d+$", "", dev)
            cp2 = await _run("readlink", "-f", f"/sys/class/nvme/{Path(ctrl).name}/device", check=False)
            if not any(addr in cp2.stdout for addr in resources.nvme_pci):
                continue
            r = await _run("nvme", "sanitize", ctrl, "--sanact=4", check=False, timeout=600)  # crypto erase
            if r.returncode != 0:
                r = await _run("nvme", "format", dev, "--ses=2", "--force", check=False, timeout=600)
            done.append(ctrl)
        return done

    def host_inventory(self) -> dict:
        from ..inventory import real_inventory

        return real_inventory()
