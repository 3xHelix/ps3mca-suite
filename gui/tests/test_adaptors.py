"""Two adaptors at once: each is its own device, named to the tool by its USB port."""
import json
import os
import unittest

from tests.harness import Case, ID_A, ID_B, virtual
from tests.test_window import confirm
from ps3mca.ui.overlay import ConfirmSheet


class Two(Case):
    images = 1

    def before(self):
        with open(os.path.join(self.state, "adaptors.json"), "w") as f:
            json.dump(["1-1", "1-2"], f)
        self.world.store("hw@1-2", virtual.VCard(ID_B, saves=virtual.demo_saves(self.names[5:7])))

    def flag(self, name, on=True):
        p = os.path.join(self.state, name)
        if on:
            open(p, "w").close()
        elif os.path.exists(p):
            os.unlink(p)

    @property
    def second(self):
        return self.studio.device("hw@1-2")

    def both_ready(self):
        self.until(lambda: self.second is not None and self.second.content == "ready" and self.hw.content == "ready")
        self.settle()


class TwoAdaptors(Two):

    def test_each_its_own_card(self):
        self.both_ready()
        hw, b = self.hw, self.second
        self.assertEqual((hw.port, hw.arg, hw.card_id), ("1-1", "hw@1-1", ID_A))
        self.assertEqual((b.port, b.arg, b.card_id), ("1-2", "hw@1-2", ID_B))
        self.assertEqual(([s.name for s in hw.saves], [s.name for s in b.saves]),
                         (self.names[:3], self.names[5:7]))
        self.assertEqual((hw.name, b.name), ("Memory Card · USB 1-1", "Memory Card · USB 1-2"))
        # adaptors first, in the list and in the sidebar
        self.assertEqual([d.is_hw for d in self.studio.devices], [True, True, False])
        col = self.win.sidebar.col
        order = sorted(self.win.sidebar.tiles, key=lambda k: col.indexOf(self.win.sidebar.tiles[k]))
        self.assertEqual(order, ["hw", "hw@1-2", self.paths[0]])
        # every command names its adaptor by port, never plain "hw"
        used = [a for c in self.calls() if c[0] != "watch" for a in c[1:] if a == "hw" or a.startswith("hw@")]
        self.assertEqual(set(used), {"hw@1-1", "hw@1-2"})

    def test_copy_between_adaptors(self):
        self.both_ready()
        save = self.hw.saves[0]
        self.win.start_transfer(self.hw, [save], self.second, False)
        self.assertIsInstance(self.sheet, ConfirmSheet)
        confirm(self.sheet)
        self.assertTrue(self.finish().ok)
        self.assertEqual(self.calls("copy"), [["copy", "hw@1-1", save.name, "hw@1-2", "--confirm-id", ID_B]])
        self.assertIn(save.name, self.world.load("hw@1-2").saves)
        self.assertIn(save.name, self.world.load("hw").saves)          # copied, not moved

    def test_unplug_and_replug_the_second(self):
        self.both_ready()
        self.flag("no_adaptor@1-2")
        self.until(lambda: self.second is None)
        self.assertEqual((self.hw.content, self.hw.name), ("ready", "Memory Card"))
        self.flag("no_adaptor@1-2", False)
        self.both_ready()
        self.assertEqual(self.second.card_id, ID_B)

    def test_unplug_the_main_one(self):
        self.both_ready()
        self.flag("no_adaptor@1-1")
        self.until(lambda: self.hw.presence == "no_adaptor")
        self.assertEqual(self.second.content, "ready")
        self.flag("no_adaptor@1-1", False)
        self.both_ready()
        self.assertEqual((self.hw.port, self.hw.card_id), ("1-1", ID_A))

    def test_no_adaptor_at_all(self):
        self.both_ready()
        self.flag("no_adaptor@1-1")
        self.flag("no_adaptor@1-2")
        self.until(lambda: self.second is None and self.hw.presence == "no_adaptor")

    def test_one_in_use_by_another_program(self):
        self.both_ready()
        self.flag("busy@1-2")
        self.until(lambda: self.second.presence == "foreign")
        self.assertEqual(self.hw.content, "ready")

    def test_card_swapped_in_the_second_only(self):
        self.both_ready()
        os.unlink(self.world.hw_path("hw@1-2"))
        self.until(lambda: self.second.presence == "empty")
        self.assertEqual(self.hw.content, "ready")
        self.world.store("hw@1-2", virtual.VCard("1122334455667788", saves=virtual.demo_saves(self.names[:1])))
        self.until(lambda: self.second.content == "ready" and self.second.card_id == "1122334455667788")

    def test_not_ready_pro2_as_the_second(self):
        self.flag("not_ready@1-2")
        self.until(lambda: self.second is not None and self.second.presence == "not_ready")
        self.assertTrue(self.second.is_pro2)
        self.assertEqual(self.win.content_state(self.second, [], "")[3][0][0], "Manage")
        self.flag("not_ready@1-2", False)
        self.both_ready()


class OneWatchForBoth(Two):
    """The first watch is let report both adaptors before a load stops it: no second watch in between."""

    def before(self):
        super().before()
        from ps3mca import hw
        old, hw.HwArbiter.SETTLE_MS = hw.HwArbiter.SETTLE_MS, 400
        self.addCleanup(setattr, hw.HwArbiter, "SETTLE_MS", old)
        self.flag("slow@1-2")

    def test_both_loads_from_the_first_watch(self):
        self.both_ready()
        c = [x[0] + (" " + x[1] if len(x) > 1 else "") for x in self.calls() if x[0] in ("watch", "ls")]
        first_ls = [i for i, x in enumerate(c) if x.startswith("ls hw@")][:2]
        self.assertEqual(c[0], "watch")
        self.assertEqual(len(first_ls), 2, c)
        self.assertFalse(any(x.startswith("watch") for x in c[1:first_ls[1]]), c)


class WithAPro2(Two):
    """The second adaptor is a MemCard PRO2 acting as one: not polled, the other one still is."""

    def before(self):
        super().before()
        c = self.world.load("hw@1-2")
        c.maker, c.mmce, c.volatile = "mmce", "bridge", True
        self.world.store("hw@1-2", c)
        with open(os.path.join(self.state, "kinds.json"), "w") as f:
            json.dump({"1-2": "emulator"}, f)

    def test_named_by_what_they_are(self):
        self.both_ready()
        self.assertEqual((self.hw.adaptor, self.second.adaptor), ("sony", "emulator"))
        self.assertEqual((self.hw.name, self.second.name), ("Sony adaptor", "MemCard PRO2"))
        self.assertEqual(self.win.sidebar.tiles["hw@1-2"].subtitle(), "Acting as the adaptor · 8 MB")
        self.flag("no_adaptor@1-2")                                     # alone again: a plain name
        self.until(lambda: self.second is None and self.hw.name == "Memory Card")

    def test_a_pro2_is_left_alone_the_other_watched(self):
        self.both_ready()
        self.until(lambda: self.studio.arbiter.skip == ("1-2",))
        self.until(lambda: any(w[:3] == ["watch", "--skip", "1-2"] for w in self.calls("watch")))
        self.assertTrue(self.second.is_pro2)
        self.assertEqual(self.second.info.maker_text, "MemCard Pro2 acting as the adaptor")
        self.eject()                                                    # the main one is still watched
        self.until(lambda: self.hw.presence == "empty")
        self.assertEqual(self.second.content, "ready")

    def test_unplugged_and_back(self):
        self.both_ready()
        self.until(lambda: self.studio.arbiter.skip == ("1-2",))
        self.flag("no_adaptor@1-2")                                     # gone from the list of ports
        self.until(lambda: self.second is None and self.studio.arbiter.skip == ())
        self.flag("no_adaptor@1-2", False)
        self.both_ready()
        self.assertEqual((self.second.card_id, self.studio.arbiter.skip), (ID_B, ("1-2",)))



class SonyIsTheMainOne(Two):
    """The PRO2 on the lower port and quicker to answer: the Sony adaptor is still the main device."""

    def before(self):
        with open(os.path.join(self.state, "adaptors.json"), "w") as f:
            json.dump(["1-1", "1-2"], f)
        with open(os.path.join(self.state, "kinds.json"), "w") as f:
            json.dump({"1-1": "emulator"}, f)
        self.world.store("hw@1-2", virtual.VCard(ID_B, saves=virtual.demo_saves(self.names[5:7])))

    @property
    def second(self):
        return self.studio.device("hw@1-1")

    def test_main_device_is_the_sony_adaptor(self):
        self.both_ready()
        self.assertEqual((self.hw.port, self.hw.adaptor, self.hw.card_id), ("1-2", "sony", ID_B))
        self.assertEqual((self.second.adaptor, self.second.name, self.second.card_id), ("emulator", "MemCard PRO2", ID_A))


if __name__ == "__main__":
    unittest.main()
