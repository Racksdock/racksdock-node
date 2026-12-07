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
