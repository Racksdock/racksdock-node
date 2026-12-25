"""The maintenance this node has announced: kept on disk, so it survives a restart of the host agent, and over by itself at its end."""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
from pathlib import Path

log = logging.getLogger("racksdock.host-agent.maintenance")


def parse_time(value: object) -> dt.datetime:
    """An ISO 8601 time with a time zone. Without one the end could be hours off, so it is refused (ValueError)."""
    if not isinstance(value, str):
        raise ValueError(f"not a time: {value!r}")
    t = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError(f"no time zone in {value!r} (write it like 2027-01-31T18:00:00Z)")
    return t


class Maintenance:
    def __init__(self, path: Path):
        self.path = path
        self._ends_at: str | None = None
        self._load()

    def _load(self) -> None:
        try:
            ends_at = json.loads(self.path.read_text())["ends_at"]
            parse_time(ends_at)
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("could not read the announced maintenance (%s); ignoring it", e)
            return
        self._ends_at = ends_at
        if self.until() is not None:
            log.info("maintenance announced until %s is still running", ends_at)

    def announce(self, ends_at: object) -> None:
        """Replaces the maintenance announced before. ValueError when `ends_at` is not a usable time; the old one then stays."""
        parse_time(ends_at)
        self._ends_at = str(ends_at)
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({"ends_at": self._ends_at}) + "\n")
            os.replace(tmp, self.path)  # never a half-written file, also when the host loses power
        except OSError as e:
            log.warning("could not store the announced maintenance (%s); it is lost when the host agent restarts", e)

    def until(self, now: dt.datetime | None = None) -> str | None:
        """The end of the maintenance that is announced, None when there is none or when it is over."""
        if self._ends_at is None:
            return None
        if parse_time(self._ends_at) > (now or dt.datetime.now(dt.UTC)):
            return self._ends_at
        log.info("maintenance is over (announced until %s)", self._ends_at)
        self._ends_at = None
        try:
            self.path.unlink(missing_ok=True)
        except OSError as e:
            log.warning("could not remove %s: %s", self.path, e)
        return None
