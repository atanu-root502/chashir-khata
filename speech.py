"""Bengali speech: Sarvam for STT and TTS, ffmpeg for the audio formats."""
import asyncio
import base64
import os
import tempfile
from pathlib import Path

import httpx

URL = "https://api.sarvam.ai"
MAX_SECONDS = 30  # Sarvam's limit for one direct speech-to-text call


class SpeechError(Exception):
    """Speech did not work. The message is safe to log: it never holds audio, words or keys."""


class SpeechOffline(SpeechError):
    """Sarvam could not be reached, or took too long. Worth another try."""


async def _ffmpeg(*args: str, stdin: bytes) -> bytes:
    p = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error", *args,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await p.communicate(stdin)
    if p.returncode:
        raise SpeechError(f"ffmpeg exit {p.returncode}: {err.decode(errors='replace')[:200]}")
    return out


async def ogg_to_wav(ogg: bytes) -> bytes:
    with tempfile.TemporaryDirectory() as d:  # a real file, so the WAV header has the right length
        wav = Path(d) / "in.wav"
        await _ffmpeg("-i", "pipe:0", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav), stdin=ogg)
        return wav.read_bytes()


async def wav_to_ogg(wav: bytes) -> bytes:
    return await _ffmpeg("-i", "pipe:0", "-ac", "1", "-c:a", "libopus", "-b:a", "24k",
                         "-application", "voip", "-f", "ogg", "pipe:1", stdin=wav)


async def _sarvam(path: str, **request) -> dict:
    try:
        async with httpx.AsyncClient(timeout=30) as http:
            r = await http.post(URL + path, headers={"api-subscription-key": os.environ["SARVAM_API_KEY"]}, **request)
    except httpx.TransportError as e:  # timeouts and lost connections
        raise SpeechOffline(f"sarvam {path}: {type(e).__name__}") from None
    except httpx.HTTPError as e:
        raise SpeechError(f"sarvam {path}: {type(e).__name__}") from None
    if r.status_code != 200:
        try:
            error = r.json()["error"]
            why = f"{error.get('code')} request_id={error.get('request_id')}"
        except (ValueError, KeyError, TypeError, AttributeError):
            why = "no details"
        raise SpeechError(f"sarvam {path}: HTTP {r.status_code} {why}")
    return r.json()


async def transcribe(ogg: bytes) -> str:
    wav = await ogg_to_wav(ogg)
    reply = await _sarvam("/speech-to-text", files={"file": ("voice.wav", wav, "audio/wav")},
                          data={"model": "saaras:v4", "language_code": "bn-IN", "mode": "transcribe"})
    return (reply.get("transcript") or "").strip()


async def speak(text: str) -> bytes:
    reply = await _sarvam("/text-to-speech", json={
        "text": text[:2500], "language_code": "bn-IN", "model": "bulbul:v4-flash",
        "speaker": "roopa_bn_conversational", "speech_sample_rate": 24000, "output_audio_codec": "wav"})
    return await wav_to_ogg(base64.b64decode(reply["audios"][0]))
