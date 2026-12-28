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
  By mmceman's protocol document (read, not tried): 8b replaces 81 as the first byte, and the reply is ff aa 00,
  version, product, revision, ff. So this reply says version 8b, product 27, revision 00, end 00: not what the
  document gives for a PRO2 (product 02, end ff). Get card and get channel also end in 00 and read 0 here, so
  firmware 1.6.0 behind the adaptor may only be filling the reply. Not shifted: nothing goes in front of 8b.
- The slot (F7) is remembered by the card until it loses power. Login tries: configured keys with the slot as it is,
  developer in slot 0, retail in slot 1. If a slot was selected, it is set back to 0 on close.
- Third-party cards that log in (and so have a card ID) are written like Sony cards, also those that erase 32 pages at
  a time (since 2026-12-02, see below). Cards that are not identified stay read-only. MMCE emulators other than the
  PRO2 stay read-only. A PRO2 ID may not be unique, and it can switch virtual cards without a removal event.
- A filesystem laid out in blocks of a different size than the card erases (16-page layout on a 32-page card) is
  only read. Images can hold either layout and are written as they are.

## Cards that erase 32 pages at a time (third-party 128 MB), 2026-12-02
The superblock says pages_per_block 32 and its journal blocks (backup_block1/2) count 32-page blocks; the card's own
layout here: ifc 8-11, alloc_offset 524, journal 8191/8190. The program still works in 16-page blocks; the adaptor
code turns them into erase blocks:
- an erase is addressed to the erase block (page = block x 32) and wipes exactly that;
- changing 16 pages reads the other 16 as they are on the card, then journals and writes all 32. When both halves
  change, they are written together (write_eblock), one erase and one journal entry;
- the journal is the console's own format in 32-page units: copy of the whole erase block in backup_block1, target in
  page 0 of backup_block2 and "copy complete" in its page 1.
On this layout block 0 holds the superblock together with the allocation table's first clusters, so changing files can
rewrite it. If power is lost while it is being rewritten, page 0 may be unreadable; the superblock is then taken from
the journal's finished copy of block 0 (the journal is always the last two erase blocks) and the write is completed.
A console that finds such a card may report it unformatted: do not format it, read or write it here once.
Journal marks that cannot be read (power lost while the journal itself was erased) are discarded: the target is only
touched once both marks are written. Damage in the journal blocks is not reported by check for the same reason.
Measured on the card (read 6-14 ms per page): `info` 7 s (it reads the 512 KB allocation table); importing a 78 KB save
32 s (14 journalled erase-block writes of 0.8 s); deleting it 5.5 s; a 7.7 MB save 788 s with the journal and 213 s
with --fast (data into erase blocks nothing uses, unjournalled; the table and folders journalled), which the app uses
for imports to these cards. Deleting the 7.7 MB save: 8 s.
Faster since (same card, empty, old build against new): the 78 KB save 34.6 s -> 9.0 s, the 7.7 MB save with --fast
397 s -> 194 s. An import now reads the allocation table only until it has found enough free space (not all 512 KB,
twice), keeps what the check before writing read, does not read blocks that only new data will fill, makes the save's
folders big enough at once, and compares the result with what was read back while writing instead of reading it all
again (--verify-card still does). A full backup or check of this card takes about 27 minutes.
Reading is limited by the card link, not by the number of requests: reading a page in three requests of 176 or 255
bytes instead of five of 128 gave the same data and was only 9% faster (6.05 -> 5.51 ms, Sony 8 MB card), so it is not
used. The adaptor answers 55 a4 to the one-request page read (AA 52) found in the PS3's library.
The write speed test is refused on these cards (it puts its block back page by page, which needs 16-page erases).

## Write tests, 2026-12-01 (scratch probes, before writing was supported)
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

## A MemCard PRO2 as the adaptor itself
Plugged into the PC by USB in its adaptor mode, a PRO2 enumerates as the Sony adaptor (054c:02ea). It follows Sony's
PS3 library rather than the adaptor: pages are read with AA 52 (the Sony adaptor answers that with 55 A4), and a card
command it does not know is left unanswered, after which it answers nothing but AA 40 (with 55 AF) until the next
AA 52. The program wakes it with a read of page 0 and then reads all pages that way (about 3 ms a page; an 8 MB
backup takes about a minute). It is shown as "MemCard Pro2 acting as the adaptor", drawn as the PRO2 with its Manage
screen (also while it has no card ready, which only it answers with 55 AF). Its replies leave out spare bytes 10 and
11, which are filled in from the data.
Its 8 MB cards are written as the PS3 writes, one page per AA 57 (`AA 57 03 <page LE32> <528 bytes> 55 2B`, answered
55 5A in about 1.2 ms; the frame is from Sony's library as decompiled for sd2psXtd). Measured 2026-12-04 on a spare
virtual card: the page reads back as written, a page is overwritten without an erase, and the PRO2 keeps the ECC it
computes, not the spare bytes sent. There is no erase command, so an erase (the journal's) writes blank pages, and a
block that is written whole is not erased first. Writes keep the same rules as for any emulator: a backup first and
the virtual card's ID confirmed. Signing (FreeMcBoot) through it has not been tried and is refused.
Telling it from a Sony adaptor without opening it: the Sony adaptor's firmware answers string descriptor 1
("Renesas") and 3 ("000000000000"), which its device descriptor does not list; the PRO2 copies the descriptor and
refuses them. `ps3mca-cli adaptors` reports this as kind sony or emulator.
