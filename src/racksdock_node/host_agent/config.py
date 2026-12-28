from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from racksdock_subnet.core.agentproto import VSOCK_PORT
from racksdock_subnet.core.schemas import VmResources
from racksdock_subnet.verifier.config import TrustConfig


@dataclass
class NetworkConfig:
    """How the VM reaches the internet and how tenants reach its SSH port.

    bridge: the VM gets `public_ip`, an address of its own, on `bridge`. `gateway` and `prefix` belong to that address; when unset
            they are taken from the host's own network on the bridge.
    nat:    the VM sits on the libvirt NAT network `nat_network`; the host forwards host:`nat_ssh_port` to VM:22 (single-IP hosts,
            lab boxes). `public_ip` is then the host address tenants connect to (auto-detected from the default route when unset).
    """

    mode: str = "bridge"  # bridge | nat
    bridge: str = "br0"
    public_ip: str | None = None
    gateway: str | None = None
    prefix: int | None = None
    nat_network: str = "default"
    nat_ssh_port: int = 20022
    expose: str = "all"  # all: the whole public IP (every port except reserved_ports) is forwarded 1:1 to the rental | ssh: only nat_ssh_port
    reserved_ports: list[int] = field(default_factory=lambda: [22])  # host ports never forwarded (the host's own sshd)
    sriov_vf_pci: str | None = None


MODES = ("real", "docker", "dual", "static")


@dataclass
class HostAgentConfig:
    mode: str = "real"  # real (KVM VM) | docker (container tier) | dual (both, customer picks) | static
    platform_ws: str = "ws://127.0.0.1:8000/v1/hosts/ws"
    state_dir: Path = Path("/var/lib/racksdock-host-agent")
    key_path: Path = Path("/var/lib/racksdock-host-agent/host.seed")
    miner_hotkey: str = ""
    host_image_version: str = "host_v0"
    region: str = "unknown"
    oem_platform: str = ""
    image_dir: Path = Path("/var/lib/racksdock/images")
    vm_dir: Path = Path("/var/lib/racksdock/vms")
    agent_port: int = VSOCK_PORT
    agent_transport: str = "vsock"  # vsock | tcp
    agent_bind_host: str = "127.0.0.1"  # tcp transport: docker mode binds the docker bridge gateway so the container can reach it
    # docker mode (container tier)
    docker_data_dir: Path = Path("/var/lib/racksdock/containers")
    docker_image_repo: str = "racksdock"
    docker_privileged: bool = True  # nested Docker + GPU reset need it; sysbox is the non-privileged alternative
    docker_shm_gb: int = 64
    docker_bridge: str = "docker0"
    docker_data_gb: int = 0  # per-rental encrypted volume (0: the node's data_disk_gb, else 200 GiB)
    resources: VmResources = field(default_factory=VmResources)
    network: NetworkConfig = field(default_factory=NetworkConfig)
    heartbeat_interval_s: float = 30.0
    catalog_wait_s: float = 1800.0  # bootstrap waits this long for the verify image to arrive from the catalog
    catalog_url: str | None = None  # platform image store (default: http://<platform host>/catalog/current); empty string disables sync
    catalog_sync_s: float = 600.0
    boot_timeout_s: float = 900.0
    teardown_ack_timeout_s: float = 60.0
    # static mode (this machine is the node; workflow tests only)
    static_node_agent_cmd: str = "racksdock-node-agent"
    static_public_ip: str = "127.0.0.1"
    static_ssh_port: int = 22
    static_authorized_keys: Path = Path("/home/ubuntu/.ssh/authorized_keys")
    static_ssh_service: str | None = "ssh"  # restarted on "reboot" of a static node; None disables (tests)
    trust: TrustConfig = field(default_factory=TrustConfig.from_env)

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"host-agent mode {self.mode!r} is not supported (RACKSDOCK_HOST_AGENT_MODE: {' | '.join(MODES)})")

    @property
    def static(self) -> bool:
        return self.mode == "static"

    @property
    def docker(self) -> bool:
        return self.mode == "docker"

    @property
    def dual(self) -> bool:
        return self.mode == "dual"

    @property
    def image_kinds(self) -> tuple[str, ...]:
        return {"docker": ("container",), "dual": ("vm", "container"), "static": ()}.get(self.mode, ("vm",))

    @property
    def effective_catalog_url(self) -> str | None:
        """None when sync is disabled (RACKSDOCK_CATALOG_URL=''); otherwise the configured URL or the platform's /catalog/current."""
        if self.catalog_url is not None:
            return self.catalog_url or None
        from urllib.parse import urlparse

        u = urlparse(self.platform_ws)
        scheme = "https" if u.scheme == "wss" else "http"
        return f"{scheme}://{u.netloc}/catalog/current" if u.netloc else None

    @property
    def deployment(self) -> str:
        """Tier recorded in the registration: KVM VM (real), Docker container (docker), or the machine itself (static, lab)."""
        return {"real": "vm", "docker": "container", "static": "static", "dual": "dual"}.get(self.mode, "vm")

    @property
    def metadata_carries_user_data(self) -> bool:
        """A static node cannot read cloud-init's copy of the user-data, so the host sends it over the agent link."""
        return self.mode == "static"

    @classmethod
    def from_env(cls) -> HostAgentConfig:
        e = os.environ.get
        cfg = cls(
            mode=e("RACKSDOCK_HOST_AGENT_MODE", "real"),
            platform_ws=e("RACKSDOCK_PLATFORM_WS", "ws://127.0.0.1:8000/v1/hosts/ws"),
            state_dir=Path(e("RACKSDOCK_STATE_DIR", "/var/lib/racksdock-host-agent")),
            miner_hotkey=e("RACKSDOCK_MINER_HOTKEY", ""),
            host_image_version=e("RACKSDOCK_HOST_IMAGE_VERSION", "host_v0"),
            region=e("RACKSDOCK_REGION", "unknown"),
            oem_platform=e("RACKSDOCK_OEM_PLATFORM", ""),
            image_dir=Path(e("RACKSDOCK_IMAGE_DIR", "/var/lib/racksdock/images")),
            vm_dir=Path(e("RACKSDOCK_VM_DIR", "/var/lib/racksdock/vms")),
            agent_port=int(e("RACKSDOCK_AGENT_PORT", str(VSOCK_PORT))),
            agent_transport=e("RACKSDOCK_AGENT_TRANSPORT", "vsock"),
            heartbeat_interval_s=float(e("RACKSDOCK_HEARTBEAT_S", "30")),
            catalog_wait_s=float(e("RACKSDOCK_CATALOG_WAIT_S", "1800")),
            catalog_url=e("RACKSDOCK_CATALOG_URL"), catalog_sync_s=float(e("RACKSDOCK_CATALOG_SYNC_S", "600")),
            static_node_agent_cmd=e("RACKSDOCK_STATIC_NODE_AGENT_CMD", "racksdock-node-agent"),
            trust=TrustConfig.from_env(),
        )
        cfg.key_path = cfg.state_dir / "host.seed"
        rp = e("RACKSDOCK_RESOURCES_JSON")
        if rp and Path(rp).exists():
            cfg.resources = VmResources.model_validate(json.loads(Path(rp).read_text()))
        if e("RACKSDOCK_NET_MODE"):
            cfg.network = NetworkConfig(mode=e("RACKSDOCK_NET_MODE", "bridge"), bridge=e("RACKSDOCK_NET_BRIDGE", "br0"),
                                        public_ip=e("RACKSDOCK_PUBLIC_IP") or None, gateway=e("RACKSDOCK_NET_GATEWAY") or None,
                                        prefix=int(e("RACKSDOCK_NET_PREFIX") or 0) or None, nat_network=e("RACKSDOCK_NAT_NETWORK", "default"),
                                        nat_ssh_port=int(e("RACKSDOCK_NAT_SSH_PORT", "20022")), sriov_vf_pci=e("RACKSDOCK_SRIOV_VF_PCI"),
                                        expose=e("RACKSDOCK_NAT_EXPOSE", "all"),
                                        reserved_ports=[int(p) for p in e("RACKSDOCK_NAT_RESERVED_PORTS", "22").split(",") if p.strip()])
        if cfg.static:
            cfg.agent_transport = "tcp"
            if not e("RACKSDOCK_AGENT_PORT"):
                cfg.agent_port = 0  # ephemeral
        if cfg.docker or cfg.dual:
            if cfg.docker:
                cfg.agent_transport = "tcp"  # dual keeps vsock for VMs and adds the TCP listener for containers
            cfg.agent_bind_host = e("RACKSDOCK_AGENT_BIND_HOST", "")  # empty: the docker bridge gateway, detected at start
            cfg.docker_data_dir = Path(e("RACKSDOCK_DOCKER_DATA_DIR", "/var/lib/racksdock/containers"))
            cfg.docker_image_repo = e("RACKSDOCK_DOCKER_IMAGE_REPO", "racksdock")
            cfg.docker_privileged = e("RACKSDOCK_DOCKER_PRIVILEGED", "1") == "1"
            cfg.docker_shm_gb = int(e("RACKSDOCK_DOCKER_SHM_GB", "64"))
            cfg.docker_bridge = e("RACKSDOCK_DOCKER_BRIDGE", "docker0")
            cfg.docker_data_gb = int(e("RACKSDOCK_DOCKER_DATA_GB", "0"))
        cfg.static_public_ip = e("RACKSDOCK_STATIC_PUBLIC_IP", "127.0.0.1")
        cfg.static_ssh_port = int(e("RACKSDOCK_STATIC_SSH_PORT", "22"))
        cfg.static_authorized_keys = Path(e("RACKSDOCK_STATIC_AUTHORIZED_KEYS", "/home/ubuntu/.ssh/authorized_keys"))
        cfg.static_ssh_service = e("RACKSDOCK_STATIC_SSH_SERVICE", "ssh") or None
        return cfg
