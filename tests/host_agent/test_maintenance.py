import asyncio
import datetime as dt
from types import SimpleNamespace

import pytest

from racksdock_node.host_agent.maintenance import Maintenance

NOON = dt.datetime(2027, 1, 31, 12, 0, tzinfo=dt.UTC)


def test_maintenance_survives_a_restart_and_ends_by_itself(tmp_path):
    p = tmp_path / "maintenance.json"
    m = Maintenance(p)
    assert m.until(NOON) is None
    m.announce("2099-01-31T14:00:00Z")
    assert Maintenance(p).until(NOON) == "2099-01-31T14:00:00Z"  # a new process reads it back
    end = dt.datetime(2099, 1, 31, 14, 0, tzinfo=dt.UTC)
    assert m.until(end - dt.timedelta(seconds=1)) == "2099-01-31T14:00:00Z"
    assert m.until(end) is None and not p.exists()
    assert m.until(NOON) is None and Maintenance(p).until(NOON) is None  # over is over


def test_maintenance_that_ended_while_the_agent_was_off_is_not_reported(tmp_path):
    p = tmp_path / "maintenance.json"
    p.write_text('{"ends_at": "2020-01-01T00:00:00Z"}\n')
    assert Maintenance(p).until() is None and not p.exists()


def test_a_new_announcement_replaces_the_old_one(tmp_path):
    p = tmp_path / "maintenance.json"
    m = Maintenance(p)
    m.announce("2099-01-31T18:00:00Z")
    m.announce("2099-01-31T14:00:00+02:00")  # earlier, and in another time zone
    assert m.until(dt.datetime(2099, 1, 31, 11, 59, tzinfo=dt.UTC)) == "2099-01-31T14:00:00+02:00"
    assert m.until(dt.datetime(2099, 1, 31, 12, 0, tzinfo=dt.UTC)) is None


@pytest.mark.parametrize("bad", [None, "", "tomorrow", 1234, "2099-01-31T18:00:00"])
def test_an_unusable_time_is_refused_and_keeps_the_announced_one(tmp_path, bad):
    m = Maintenance(tmp_path / "maintenance.json")
    m.announce("2099-01-31T14:00:00Z")
    with pytest.raises(ValueError):
        m.announce(bad)
    assert m.until(NOON) == "2099-01-31T14:00:00Z"
    assert Maintenance(tmp_path / "maintenance.json").until(NOON) == "2099-01-31T14:00:00Z"


@pytest.mark.parametrize("content", ["", "{", "[]", "{}", "null", '{"ends_at": null}', '{"ends_at": "soon"}', '{"ends_at": "2099-01-31T18:00:00"}'])
def test_a_damaged_file_does_not_stop_the_agent(tmp_path, content):
    p = tmp_path / "maintenance.json"
    p.write_text(content)
    m = Maintenance(p)
    assert m.until(NOON) is None
    m.announce("2099-01-31T14:00:00Z")
    assert Maintenance(p).until(NOON) == "2099-01-31T14:00:00Z"


def test_a_state_directory_that_cannot_be_written_keeps_it_in_memory(tmp_path):
    m = Maintenance(tmp_path / "missing" / "maintenance.json")
    m.announce("2099-01-31T14:00:00Z")
    assert m.until(NOON) == "2099-01-31T14:00:00Z"


def test_the_host_agent_reports_maintenance_in_its_heartbeats_until_it_is_over(tmp_path):
    """Command -> heartbeat -> restart -> heartbeat -> end -> heartbeat, on the agent itself."""
    from racksdock_subnet.core.schemas import HostCommand
    from racksdock_subnet.verifier.config import TrustConfig

    from racksdock_node.host_agent.agent import HostAgent
    from racksdock_node.host_agent.config import HostAgentConfig

    cfg = HostAgentConfig(state_dir=tmp_path / "state", key_path=tmp_path / "state" / "host.seed", heartbeat_interval_s=0.01, trust=TrustConfig())

    def start():
        agent = HostAgent(cfg, backend=SimpleNamespace())
        sent = []

        async def send(ev):
            sent.append(ev)

        agent.platform = SimpleNamespace(send=send)
        return agent, sent

    async def reported(agent, sent):
        sent.clear()
        task = asyncio.create_task(agent._heartbeat_loop())
        try:
            async with asyncio.timeout(10):
                while not sent:
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
        assert sent[0].kind == "heartbeat"
        return sent[0].payload["maintenance_until"]

    async def scenario():
        agent, sent = start()
        assert await reported(agent, sent) is None
        sent.clear()
        await agent._cmd_announce_maintenance(HostCommand(kind="announce_maintenance", command_id="c1", payload={"ends_at": "2099-01-01T00:00:00Z"}))
        assert (sent[0].kind, sent[0].command_id, sent[0].payload) == ("ack", "c1", {"maintenance_until": "2099-01-01T00:00:00Z"})
        assert await reported(agent, sent) == "2099-01-01T00:00:00Z"
        agent, sent = start()  # restarted
        assert await reported(agent, sent) == "2099-01-01T00:00:00Z"
        with pytest.raises(ValueError):  # the platform link answers a failed command with an error event
            await agent._cmd_announce_maintenance(HostCommand(kind="announce_maintenance", command_id="c2", payload={"ends_at": "soon"}))
        soon = (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=0.5)).isoformat()
        await agent._cmd_announce_maintenance(HostCommand(kind="announce_maintenance", command_id="c3", payload={"ends_at": soon}))
        await asyncio.sleep(0.6)
        assert await reported(agent, sent) is None  # over, without a restart

    asyncio.run(scenario())
