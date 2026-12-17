"""BG1 (17. 12.): job na pozadí, kde Soulseek do SLSKD_PATIENCE_S nezačne
posílat, přidá YouTube -- další skladba fronty je pak hotová dřív, než na ni
dojde. Složka alba (preferred_source) dál trpělivě čeká na Soulseek."""

import asyncio
from pathlib import Path

import pytest

from app import worker
from app.providers import FetchResult, TrackMetadata


class _Redis:
    async def get(self, _key):
        return None


class _SlowSlskd:
    """Najde kandidáta, ale peer nikdy nezačne posílat."""

    def __init__(self):
        self.cancelled = False

    async def resolve(self, track, interactive=False):
        return object()

    async def fetch(self, track, candidate, dest, on_progress, on_file_located):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class _Youtube:
    def __init__(self):
        self.calls = 0

    async def resolve(self, track):
        self.calls += 1
        return object()

    async def fetch(self, track, candidate, dest, on_progress, on_file_located):
        return FetchResult(path=Path("/tmp/yt.opus"), format="opus", source_provider="youtube")


async def _noop(*_a):
    return None


@pytest.fixture
def fakes(monkeypatch):
    slskd, yt = _SlowSlskd(), _Youtube()
    monkeypatch.setattr(worker, "_slskd", slskd)
    monkeypatch.setattr(worker, "_youtube", yt)
    monkeypatch.setattr(worker, "SLSKD_PATIENCE_S", 0.3)
    monkeypatch.setattr(worker, "_spawn_upgrade", lambda *a, **k: None)
    return slskd, yt


def test_background_job_adds_youtube_when_slskd_silent(fakes):
    slskd, yt = fakes
    track = TrackMetadata(recording_id="r1", title="Preoccupied", artist_name="Mac DeMarco")
    result = asyncio.run(asyncio.wait_for(worker._acquire(_Redis(), "j1", track, False, _noop, _noop), 5))
    assert result.source_provider == "youtube"
    assert yt.calls == 1


def test_album_folder_keeps_waiting_for_slskd(fakes):
    slskd, yt = fakes
    track = TrackMetadata(recording_id="r2", title="X", artist_name="Y", preferred_source={"username": "peer", "directory": "dir"})
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(asyncio.wait_for(worker._acquire(_Redis(), "j2", track, False, _noop, _noop), 1))
    assert yt.calls == 0
