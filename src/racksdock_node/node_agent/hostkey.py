"""SSH host key handling: the node uses sshd's ed25519 host key."""
from __future__ import annotations

import subprocess
from pathlib import Path


def ensure_host_key_line(cfg) -> str:
    pub = Path(cfg.ssh_host_key_pub)
    if not pub.exists():
        subprocess.run(["ssh-keygen", "-A"], check=False, capture_output=True)
    return pub.read_text().strip()
