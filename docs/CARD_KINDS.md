# Telling PS2 cards apart

Measured 2026-12-01 on two Sony 8 MB cards, one third-party 128 MB card and one MemCard PRO2 (firmware 1.6.0).
Evidence, not proof: a clone could hold every key set. The app says "answers like a Sony card", never "genuine".

| | Sony | Third-party 128 MB | MemCard PRO2 |
|---|---|---|---|
| developer keys, slot 0 | yes | no | no |
| retail keys, slot 1 | yes (one card tried) | yes | yes |
| retail keys, other slots | no (one card tried) | no | yes, slots are ignored |
| arcade keys, default and slot 3 | yes (one card tried) | no | no |
| MMCE ping 8b 01 ff.. | refused | refused | ff aa 00 8b 27 00 00 |
| reads without login | refused | refused | allowed |
| auth reset f3 ends with | 5a | ff | ff |
| PS1 Get ID | refused | refused | answered, no PS1 data |
| pages per erase block | 16 | 32 | 16 |
| challenge | varies, may repeat | varies, may repeat | constant in 15 logins |

- 8b 27 is not an assigned MMCE product ID (2 is the PRO2), so it is shown as "likely".
- The slot (F7) is remembered by the card until it loses power. Login tries: configured keys with the slot as it is,
  developer in slot 0, retail in slot 1. If a slot was selected, it is set back to 0 on close.
- Cards that are third-party, MMCE or erase 32 pages are read-only: in block_erase and page_data_write, write_block,
  recover, the helper's arm() and open_card(), the driver's mount, and the app. A PRO2 ID may not be unique, and it can
  switch virtual cards without a removal event; neither kind has ever been written by this program.

## Write tests, 2026-12-01 (scratch probes; the program itself still refuses both kinds)
Third-party 128 MB, one blank unallocated area: program 6.2 ms, erase 1.9 ms, 3 cycles clean. An erase covers 32 pages. An
erase addressed to page 16 of a block is accepted and wipes all 32: 16-page code would destroy data. All used pages compared
equal afterwards.
MemCard PRO2, a virtual card made for the test: program 6.2 ms, erase 1.0 ms, exactly 16 pages; overwriting without erasing
works. card_id is the device's: FMCB and the test card had the same one, so an ID check cannot tell virtual cards apart.
Switching (2 of 2 measured): reads fail at once, status 0 for ~2.5 s, removal latched ~0.2 s after the first failed read, then
status 1 (PS1!) for ~60 ms, then 2. Creating a card switches to it. After writes it may refuse with "Cloud busy!"; after three
tries in 90 s it dropped off the reader and the network until it was replugged (cause unknown).

### PRO2 writes with the program, 2026-12-01 (scratch virtual card)
import of 20 KB verified and exported equal, 218 s (205 of them backup). The card syncs to cloud storage after a write; during
that time switch requests get "Cloud busy!". A 3 MB import started during an upload ran, but slowly; the screen stayed at
"Uploading 9%". Never start a second change until the device is idle. Switching in the middle of a write: not tested (the
request was refused).
The reader was unplugged at block 354 of 388 of that import. The upload resumed at once, so using the card probably holds it up
(the device has its own power here). Left behind: the old save intact, a temporary folder, one block in the journal; no errors.
Removing the folder on a copy finished the journal and gave back all space. Studio now leaves an emulator alone after a write.
Known: the first command after a switch nobody was watching reports "removed" (seen 3 times, also 30 s later); repeat it.

MemCard PRO2 files, seen on its SD card (exFAT) on 2026-12-01: PS2/ID/ID-N.mc2, N = 1 to 8 (the channel), plus name.txt. Each is a
raw 8 MB card without ECC, alloc_offset 49. A channel's file is only made when it is first selected: one card here has 8, the
other eight have 1. The state reports gameID and currentChannel; `query` lists a card once. `delete` takes only the game ID, so
it is expected to remove every channel (not tested).
All never-used cards are byte-identical (12 of 16 files), also their time stamps, so they all get the same contents ID from the
program: it cannot tell one blank card or channel from another. MemoryCard1-1.mc2 equals the USB dump of 15:46 exactly.
With "use templates" on, new cards are copies of PS2/Templates/Template_8mb.mc2 (16mb, 32mb ...), says the old web page.
os/webui on the SD card is an older web page that the card served itself over HTTP, with the same /api calls and no file transfer.
With the 250 ms drain the first command after a switch no longer reported "removed" (seen once by `ls`, once by `info`;
reported by the user, whether nothing else had used the reader in between was not recorded).

### The adaptor's timeout, and MMCE queries (2026-12-01)
Refused commands take 20.14 ms (300 of 300 on a Sony card; answered ones 0.16 to 0.25 ms), so the adaptor waits 20 ms for an /ACK.
MMCE file access makes the host wait for the SD card and OPL allows 1 to 2 s: not built. AA 40 took 20.5 ms on a PS1 card, so it
probably talks to the card itself. After MMCE ping and PS1 Get ID a Sony card refuses commands until the next login.
MemCard PRO2 1.6.0 on MemoryCard1 channel 3: get channel (05) and get card (03) -> ff aa 00 00 00 00, get status (02) ->
ff aa 00 00 00 ff; about 0.2 ms, stable, `00` filler. Neither number matches the device's screen: not usable to identify a card.
The blank channel got the same contents ID, the same as another blank card earlier that day.

Upload test, 2026-12-01: with the PRO2 in the adaptor and Studio open but not polling, a cloud upload ran to the end (seen by the
user on the device's screen). Not compared with a polling Studio, so it is not proven that polling was what stalled it before.

## Speed, 2026-12-01 (`ps3mca-cli speed hw [--write]`, a Sony card)
Read 6.0 ms per page (83 KB/s, 8 MB in ~98 s). Write with read-back 198 ms per 8 KB block (40 KB/s, ~3 min 22 s). Identical
through a hub and directly on a front port (USB 1.1, 12 Mb/s, 64-byte packets). Per exchange: 128-byte piece 1.12 ms, 16-byte
spare 0.33 ms, start/finish/erase steps 0.16-0.23 ms: about 0.17 ms fixed plus 7 µs per byte, i.e. the adaptor's link to the
card, not USB. Program and erase hardly show. israpps/ps3mca_tool uses the same 7 exchanges per page with 128-byte pieces and
no pipelining; paolo-caroni/ps3mca-ps1 waits 50 ms after each PS1 write (we wait 12). The write test uses a block that the
card's table does not use, keeps its raw pages and puts them back exactly; the card compared equal to a backup taken before.

Read-back off (`--no-readback`): 102 ms per 8 KB block, 78 KB/s, an 8 MB card in ~1 min 45 s (checked: 198 ms, ~3 min 22 s).
Backup verified by the file (default since 2026-12-01): 99 s for 8 MB, against 197 s when the card is read twice
(`--verify-card`). Every 128-byte piece already carries the adaptor's checksum and every PS2 page its ECC.
