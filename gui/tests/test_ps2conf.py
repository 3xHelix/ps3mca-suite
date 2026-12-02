"""The settings-file model: edits values and keeps every other byte."""
import unittest

from ps3mca.ps2conf import ConfError, ConfFile, Field


class Model(unittest.TestCase):
    def test_round_trip_is_exact(self):
        for raw in (b"", b"a=1", b"a=1\n", b"a=1\r\nb = 2\r\n", b"# note\r\n\r\nx\t=\ty  \r\nweird line\r\n",
                    b"k=\xe9\xff\r\n", b"a=1\nb=2", b"OSDSYS_menu_x = 320\r\n"):
            self.assertEqual(ConfFile(raw).to_bytes(), raw, raw)

    def test_set_keeps_style_and_order(self):
        c = ConfFile(b"# top\r\nb = 2\r\nunknown_key = keep me\r\na = 1\r\n")
        c.set("a", "5")
        c.set("new", "x")
        self.assertEqual(c.to_bytes(), b"# top\r\nb = 2\r\nunknown_key = keep me\r\na = 5\r\nnew = x\r\n")
        self.assertEqual(c.changes(), [("a", "1", "5"), ("new", None, "x")])
        self.assertEqual(ConfFile(b"a=1\n").to_bytes(), b"a=1\n")
        d = ConfFile(b"a=1")
        d.set("b", "2")
        self.assertEqual(d.to_bytes(), b"a=1\nb=2\n")

    def test_unchanged_is_unchanged(self):
        c = ConfFile(b"a=1\r\n")
        c.set("a", "1")
        self.assertFalse(c.changed)
        self.assertEqual(c.changes(), [])

    def test_refuses_line_breaks_and_controls(self):
        c = ConfFile(b"a=1\n")
        for bad in ("x\ny", "x\rz", "\x00", " lead", "trail "):
            with self.assertRaises(ConfError):
                c.set("a", bad)
        self.assertEqual(c.to_bytes(), b"a=1\n")

    def test_first_of_duplicates(self):
        c = ConfFile(b"a=1\na=2\n")
        self.assertEqual(c.get("a"), "1")
        c.set("a", "3")
        self.assertEqual(c.to_bytes(), b"a=3\na=2\n")

    def test_fields(self):
        self.assertEqual(Field("v", "V", "int", lo=0, hi=9).check(" 7 "), "7")
        self.assertEqual(Field("c", "C", "color").check("#1ea0ff"), "#1EA0FF")
        self.assertEqual(Field("i", "I", "ip").check("192.168.000.010".replace("000", "0").replace("010", "10")), "192.168.0.10")
        for f, v in ((Field("v", "V", "int", lo=0, hi=9), "10"), (Field("v", "V", "int"), "x"), (Field("i", "I", "ip"), "300.1.1.1"),
                     (Field("c", "C", "choice", choices=[("0", "a")]), "1"), (Field("b", "B", "bool"), "2"),
                     (Field("t", "T", maxlen=3), "abcd"), (Field("c", "C", "color"), "red")):
            with self.assertRaises(ConfError):
                f.check(v)

    def test_too_large(self):
        with self.assertRaises(ConfError):
            ConfFile(b"a" * (65 << 10))


if __name__ == "__main__":
    unittest.main()
