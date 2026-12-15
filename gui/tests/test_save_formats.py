"""Other tools' save formats (.max .cbs .xps .sps .psv): reading, the PS3's .psv written, and importing and
exporting them in the app. Made-up saves only; real files are checked only when PS3MCA_SAVE_SAMPLES names a folder."""
import os
import struct
import zlib

from tests.harness import Case, ID_A
from tests.lzari_enc import lzari
from ps3mca import virtual
from ps3mca.formats import aes128, psu, saves
from ps3mca.formats.psu import PsuFile, Save, pack_time

T0, T1 = 1700000000, 1700086400


def a_save(name="BASLUS-29001AURORA", big=False):
    sysdata = bytearray(964)
    sysdata[:4] = b"PS2D"
    sysdata[0x104:0x10C] = b"view.ico"
    sysdata[0x144:0x14C] = b"view.ico"
    sysdata[0x184:0x18C] = b"view.ico"
    data = bytes(range(256)) * (400 if big else 12) + b"\x00" * 37
    return Save(name, [PsuFile("icon.sys", bytes(sysdata), 0x8497, T0, T1),
                       PsuFile("view.ico", b"\x00\x01\x02" * 700 + b"x", 0x8497, T0, T1),
                       PsuFile("DATA", data, 0x8497, T0, T1)], 0x8427, T0, T1)


def files_of(s):
    return {f.name: bytes(f.data) for f in s.files}


# --- writers for the tests (the app only reads these three) --------------------------------------

def make_max(s, crc=True):
    arc = bytearray()
    for f in s.files:
        arc += struct.pack("<I", len(f.data)) + f.name.encode().ljust(32, b"\0") + f.data
        arc += bytes((-(len(arc) + 8)) % 16)
    stream = lzari(bytes(arc))
    head = bytearray(b"Ps2PowerSave" + bytes(4) + s.name.encode().ljust(32, b"\0") + b"Title".ljust(32, b"\0"))
    head += struct.pack("<III", len(stream) + 4, len(s.files), len(arc))
    out = head + stream
    if crc:
        out[0x0C:0x10] = struct.pack("<I", zlib.crc32(bytes(out)))
    return bytes(out)


def make_cbs(s, mode_at=0x48):
    arc = b"".join(pack_time(f.created) + pack_time(f.modified) + struct.pack("<IHH8x", len(f.data), f.mode, 0)
                   + f.name.encode().ljust(32, b"\0") + f.data for f in s.files)
    comp = zlib.compress(arc, 9)
    head = bytearray(0x128)
    head[0:4] = b"CFU\0"
    struct.pack_into("<IIII", head, 4, 0x1F40, 0x128, len(arc), 0x128 + len(comp))
    head[0x14:0x34] = s.name.encode().ljust(32, b"\0")
    head[0x34:0x3C], head[0x3C:0x44] = pack_time(s.created), pack_time(s.modified)
    struct.pack_into("<I", head, mode_at, s.mode)
    return bytes(head) + saves.cbs_crypt(comp)


def _desc(name, length, mode, c, m):
    d = bytearray(250)
    struct.pack_into("<H", d, 0, 250)
    d[2:2 + len(name)] = name.encode()
    struct.pack_into("<I", d, 0x42, length)
    struct.pack_into(">H", d, 0x4E, mode)
    d[0x52:0x5A], d[0x5A:0x62] = pack_time(c), pack_time(m)
    return bytes(d)


def make_xps(s, checksum=True):
    body = _desc(s.name, len(s.files) + 2, s.mode | 0x80, s.created, s.modified) + b"".join(
        _desc(f.name, len(f.data), f.mode, f.created, f.modified) + f.data for f in s.files)
    strings = b"".join(struct.pack("<I", len(x)) + x for x in (b"A title", b"Made for a test", b""))
    out = b"\x0d\x00\x00\x00SharkPortSave" + bytes(4) + strings + struct.pack("<I", len(body)) + body
    return out + (struct.pack("<I", saves.xps_sum(body)) if checksum else b"")


class Reading(Case):
    def test_each_format_gives_the_same_save(self):
        s = a_save()
        for kind, data in (("max", make_max(s)), ("max", make_max(s, crc=False)), ("cbs", make_cbs(s)),
                           ("cbs", make_cbs(s, 0x4C)), ("xps", make_xps(s)), ("xps", make_xps(s, False)),
                           ("psv", saves.write_psv(s)), ("psu", psu.build(s))):
            got = saves.load(data)
            self.assertEqual((got.kind, got.system, got.save.name), (kind, "ps2", s.name))
            self.assertEqual(files_of(got.save), files_of(s), kind)
            self.assertEqual(got.save.mode, 0x8427, kind)
            if kind in ("cbs", "xps", "psv", "psu"):
                self.assertEqual([(f.created, f.modified, f.mode) for f in got.save.files],
                                 [(T0, T1, 0x8497)] * 3, kind)
                self.assertEqual((got.save.created, got.save.modified), (T0, T1), kind)

    def test_a_large_max(self):
        s = a_save(big=True)
        self.assertEqual(files_of(saves.load(make_max(s)).save), files_of(s))

    def test_damage_is_refused(self):
        s = a_save()
        bad = []
        m = bytearray(make_max(s))
        m[-5] ^= 1
        bad.append(("max checksum", m))
        bad.append(("max cut", make_max(s, crc=False)[:-200]))
        x = bytearray(make_xps(s))
        x[300] ^= 1
        bad.append(("xps checksum", x))
        bad.append(("xps cut", make_xps(s)[:-500]))
        c = bytearray(make_cbs(s))
        c[0x140] ^= 0x55
        bad.append(("cbs body", c))
        bad.append(("cbs cut", make_cbs(s)[:0x130]))
        bad.append(("psv cut", saves.write_psv(s)[:0x150]))
        bad.append(("not a save", os.urandom(4000)))
        bad.append(("empty", b""))
        bad.append(("bad name", make_cbs(a_save("A/B"))))
        for what, data in bad:
            with self.assertRaises((saves.FormatError, psu.PsuError), msg=what):
                saves.load(bytes(data))

    def test_names_and_folders_inside(self):
        s = a_save()
        nested = Save(s.name, [PsuFile("SUB", b"", 0x8427, T0, T1)], 0x8427, T0, T1)
        with self.assertRaises(saves.FormatError):
            saves.load(make_cbs(nested))
        twice = Save(s.name, [s.files[0], s.files[0]], 0x8427, T0, T1)
        with self.assertRaises(saves.FormatError):
            saves.load(make_xps(twice))


class Psv(Case):
    def test_entries_sharing_bytes_are_refused_before_copying(self):
        import tracemalloc
        n, size = 300, 1 << 20
        head = bytearray(0xA0 + 0x3C * n)
        head[0:4] = b"\0VSP"
        struct.pack_into("<II", head, 0x38, 0x2C, 2)
        struct.pack_into("<I", head, 0x64, n)
        struct.pack_into("<II", head, 0x78, n + 2, 0x8427)
        head[0x80:0x84] = b"SAVE"
        for i in range(n):
            e = 0xA0 + 0x3C * i
            struct.pack_into("<II", head, e + 0x10, size, 0x8497)
            head[e + 0x18:e + 0x20] = b"f%07d" % i
            struct.pack_into("<I", head, e + 0x38, 1)              # every file: the same bytes
        data = bytes(head) + bytes(size)
        tracemalloc.start()
        try:
            with self.assertRaises(saves.FormatError):
                saves.load(data)
            self.assertLess(tracemalloc.get_traced_memory()[1], 32 << 20)
        finally:
            tracemalloc.stop()

    def test_keys_and_aes(self):
        self.assertEqual(aes128.encrypt(bytes(range(16)), bytes.fromhex("00112233445566778899aabbccddeeff")).hex(),
                         "69c4e0d86a7b0430d8cdb78070b4c55a")
        self.assertEqual(aes128.decrypt(saves.PSV_KEY[2], bytes(16)).hex(), "56e3a14950069f10141107e1780fc133")
        self.assertEqual(aes128.encrypt(saves.PSV_KEY[1], bytes(16)).hex(), "7543deb5a2a0f952e3bcb4702d81a247")
        for seed, k1, k2 in ((bytes(20), "71b61141282c3eb8240401760922122f7543deb5",
                              "e5ec5fa4e7dac1a7072ca1ec6364edef56e3a149"),
                             (saves.SEED, "aa67d6f6e308d186f370980cd961b8aa358d1416",
                              "ae5f6d1ffea8965bce06ebc0b108a08efad9dd4f"),
                             (b"www.bucanero.com.ar\0", "b7c142996910d03e4fa9ebd98ac32872ffa7a604",
                              "81228039f3dd2d41942e05aa2fff19bf10ddb697")):
            self.assertEqual(saves.psv_hmac_key(1, seed).hex(), k1)
            self.assertEqual(saves.psv_hmac_key(2, seed).hex(), k2)

    def test_signature_states(self):
        out = saves.write_psv(a_save())
        self.assertEqual(saves.load(out).note, "valid")
        changed = bytearray(out)
        changed[-1] ^= 1
        self.assertEqual(saves.load(bytes(changed)).note, "invalid")
        changed[0x1C:0x30] = bytes(20)
        self.assertEqual(saves.load(bytes(changed)).note, "unsigned")

    def test_layout(self):
        s = a_save()
        out = saves.write_psv(s)
        n = len(s.files)
        self.assertEqual(struct.unpack_from("<I", out, 0x64)[0], n)
        start = 0xA0 + 0x3C * n
        self.assertEqual(len(out), start + sum(len(f.data) for f in s.files))
        sys_off, sys_len, ico_off, ico_len = struct.unpack_from("<IIII", out, 0x44)
        self.assertEqual((sys_off, sys_len), (start, 964))
        self.assertEqual(out[ico_off:ico_off + ico_len], s.files[1].data)
        self.assertEqual(struct.unpack_from("<IIII", out, 0x54), (ico_off, ico_len, ico_off, ico_len))
        self.assertEqual(saves.psv_filename("BESCES-50501REZ"), "BESCES-5050152455A.PSV")
        self.assertEqual(saves.psv_filename("BASLUS-006620000000A"), "BASLUS-006623030303030303041.PSV")

    def test_ps1(self):
        blocks = b"SC" + bytes(range(256)) * 63 + bytes(8192 * 2 - 2 - 256 * 63)
        frame = bytearray(128)
        struct.pack_into("<IIH", frame, 0, 0x51, len(blocks), 0xFFFF)
        frame[0x0A:0x1E] = b"BASLUS-00000TEST0000"
        x = 0
        for c in frame[:0x7F]:
            x ^= c
        frame[0x7F] = x
        mcs = bytes(frame) + blocks
        out, name = saves.write_psv_ps1(mcs)
        self.assertEqual(name, "BASLUS-00000TEST0000")
        got = saves.load(out)
        self.assertEqual((got.kind, got.system, got.note, got.save), ("psv", "ps1", "valid", mcs))

    def test_real_files_when_given(self):
        d = os.environ.get("PS3MCA_SAVE_SAMPLES")
        if not d:
            self.skipTest("PS3MCA_SAVE_SAMPLES is not set")
        for f in sorted(os.listdir(d)):
            with open(os.path.join(d, f), "rb") as h:
                got = saves.load(h.read())
            if got.kind == "psv":
                self.assertEqual(got.note, "valid", f)


class InTheApp(Case):
    def before(self):
        self.world.store("hw", virtual.VCard(ID_A, saves=virtual.demo_saves(["BASLUS-29001AURORA"])))

    def card(self):
        return self.world.load("hw")

    def test_import_each_format(self):
        from ps3mca.ui.overlay import ConfirmSheet
        self.select(self.hw)
        for i, (ext, maker) in enumerate((("max", make_max), ("cbs", make_cbs), ("xps", make_xps),
                                         ("psv", saves.write_psv))):
            s = a_save(f"BASLUS-2900{i}TEST{ext.upper()}")
            p = os.path.join(self.state, f"in.{ext}")
            with open(p, "wb") as f:
                f.write(maker(s))
            self.win.start_import(self.hw, [p])
            self.until(lambda: not self.studio.busy and (
                s.name in [x.name for x in self.hw.saves] or isinstance(self.win.overlay.top, ConfirmSheet)))
            if isinstance(self.win.overlay.top, ConfirmSheet):
                self.win.overlay.top.b_ok.click()
            self.until(lambda: s.name in self.card().saves and not self.studio.busy)
            self.assertEqual(self.card().saves[s.name].files, files_of(s), ext)

    def test_a_mixed_batch(self):
        from ps3mca.formats import psu as _psu
        from ps3mca.ui.overlay import ConfirmSheet
        self.select(self.hw)
        a, b = a_save("BASLUS-29010MIXEDMAX"), a_save("BASLUS-29011MIXEDPSU")
        pa, pb = os.path.join(self.state, "a.max"), os.path.join(self.state, "b.psu")
        with open(pa, "wb") as f:
            f.write(make_max(a))
        with open(pb, "wb") as f:
            f.write(_psu.build(b))
        self.win.start_import(self.hw, [pa, pb])
        done = lambda: {a.name, b.name} <= set(self.card().saves) and not self.studio.busy
        self.until(lambda: done() or isinstance(self.win.overlay.top, ConfirmSheet) and not self.studio.busy)
        if isinstance(self.win.overlay.top, ConfirmSheet):
            self.win.overlay.top.b_ok.click()
        self.until(done)

    def test_a_ps1_save_is_refused_on_a_ps2_card(self):
        from ps3mca.ui.overlay import MessageSheet
        blocks = b"SC" + bytes(8190)
        frame = bytearray(128)
        struct.pack_into("<IIH", frame, 0, 0x51, len(blocks), 0xFFFF)
        frame[0x0A:0x10] = b"BASLUS"
        p = os.path.join(self.state, "ps1.psv")
        with open(p, "wb") as f:
            f.write(saves.write_psv_ps1(bytes(frame) + blocks)[0])
        self.select(self.hw)
        self.win.start_import(self.hw, [p])
        self.until(lambda: isinstance(self.win.overlay.top, MessageSheet))
        self.assertEqual(len(self.card().saves), 1)

    def test_export_for_ps3(self):
        self.select(self.hw)
        self.win._sel = lambda: [x for x in self.hw.saves if x.name == "BASLUS-29001AURORA"]
        out = os.path.join(self.state, "psv")
        os.makedirs(out)
        self.win.export_dialog(out, psv=True)
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        files = os.listdir(out)
        self.assertEqual(files, [saves.psv_filename("BASLUS-29001AURORA")])
        with open(os.path.join(out, files[0]), "rb") as f:
            got = saves.load(f.read())
        self.assertEqual(got.note, "valid")
        self.assertEqual(files_of(got.save), self.card().saves["BASLUS-29001AURORA"].files)
