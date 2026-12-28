"""What a VM host tells its VMs and its firmware: the CPU sockets, the network of a VM with its own address, the window for the GPUs."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

import pytest
import yaml
from racksdock_subnet.core.schemas import VmResources

from racksdock_node.host_agent.cloudinit import network_config
from racksdock_node.host_agent.config import HostAgentConfig
from racksdock_node.host_agent.hypervisor import libvirt_backend
from racksdock_node.host_agent.hypervisor.libvirt_backend import LibvirtBackend, host_network
from racksdock_node.host_agent.hypervisor.libvirt_xml import build_domain_xml, numa_plan, split_vcpus

ROOT = Path(__file__).resolve().parents[2]
SETUP = ROOT / "host-image/scripts/setup-host.sh"
GB = 1 << 30


# ---- CPU sockets -------------------------------------------------------------------------------------------------------
def _sockets(host: dict[int, list[int]], vcpus: int, memory_gb: int) -> ET.Element:
    p = Path("/x")
    return ET.fromstring(build_domain_xml("racksdock-n", VmResources(vcpus=vcpus, memory_gb=memory_gb), p / "os", p / "seed", p / "nvram", host_cores=host))


@pytest.mark.parametrize("host", [
    {0: list(range(4, 64)), 1: list(range(68, 128))},
    {0: [*range(4, 32), *range(64, 96)], 1: [*range(36, 64), *range(96, 128)]},  # hyperthreads: two ranges per socket
    {n: list(range(n * 16 + 1, n * 16 + 16)) for n in range(8)},  # eight nodes
    {1: list(range(0, 40)), 3: list(range(40, 60))},  # node numbers with gaps, nodes of different size
])
def test_every_socket_of_the_vm_is_one_socket_of_the_host(host):
    """The VM was told that the first half of its CPUs is on socket 0 while they were spread over both sockets of the host."""
    vcpus = sum(map(len, host.values()))
    root = _sockets(host, vcpus, 1941)
    pins = {int(p.get("vcpu")): int(p.get("cpuset")) for p in root.findall("./cputune/vcpupin")}
    assert sorted(pins) == list(range(vcpus)) and len(set(pins.values())) == vcpus
    cells, memnodes = root.findall("./cpu/numa/cell"), root.findall("./numatune/memnode")
    assert len(cells) == len(memnodes) == len(host)
    for cell, mem in zip(cells, memnodes, strict=True):
        first, last = map(int, cell.get("cpus").split("-"))
        node = int(mem.get("nodeset"))
        assert mem.get("cellid") == cell.get("id") and mem.get("mode") == "preferred"
        assert {pins[v] for v in range(first, last + 1)} == set(host[node])
    assert sum(int(c.get("memory")) for c in cells) == 1941 == int(root.find("./memory").text)


def test_vcpus_are_split_evenly_over_the_sockets():
    assert split_vcpus(100, [60, 60]) == [50, 50] and split_vcpus(121, [61, 61]) == [61, 60]
    assert split_vcpus(88, [60, 28]) == [60, 28]  # a smaller node is not overloaded while the other has room
    assert split_vcpus(128, [60, 60]) == [64, 64]  # more vCPUs than free CPUs


def test_vcpus_beyond_the_free_cpus_stay_on_their_socket():
    cells = numa_plan(6, 8, {0: [1, 2], 1: [5, 6]})
    assert [c.pins() for c in cells] == [[(0, "1"), (1, "2"), (2, "1,2")], [(3, "5"), (4, "6"), (5, "5,6")]]


def test_one_socket_or_a_tiny_vm_needs_no_numa_layout():
    for host, vcpus, memory in (({0: list(range(8, 128))}, 120, 439), ({0: [1], 1: [3]}, 1, 4), ({0: [1], 1: [3]}, 2, 1)):
        root = _sockets(host, vcpus, memory)
        assert root.find("./cpu/numa") is None and root.find("./numatune") is None and len(root.findall("./cputune/vcpupin")) == vcpus
    assert numa_plan(4, 8, None) == [] == numa_plan(4, 8, {})


def test_host_cpus_are_read_with_their_node_number(tmp_path):
    for n, cpus in ((0, "0-3,8-11"), (1, ""), (2, "16-19"), (10, "4-7,12-15")):
        (tmp_path / f"node{n}").mkdir()
        (tmp_path / f"node{n}" / "cpulist").write_text(cpus + "\n")
    found = LibvirtBackend._discover_host_cores(6, tmp_path)
    assert found == {0: [2, 3, 8, 9, 10, 11], 2: [18, 19], 10: [6, 7, 12, 13, 14, 15]} and list(found) == [0, 2, 10]
    assert LibvirtBackend._discover_host_cores(4, tmp_path / "none") == {}


# ---- a VM with an address of its own (bridge mode) ---------------------------------------------------------------------
def _addr(dev, ip, prefix):
    return {"ifname": dev, "addr_info": [{"family": "inet", "local": ip, "prefixlen": prefix}]}


ADDRS = [{}, _addr("lo", "127.0.0.1", 8), _addr("br0", "203.0.113.2", 26), _addr("eno2", "10.0.0.2", 24)]
ROUTES = [{"dst": "default", "gateway": "10.0.0.1", "dev": "eno2", "metric": 50}, {"dst": "default", "gateway": "203.0.113.62", "dev": "br0", "metric": 200},
          {"dst": "default", "gateway": "203.0.113.1", "dev": "br0", "metric": 100}, {"dst": "default", "dev": "ppp0"}]


def test_the_vm_gets_the_network_of_the_bridge():
    assert host_network("203.0.113.5", "br0", ADDRS, ROUTES) == ("203.0.113.1", 26)  # not the route of another card, not the backup route
    assert host_network("198.51.100.7", "br0", ADDRS, ROUTES) == ("203.0.113.1", 32)  # a single address routed to this server
    assert host_network("203.0.113.5", "br1", ADDRS, ROUTES) == (None, 32)
    assert host_network("10.0.0.9", None, ADDRS, ROUTES) == ("10.0.0.1", 24)


def test_the_network_file_of_the_vm_has_a_default_route():
    eth = yaml.safe_load(network_config("203.0.113.5", "203.0.113.1", 26))["ethernets"]["primary"]
    assert eth["addresses"] == ["203.0.113.5/26"] and eth["routes"] == [{"to": "default", "via": "203.0.113.1"}]
    eth = yaml.safe_load(network_config("198.51.100.7", "203.0.113.1", 32))["ethernets"]["primary"]
    assert eth["routes"] == [{"to": "default", "via": "203.0.113.1", "on-link": True}]  # the gateway is outside the VM's own network
    assert network_config(None) is None


@pytest.fixture
def host(monkeypatch):
    """A server with ADDRS and ROUTES; nothing is executed."""
    async def run(*cmd, **kw):
        assert cmd[:3] == ("ip", "-j", "-4")
        return subprocess.CompletedProcess(cmd, 0, json.dumps(ADDRS if cmd[3] == "addr" else ROUTES), "")

    monkeypatch.setattr(libvirt_backend, "_run", run)
    monkeypatch.setattr(libvirt_backend.Path, "exists", lambda self: str(self) == "/sys/class/net/br0/bridge")


def _bridge(public_ip="203.0.113.5", **kw):
    return LibvirtBackend(host_cores={0: [0]}, net_mode="bridge", public_ip=public_ip, **kw)


def test_configured_network_values_win(host):
    res = VmResources()
    assert asyncio.run(_bridge().vm_network(res)) == ("203.0.113.1", 26)
    assert asyncio.run(_bridge(gateway="203.0.113.62").vm_network(res)) == ("203.0.113.62", 26)
    assert asyncio.run(_bridge(gateway="192.0.2.1", prefix=32).vm_network(res)) == ("192.0.2.1", 32)


def test_bridge_mode_problems_are_named_before_a_start(host):
    def problems(b, **res):
        return asyncio.run(b._bridge_problems(VmResources(**res)))

    assert problems(_bridge()) == []
    assert ["not a network bridge" in p for p in problems(_bridge(bridge="br1"))] == [True, False]  # and no route on it
    assert "RACKSDOCK_NET_GATEWAY" in problems(_bridge(bridge="br1"))[1]
    assert problems(_bridge(bridge="br1"), nic_vf_pci="0000:b0:00.1") == []  # a passed-through network card needs no bridge
    [p] = problems(_bridge(public_ip="203.0.113.2"))
    assert "address of this server" in p
    [p] = problems(_bridge(public_ip=None))
    assert "RACKSDOCK_PUBLIC_IP not set" in p


def test_network_settings_reach_the_backend(monkeypatch, tmp_path):
    from racksdock_node.host_agent.agent import HostAgent

    for k, v in {"MODE": "bridge", "GATEWAY": "203.0.113.1", "PREFIX": "26"}.items():
        monkeypatch.setenv(f"RACKSDOCK_NET_{k}", v)
    monkeypatch.setenv("RACKSDOCK_STATE_DIR", str(tmp_path))
    agent = HostAgent.__new__(HostAgent)
    for mode in ("real", "dual"):
        monkeypatch.setenv("RACKSDOCK_HOST_AGENT_MODE", mode)
        agent.cfg = HostAgentConfig.from_env()
        backend = agent._make_backend()
        vm = backend if mode == "real" else backend.vm
        assert (vm.gateway, vm.prefix) == ("203.0.113.1", 26)
    monkeypatch.setenv("RACKSDOCK_NET_GATEWAY", "")  # setup-host.sh writes empty values for "take it from the bridge"
    monkeypatch.setenv("RACKSDOCK_NET_PREFIX", "")
    net = HostAgentConfig.from_env().network
    assert (net.gateway, net.prefix) == (None, None)


@pytest.mark.parametrize("env, message", [
    ({"DEPLOYMENT": "dual", "PUBLIC_IP": "203.0.113.5"}, "DEPLOYMENT=vm only"),
    ({}, "needs PUBLIC_IP"),
    ({"PUBLIC_IP": "127.0.0.1"}, "is the address of this server"),
    ({"PUBLIC_IP": "203.0.113.5", "BRIDGE": "no-such-bridge"}, "no-such-bridge is not a network bridge"),
])
def test_setup_stops_a_wrong_bridge_configuration_before_it_installs_anything(env, message):
    """Only the part of the script up to the first step runs, and not the check for root."""
    head = SETUP.read_text().split("\nstep() ")[0].replace('[ "$(id -u)" = 0 ]', "true")
    assert "apt-get install" not in head and "NET_MODE" in head
    r = subprocess.run(["bash", "-s"], input=head + "\necho passed", capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "REPOS": "/x", "MINER_HOTKEY": "5Test", "NET_MODE": "bridge", **env})
    assert r.returncode == 1 and message in r.stderr and "passed" not in r.stdout


# ---- the address window for the GPUs -----------------------------------------------------------------------------------
@pytest.fixture
def discover(monkeypatch, tmp_path):
    loader = SourceFileLoader("discover_resources", str(ROOT / "host-image/mkosi.extra/usr/local/bin/racksdock-discover-resources"))
    mod = module_from_spec(spec_from_loader(loader.name, loader))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    loader.exec_module(mod)
    monkeypatch.setattr(mod, "PCI", tmp_path / "pci")
    (tmp_path / "pci").mkdir()

    def add(addr: str, *bars: int, cls: str = "0x030200", vendor: str = "0x10de") -> str:
        d = tmp_path / "pci" / addr
        d.mkdir()
        (d / "class").write_text(cls + "\n")
        (d / "vendor").write_text(vendor + "\n")
        lines, at = [], 1 << 46
        for size in bars:
            at = -(-at // size) * size
            lines += [(at, at + size - 1, 0x14220C), (0, 0, 0)]  # a 64-bit window takes two of the six lines
            at += size
        lines += [(0, 0, 0)] * (6 - len(lines)) + [(1 << 46, (1 << 46) + 64 * GB - 1, 0x14220C)]  # line 7 on: ROM and virtual functions, not seen by a VM
        (d / "resource").write_text("".join(f"0x{s:016x} 0x{e:016x} 0x{f:016x}\n" for s, e, f in lines))
        return addr

    mod.add = add
    return mod


def _gpus(mod, gb: int, n: int = 8) -> list[str]:
    return [mod.add(f"0000:{i + 1:02x}:00.0", 16 << 20, gb * GB, 32 << 20) for i in range(n)]


@pytest.mark.parametrize("gb, needed_gb, window", [(32, 480, 1 << 20), (128, 1920, 4 << 20), (256, 3840, 8 << 20), (512, 7680, 16 << 20)])
def test_the_window_holds_eight_gpus(discover, gb, needed_gb, window):
    """Every GPU has a port of its own, which starts at a multiple of its largest BAR: eight times 512 GB need 7.5 TB, not 4. These
    values were tried with the firmware of Ubuntu 22.04 and 24.04 and eight emulated cards: all eight were mapped."""
    needed = discover.window_needed_mb(_gpus(discover, gb))
    assert needed == needed_gb * 1024 + 48  # the two small BARs of the last card
    assert discover.window_mb(needed) == window


def test_small_devices_leave_the_default_window(discover):
    nvme = [discover.add(f"0000:a{i}:00.0", 16 << 10, cls="0x010802", vendor="0x144d") for i in range(8)]
    assert discover.window_needed_mb(nvme) == 1 and discover.window_mb(1) == 0
    assert discover.window_needed_mb([]) == 0 and discover.window_needed_mb(["0000:ff:00.0"]) == 0
    assert discover.window_mb(100 << 20) == 16 << 20  # never more than the firmware accepts


def _run(discover, monkeypatch, tmp_path, capsys, *args) -> tuple[dict, str]:
    monkeypatch.setattr(sys, "argv", ["racksdock-discover-resources", "--out", str(tmp_path / "r.json"), "--data-disk-gb", "0", *args])
    discover.main()
    return json.loads((tmp_path / "r.json").read_text()), capsys.readouterr().err


def test_the_setup_writes_the_calculated_window(discover, monkeypatch, tmp_path, capsys):
    _gpus(discover, 512)
    for deployment, window in (("vm", 16 << 20), ("dual", 16 << 20), ("container", 0)):
        res, err = _run(discover, monkeypatch, tmp_path, capsys, "--deployment", deployment)
        assert (len(res["gpu_pci"]), res["pci_mmio64_mb"]) == (8, window) and "MMIO window" not in err
    res, err = _run(discover, monkeypatch, tmp_path, capsys, "--pci-mmio64-mb", "2048000")
    assert res["pci_mmio64_mb"] == 2048000 and "2048000 MB is too small: the devices need 7864368 MB" in err  # the docs named this value once
    res, err = _run(discover, monkeypatch, tmp_path, capsys, "--pci-mmio64-mb", "0")
    assert res["pci_mmio64_mb"] == 0 and "MMIO window" not in err  # asked for the firmware's own size


def test_a_dual_host_passes_on_everything_a_vm_host_does(discover, monkeypatch, tmp_path, capsys):
    """setup-host.sh hands DEPLOYMENT to the script, which did not know "dual": a dual host could not be set up."""
    gpu = _gpus(discover, 512, 1)[0]
    audio = discover.add("0000:01:00.1", cls="0x040300")
    monkeypatch.setattr(discover, "group_members", lambda addr: [gpu, audio])
    vm, dual, container = (_run(discover, monkeypatch, tmp_path, capsys, "--deployment", d)[0] for d in ("vm", "dual", "container"))
    assert vm == dual and vm["extra_pci"] == [audio] and container["extra_pci"] == []
    assert '--deployment "$DEPLOYMENT"' in SETUP.read_text()
