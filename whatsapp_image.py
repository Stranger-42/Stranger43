"""Bounded validation and pixel-only review copies for isolated fixtures."""
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import warnings
import zlib

MAX_BYTES = 5 * 1024**2
MAX_PIXELS = 12_000_000
MAX_SIDE = 6000
TIMEOUT = 5
FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG"}


class InvalidImage(ValueError):
    pass


def validate_image(data, mime):
    _run(data, mime, False)


def review_copy(data, mime):
    """Worker primitive only. Caller must verify manager selection and source digest."""
    output = _run(data, mime, True)
    validate_image(output, mime)
    return output


def _run(data, mime, render):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES or mime not in FORMATS:
        raise InvalidImage
    command = ["/usr/bin/prlimit", "--as=402653184", "--cpu=3", "--core=0", "--nofile=32",
               f"--fsize={MAX_BYTES+1 if render else 0}", "--", sys.executable, "-I", "-B",
               str(Path(__file__).resolve()), mime, "render" if render else "check"]
    with os.fdopen(os.memfd_create("review"),"w+b") as out:
        try:
            result = subprocess.run(command, input=data, timeout=TIMEOUT, env={}, cwd="/",
                                    stdout=out, stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise TimeoutError("Image validation timeout") from None
        if result.returncode:
            raise InvalidImage
        if render:
            _check(0 < os.fstat(out.fileno()).st_size <= MAX_BYTES)
            out.seek(0)
            return out.read(MAX_BYTES)


def _check(ok):
    if not ok:
        raise InvalidImage


def _jpeg(data):
    # Skip APP and comment payloads before Pillow. Do not inspect EXIF tags.
    _check(data.startswith(b"\xff\xd8"))
    clean = bytearray(data[:2])
    pos = 2
    frames = scans = 0
    for _ in range(4096):
        _check(data[pos] == 255)
        while data[pos] == 255:
            pos += 1
        marker = data[pos]
        pos += 1
        if marker == 217:
            _check(pos == len(data) and frames == 1 and scans)
            return bytes(clean) + b"\xff\xd9"
        _check(marker not in (0,1,216) and not 208 <= marker <= 215)
        size = int.from_bytes(data[pos:pos+2], "big")
        end = pos + size
        _check(size >= 2 and end <= len(data))
        if marker in (192,193,194):
            frames += 1
        if marker == 226:
            _check(not data.startswith(b"MPF\0",pos+2))
        if not 224 <= marker <= 239 and marker != 254:
            clean.extend(data[pos-2:end])
        pos = end
        if marker == 218:
            scans += 1
            _check(scans <= 100)
            boundary = re.compile(b"\xff[^\x00\xd0-\xd7]").search(data,pos)
            _check(boundary and boundary.start() > pos)
            clean.extend(data[pos:boundary.start()])
            pos = boundary.start()
    raise InvalidImage


def _png(data):
    _check(data.startswith(b"\x89PNG\r\n\x1a\n"))
    clean = bytearray(data[:8])
    pos = 8
    compressed = bytearray()
    for i in range(4096):
        length = int.from_bytes(data[pos:pos+4],"big")
        kind = data[pos+4:pos+8]
        end = pos + length + 12
        _check(end <= len(data) and (i == 0) == (kind == b"IHDR"))
        _check(zlib.crc32(data[pos+4:end-4]) == int.from_bytes(data[end-4:end],"big"))
        if kind == b"IDAT":
            compressed.extend(data[pos+8:end-4])
        if kind in (b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS"):
            clean.extend(data[pos:end])
        else:
            # Drop ancillary metadata, including compressed text and EXIF.
            _check(kind[:1].islower() and kind not in (b"acTL",b"fcTL",b"fdAT"))
        pos = end
        if kind == b"IEND":
            _check(not length and pos == len(data) and compressed)
            return bytes(clean), compressed
    raise InvalidImage


def _decode(data, mime, render=False):
    from PIL import Image, ImageFile
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    ImageFile.LOAD_TRUNCATED_IMAGES = False
    warnings.simplefilter("error")
    _check(0 < len(data) <= MAX_BYTES)
    fmt = FORMATS[mime]
    clean, compressed = _png(data) if fmt == "PNG" else (_jpeg(data), None)
    with Image.open(io.BytesIO(clean), formats=[fmt]) as image:
        w,h = image.size
        _check(image.format == fmt and getattr(image,"n_frames",1) == 1)
        _check(0 < max(w,h) <= MAX_SIDE and 0 < w*h <= MAX_PIXELS)
        if compressed is not None:
            # Only non-interlaced PNG. Bound inflation by exact scanline layout.
            depth, color = clean[24:26]
            channels = {0:1,2:3,3:1,4:2,6:4}[color]
            _check(clean[28] == 0 and depth in (1,2,4,8,16))
            expected = h * (1 + (w*channels*depth+7)//8)
            stream = zlib.decompressobj()
            _check(len(stream.decompress(compressed, expected+1)) == expected
                   and stream.eof and not stream.unused_data)
        image.load()
        if render:
            # Composite transparency so invisible RGB cannot reappear in the copy.
            pixels = Image.new("RGB", image.size, "white")
            rgba = image.convert("RGBA")
            pixels.paste(rgba, mask=rgba.getchannel("A"))
            rgba.close()
            encoded = io.BytesIO()
            pixels.save(encoded, format=fmt, quality=88)
            pixels.close()
            output = encoded.getvalue()
            if fmt == "JPEG":
                output = _jpeg(output)  # remove encoder APP0 as well
            else:
                _check(_png(output)[0] == output)
            _check(0 < len(output) <= MAX_BYTES)
            sys.stdout.buffer.write(output)
            sys.stdout.buffer.flush()


if __name__ == "__main__":
    try:
        _decode(sys.stdin.buffer.read(MAX_BYTES+1),sys.argv[1],sys.argv[2]=="render")
    except Exception:
        sys.exit(1)
