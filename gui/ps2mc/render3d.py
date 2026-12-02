"""Software renderer for PS2 save icons: numpy only, needs no GPU and no display."""
import math

import numpy as np
from PySide6.QtGui import QImage

# Limits that keep a hostile model from eating memory or time. No real icon gets near.
MAX_TRIS = 20000
MAX_ROWS = 400_000
MAX_FRAGS = 3_000_000

CAMERA = 4.6                    # distance in model radii; mild perspective like the console
_LIGHTS = (((0.5, 0.5, 0.5), (0.0, -0.4, -0.1), (-0.5, -0.5, 0.5)),
           ((0.3,) * 3, (0.4,) * 3, (0.5,) * 3), (0.5,) * 3)


class _Scene:
    """What can be worked out once per model."""

    def __init__(self, model):
        self.model = model
        p = model.shapes
        lo, hi = p.min((0, 1)), p.max((0, 1))
        self.center = (lo + hi) / 2
        q = p - self.center
        # Framing must not change with yaw or animation: fit the swept cylinder.
        r = float(np.sqrt((q[..., 0] ** 2 + q[..., 2] ** 2).max()))
        h = float(np.abs(q[..., 1]).max())
        self.radius = max(math.hypot(r, h), 1e-3)
        d = CAMERA * self.radius
        # Widest projections over a whole turn of that cylinder.
        wide = r / math.sqrt(max(d * d - r * r, 1e-9))
        tall = h / max(d - r, 1e-6)
        self.scale = 0.46 / max(wide, tall, 1e-4)
        n = model.normals
        length = np.linalg.norm(n, axis=1, keepdims=True)
        self.normals = n / np.where(length > 1e-6, length, 1)
        self.colors = model.colors[:, :3].astype(np.float32) / 128
        self.tex = self._texture(model.texture)
        self.key = self.pos = None

    @staticmethod
    def _texture(t):
        """Three flat 256x256 planes: the texture doubled with bilinear filtering, so that
        one nearest lookup per sample is smooth enough."""
        if t is None:
            return None
        f = t[..., :3].astype(np.float32)
        big = np.empty((256, 256, 3), np.float32)
        # Output texel centres fall a quarter source texel either side of each centre.
        rows = np.empty((256, 128, 3), np.float32)
        rows[0::2] = f * .75 + np.roll(f, 1, 0) * .25
        rows[1::2] = f * .75 + np.roll(f, -1, 0) * .25
        big[:, 0::2] = rows * .75 + np.roll(rows, 1, 1) * .25
        big[:, 1::2] = rows * .75 + np.roll(rows, -1, 1) * .25
        return [big[..., c].ravel().copy() for c in range(3)]

    def morph(self, t):
        w = self.model.weights(t)
        if self.key is None or not np.array_equal(w, self.key):
            p = sum(w[i] * self.model.shapes[i] for i in np.flatnonzero(w))
            self.key, self.pos = w, p - self.center
        return self.pos


class IconRenderer:
    """render(model, iconsys, t_seconds, yaw in radians) -> QImage with a transparent
    background. `samples` is the supersampling factor per axis (None: 2, or 3 when small)."""

    def __init__(self, size=256, samples=None):
        self.size = min(max(int(size), 8), 1024)
        self.samples = samples or (3 if self.size <= 96 else 2 if self.size <= 512 else 1)
        self._scene = None

    def render(self, model, iconsys=None, t_seconds=0.0, yaw=0.0):
        n = self.size
        out = self.render_array(model, iconsys, t_seconds, yaw)
        return QImage(out.data, n, n, n * 4, QImage.Format_ARGB32_Premultiplied).copy()

    def render_array(self, model, iconsys=None, t_seconds=0.0, yaw=0.0):
        """The same as a uint32 array of premultiplied 0xAARRGGBB."""
        if self._scene is None or self._scene.model is not model:
            self._scene = _Scene(model)
        with np.errstate(all="ignore"):
            buf = self._raster(self._scene, iconsys, t_seconds, yaw)
        return self._resolve(buf)

    def _light(self, scene, iconsys, rot):
        dirs, cols, amb = _LIGHTS if iconsys is None else (
            iconsys.light_dirs, iconsys.light_colors, iconsys.ambient)
        light = np.empty_like(scene.normals)
        light[:] = amb
        for d, c in zip(dirs, cols):
            d = np.array(d, np.float32)
            length = float(np.linalg.norm(d))
            if length < 1e-4 or not any(c):
                continue
            # d is where the light travels to; the lights stay put while the icon turns.
            lit = np.maximum(scene.normals @ (rot.T @ (-d / length)), 0)
            light += lit[:, None] * np.array(c, np.float32)
        return np.clip(scene.colors * light, 0, 255 / 128)

    def _raster(self, scene, iconsys, t, yaw):
        ss = self.samples
        size = self.size * ss
        buf = np.zeros(size * size, np.uint32)
        yaw = yaw if math.isfinite(yaw) else 0.0
        c, s = math.cos(yaw), math.sin(yaw)
        rot = np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], np.float32)
        v = (scene.morph(t) @ rot.T)[:MAX_TRIS * 3]
        # x right, y down, z into the screen.
        d = CAMERA * scene.radius
        iw = d / (v[:, 2] + d)                      # in (0, inf), bigger is nearer
        f = scene.scale * size / d * iw
        X = (v[:, 0] * f + size / 2).reshape(-1, 3)
        Y = (v[:, 1] * f + size / 2).reshape(-1, 3)
        Z = iw.reshape(-1, 3)
        det = (X[:, 1] - X[:, 0]) * (Y[:, 2] - Y[:, 0]) \
            - (X[:, 2] - X[:, 0]) * (Y[:, 1] - Y[:, 0])
        y0 = np.ceil(np.clip(Y.min(1), 0, size) - .5).astype(np.int32)
        y1 = np.ceil(np.clip(Y.max(1), 0, size) - .5).astype(np.int32)
        # Absurd morph weights can throw vertices behind the camera or out of range.
        sane = ((Z > 0) & (Z < 10) & (np.abs(X) < 1e5) & (np.abs(Y) < 1e5)).all(1)
        tri = np.flatnonzero(sane & (np.abs(det) > 1e-4) & (y1 > y0))
        if (y1 - y0)[tri].sum() > MAX_ROWS:         # keep the nearest
            tri = tri[np.argsort(-Z[tri].max(1), kind="stable")]
            tri = tri[np.cumsum((y1 - y0)[tri]) <= MAX_ROWS]
        if not len(tri):
            return buf
        X, Y, Z, det, y0 = X[tri], Y[tri], Z[tri], det[tri], y0[tri]
        cnt = y1[tri] - y0

        # One row per triangle and scanline.
        T = np.repeat(np.arange(len(tri)), cnt)
        first = np.cumsum(cnt) - cnt
        row = np.arange(len(T)) - first[T] + y0[T]
        yc = row + np.float32(.5)
        o = np.argsort(Y, axis=1, kind="stable")
        sx, sy = np.take_along_axis(X, o, 1), np.take_along_axis(Y, o, 1)

        def edge(a, b):
            dy = sy[:, b] - sy[:, a]
            m = np.where(dy > 0, (sx[:, b] - sx[:, a]) / np.where(dy > 0, dy, 1), 0)
            return sx[:, a][T] + (yc - sy[:, a][T]) * m[T]

        long = edge(0, 2)
        short = np.where(yc < sy[:, 1][T], edge(0, 1), edge(1, 2))
        xa = np.clip(np.ceil(np.minimum(long, short) - .5), 0, size).astype(np.int32)
        xb = np.clip(np.ceil(np.maximum(long, short) - .5), 0, size).astype(np.int32)
        n = xb - xa
        keep = n > 0
        T, xa, n, yc, row = T[keep], xa[keep], n[keep], yc[keep], row[keep]
        if n.sum() > MAX_FRAGS:
            near = np.argsort(-Z.max(1)[T], kind="stable")
            near = near[np.cumsum(n[near]) <= MAX_FRAGS]
            T, xa, n, yc, row = T[near], xa[near], n[near], yc[near], row[near]
        if not len(T):
            return buf

        # An attribute is linear in screen space: value at each row's first pixel + slope.
        rx = xa + np.float32(.5) - X[:, 0][T]
        ry = yc - Y[:, 0][T]
        ax, ay = X[:, 1] - X[:, 0], Y[:, 1] - Y[:, 0]
        bx, by = X[:, 2] - X[:, 0], Y[:, 2] - Y[:, 0]

        def plane(q):
            a, b = (q[:, 1] - q[:, 0]) / det, (q[:, 2] - q[:, 0]) / det
            gx, gy = (a * by - b * ay)[T], (b * ax - a * bx)[T]
            return (q[:, 0][T] + gx * rx + gy * ry).astype(np.float32), gx.astype(np.float32)

        # Fragments, nearest wins.
        R = np.repeat(np.arange(len(T), dtype=np.int32), n)
        first = (np.cumsum(n) - n).astype(np.int32)
        k = np.arange(len(R), dtype=np.int32) - first[R]
        pix = (row * size + xa).astype(np.intp)[R] + k
        k = k.astype(np.float32)        # int32 would promote everything to float64
        z0, zx = plane(Z)
        z = z0[R] + zx[R] * k
        zbuf = np.full(size * size, -np.inf, np.float32)
        np.maximum.at(zbuf, pix, z)
        win = np.flatnonzero(zbuf[pix] == z)
        R, pix, z, k = R[win], pix[win], z[win], k[win]

        light = self._light(scene, iconsys, rot)[:len(v)].reshape(-1, 3, 3)[tri]
        light *= 1 if scene.tex else 128

        def attr(q):
            q0, qx = plane(q)
            return q0[R] + qx[R] * k

        if scene.tex:
            uv = scene.model.uvs[:len(v)].reshape(-1, 3, 2)[tri]
            inv = 256 / z
            u = np.floor(attr(uv[..., 0] * Z) * inv).astype(np.int32) & 255
            w = np.floor(attr(uv[..., 1] * Z) * inv).astype(np.int32) & 255
            texel = w * 256 + u
        rgb = np.full(len(R), 0xFF, np.uint32)
        for ch in range(3):
            q = light[..., ch]
            # Flat-lit icons (ambient only) are common enough to skip the gradient.
            val = attr(q) if np.ptp(q) > 1e-3 else q.flat[0]
            if scene.tex:
                val = scene.tex[ch][texel] * val
            rgb <<= 8
            rgb |= np.clip(np.broadcast_to(val, R.shape), 0, 255).astype(np.uint32)
        buf[pix] = rgb
        return buf

    def _resolve(self, buf):
        ss, n = self.samples, self.size
        if ss == 1:
            return buf.reshape(n, n)
        b = buf.reshape(n * ss, n, ss)
        lo, hi = b & 0x00FF00FF, b >> 8 & 0x00FF00FF
        half = np.uint32(ss * ss // 2 * 0x00010001)
        out = np.zeros((n, n), np.uint32)
        for part, shift in (lo, 0), (hi, 8):
            x = sum(part[..., i] for i in range(ss))
            x = sum(x[i::ss] for i in range(ss)) + half
            if ss == 2:
                x = x >> 2 & 0x00FF00FF
            else:
                x = (x & 0xFFFF) // (ss * ss) | (x >> 16) // (ss * ss) << 16
            out |= x << np.uint32(shift)
        return out
