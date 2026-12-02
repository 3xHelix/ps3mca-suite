#!/usr/bin/env python3
"""Parsers and icon renderer. Headless, no hardware, no files outside this tree are written.
PS3MCA_TEST_CARD=<copy of a .ps2 image> additionally checks every save on a real card."""
import os
import random
import struct
import sys
import time
import tracemalloc
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import numpy as np  # noqa: E402

from ps3mca import render3d  # noqa: E402
from ps3mca.formats import icon_model, icon_sys, psu, titles  # noqa: E402
from ps3mca.formats.icon_model import IconError  # noqa: E402

# 2022-05-10 15:16:17 UTC is 00:16:17 the next day in Japan.
WHEN = 1652195777


def make_icon_sys(one="ＢＯＯＴ", two="Ｆｏｌｄｅｒ", brk=None, icon=b"a.icn", magic=b"PS2D"):
    title = (one + two).encode("cp932")
    brk = len(one.encode("cp932")) if brk is None else brk
    d = struct.pack("<4sHHII", magic, 0, brk, 0, 96)
    d += struct.pack("<16i", *range(16))
    d += struct.pack("<12f", .5, .5, .5, 0, 0, -.4, -.1, 0, -.5, -.5, .5, 0)
    d += struct.pack("<16f", *[.25] * 16)
    d += title.ljust(68, b"\0") + icon.ljust(64, b"\0") * 3
    return d.ljust(964, b"\0")


def make_icon(verts=((-1, -2, 0), (1, -2, 0), (-1, 0, 0), (1, -2, 0), (1, 0, 0), (-1, 0, 0)),
              shapes=1, ttype=7, frames=None, texture=None, normal=(0, 0, -1), color=128):
    """A quad facing the viewer; texture's left half red, right half blue, white top row band."""
    lo, hi = (min(v[0] for v in verts), min(v[1] for v in verts)), \
             (max(v[0] for v in verts), max(v[1] for v in verts))
    d = struct.pack("<5I", 0x10000, shapes, ttype, 0x3F800000, len(verts))
    for v in verts:
        for s in range(shapes):
            d += struct.pack("<4h", *(int(c * 4096) for c in (v[0] + s, v[1], v[2])), 1024)
        d += struct.pack("<4h", *(int(c * 4096) for c in normal), 1024)
        uv = [(v[i] - lo[i]) / ((hi[i] - lo[i]) or 1) for i in (0, 1)]
        d += struct.pack("<2h4B", *(int(c * 4096) for c in uv), color, color, color, 128)
    frames = [(0, [(0, 1)])] if frames is None else frames
    d += struct.pack("<IIfII", 1, 60, 1.0, 0, len(frames))
    for s, keys in frames:
        d += struct.pack("<II", s, len(keys)) + b"".join(struct.pack("<2f", *k) for k in keys)
    if texture is None:
        px = np.zeros((128, 128), "<u2")
        px[:, :64], px[:, 64:] = 0x001F, 0x7C00
        px[:32] = 0x7FFF
        texture = px.tobytes()
        if ttype & 8:
            texture = rle(texture)
    return d + texture


def rle(raw):
    px, out, i = np.frombuffer(raw, "<u2").tolist(), [], 0
    while i < len(px):
        n = 1
        while i + n < len(px) and px[i + n] == px[i] and n < 0xFEFF:
            n += 1
        out += [n, px[i]] if n > 1 else [0xFFFF, px[i]]
        i += n
    return struct.pack(f"<I{len(out)}H", len(out) * 2, *out)


def make_psu():
    return psu.build(psu.Save("BASLUS-21376", [
        psu.PsuFile("icon.sys", make_icon_sys(), 0x8497, WHEN, WHEN + 60),
        psu.PsuFile("empty", b"", 0x8417, WHEN, WHEN),
        psu.PsuFile("exact", b"x" * 1024, 0x8497, 0, 0)], 0x8427, WHEN, WHEN))


def mutations(seed, good, n):
    """Random, truncated, bit-flipped, spliced and extreme-word variants."""
    rnd = random.Random(seed)
    yield b""
    for cut in (1, 3, 4, 19, 20, 21, 511, 512, 513, 963, 964, 1535, 1536):
        yield good[:cut]
    for _ in range(n):
        how = rnd.randrange(6)
        b = bytearray(good)
        if how == 0:
            b = rnd.randbytes(rnd.randrange(3000))
        elif how == 1:
            b = b[:rnd.randrange(len(b) + 1)]
        elif how == 2:
            for _ in range(rnd.randrange(1, 40)):
                b[rnd.randrange(len(b))] ^= 1 << rnd.randrange(8)
        elif how == 3:                        # headers are where the dangerous fields live
            head = min(len(b), 2048)
            for _ in range(rnd.randrange(1, 8)):
                b[rnd.randrange(head)] = rnd.randrange(256)
        elif how == 4:
            for _ in range(rnd.randrange(1, 4)):
                o = rnd.randrange(0, min(len(b), 2048) - 4, 4)
                struct.pack_into("<I", b, o, rnd.choice(
                    (0, 1, 3, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, 0x7FC00000, 0x7F800000,
                     0xFF800000, 0x10000, 0xFFFF, rnd.getrandbits(32))))
        else:
            o = rnd.randrange(len(b))
            b[o:o + rnd.randrange(200)] = rnd.randbytes(rnd.randrange(200))
        yield bytes(b)


class Bounded:
    """Fails the test when a block allocates or takes too much."""

    def __init__(self, test, mb, seconds):
        self.test, self.mb, self.seconds = test, mb, seconds

    def __enter__(self):
        tracemalloc.start()
        self.t = time.monotonic()

    def __exit__(self, *exc):
        peak, dt = tracemalloc.get_traced_memory()[1], time.monotonic() - self.t
        tracemalloc.stop()
        if exc[0] is None:
            self.test.assertLess(peak, self.mb << 20)
            self.test.assertLess(dt, self.seconds)


class Psu(unittest.TestCase):
    def test_round_trip(self):
        raw = make_psu()
        s = psu.parse(raw)
        self.assertEqual(s.name, "BASLUS-21376")
        self.assertEqual([f.name for f in s.files], ["icon.sys", "empty", "exact"])
        self.assertEqual(s.files[0], ("icon.sys", make_icon_sys(), 0x8497, WHEN, WHEN + 60))
        self.assertEqual((s.mode, s.created, s.modified), (0x8427, WHEN, WHEN))
        self.assertEqual(psu.build(s), raw)
        self.assertEqual(s.size, 964 + 1024)

    def test_layout(self):
        raw = make_psu()
        self.assertEqual(len(raw), 512 * 3 + 512 + 1024 + 512 + 512 + 1024)
        self.assertEqual(struct.unpack_from("<HHI", raw), (0x8427, 0, 5))
        self.assertEqual(raw[8:16], bytes([0, 17, 16, 0, 11, 5]) + struct.pack("<H", 2022))
        self.assertEqual((raw[512 + 64], raw[1024 + 64:1024 + 66]), (0x2E, b".."))

    def test_missing_final_padding(self):
        s = psu.Save("X", [("a", b"abc", 0x8497, 0, 0)])
        raw = psu.build(s)
        self.assertEqual(psu.parse(raw[:512 * 4 + 3]).files[0].data, b"abc")
        with self.assertRaises(psu.PsuError):
            psu.parse(raw[:512 * 4 + 2])

    def test_rejects(self):
        raw = make_psu()
        for off, patch in ((64, b"../x\0"), (512 * 3 + 64, b"a/b\0"), (512 * 3 + 64, b"..\0"),
                           (512 * 3 + 64, b"\0"), (512 * 3 + 64, b"\xff\xfe\0"),
                           (512 * 3 + 64, b"a\nb\0"), (512 * 3, b"\x27\x84"),
                           (4, b"\xff\xff\xff\xff"), (4, b"\0\0\0\0"),
                           (512 * 3 + 4, b"\xff\xff\xff\xff")):
            b = bytearray(raw)
            b[off:off + len(patch)] = patch
            with self.assertRaises(psu.PsuError, msg=(off, patch)):
                psu.parse(b)
        for bad in ("", ".", "..", "a/b", "a\0", "x" * 33, "é", "a*"):
            with self.assertRaises(psu.PsuError):
                psu.build(psu.Save("X", [(bad, b"", 0x8497, 0, 0)]))
            with self.assertRaises(psu.PsuError):
                psu.build(psu.Save(bad))
        with self.assertRaises(psu.PsuError):
            psu.build(psu.Save("X", [("a", b"", 0, 0, 0)] * 2))
        with self.assertRaises(psu.PsuError):
            psu.parse(None)

    def test_times(self):
        self.assertEqual(psu.unpack_time(psu.pack_time(WHEN)), WHEN)
        for junk in (bytes(8), b"\xff" * 8, struct.pack("<6BH", 0, 0, 0, 0, 31, 2, 2020)):
            self.assertEqual(psu.unpack_time(junk), 0)
        for junk in (0, None, -5, 1 << 60):
            self.assertEqual(psu.pack_time(junk), bytes(8))

    def test_fuzz(self):
        with Bounded(self, 64, 60):
            for b in mutations(1, make_psu(), 4000):
                try:
                    s = psu.parse(b)
                except psu.PsuError:
                    continue
                self.assertTrue(all(psu.valid_name(f.name) for f in s.files))
                self.assertLessEqual(s.size, len(b))
                psu.build(s)


class IconSys(unittest.TestCase):
    def test_parse(self):
        s = icon_sys.parse(make_icon_sys())
        self.assertEqual((s.title_line1, s.title_line2), ("BOOT", "Folder"))
        self.assertEqual(s.title, "BOOT Folder")
        self.assertEqual((s.icon_normal, s.icon_copy, s.icon_delete), ("a.icn",) * 3)
        self.assertEqual(s.bg_opacity, 96)
        self.assertEqual(s.bg_colors, ((0, 1, 2), (4, 5, 6), (8, 9, 10), (12, 13, 14)))
        self.assertEqual(s.light_dirs[0], (.5, .5, .5))
        self.assertEqual(s.light_colors, ((.25,) * 3,) * 3)
        self.assertEqual(s.ambient, (.25,) * 3)

    def test_titles(self):
        def lines(*a, **k):
            s = icon_sys.parse(make_icon_sys(*a, **k))
            return s.title_line1, s.title_line2

        self.assertEqual(lines("ＦＩＮＡＬ　ＦＡＮＴＡＳＹ", "Ｘ"), ("FINAL FANTASY", "X"))
        self.assertEqual(lines("ＡＢＣＤ", ""), ("ABCD", ""))
        self.assertEqual(lines("ＡＢ", "ＣＤ", brk=0), ("ABCD", ""))
        self.assertEqual(lines("ＡＢ", "ＣＤ", brk=60000), ("ABCD", ""))
        self.assertEqual(lines("ＡＢ", "ＣＤ", brk=3), ("A", "BCD"))    # inside a character
        self.assertEqual(lines("ゼルダ", "伝説"), ("ゼルダ", "伝説"))
        d = bytearray(make_icon_sys("ＡＢ", ""))
        d[192:196] = b"\x82?\x82\x60"                                   # broken first character
        self.assertEqual(icon_sys.parse(d).title_line1, "?A")
        d[192:196] = b"a\x1b\x07\n"
        self.assertEqual(icon_sys.parse(d).title_line1, "a")

    def test_rejects(self):
        self.assertIsNone(icon_sys.parse(make_icon_sys(magic=b"PS2X")))
        self.assertIsNone(icon_sys.parse(make_icon_sys()[:963]))
        self.assertIsNone(icon_sys.parse(b""))
        self.assertIsNone(icon_sys.parse(None))
        self.assertIsNotNone(icon_sys.parse(make_icon_sys() + bytes(812)))
        for name in (b"../../x", b"/etc/passwd", b"..", b"a\x01", b"\xff", b""):
            self.assertEqual(icon_sys.parse(make_icon_sys(icon=name)).icon_normal, "")

    def test_fuzz(self):
        good = make_icon_sys()
        with Bounded(self, 16, 60):
            for b in mutations(2, good, 4000):
                self.check(icon_sys.parse(b))
            rnd = random.Random(3)
            for _ in range(4000):
                b = bytearray(good)
                b[6:452] = rnd.randbytes(446)
                self.check(icon_sys.parse(b))

    def check(self, s):
        if s is None:
            return
        self.assertTrue(s.title.isprintable(), ascii(s.title))
        nums = [*s.ambient, *sum(s.light_dirs, ()), *sum(s.light_colors, ())]
        self.assertTrue(np.isfinite(nums).all())
        self.assertTrue(all(0 <= v <= 255 for c in s.bg_colors for v in c))
        self.assertTrue(0 <= s.bg_opacity <= 128)
        for n in (s.icon_normal, s.icon_copy, s.icon_delete):
            self.assertNotIn("/", n)


class Model(unittest.TestCase):
    def test_parse(self):
        m = icon_model.parse(make_icon(shapes=2, frames=[(0, [(0, 1), (30, 0)]),
                                                         (1, [(0, 0), (30, 1)])]))
        self.assertEqual(m.shapes.shape, (2, 6, 3))
        self.assertEqual((m.normals.shape, m.uvs.shape, m.colors.shape, m.texture.shape),
                         ((6, 3), (6, 2), (6, 4), (128, 128, 4)))
        self.assertEqual(m.shapes[0, 0].tolist(), [-1, -2, 0])
        self.assertEqual(m.shapes[1, 0].tolist(), [0, -2, 0])
        self.assertEqual(m.normals[0].tolist(), [0, 0, -1])
        self.assertEqual(m.uvs[4].tolist(), [1, 1])
        self.assertEqual(m.colors[0].tolist(), [128] * 4)
        self.assertEqual(m.texture[100, 0].tolist(), [255, 0, 0, 255])
        self.assertEqual(m.texture[100, 127].tolist(), [0, 0, 255, 255])
        self.assertEqual((len(m.frames), m.anim_speed, m.frame_length), (2, 1.0, 60))
        self.assertTrue(m.animated)
        np.testing.assert_allclose(m.weights(0), [1, 0])
        np.testing.assert_allclose(m.weights(.25), [.5, .5])
        np.testing.assert_allclose(m.weights(.75), [0, 1])
        np.testing.assert_allclose(m.weights(1.25), [.5, .5])
        self.assertEqual(m.warnings, [])

    def test_rle(self):
        a = icon_model.parse(make_icon(ttype=7)).texture
        b = icon_model.parse(make_icon(ttype=15)).texture
        np.testing.assert_array_equal(a, b)
        # 0xFFFE is a literal run of two, 3 a run of three; alternating pixels use literals.
        px = np.arange(16384, dtype="<u2") & 0x7FFF
        body = b"".join(struct.pack("<H", 0x10000 - 128) + px[i:i + 128].tobytes()
                        for i in range(0, 16384, 128))
        t = icon_model.parse(make_icon(ttype=15, texture=struct.pack("<I", len(body)) + body))
        np.testing.assert_array_equal(t.texture, icon_model._rgba(px))

    def test_no_texture(self):
        m = icon_model.parse(make_icon(ttype=3))
        self.assertIsNone(m.texture)
        self.assertEqual(m.warnings, [])

    def test_damaged_parts(self):
        good = make_icon()
        m = icon_model.parse(good[:-100])
        self.assertIsNone(m.texture)
        self.assertTrue(m.warnings)
        anim = 20 + 6 * 24
        m = icon_model.parse(good[:anim] + b"\xff" * 4 + good[anim + 4:])
        self.assertEqual(m.frames, [])
        self.assertIsNotNone(m.texture)          # a raw texture is still the tail

    def test_rejects(self):
        good = make_icon()
        for off, v in ((0, 0), (4, 0), (4, 65), (4, 2 ** 32 - 1), (16, 0), (16, 4),
                       (16, 3 * 2 ** 30), (16, 2 ** 32 - 1)):
            b = bytearray(good)
            struct.pack_into("<I", b, off, v)
            with self.assertRaises(IconError):
                icon_model.parse(b)
        for b in (None, b"", good[:100], bytes(icon_model.MAX_SIZE + 1)):
            with self.assertRaises(IconError):
                icon_model.parse(b)

    def test_rle_bomb_is_bounded(self):
        body = b"\xff\xfe\x01\x00" * 4000
        bombs = [struct.pack("<I", len(body)) + body, struct.pack("<I", 2 ** 32 - 1) + body,
                 struct.pack("<I", 4000) + bytes(4000), struct.pack("<I", 0),
                 struct.pack("<I", 1) + b"\0"]
        with Bounded(self, 16, 10):
            for t in bombs:
                icon_model.parse(make_icon(ttype=15, texture=t))

    def test_frame_bomb_is_bounded(self):
        with Bounded(self, 64, 10):
            m = icon_model.parse(make_icon(frames=[(0, [])] * 5000))
            self.assertEqual(m.frames, [])

    def test_fuzz(self):
        with Bounded(self, 64, 120):
            for good in (make_icon(shapes=3, ttype=15, frames=[(0, [(0, 1), (9, 0)]),
                                                               (2, [(0, 0), (9, 1)])]),
                         make_icon()):
                for b in mutations(4, good, 2500):
                    try:
                        m = icon_model.parse(b)
                    except IconError:
                        continue
                    for t in (0, .3, 1e9, float("nan"), float("inf")):
                        w = m.weights(t)
                        self.assertTrue(np.isfinite(w).all())
                        self.assertAlmostEqual(float(w.sum()), 1, places=2)


class Titles(unittest.TestCase):
    def test_product_code(self):
        for folder, want, reg in (
                ("BASLUS-21376", "SLUS-21376", "NTSC-U"), ("BASCUS-97113sly", "SCUS-97113", "NTSC-U"),
                ("BESLES-50330GTA3", "SLES-50330", "PAL"), ("BESCES-50001", "SCES-50001", "PAL"),
                ("BISLPS-25050", "SLPS-25050", "NTSC-J"), ("BISLPM-65001", "SLPM-65001", "NTSC-J"),
                ("BISCPS-15001", "SCPS-15001", "NTSC-J"), ("BASCAJ-20001", "SCAJ-20001", "NTSC-J (Asia)"),
                ("BKSLKA-25001", "SLKA-25001", "NTSC-K"), ("BASLUSP00594X", "SLUS-00594", "NTSC-U"),
                ("BAEXEC-SYSTEM", None, ""), ("BOOT", None, ""), ("", None, ""),
                ("BAXXXX-12345", None, ""), ("BASLUS-1234", None, ""), ("BASLUS-１２３４５", None, "")):
            self.assertEqual(titles.product_code(folder), want, folder)
            self.assertEqual(titles.region(want), reg, folder)

    def test_kind(self):
        for folder, icon, want in (
                ("BASLUS-21376", True, "save"), ("BASLUS-21376", False, "save"),
                ("BAEXEC-SYSTEM", True, "system"), ("BADATA-SYSTEM", False, "system"),
                ("BIEXEC-SYSTEM", True, "system"), ("BOOT", False, "app"), ("APPS", True, "app"),
                ("OPL", True, "app"), ("HOMEBREW", True, "app"), ("ROMS", False, "folder")):
            self.assertEqual(titles.kind(folder, icon), want, folder)

    def test_fuzz(self):
        rnd = random.Random(5)
        for _ in range(5000):
            s = "".join(chr(rnd.choice((rnd.randrange(128), rnd.randrange(0x3000)))) for _ in
                        range(rnd.randrange(40)))
            s = rnd.choice(("", "BASLUS-", "B")) + s
            titles.region(titles.product_code(s))
            self.assertIn(titles.kind(s, False), ("save", "system", "app", "folder"))
        self.assertIsNone(titles.product_code(None))
        self.assertEqual(titles.region(None), "")


class Render(unittest.TestCase):
    def px(self, a, fx, fy):
        n = len(a)
        v = int(a[int(fy * n), int(fx * n)])
        return v >> 24, v >> 16 & 255, v >> 8 & 255, v & 255

    def test_orientation(self):
        """Upright and not mirrored: white band on top, red left, blue right."""
        m = icon_model.parse(make_icon())
        a = render3d.IconRenderer(128).render_array(m)
        self.assertEqual(self.px(a, .02, .02), (0, 0, 0, 0))
        top, left, right = self.px(a, .5, .2), self.px(a, .3, .7), self.px(a, .7, .7)
        self.assertEqual({top[0], left[0], right[0]}, {255})
        self.assertGreater(min(top[1:]), 60)
        self.assertTrue(left[1] > 60 > left[3], left)
        self.assertTrue(right[3] > 60 > right[1], right)

    def test_texture_is_perspective_correct(self):
        """A quad turned away keeps its red/blue border on the projected centre line."""
        m = icon_model.parse(make_icon())
        for yaw in (-1, -.5, 0, .5, 1):
            a = render3d.IconRenderer(256, samples=1).render_array(m, None, 0, yaw)
            row = a[160]
            red = np.flatnonzero((row >> 16 & 255) > (row & 255))
            blue = np.flatnonzero((row >> 16 & 255) < (row & 255))
            self.assertLess(abs((red.max() + blue.min()) / 2 - 127.5), 3, yaw)

    def test_nearest_wins(self):
        """Of two quads in one file the one with smaller z is in front, in either order."""
        near = [(x, y, -.5) for x, y in ((-1, -2), (1, -2), (-1, 0))]
        far = [(x, y, .5) for x, y in ((-1, -2), (1, -2), (-1, 0))]
        for verts in (near + far, far + near):
            m = icon_model.parse(make_icon(verts=verts, ttype=3))
            m.colors[:, :3] = [[255, 0, 0] if z < 0 else [0, 0, 255] for z in m.shapes[0][:, 2]]
            p = self.px(render3d.IconRenderer(64).render_array(m), .4, .4)
            self.assertTrue(p[1] > 0 == p[3], p)

    def test_no_holes(self):
        """Adjacent triangles share edges without gaps."""
        verts, n = [], 12
        for i in range(n):
            for j in range(n):
                x0, x1, y0, y1 = i / n, (i + 1) / n, j / n, (j + 1) / n
                verts += [(x0, y0, 0), (x1, y0, 0), (x0, y1, 0),
                          (x1, y0, 0), (x1, y1, 0), (x0, y1, 0)]
        m = icon_model.parse(make_icon(verts=verts, ttype=3))
        for yaw in (0, .3, 1.0, 2.5):
            a = render3d.IconRenderer(128, samples=1).render_array(m, yaw=yaw) >> 24 > 0
            for line in (a, a.T):
                for row in line:
                    on = np.flatnonzero(row)
                    if len(on):
                        self.assertEqual(len(on), on[-1] - on[0] + 1)

    def test_light_and_turn(self):
        m = icon_model.parse(make_icon(ttype=3))
        lit = icon_sys.IconSys("", "", "", "", "", 0, ((0, 0, 0),) * 4,
                               ((0, 0, 1), (0, 0, 0), (0, 0, 0)), ((1, 1, 1),) + ((0, 0, 0),) * 2,
                               (0, 0, 0))
        r = render3d.IconRenderer(64)
        bright = self.px(r.render_array(m, lit, 0, 0), .5, .5)
        tilted = self.px(r.render_array(m, lit, 0, 1.0), .5, .5)
        back = self.px(r.render_array(m, lit, 0, np.pi), .5, .5)
        self.assertTrue(bright[1] > 120 and 40 < tilted[1] < 100 and back[1] < 5,
                        (bright, tilted, back))

    def test_stays_in_frame(self):
        rnd = np.random.default_rng(6)
        for _ in range(30):
            size = rnd.uniform(.02, 3.5, 3)
            verts = [tuple(v) for v in rnd.uniform(-size, size, (60, 3))]
            m = icon_model.parse(make_icon(verts=verts, ttype=3))
            for yaw in (0, .7, 1.6, 4):
                a = render3d.IconRenderer(64).render_array(m, yaw=yaw) >> 24
                self.assertTrue(a.any())
                self.assertFalse(a[0].any() or a[-1].any() or a[:, 0].any() or a[:, -1].any())

    def test_qimage(self):
        m = icon_model.parse(make_icon())
        for size in (16, 64, 96, 128, 256):
            q = render3d.IconRenderer(size).render(m, icon_sys.parse(make_icon_sys()), 1.0, .4)
            self.assertEqual((q.width(), q.height(), q.hasAlphaChannel()), (size, size, True))
            self.assertEqual(q.pixelColor(0, 0).alpha(), 0)
            self.assertEqual(q.pixelColor(size // 2, size // 2).alpha(), 255)

    def test_hostile_models_are_bounded(self):
        rnd = np.random.default_rng(7)
        v = 100_000 // 3 * 3
        a = rnd.integers(-32768, 32768, (v, 12), dtype=np.int16)
        # Every triangle covers the whole view.
        a[:, :3] = [[-32768, -32768, 0], [32767, -32768, 0], [0, 32767, 0]] * (v // 3)
        a[:, 2] = rnd.integers(-9000, 9000, v)
        raw = struct.pack("<5I", 0x10000, 1, 3, 0, v) + a.tobytes() + bytes(20)
        with Bounded(self, 512, 20):
            m = icon_model.parse(raw)
            render3d.IconRenderer(256).render_array(m, None, 0, .5)
            for yaw in (float("nan"), float("inf"), 1e30):
                render3d.IconRenderer(32).render_array(m, None, float("nan"), yaw)

    def test_degenerate(self):
        for verts in ([(0, 0, 0)] * 3, [(1, 1, 1)] * 6, [(0, 0, 0), (1, 0, 0), (2, 0, 0)]):
            m = icon_model.parse(make_icon(verts=verts, normal=(0, 0, 0)))
            render3d.IconRenderer(32).render_array(m, icon_sys.parse(make_icon_sys()), 1, 1)
        m = icon_model.parse(make_icon(shapes=2, frames=[(0, [(0, 9e5), (9, 1)]),
                                                         (1, [(0, -8.9e5), (9, 1)])]))
        for t in (0, .05, .1):
            render3d.IconRenderer(64).render_array(m, None, t, 1)

    def test_fuzz(self):
        with np.errstate(all="raise"):
            good = make_icon(shapes=3, ttype=15, frames=[(0, [(0, 1), (9, 0)]),
                                                         (2, [(0, 0), (9, 1)])])
            sys_good = make_icon_sys()
            r = render3d.IconRenderer(48)
            done = 0
            for b, s in zip(mutations(8, good, 1500), mutations(9, sys_good, 1500)):
                try:
                    m = icon_model.parse(b)
                except IconError:
                    continue
                r.render_array(m, icon_sys.parse(s), done * .1, done * .3)
                done += 1
            self.assertGreater(done, 200)

    def test_speed(self):
        """A heavy icon (1500 triangles, 4 shapes) at 256 px; the target is 30 fps."""
        rnd = np.random.default_rng(10)
        th, ph = np.meshgrid(np.linspace(0, 6.2832, 31), np.linspace(0.01, 3.13, 26))
        p = np.stack([np.cos(th) * np.sin(ph), -np.cos(ph), np.sin(th) * np.sin(ph)], -1)
        q = [(p[i, j], p[i, j + 1], p[i + 1, j], p[i, j + 1], p[i + 1, j + 1], p[i + 1, j])
             for i in range(25) for j in range(30)]
        verts = np.array(q).reshape(-1, 3) + rnd.uniform(-.01, .01, (4500, 3))
        m = icon_model.parse(make_icon(verts=verts.tolist(), shapes=4, frames=[]))
        s, r = icon_sys.parse(make_icon_sys()), render3d.IconRenderer(256)
        r.render(m, s, 0, 0)
        t = time.perf_counter()
        for i in range(20):
            r.render(m, s, i / 30, i / 10)
        fps = 20 / (time.perf_counter() - t)
        print(f"\n1500 triangles, 4 shapes, 256 px 2x2: {fps:.0f} fps")
        self.assertGreater(fps, 10)             # lenient: the test machine may be busy


@unittest.skipUnless(os.environ.get("PS3MCA_TEST_CARD"), "PS3MCA_TEST_CARD not set")
class RealCard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.environ["PS3MCA_TEST_CARD"], "rb") as f:
            raw = f.read()

        def cluster(c):
            return b"".join(raw[n * 528:n * 528 + 512] for n in (2 * c, 2 * c + 1))

        sb = cluster(0)
        alloc, = struct.unpack_from("<I", sb, 52)
        ind = struct.unpack("<256I", cluster(struct.unpack_from("<I", sb, 80)[0]))

        def chain(c):
            out = []
            while c != 0xFFFFFFFF and len(out) < 8192:
                out.append(cluster(alloc + c))
                n, = struct.unpack_from("<I", cluster(ind[c // 256]), c % 256 * 4)
                c = n if n == 0xFFFFFFFF else n & 0x7FFFFFFF
            return b"".join(out)

        def listing(c, n):
            d = chain(c)
            for i in range(2, n):
                mode, _, length, _, start = struct.unpack_from("<HHI8sI", d, i * 512)
                if mode & 0x8000:
                    name = d[i * 512 + 64:i * 512 + 96].split(b"\0")[0].decode("ascii")
                    yield name, mode, length, start

        cls.saves = {}
        for name, mode, n, start in listing(0, struct.unpack_from("<I", chain(0), 4)[0]):
            if mode & 0x20:
                cls.saves[name] = {f: chain(c)[:size] for f, m, size, c in listing(start, n)}

    def test_every_save(self):
        models = 0
        for name, files in self.saves.items():
            with self.subTest(name):
                s = psu.Save(name, [(f, d, 0x8497, WHEN, WHEN) for f, d in files.items()])
                back = psu.parse(psu.build(s))
                self.assertEqual([(f.name, f.data) for f in back.files], list(files.items()))
                if "icon.sys" not in files:
                    continue
                info = icon_sys.parse(files["icon.sys"])
                self.assertTrue(info.title)
                if info.icon_normal not in files:
                    continue
                m = icon_model.parse(files[info.icon_normal])
                self.assertEqual(m.warnings, [])
                self.assertIsNotNone(m.texture)
                a = render3d.IconRenderer(128).render_array(m, info, .5, .4)
                self.assertGreater((a >> 24).astype(bool).mean(), .02)
                self.assertGreater(len(np.unique(a)), 50)
                models += 1
        print(f"\n{len(self.saves)} folders, {models} icons")

    def test_fuzz_real_icons(self):
        r = render3d.IconRenderer(32)
        for name, files in self.saves.items():
            for f, d in files.items():
                if d[:4] != b"\0\0\1\0":
                    continue
                for b in mutations(name, d, 40):
                    try:
                        r.render_array(icon_model.parse(b), None, .3, .4)
                    except IconError:
                        pass


if __name__ == "__main__":
    unittest.main()
