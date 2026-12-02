"""PS2 3D save icons (.ico/.icn): morph shapes, normals, UVs, colours, 128x128 texture."""
import math
import struct
from dataclasses import dataclass, field

import numpy as np

MAGIC = 0x00010000
MAX_SIZE = 4 * 1024 * 1024      # real icons are well under 1 MB
MAX_FRAMES = 1024
MAX_KEYS = 65536
TEX = 128


class IconError(ValueError):
    pass


@dataclass(frozen=True)
class Frame:
    shape: int
    times: np.ndarray           # ascending, in 1/60 s units at anim_speed 1
    values: np.ndarray          # weight of the shape at each time


@dataclass(eq=False)
class IconModel:
    shapes: np.ndarray          # float32 [S,V,3], PS2 axes: y down, floor at 0
    normals: np.ndarray         # float32 [V,3]
    uvs: np.ndarray             # float32 [V,2], repeat wrapping
    colors: np.ndarray          # uint8 [V,4], 128 = 1.0
    texture: np.ndarray | None  # uint8 [128,128,4] RGBA
    frames: list = field(default_factory=list)
    anim_speed: float = 1.0
    frame_length: int = 1
    warnings: list = field(default_factory=list)    # what was damaged and left out

    @property
    def animated(self):
        return len(self.shapes) > 1

    @property
    def duration(self):
        """Seconds per animation cycle."""
        if any(len(f.times) > 1 for f in self.frames):
            return self.frame_length / (60.0 * self.anim_speed)
        return len(self.shapes) / 8.0

    def weights(self, t):
        """Blend weight of every shape at time t (seconds); they add up to 1."""
        n = len(self.shapes)
        w = np.zeros(n, np.float32)
        t = t % self.duration if math.isfinite(t) else 0.0
        if n > 1 and any(len(f.times) > 1 for f in self.frames):
            at = t * 60.0 * self.anim_speed
            for f in self.frames:
                w[f.shape] += np.interp(at, f.times, f.values)
            total = float(w.sum())
            if math.isfinite(total) and total > 1e-3:
                return w / total
            w[:] = 0
        elif n > 1:                      # no keys: step through the shapes at 8 a second
            p = t * 8.0
            i, f = int(p) % n, p - int(p)
            w[i] = 1 - f
            w[(i + 1) % n] += f
            return w
        w[0] = 1
        return w


def _rle(data, off):
    size, = struct.unpack_from("<I", data, off)
    off += 4
    if not 2 <= size <= len(data) - off:
        raise IconError("texture is truncated")
    src = np.frombuffer(data, "<u2", size // 2, off)
    out, n, i = np.zeros(TEX * TEX, np.uint16), 0, 0
    while i < len(src) and n < len(out):
        code = int(src[i])
        i += 1
        if code >= 0xFF00:               # literal run
            k = min(0x10000 - code, len(out) - n)
            if k > len(src) - i:
                raise IconError("texture is truncated")
            out[n:n + k] = src[i:i + k]
            i += k
        else:
            if i >= len(src):
                break
            k = min(code, len(out) - n)
            out[n:n + k] = src[i]
            i += 1
        n += k
    # Some encoders leave out the tail; far less than a full image is damage.
    if n < len(out) // 2:
        raise IconError("texture is incomplete")
    return out


def _rgba(px):
    px = px.reshape(TEX, TEX)
    out = np.empty((TEX, TEX, 4), np.uint8)
    for c in range(3):
        v = (px >> (5 * c) & 31).astype(np.uint8)
        out[..., c] = v << 3 | v >> 2
    out[..., 3] = 255                    # the PS2 browser ignores the alpha bit
    return out


def _animation(data, off, shapes):
    """-> frames, speed, frame_length, end offset."""
    tag, length, speed, _, count = struct.unpack_from("<IIfII", data, off)
    off += 20
    if tag != 1 or count > MAX_FRAMES:
        raise IconError("animation is damaged")
    frames, total = [], 0
    for _ in range(count):
        shape, keys = struct.unpack_from("<II", data, off)
        off += 8
        total += keys
        if total > MAX_KEYS or keys > (len(data) - off) // 8:
            raise IconError("animation is damaged")
        if not keys:
            continue
        kv = np.frombuffer(data, "<f4", keys * 2, off).reshape(-1, 2).astype(np.float64)
        off += keys * 8
        kv = kv[np.isfinite(kv).all(axis=1) & (np.abs(kv) < 1e6).all(axis=1)]
        if shape < shapes and len(kv):
            kv = kv[np.argsort(kv[:, 0], kind="stable")]
            frames.append(Frame(shape, kv[:, 0], kv[:, 1]))
    if not (math.isfinite(speed) and 0.01 <= speed <= 100):
        speed = 1.0
    return frames, float(speed), min(max(length, 1), 1 << 20), off


def parse(data):
    """bytes -> IconModel. Raises IconError only. Broken geometry is an error; a broken
    animation or texture is dropped and noted in .warnings."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise IconError("icon data must be bytes")
    if len(data) > MAX_SIZE:
        raise IconError("icon is too large")
    data = bytes(data)
    if len(data) < 20:
        raise IconError("not a PS2 icon")
    magic, ns, ttype, _, nv = struct.unpack_from("<5I", data)
    if magic != MAGIC:
        raise IconError("not a PS2 icon")
    if not 1 <= ns <= 64 or nv < 3 or nv % 3:
        raise IconError("icon has impossible dimensions")
    end = 20 + nv * (ns * 8 + 16)
    if end > len(data):
        raise IconError("icon is truncated")
    a = np.frombuffer(data, "<i2", nv * (ns * 4 + 8), 20).reshape(nv, -1)
    k = ns * 4
    pos = a[:, :k].reshape(nv, ns, 4)[..., :3].astype(np.float32).transpose(1, 0, 2) / 4096
    m = IconModel(pos.copy(), a[:, k:k + 3].astype(np.float32) / 4096,
                  a[:, k + 4:k + 6].astype(np.float32) / 4096,
                  a[:, k + 6:k + 8].copy().view(np.uint8).reshape(nv, 4), None)
    raw = TEX * TEX * 2
    off = None
    try:
        m.frames, m.anim_speed, m.frame_length, off = _animation(data, end, ns)
    except (IconError, struct.error) as e:
        m.warnings.append(f"animation: {e}")
    if ttype & 4:
        try:
            if ttype & 8:
                if off is None:
                    raise IconError("texture cannot be located")
                px = _rle(data, off)
            else:
                # Without an animation to skip, a raw texture is the file's tail.
                o = off if off is not None else len(data) - raw
                if o < end or o + raw > len(data):
                    raise IconError("texture is truncated")
                px = np.frombuffer(data, "<u2", TEX * TEX, o)
            m.texture = _rgba(px)
        except (IconError, struct.error) as e:
            m.warnings.append(f"texture: {e}")
    return m
