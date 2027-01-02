"""The repodata records of a conda channel, fetched with py-rattler (sharded repodata
where the channel has it, compressed and cached otherwise)."""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

import rattler
from rattler.exceptions import FetchRepoDataError

REPODATA_CACHE = Path(tempfile.gettempdir()) / "robostack-repodata"


def channel_records(channel: str, platform: str) -> list[dict] | None:
    """The records of the channel's platform subdir (each with its "fn" and "url"),
    or None when the channel has no such subdir; network failures raise."""
    try:
        [repodata] = asyncio.run(rattler.fetch_repo_data(
            channels=[rattler.Channel(channel)], platforms=[rattler.Subdir(platform)],
            cache_path=REPODATA_CACHE, callback=None,
        ))
    except FetchRepoDataError as error:
        # network failures raise the same type
        if not str(error).startswith("repodata not found"):
            raise
        return None
    return [json.loads(record.to_json()) for record in repodata.load_all_records()]
