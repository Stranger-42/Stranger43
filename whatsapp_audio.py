"""Linux-only, bounded Ogg/Opus decoder for synthetic fixtures. No ASR service."""
import os
import subprocess
from typing import Protocol

MAX_INPUT = 16 * 1024**2
RATE = 16000
MAX_SECONDS = 60
MAX_PCM = RATE * 2 * MAX_SECONDS
TIMEOUT = 6


class InvalidAudio(ValueError):
    pass


class SpeechProvider(Protocol):
    def __call__(self, pcm: bytes, *, sample_rate: int, language: str) -> str: ...


class FixtureSpeech:
    """Explicitly injected local test callback. No provider configuration path."""
    def __init__(self, callback: SpeechProvider):
        self.callback = callback


def _pages(data):
    # Single logical stream, mono/stereo Opus mapping family zero, complete EOS.
    if not (data.startswith(b"OggS\x00\x02") and data[26:28] == b"\x01\x13"
            and data[28:37] == b"OpusHead\x01" and data[37] in (1,2) and data[46:47] == b"\0"):
        raise InvalidAudio
    pos = 0
    for seq in range(4096):
        header = data[pos:pos+27]
        if (len(header)!=27 or header[:5]!=b"OggS\0" or header[14:18]!=data[14:18]
                or int.from_bytes(header[18:22],"little")!=seq
                or (seq and header[5] not in (0,1,4,5))):
            raise InvalidAudio
        end = pos + 27 + header[26]
        pos = end + sum(data[pos+27:end])
        if header[5] & 4:
            if pos != len(data):
                raise InvalidAudio
            return
    raise InvalidAudio


def decode_opus(data, mime):
    if (not isinstance(data, bytes) or not 47 <= len(data) <= MAX_INPUT
            or mime not in ("audio/ogg","audio/ogg; codecs=opus")):
        raise InvalidAudio
    _pages(data)
    # Extra sample distinguishes oversize from exactly-at-limit. Never truncate to fit.
    command = ["/usr/bin/prlimit", "--as=1073741824", "--cpu=3", "--core=0",
               "--nofile=32", f"--fsize={MAX_PCM+2}", "--", "/usr/bin/ffmpeg",
               "-nostdin", "-v", "error", "-xerror", "-err_detect", "crccheck+explode",
               "-protocol_whitelist", "pipe", "-f", "ogg", "-c:a", "opus",
               "-threads", "1", "-i", "pipe:0", "-map", "0:a:0", "-map_metadata", "-1",
               "-filter_threads", "1", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1"]
    with os.fdopen(os.memfd_create("pcm"),"w+b") as out, os.fdopen(os.memfd_create("errors"),"w+b") as err:
        try:
            result = subprocess.run(command, input=data, stdout=out, stderr=err, timeout=TIMEOUT,
                                    cwd="/", env={"OPENBLAS_NUM_THREADS":"1","OMP_NUM_THREADS":"1"})
        except subprocess.TimeoutExpired:
            raise TimeoutError("Audio decode timeout") from None
        size = os.fstat(out.fileno()).st_size
        if result.returncode or os.fstat(err.fileno()).st_size:
            raise InvalidAudio(f"Decoder failure (exit {result.returncode})")
        if not 0 < size <= MAX_PCM or size % 2:
            raise InvalidAudio("Invalid PCM length")
        out.seek(0)
        return out.read(MAX_PCM)


def transcribe_fixture(data, mime, provider=None):
    if type(provider) is not FixtureSpeech:
        raise RuntimeError("Speech provider disabled")
    pcm = decode_opus(data, mime)
    try:
        text = provider.callback(pcm, sample_rate=RATE, language="ar")
    except Exception:
        raise RuntimeError("Fixture speech failed") from None
    if not isinstance(text,str) or not 0 < len(text) <= 4096 or not text.strip() or "\0" in text:
        raise RuntimeError("Invalid fixture response")
    return text
