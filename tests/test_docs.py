"""The documentation must match the repository: links, file names, settings, commands and a few facts that were wrong before."""
from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / "README.md", ROOT / "CHANGELOG.md", ROOT / "host-image" / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
CODE_DIRS = ("src", "host-image", "image-build", "container-image", "docs")
TOP_DIRS = ("src/", "docs/", "tests/", "host-image/", "image-build/", "container-image/")
SETUP = ROOT / "host-image" / "scripts" / "setup-host.sh"


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def _prose(text: str) -> str:
    return re.sub(r"^```.*?^```", "", text, flags=re.S | re.M)


def _anchors(text: str) -> set[str]:
    """The anchors GitHub gives to the headings of a page."""
    out = set()
    for h in re.findall(r"^#+ +(.+?) *$", _prose(text), flags=re.M):
        h = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", h).lower()
        out.add(re.sub(r"[^\w\- ]", "", h).replace(" ", "-"))
    return out


def _commands(name: str) -> list[list[str]]:
    """Every use of a command in the docs, code blocks and inline code alike, split into words."""
    out = []
    for p in DOCS:
        text = _read(p)
        blocks = re.findall(r"^```\w*\n(.*?)^```", text, flags=re.S | re.M)
        spans = [ln for b in blocks for ln in b.replace("\\\n", " ").splitlines()] + re.findall(r"`([^`\n]+)`", _prose(text))
        for s in spans:
            m = re.match(rf"\s*(?:/\S+/)?{re.escape(name)}\s+(\S.*)", s)
            if m:
                out.append(shlex.split(re.sub(r"<[^>]*>", "X", m.group(1)).split(" > ")[0]))
    return out


@pytest.mark.parametrize("page", DOCS, ids=lambda p: str(p.relative_to(ROOT)))
def test_links_and_file_names_exist(page):
    text = _read(page)
    for target in re.findall(r"\]\(([^)\s]+)\)", _prose(text)):
        if target.startswith(("http://", "https://")):
            continue
        name, _, anchor = target.partition("#")
        dest = (page.parent / name).resolve() if name else page
        assert dest.exists(), f"{page.name}: link to {target}"
        if anchor:
            assert anchor in _anchors(_read(dest)), f"{page.name}: no heading for {target}"
    for span in re.findall(r"`([^`\n]+)`", _prose(text)):
        path = span.split()[0]
        if path.startswith(TOP_DIRS) and not re.search(r"[<*]", path):
            assert (ROOT / path).exists(), f"{page.name}: {path} does not exist"


def test_settings_named_in_the_docs_exist_in_the_code():
    files = [p for d in ("src", "host-image", "image-build", "container-image") for p in (ROOT / d).rglob("*") if p.is_file() and p.suffix not in (".md", ".pyc")]
    known = {v for p in files for v in re.findall(r"RACKSDOCK_[A-Z0-9_]+", _read(p))}
    for page in DOCS:
        for var in set(re.findall(r"RACKSDOCK_[A-Z0-9_]+", _read(page))):
            assert var in known, f"{page.name}: {var} is not read anywhere"


def test_every_setup_input_is_listed_at_the_top_of_the_script():
    text = _read(SETUP)
    header, _, body = text.partition("set -euo pipefail")
    inputs = set(re.findall(r"\$\{([A-Z][A-Z0-9_]+):-", body)) - {"PATH", "HOST_KEY"}
    assert {"PCI_MMIO64_MB", "NET_MODE", "HUGEPAGES_GB"} <= inputs
    missing = {v for v in inputs if not re.search(rf"\b{v}\b", header)}
    assert not missing, f"setup-host.sh reads {sorted(missing)} but does not list them"


def test_image_commands_in_the_docs_exist():
    import typer

    from racksdock_node.images.cli import app

    root = typer.main.get_command(app)
    seen = _commands("racksdock-images")
    assert len(seen) >= 6
    for words in seen:
        cmd, rest = root, list(words)
        while hasattr(cmd, "commands"):
            assert rest and rest[0] in cmd.commands, f"racksdock-images {' '.join(words)}"
            cmd = cmd.commands[rest.pop(0)]
        options = {o for p in cmd.params for o in (*p.opts, *p.secondary_opts)}
        for w in rest:
            assert not w.startswith("--") or w in options, f"racksdock-images {' '.join(words)}: no option {w}"


def test_no_reference_to_files_outside_this_repository():
    for d in CODE_DIRS:
        for p in (ROOT / d).rglob("*"):
            if p.is_file() and p.suffix != ".pyc":
                assert not re.search(r"docs/0\d\b", _read(p), flags=re.I), f"{p.relative_to(ROOT)} names a document that is not here"
    for page in DOCS:
        assert "racksdock-platform" not in _read(page) and "dev/vmtest" not in _read(page), f"{page.name} names a file that is not here"


def test_facts():
    from racksdock_node.host_agent.config import HostAgentConfig, NetworkConfig
    from racksdock_node.host_agent.hypervisor.dual_backend import HUGEPAGE_ATTEMPTS

    host, node, privileges = (_read(ROOT / "docs" / n) for n in ("host-agent.md", "node-agent.md", "node-agent-privileges.md"))
    unit = _read(ROOT / "image-build/overlay/etc/systemd/system/racksdock-node-agent.service")
    assert not re.search(r"^(User|DynamicUser|ProtectHome|ProtectSystem|PrivateTmp)=", unit, flags=re.M)
    assert "runs as root" in node and "**as root" in privileges and "unprivileged" not in node
    assert "mtls" not in host.lower()
    for page in DOCS:
        assert not re.search(r"PCI_MMIO64_MB=\d", _read(page)), f"{page.name}: the setup calculates this value, a fixed one is wrong for other GPUs"
    cfg, net = HostAgentConfig(), NetworkConfig()
    assert f"up to {HUGEPAGE_ATTEMPTS} attempts" in host
    assert f"heartbeat every {cfg.heartbeat_interval_s:.0f} seconds" in host
    assert f"waits up to {cfg.teardown_ack_timeout_s:.0f} seconds" in host
    assert f"not active after {cfg.boot_timeout_s / 60:.0f} minutes" in " ".join(host.split())
    assert f"`RACKSDOCK_CATALOG_SYNC_S` seconds (default {cfg.catalog_sync_s:.0f})" in host
    assert f"`RACKSDOCK_NAT_SSH_PORT` (default {net.nat_ssh_port})" in host
