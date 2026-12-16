"""SHZ1: Open Shazam zkouší víc výřezů nahrávky (konec, začátek, prostředek)."""

import asyncio
import io
import wave

from app import recognize as rec


def _ffmpeg_like_wav(seconds: float) -> bytes:
    # Jako ffmpeg do roury: blok LIST před daty a velikosti 0xFFFFFFFF.
    pcm = bytes(i % 251 for i in range(int(seconds * rec._RATE) * 2))
    fmt = rec._wav(b"")[12:36]
    lst = b"LIST" + (26).to_bytes(4, "little") + b"INFOISFT" + (14).to_bytes(4, "little") + b"Lavf61.7.100\x00\x00"
    return b"RIFF" + b"\xff\xff\xff\xff" + b"WAVE" + fmt + lst + b"data" + b"\xff\xff\xff\xff" + pcm


def _seconds(chunk: bytes) -> float:
    with wave.open(io.BytesIO(chunk)) as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth()) == (1, rec._RATE, 2)
        return w.getnframes() / rec._RATE


def test_kratka_nahravka_cela():
    wav = _ffmpeg_like_wav(8)
    assert rec.windows(wav) == [wav]


def test_dlouha_nahravka_konec_zacatek_prostredek():
    wav = _ffmpeg_like_wav(20)
    out = rec.windows(wav)
    assert len(out) == 3
    assert all(_seconds(c) == rec.WINDOW_S for c in out)
    pcm = rec._pcm(wav)
    size = rec.WINDOW_S * rec._RATE * 2
    assert rec._pcm(out[0]) == pcm[-size:]
    assert rec._pcm(out[1]) == pcm[:size]


def test_zkousi_dalsi_vyrez_kdyz_prvni_nic(monkeypatch):
    calls = []

    class FakeShazam:
        def __init__(self, **_):
            pass

        async def recognize(self, data, proxy=None, options=None):
            calls.append(data)
            if len(calls) < 2:
                return {"matches": []}
            return {"track": {"title": "Ruby", "subtitle": "Kaiser Chiefs"}}

    import shazamio

    async def fake_to_wav(_raw):
        return _ffmpeg_like_wav(20)

    monkeypatch.setattr(shazamio, "Shazam", FakeShazam)
    monkeypatch.setattr(rec, "_to_wav", fake_to_wav)
    monkeypatch.setenv("SHAZAM_PROXY", "http://proxy:1")
    match = asyncio.run(rec.recognize(b"x"))
    assert match is not None and match.title == "Ruby"
    assert len(calls) == 2
