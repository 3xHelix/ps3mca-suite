"""How fast the adaptor reads and writes the card in it."""

from .. import ops
from .overlay import ConfirmSheet, MessageSheet
from .widgets import Callout, Toggle, holder, hbox

NAMES = {"read_start": "Read: start", "read_data": "Read: 128 bytes", "finish": "Finish", "write_start": "Write: start",
         "write_data": "Write: 128 bytes", "erase": "Erase", "erase_confirm": "Erase: confirm", "erase_wait": "Erase: wait"}


def why_no_write(d):
    if d.info and d.info.why_readonly:
        return d.info.why_readonly
    if d.info and d.info.pages_per_block == 32:
        return "Only on cards that erase 16 pages at a time: this one erases 32."
    if d.info and d.info.volatile:
        return "Not on a memory card emulator: every write starts its cloud sync."
    if d.free_kb is not None and d.free_kb < 16:
        return "The card has no free space to test in."
    return ""


class SpeedSheet(ConfirmSheet):
    def __init__(self, main, d):
        self.main, self.dev, self.guard = main, d, d.guard()
        no = why_no_write(d)
        self.write = Toggle("Also test writing", False)
        self.write.setEnabled(not no)
        self.wnote = Callout("info", "One write into a block that nothing on the card uses, checked, then put back exactly as "
                             "it was. Saves are never touched.", "Writing test")
        super().__init__("Speed test", "Reads 256 pages spread over the card and times every exchange with it. About 2 seconds.",
                         main._facts(d), [("info", no, "Reading only")] if no else [], "Start", danger=False,
                         icon="transfer", width=560, body_widgets=(holder(hbox(self.write, None)), self.wnote))
        self.write.toggled.connect(self._w)
        self._w(False)
        self.accepted.connect(self._go)

    def _w(self, on):
        self.wnote.setVisible(on)
        self.main.overlay.relayout()

    def _go(self):
        self.main.run(ops.make_speed(self.main.studio, self.guard, self.write.isChecked() and self.write.isEnabled()))


def _ms(v):
    return "–" if v is None else f"{v:.1f} ms" if v >= 10 else f"{v:.2f} ms"


def _dur(s):
    if s is None:
        return "–"
    s = int(round(s))
    return f"{s // 60} min {s % 60:02d} s" if s >= 60 else f"{s} s"


def result_sheet(op):
    d = op.outcome.data
    r, w = d["read"] or {}, d["write"]
    link = f"USB {'1.1' if d['usb_mbps'] == 12 else '2.0' if d['usb_mbps'] == 480 else ''} " \
           f"({int(d['usb_mbps'] or 0)} Mb/s){', through a hub' if d['hubs'] else ', direct'}"
    facts = [("Connection", link),
             ("Reading", f"{r.get('kb_s') or 0:.0f} KB/s · {_ms(r.get('ms'))} per page"),
             ("Whole card", f"about {_dur(r.get('full_s'))} to read")]
    if w:
        facts += [("Writing", f"{w.get('kb_s') or 0:.0f} KB/s · {_ms(w.get('ms'))} per 8 KB block, "
                              f"{'read back' if d.get('readback', True) else 'not read back'}"),
                  ("Whole card", f"about {_dur(w.get('full_s'))} to write")]
    steps = {}
    for part in (r, w or {}):
        for c in part.get("cmds", []):
            if c["avg_us"] is not None and c["cmd"] not in steps:
                steps[c["cmd"]] = c["avg_us"]
    facts += [(NAMES[k], _ms(v / 1000)) for k, v in steps.items()]
    notes = [("info", "The adaptor moves about 7 µs per byte to the card plus about 0.2 ms per exchange, the same through "
              "a hub or directly. Times far above these point to a busy USB bus or a weak card.", "For comparison")]
    if w:
        notes.append(("ok", "The test block was put back exactly as it was.", "Card unchanged") if d["restored"] else
                     ("warn", "The test block was not confirmed as restored. It was free space, so no save is affected.",
                      "Check"))
    return MessageSheet("Speed test", op.title, "ok", notes, facts, width=560)
