import pytest
from racksdock_subnet.core.keys import SigningKey
from racksdock_subnet.verifier.config import TrustConfig

from racksdock_node.node_agent.agent import NodeAgent
from racksdock_node.node_agent.config import NodeAgentConfig


@pytest.mark.asyncio
async def test_real_mode_teardown_never_powers_off(tmp_path, monkeypatch):
    """Regression: a node-agent once ran `systemctl poweroff` on teardown and shut down a lab host. The agent must not contain
    any power-off/reboot command, and real-mode teardown must not spawn system commands beyond the disk erase it owns."""
    import subprocess as sp
    from pathlib import Path as _P

    import racksdock_node.node_agent as pkg

    src = "".join(p.read_text() for p in _P(pkg.__file__).parent.glob("*.py"))
    for forbidden in ("poweroff", "reboot", "shutdown -", "halt"):
        assert forbidden not in src.replace("shuts the VM down", ""), forbidden
    from racksdock_node.node_agent import agent as agent_mod

    calls = []
    monkeypatch.setattr(sp, "run", lambda cmd, **kw: calls.append(list(cmd)) or sp.CompletedProcess(cmd, 0, "", ""))
    cfg = NodeAgentConfig(mode="real", transport="tcp", state_dir=tmp_path / "state", trust=TrustConfig(), ssh_host_key_pub=tmp_path / "missing.pub")
    monkeypatch.setattr(agent_mod, "ensure_host_key_line", lambda c: SigningKey.generate().public.ssh_public_line("h"))
    ag = NodeAgent(cfg)

    class Conn:
        async def send(self, msg):
            pass

    await ag._teardown(Conn())
    assert calls == [], calls  # nothing opened -> nothing erased -> no system commands at all
    assert ag.disk.opened is False


def test_only_real_mode_exists():
    with pytest.raises(ValueError, match="not supported"):
        NodeAgentConfig(mode="sim")


def _agent(tmp_path, monkeypatch, trust: TrustConfig) -> NodeAgent:
    from racksdock_node.node_agent import agent as agent_mod

    monkeypatch.setattr(agent_mod, "ensure_host_key_line", lambda c: SigningKey.generate().public.ssh_public_line("h"))
    return NodeAgent(NodeAgentConfig(mode="real", transport="tcp", state_dir=tmp_path / "state", trust=trust, ssh_host_key_pub=tmp_path / "missing.pub"))


def test_the_collector_follows_the_trust_settings(tmp_path, monkeypatch):
    """Hosts are not in confidential-computing mode: by default nvattest reads the GPUs in-band (corelib, Blackwell)."""
    c = _agent(tmp_path, monkeypatch, TrustConfig()).collector
    assert (c.name, c.binary, c.evidence_source, c.gpu_architecture) == ("nvattest", "nvattest", "corelib", "blackwell")
    c = _agent(tmp_path, monkeypatch, TrustConfig(nvattest_bin="/opt/nvattest", evidence_source="nvml")).collector
    assert (c.binary, c.evidence_source) == ("/opt/nvattest", "nvml")


@pytest.mark.asyncio
async def test_a_failed_evidence_collection_is_reported_to_the_host(tmp_path, monkeypatch):
    """Without nvattest the agent cannot attest: it tells the host why (a waiting bootstrap ends at once with that reason)
    before it gives up, instead of leaving the miner to wait for a timeout."""
    from racksdock_subnet.core.agentproto import Metadata

    ag = _agent(tmp_path, monkeypatch, TrustConfig(nvattest_bin="/nonexistent/nvattest"))
    ag.meta = Metadata(instance_id="bootstrap-1", tenant_nonce="ab" * 32, mode="verify", image_version="verify_v1", user_data="#cloud-config\n{}\n")
    sent = []

    class Conn:
        async def send(self, msg):
            sent.append(msg)

    with pytest.raises(RuntimeError, match="not found"):
        await ag._boot(Conn())
    assert [m.type for m in sent] == ["evidence_error"] and "/nonexistent/nvattest not found" in sent[0].payload["error"]
