"""Offline: real ffmpeg, no Sarvam. Checks the formats Sarvam and Telegram need."""
import asyncio
import io
import math
import struct
import wave

import speech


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
