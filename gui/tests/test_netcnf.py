"""The PS2's own network settings (BWNETCNF): the scrambling, learning a console's key, editing, and the
settings editor's page, with made-up consoles. Never hardware, never a real console's files."""
import os
import random
import shutil

from tests.harness import Case, ID_A, ID_B
from ps3mca import netcnf, virtual
from ps3mca.ps2conf import ConfError
from ps3mca.ui.ps2settings_ui import consoles
from tests.test_ps2settings import EditorBase


def key_of(ident):
    """The rotation amounts netcnf derives from an 8-byte i.LINK ID."""
    out = []
    for b in ident:
        out += [(b >> 5) + 1, ((b >> 2) & 7) + 1, (b & 3) + 1]
    return out


KEY = key_of(bytes([0x08, 0x00, 0x46, 0x13, 0x37, 0xC0, 0xFE, 0x80]))
OTHER = key_of(bytes([0x08, 0x00, 0x46, 0x77, 0x01, 0x22, 0x9A, 0x80]))
ICONS = {netcnf.ICON: (bytes(range(256)) * 0x84)[:0x8398], netcnf.ICON_SYS: b"PS2D" + bytes(0x3C0)}
H = netcnf.HEADER.decode()
STATIC = (H + "type nic\n-dhcp\naddress \"10.1.2.3\"\nnetmask \"255.255.255.0\"\nnameserver add 10.1.2.1\n"
          "route add -net 0.0.0.0 gw 10.1.2.1 netmask 0.0.0.0\n").encode()


def folder(key, ifc=None, name="Home"):
    c = netcnf.NetConfig.blank(key, ICONS, name)
    files = c.to_files()
    if ifc is not None:
        files["BWNETCNF/ifc000.dat"] = netcnf.encode(ifc, key)
    return files


def save_of(files):
    return virtual.VSave({p.split("/", 1)[1]: d for p, d in files.items()}, protected=True)


class Scrambling(Case):
    def test_round_trip_and_learning(self):
        rnd = random.Random(7)
        for _ in range(60):
            key = key_of(bytes(rnd.randrange(256) for _ in range(8)))
            files = folder(key, STATIC)
            datas = [files["BWNETCNF/ifc000.dat"], files["BWNETCNF/dev000.dat"]]
            self.assertEqual(netcnf.decode(datas[0], key), STATIC)
            self.assertEqual(netcnf.encode(STATIC, key), datas[0])
            self.assertEqual(netcnf.learn_key(datas), key)
            for odd in (STATIC + b"x", STATIC[:-1]):
                self.assertEqual(netcnf.decode(netcnf.encode(odd, key), key), odd)

    def test_not_learned_from_what_is_not_there(self):
        self.assertIsNone(netcnf.learn_key([]))
        self.assertIsNone(netcnf.learn_key([os.urandom(200)]))
        self.assertIsNone(netcnf.learn_key([STATIC]))                         # plain text is not scrambled
        a, b = folder(KEY, STATIC), folder(OTHER, STATIC)
        self.assertIsNone(netcnf.learn_key([a["BWNETCNF/ifc000.dat"], b["BWNETCNF/dev000.dat"]]))

    def test_files_of_two_consoles_are_refused(self):
        files = folder(KEY)
        files["BWNETCNF/dev000.dat"] = folder(OTHER)["BWNETCNF/dev000.dat"]
        with self.assertRaises(ConfError):
            netcnf.NetConfig.from_card(files)

    def test_larger_than_the_ps2_writes_is_not_learned(self):
        big = netcnf.encode(STATIC + b"# " + b"x" * netcnf.MAX_FILE + b"\n", KEY)
        self.assertIsNone(netcnf.learn_key([big]))
        self.assertEqual(netcnf.learn_key([netcnf.encode(STATIC, KEY)]), KEY)

    def test_key_text(self):
        self.assertEqual(netcnf.key_from_text(netcnf.key_text(KEY)), KEY)
        for bad in ("", "1" * 23, "9" * 24, "x" * 24, None, "8" * 24):
            self.assertIsNone(netcnf.key_from_text(bad))
        self.assertNotIn(netcnf.key_text(KEY), netcnf.console_tag(KEY))


class Editing(Case):
    def test_values_and_unchanged_bytes(self):
        files = folder(KEY, STATIC)
        c, key = netcnf.NetConfig.from_card(files)
        self.assertEqual(key, KEY)
        self.assertEqual(dict(c.items()), {"name": "Home", "dhcp": "0", "address": "10.1.2.3",
                                           "netmask": "255.255.255.0", "gateway": "10.1.2.1", "dns1": "10.1.2.1",
                                           "phy_config": "auto"})
        self.assertFalse(c.changed)
        self.assertEqual(c.file_writes(), [])
        self.assertEqual(c.to_files(), files)

    def test_to_automatic_and_back(self):
        c = netcnf.NetConfig.from_card(folder(KEY, STATIC))[0].copy()
        c.set("dhcp", "1")
        self.assertEqual(netcnf.decode(c.to_files()["BWNETCNF/ifc000.dat"], KEY),
                         (H + "type nic\ndhcp\nnameserver add 10.1.2.1\n").encode())
        c.set("dhcp", "0")
        for k, v in (("address", "192.168.5.9"), ("netmask", "255.255.0.0"), ("gateway", "192.168.5.1"),
                     ("dns2", "1.1.1.1"), ("phy_config", "tx_fd"), ("name", "Upstairs")):
            c.set(k, v)
        self.assertEqual(c.problems(), [])
        again, _ = netcnf.NetConfig.from_card(c.to_files())
        self.assertEqual(again.get("gateway"), "192.168.5.1")
        self.assertEqual((again.get("dns1"), again.get("dns2")), ("10.1.2.1", "1.1.1.1"))
        self.assertEqual(again.get("phy_config"), "tx_fd")
        self.assertEqual(again.get("name"), "Upstairs")
        self.assertEqual({p for p, _, _ in c.file_writes()},
                         {"BWNETCNF/BWNETCNF", "BWNETCNF/ifc000.dat", "BWNETCNF/dev000.dat"})

    def test_problems(self):
        c = netcnf.NetConfig.blank(KEY, ICONS)
        c.set("dhcp", "0")
        self.assertEqual(len(c.problems()), 3)
        with self.assertRaises(ConfError):          # it would become the first, DNS 1
            c.set("dns2", "1.1.1.1")

    def test_values_that_cannot_be_stored(self):
        c = netcnf.NetConfig.blank(KEY, ICONS)
        for k, v in (("name", 'a"b'), ("name", "a,b"), ("name", ""), ("auth_key", "a\\b"), ("phy_config", "fast"),
                     ("address", "é")):
            with self.assertRaises(ConfError, msg=(k, v)):
                c.set(k, v)

    def test_dns_set_together(self):
        two = STATIC.replace(b"nameserver add 10.1.2.1\n", b"nameserver add 10.1.2.1\nnameserver add 10.1.2.2\n")
        for d1, d2, want in (("", "", []), ("9.9.9.9", "", ["9.9.9.9"]), ("9.9.9.9", "8.8.8.8", ["9.9.9.9", "8.8.8.8"])):
            c, _ = netcnf.NetConfig.from_card(folder(KEY, two))
            c.set_dns(d1, d2)
            self.assertEqual([x for x in (c.get("dns1"), c.get("dns2")) if x], want)
        c, _ = netcnf.NetConfig.from_card(folder(KEY, two))
        with self.assertRaises(ConfError):          # DNS 2 would become DNS 1
            c.set("dns1", "")
        c.set("dns2", "")
        c.set("dns1", "")
        self.assertEqual((c.get("dns1"), c.get("dns2")), (None, None))
        c, _ = netcnf.NetConfig.from_card(folder(KEY, STATIC))
        c.set_dns("", "")
        c.set_dns("9.9.9.9", "8.8.8.8")             # none before: added after the address lines
        self.assertIn(b'netmask "255.255.255.0"\nnameserver add 9.9.9.9\nnameserver add 8.8.8.8\n',
                      netcnf.decode(c.to_files()["BWNETCNF/ifc000.dat"], KEY))
        self.assertEqual((c.get("dns1"), c.get("dns2")), ("9.9.9.9", "8.8.8.8"))
        with self.assertRaises(ConfError):
            c.set_dns("", "8.8.8.8")

    def test_unknown_lines_kept(self):
        text = (H + "type nic\nvendor \"SCE\"\ndhcp\nmtu 1454\n# a note\nnameserver add 9.9.9.9\n").encode()
        c = netcnf.NetConfig.from_card(folder(KEY, text))[0].copy()
        c.set("dns1", "8.8.8.8")
        out = netcnf.decode(c.to_files()["BWNETCNF/ifc000.dat"], KEY)
        self.assertEqual(out, text.replace(b"9.9.9.9", b"8.8.8.8"))

    def test_new_folder_as_the_ps2_makes_it(self):
        c = netcnf.NetConfig.blank(KEY, ICONS, "Home")
        name, files = virtual.psu_parse(c.psu())
        self.assertEqual(name, "BWNETCNF")
        self.assertEqual(set(files), {"BWNETCNF", "net000.cnf", "ifc000.dat", "dev000.dat", "SYS_NET.ICO", "icon.sys"})
        self.assertEqual(files["BWNETCNF"], b"0,1,net000.cnf,Combination1\n1,1,ifc000.dat,Home\n"
                                            b"2,1,dev000.dat,SCE/Ethernet (Network Adaptor)\n")
        self.assertEqual(netcnf.decode(files["ifc000.dat"], KEY), (H + "type nic\ndhcp\n").encode())
        self.assertEqual(int.from_bytes(c.psu()[:2], "little"), netcnf.DIR_MODE)


class NetPage(EditorBase):
    def before(self):
        shutil.rmtree(consoles().folder, ignore_errors=True)
        saves = {**virtual.demo_saves(["BASLUS-29001AURORA"]), **virtual.demo_homebrew(),
                 "BWNETCNF": save_of(folder(KEY, STATIC))}
        self.world.store("hw", virtual.VCard(ID_A, saves=saves))

    def net(self, s):
        return self.page(s, "BWNETCNF/BWNETCNF")

    def card_files(self):
        sv = self.card_now().saves.get("BWNETCNF")
        return {f"BWNETCNF/{n}": d for n, d in sv.files.items()} if sv else None

    def test_shown_and_learned(self):
        s = self.open()
        pg = self.net(s)
        self.assertEqual(pg.inputs["dhcp"].raw(), "0")
        self.assertEqual(pg.inputs["address"].raw(), "10.1.2.3")
        self.assertEqual(pg.inputs["gateway"].raw(), "10.1.2.1")
        self.assertNotIn("auth_key", pg.inputs)                 # not a PPPoE connection
        known = consoles().load()
        self.assertEqual([c["key"] for c in known], [netcnf.key_text(KEY)])
        self.assertEqual(consoles().icons(), ICONS)
        log = " ".join(str(x) for x in self.studio.log)
        self.assertNotIn(netcnf.key_text(KEY), log)

    def test_edit(self):
        s = self.open()
        pg = self.net(s)
        pg.inputs["dhcp"].set("1")
        pg.inputs["dns2"].set("1.0.0.1")
        txt = self.save(s)
        self.assertIn("Manual  →  Automatic (DHCP)", txt)
        c, key = netcnf.NetConfig.from_card(self.card_files())
        self.assertEqual(key, KEY)
        self.assertEqual(dict(c.items()), {"name": "Home", "dhcp": "1", "dns1": "10.1.2.1", "dns2": "1.0.0.1",
                                           "phy_config": "auto"})

    def test_manual_without_a_gateway_is_refused(self):
        s = self.open()
        pg = self.net(s)
        pg.inputs["gateway"].set("")
        s.review()
        self.assertIs(self.win.overlay.top, s)
        self.assertIn("gateway", s.msg.text())

    def test_what_the_file_cannot_hold_is_reported(self):
        for k, v, said in (("name", "Home, upstairs", "commas"), ("dns1", "", "DNS 2 needs DNS 1")):
            s = self.open()
            pg = self.net(s)
            pg.inputs["dns2"].set("1.0.0.1")
            pg.inputs[k].set(v)
            s.review()
            self.assertIs(self.win.overlay.top, s)
            self.assertIn(said, s.msg.text())
            s.dismiss()
            self.settle()

    def test_both_dns_cleared(self):
        s = self.open()
        pg = self.net(s)
        pg.inputs["dns2"].set("1.0.0.1")
        self.save(s)
        s = self.open()
        pg = self.net(s)
        pg.inputs["dhcp"].set("1")
        pg.inputs["dns1"].set("")
        pg.inputs["dns2"].set("")
        self.save(s)
        c, _ = netcnf.NetConfig.from_card(self.card_files())
        self.assertIsNone(c.get("dns1"))
        self.assertIsNone(c.get("dns2"))

    def test_created_on_another_card_for_a_known_ps2(self):
        self.open().dismiss()                                    # learned from this card
        self.settle()
        other = virtual.VCard(ID_B, saves=virtual.demo_homebrew())
        self.put_card(other)
        s = self.open()
        pg = self.net(s)
        self.assertIsNone(pg.conf)
        self.assertIsNotNone(pg.create)
        pg.create.setChecked(True)
        pg.inputs["dns1"].set("5.6.7.8")
        txt = self.save(s)
        self.assertIn("a new save", txt)
        files = self.card_files()
        self.assertEqual(set(files), {f"BWNETCNF/{n}" for n in ("BWNETCNF", "net000.cnf", "ifc000.dat", "dev000.dat",
                                                                 "SYS_NET.ICO", "icon.sys")})
        c, key = netcnf.NetConfig.from_card(files)
        self.assertEqual(key, KEY)
        self.assertEqual((c.get("dhcp"), c.get("dns1")), ("1", "5.6.7.8"))

    def test_not_offered_for_an_unknown_ps2(self):
        self.put_card(virtual.VCard(ID_B, saves=virtual.demo_homebrew()))
        s = self.open()
        pg = self.net(s)
        self.assertIsNone(pg.conf)
        self.assertIsNone(pg.create)
        self.assertIn("learns", self.texts(pg.widget))
        self.assertEqual(consoles().load(), [])
