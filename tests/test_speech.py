"""Offline: real ffmpeg, no Sarvam. Checks the formats Sarvam and Telegram need."""
import asyncio
import io
import math
import struct
import wave

import httpx
import pytest

from src.server import speech


def test_audio_formats_both_ways():
    raw = io.BytesIO()
    with wave.open(raw, "wb") as w:
        w.setparams((1, 2, 24000, 0, "NONE", ""))
        w.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(i / 12))) for i in range(48000)))

    ogg = asyncio.run(speech.wav_to_ogg(raw.getvalue()))
    assert ogg[:4] == b"OggS" and b"OpusHead" in ogg[:100]
    assert len(ogg) < 9000  # about 24 kbps: two seconds is at most a few kilobytes

    with wave.open(io.BytesIO(asyncio.run(speech.ogg_to_wav(ogg)))) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        assert 1.9 < w.getnframes() / 16000 < 2.1


@pytest.mark.parametrize("reply, offline", [(httpx.ConnectTimeout("slow"), True), (httpx.ReadError("lost"), True),
                                            (httpx.Response(402), False)])
def test_only_network_trouble_counts_as_offline(monkeypatch, reply, offline):
    async def post(*_, **__):
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setenv("SARVAM_API_KEY", "test")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with pytest.raises(speech.SpeechError) as caught:
        asyncio.run(speech._sarvam("/text-to-speech"))
    assert isinstance(caught.value, speech.SpeechOffline) is offline
