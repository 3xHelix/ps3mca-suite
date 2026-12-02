"""Pure logic: protocol, names, argument safety, guards, mount parsing, settings."""
import os
import tempfile
import unittest

from tests import harness
from ps2mc import guard, ident, model, mounts, tool, util, virtual
from ps2mc.settings import Settings
from ps2mc.tasks import TaskError
from ps2mc.ui import settings_ui


def feed(data, code=0, crashed=False):
    p = tool.EventParser()
    for i in range(0, len(data), 7):
        p.feed(data[i:i + 7])
    return p.outcome(code, crashed)


OK = b'{"ev":"result","x":1}\n'


class Protocol(unittest.TestCase):
    def test_success_needs_result_exit0_and_nothing_else(self):
        self.assertTrue(feed(b'{"ev":"progress","done":1}\n' + OK).ok)
        for bad in (b"", b'{"ev":"progress"}\n', b"garbage\n" + OK, OK + OK, OK + b'{"ev":"progress"}\n',
                    OK[:-5], OK + b"tail", b"[1]\n" + OK, b'{"ev":1}\n' + OK, b"\xff\xfe\n" + OK,
                    b'{"ev":"result","x":NaN}\n', b"[" * 5000 + b"\n" + OK):
            self.assertFalse(feed(bad).ok, bad[:40])
        self.assertFalse(feed(OK, code=1).ok)
        self.assertEqual(feed(OK, crashed=True).code, "crash")

    def test_errors(self):
        o = feed(b'{"ev":"error","code":"auth","msg":"no"}\n', 1)
        self.assertEqual((o.ok, o.code, o.msg), (False, "auth", "no"))
        self.assertEqual(feed(b'{"ev":"error","code":"nonsense"}\n', 1).code, "protocol")
        self.assertEqual(feed(b'{"ev":"error","code":"io"}\n', 0).code, "protocol")

    def test_key_material_never_survives(self):
        o = feed(b'{"ev":"error","code":"auth","msg":"key 00112233445566778899AABBCCDDEEFF bad"}\n', 1)
        self.assertNotIn("00112233", o.msg)

    def test_progress_is_bounded(self):
        for ev in ({}, {"done": -5, "total": "x"}, {"done": True}, {"phase": 5, "cancellable": "yes"},
                   {"done": 1 << 90, "total": 1 << 90}):
            p = tool.parse_progress(ev)
            self.assertTrue(0 <= p.done <= 1 << 53 and not p.cancellable)


class Arguments(unittest.TestCase):
    def test_hw_writes_need_confirmation(self):
        for c in (("import", "hw", "/a.psu"), ("copy", "/a", "S", "hw"), ("rm", "hw", "S"),
                  ("restore", "/a", "hw"), ("format", "hw")):
            for cid in (None, "", "xyz", "g" * 16, "a" * 15):
                with self.assertRaises(guard.Refused):
                    tool.build(*c, confirm_id=cid, pre_backup="/b")
        for c in (("restore", "/a", "hw"), ("format", "hw")):
            with self.assertRaises(guard.Refused):
                tool.build(*c, confirm_id="a" * 16)
        self.assertEqual(tool.build("rm", "hw", "S", confirm_id="a" * 16), ["rm", "hw", "S", "--confirm-id", "a" * 16])

    def test_option_injection(self):
        for a in ("-x", "--overwrite", "", "a\0b"):
            with self.assertRaises(guard.Refused):
                tool.build("rm", "/img", a)


class Hardware(unittest.TestCase):
    def test_tests_cannot_reach_hardware(self):
        for prog in ("/usr/bin/true", os.path.join(harness.HERE, "..", "..", "ps2mc-tool"), "/tmp/fake_tool.py"):
            with self.assertRaises(guard.Refused):
                guard.check_command(prog, ["info", "hw"])
        guard.check_command(harness.TOOL, ["info", "hw"])
        for mp in ("/home/someone/ps2card", "/mnt/x"):
            with self.assertRaises(guard.Refused):
                guard.check_mount("/usr/bin/fusermount3", "img", mp)
        with self.assertRaises(guard.Refused):
            guard.check_mount("/x/ps2mc-fuse", "hw", "/tmp/x")
        self.assertEqual(mounts.MountProbe().scan().mounts, [])

    def test_symlink_to_real_tool_is_not_fake(self):
        with tempfile.TemporaryDirectory() as d:
            link = os.path.join(d, "fake_tool.py")
            os.symlink("/usr/bin/true", link)
            self.assertFalse(guard.is_fake(link))

    def test_no_hardware_switch(self):
        guard.no_hardware = True
        try:
            with self.assertRaises(guard.Refused):
                guard.check_command(harness.TOOL, ["info", "hw"])
        finally:
            guard.no_hardware = False


class Names(unittest.TestCase):
    BAD = ["", ".", "..", "a/b", "/etc", "a\\b", "x\0y", "a?b", "a*b", "é", "a\nb", " a", "a ", "-rf", "x" * 33,
           "‮abc", 5, None]

    def test_component(self):
        for n in self.BAD:
            self.assertFalse(util.name_ok(n), repr(n))
        for n in ("BASLUS-21376XYZ", "SYS-CONF", "a.b", "icon.sys", "A B"):
            self.assertTrue(util.name_ok(n))

    def test_paths(self):
        for p in ("../x", "A/../B", "A//B", "A/./B", "//x", "", "/", "A/" * 9 + "B", None):
            with self.assertRaises(util.NameError_):
                util.split_card_path(p)
        self.assertEqual(util.split_card_path("/A/icon.sys"), ["A", "icon.sys"])

    def test_host_names(self):
        for n in ("../../etc/passwd", "/abs", "a\0b", "...", "-x", "", "x" * 500):
            h = util.host_filename(n, ".psu")
            self.assertNotIn("/", h)
            self.assertFalse(h.startswith((".", "-")))
            self.assertLess(len(h), 100)

    def test_display(self):
        self.assertNotIn("‮", util.clean("a‮b"))
        self.assertNotIn("\n", util.clean("a\nb"))
        self.assertEqual(util.clean("<b>x</b>"), "<b>x</b>")      # shown as is, labels are plain text

    def test_hostile_listing(self):
        e = [{"path": p, "dir": d, "size": z} for p, d, z in (
            ("../../x", True, 0), ("..", True, 0), ("A/../../y", False, 5), ("<img src=x>", True, 0),
            ("OK", True, 0), ("OK/icon.sys", False, 964), ("", True, 0), ("x" * 900, True, 0))]
        e += [None, 5, {}, {"path": 5}, {"path": "Z", "dir": "yes", "size": -4}]
        saves, loose = model.parse_entries(e)
        self.assertEqual([s.name for s in saves if s.valid], ["<img src=x>", "OK"])
        self.assertTrue(all("/" not in s.name and s.name != ".." for s in saves if s.valid))
        self.assertEqual(model.parse_entries("nonsense"), ([], []))

    def test_hostile_info(self):
        i = model.CardInfo({"pages": -1, "card_id": "../../../x", "ifc": "no", "free_kb": 1e9, "format": 5,
                            "bad_blocks": ["a"] * 1000, "ecc": "true"})
        self.assertEqual((i.pages, i.card_id, i.ifc, i.free_kb, i.ecc), (0, None, [], 0, False))


class Mountinfo(unittest.TestCase):
    TXT = ("36 35 98:0 / / rw - ext4 /dev/sda rw\n"
           "40 36 0:51 / /home/u/my\\040card ro,nosuid shared:1 - fuse ps2mc ro,user_id=1000\n"
           "41 36 0:52 / /mnt/b rw,nosuid - fuse ps2mc rw\n42 36 0:53 / /mnt/c rw - fuse other rw\nbroken\n")

    def test_parse(self):
        m = mounts.parse_mountinfo(self.TXT)
        self.assertEqual([(x.mountpoint, x.ro, x.dev) for x in m],
                         [("/home/u/my card", True, (0, 51)), ("/mnt/b", False, (0, 52))])

    def test_driver_args(self):
        f = mounts.parse_driver_args
        self.assertEqual(f(["ps2mc-fuse", "-o", "ro", "hw", "/a/b"], "/"), ("hw", "/a/b"))
        self.assertEqual(f(["ps2mc-fuse", "-fo", "ro", "x.ps2", "m"], "/w"), ("/w/x.ps2", "/w/m"))
        self.assertEqual(f(["ps2mc-fuse", "-d", "out", "hw"], "/"), ("hw", ""))
        self.assertEqual(f(["ps2mc-fuse"], "/"), ("", ""))

    def test_mountpoint_checks(self):
        with tempfile.TemporaryDirectory() as d:
            scan = mounts.Scan()
            os.mkdir(d + "/full")
            open(d + "/full/x", "w").close()
            os.symlink(d, d + "/link")
            open(d + "/file", "w").close()
            for bad in (d + "/full", d + "/link", d + "/file", d + "/a,b", "", "/proc/x/y"):
                with self.assertRaises(TaskError):
                    mounts.check_mountpoint(bad, scan)
            self.assertTrue(os.path.isdir(mounts.check_mountpoint(d + "/new/deep", scan)))
            scan.mounts = [mounts.MountInfo(mounts.resolve(d + "/m"), True)]
            with self.assertRaises(TaskError):
                mounts.check_mountpoint(d + "/m", scan)

    def test_launcher_lock_is_shared_with_the_desktop_helper(self):
        a, b = mounts.LauncherLock(), mounts.LauncherLock()
        with open(os.path.join(harness.HERE, "../../desktop/ps2card")) as f:
            self.assertIn("ps2card-$UID.lock", f.read())
        self.assertTrue(a.path.endswith(f"/ps2card-{os.getuid()}.lock"))
        self.assertTrue(a.acquire())
        self.assertFalse(b.acquire())
        a.release()
        self.assertTrue(b.acquire())
        b.release()


class SettingsFile(unittest.TestCase):
    def test_bad_files_fall_back(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            for data in ("", "[]", "{", '{"automount":"rw","mount_mode":5,"recent":[1]}', "[" * 9000):
                with open(p, "w") as f:
                    f.write(data)
                s = Settings(p)
                self.assertEqual((s.automount, s.mount_mode, s.recent), ("off", "ro", []))

    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x", "s.json")
            Settings(p).set(automount="ask_rw", accent="violet")
            self.assertEqual(Settings(p).accent, "violet")
            with self.assertRaises(ValueError):
                Settings(p).set(automount="rw")


class Releases(unittest.TestCase):
    def test_untrusted_json(self):
        P = settings_ui.parse_releases
        for b in (b"", b"{", b"[" * 9999, b"\xff"):
            self.assertIsNone(P(b))
        for b in (b"{}", b"5", b"[1,null,{}]"):
            P(b)
        r = P(b'[{"tag_name":"v1\\u202e","assets":[{"name":"../../x.7z","size":10,"browser_download_url":"u",'
              b'"digest":"sha256:zz"},{"name":"big","size":9e30,"browser_download_url":"u"},'
              b'{"name":"n","size":-1,"browser_download_url":"u"}]}]')
        self.assertEqual(len(r[0]["assets"]), 1)
        self.assertNotIn("/", r[0]["assets"][0]["name"])
        self.assertIsNone(r[0]["assets"][0]["sha256"])

    def test_hosts(self):
        self.assertFalse(settings_ui.url_ok(settings_ui.API))        # no network from tests
        t = guard.testing
        guard.testing = lambda: False
        try:
            self.assertTrue(settings_ui.url_ok(settings_ui.API))
            for u in ("http://api.github.com/x", "https://evil.example/x", "file:///etc/passwd",
                      "https://github.com.evil.example/", "https://api.github.com@evil.example/"):
                self.assertFalse(settings_ui.url_ok(u), u)
        finally:
            guard.testing = t


class Fallbacks(unittest.TestCase):
    def test_ident_without_parsers(self):
        load = ident._load
        ident._load = lambda n: None
        try:
            self.assertEqual(ident.product_code("BASLUS-21376X"), "SLUS-21376")
            self.assertEqual(ident.region("SLES-12345"), "PAL")
            self.assertEqual(ident.kind("BADATA-SYSTEM", True), "system")
            self.assertIsNone(ident.parse_icon_model(b"x"))
            self.assertIsNone(ident.make_renderer(64))
        finally:
            ident._load = load

    def test_psu_codecs_agree(self):
        m = ident.psu()
        if m is None:
            self.skipTest("formats.psu not present")
        files = {"a": b"x" * 1500, "b.bin": b""}
        s = m.parse(virtual.psu_build("BASLUS-00000T", files))
        self.assertEqual({f[0]: bytes(f[1]) for f in s.files}, files)
        self.assertEqual(virtual.psu_parse(m.build(s)), ("BASLUS-00000T", files))


if __name__ == "__main__":
    unittest.main()
