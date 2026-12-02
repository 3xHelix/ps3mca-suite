# PS1 memory cards: findings and design

Evidence: [M] measured 2026-12-01 on the CECHZM1 reader (054c:02ea, rev 1.00) with an official Sony 128 KB card;
[D] psx-spx (consoledev.net), not verified here; [R] paolo-caroni/ps3mca-ps1 source (check its licence before
reusing code; nothing was copied). Writing was tested on that card (below); it was left with its original bytes.

## Transport
- AA 40 -> 55 ss. 00 empty, 01 PS1, 02 PS2 [M]. ~20.5 ms per poll. Polling between reads is harmless (300/300) [M].
- AA 42 lenL lenH + payload -> 55 5A lenL lenH + reply of the same length; failure is the 2 bytes 55 AF [M].
- No authentication, no term code, no page/erase commands, no ECC.
- Identical answers after closing and reopening the interface [M].

## Read (81 52 00 00 MSB LSB + zeros, 140 bytes)
Reply, offsets in the whole 144 bytes: 5 FLAG, 6-7 5A 5D, 8-9 (don't care), 10-11 5C 5D, 12-13 sector echoed,
14-141 data, 142 checksum (MSB^LSB^data), 143 = 47 [M].
Accept only: length 144, 5A5D, 5C5D, echoed address, checksum, 47. Otherwise retry, then fail.
- Sector >= 400h: 55 AF [M]; card stays usable. Many clones wrap with AND 3FFh [D], so check the range ourselves.
- Too long: 55 AF. Too short: truncated but "55 5A" reply, no 47. Aborted read (10 bytes): harmless [M].
- 10.09 ms per sector (10.05-10.37), sequential or random: 10.3 s per card, 12.4 KB/s [M].
  Reads: 5 full passes plus the edge tests, all identical where compared.

## Get ID (81 53 + zeros, 10 bytes)
5A 5D 5C 5D 04 00 00 80 [M]: 400h sectors of 80h bytes. Sony only [D]. Not unique. Say "answers like a Sony card".
Sending 12 bytes -> 55 AF; 8 bytes -> truncated [M].

## Write (81 57 00 00 MSB LSB data[128] checksum 00 00 00, 138 bytes) [M]
Last reply byte: 47 good, 4E bad checksum, FF bad sector. No erase: a sector is the unit. Always read back.
FLAG bit 3 (08) is set at power-up and cleared only by a write; bit 2 may report a write error on the NEXT command [D].
FLAG was 08 on all 256 sampled reads [M].

## Identity: the hard part
PS1 cards have no ID, so the PS2 "exact card ID" gate cannot exist. Proposed replacement, all required for a write:
1. Removal latch: same adaptor handle and no 02/03 on endpoint 83 since the user confirmed.
2. Contents fingerprint: SHA-256 of the full card, taken when shown, rechecked just before the first write.
3. Verified backup of the whole card first. At 128 KB it is cheap, so for every write, not only format/restore.
4. After our first write FLAG bit 3 should read 0; if it returns to 1 the card was power-cycled: stop.
   Needs the write test to confirm that this reader keeps the card powered between commands.
Two blank cards are indistinguishable by contents; only 1 and 4 tell them apart.

## Filesystem
16 blocks of 64 sectors. Block 0: header "MC", 15 directory frames (state 51/52/53 used, A0 free, A1-A3 deleted;
size; next block - 1 or FFFF; 20-char name; XOR), bad-sector list 16-35, replacements 36-55, test sector 63 [D].
The Sony card's directory and list checksums are right, and sector 63 is all zero, not a copy of the header [M].
- No journal. Order: data blocks, then 52/53 links, then the 51 frame last. Delete: 51 -> A1 first.
- Bad-sector list entries redirect a sector; reads and writes must honour it. A card with entries: read-only at first.
- Deleted saves keep their data (A1-A3): undelete is possible, a function PS2 cards do not have.
- Title Shift-JIS, 1-3 icon frames of 16x16x4bpp with a 16-colour palette: 2D animation, no 3D renderer.
- PocketStation cards answer like PS1 cards and have extra commands [D]; treat as plain PS1, never send those.

## Functions
| Function | PS1 |
|---|---|
| View, details, icons, titles | yes (2D icons) |
| Backup, verify, compare, check | yes; .mcr/.mcd raw, read .gme/.mem/.psx/.vgs headers |
| Export / import a save | .mcs; import also 54-byte Action Replay. PSU is PS2 only |
| Copy / move / delete / undelete | within PS1 only; a PS1 save on a PS2 card is a different thing |
| Format, restore, clone, create image | yes, after the write test |
| Mount in Dolphin | yes, FUSE: one .mcs per save plus card.mcr; read-only first |
| FreeMcBoot, MagicGate, ECC | none |

## Code plan
- src/ps1mca.c: transport above, sharing USB open, claim and removal latch with ps3mca_backend.c (split those out).
- src/ps1fs.[ch]: parser and planner on a 128 KB memory image; every change becomes an ordered list of sector writes.
- tool.c: dispatch on card type; `info` gains "system":"ps1"|"ps2". Replace the EMEDIUMTYPE refusal (main.c mount too).
- file_backend.c: 131072 bytes + "MC" = PS1 raw.
- GUI: presence "ps1" (studio.py, sidebar.py, model.py, ui/main.py), formats/ps1.py, per-system action table.
- test/fake_usb.c: simulated PS1 card, with the measured replies, pulls, power cuts and bad sectors.

## Write measurements [M]
- Reply 142 bytes, 5C 5D then 47 (good) or 4E (bad checksum, sector unchanged). 8.6 ms.
- Afterwards the card is busy: the next command gets 55 AF if it comes within about 5 ms, never after 10 ms. 12 ms is used.
- FLAG 08 -> 00 on the first good write; still 00 after status polls, close/reopen and 10 s idle. A bad-checksum write
  leaves 08. So 00 -> 08 means the card lost power (used as a second removal latch).
- Full cycle on the Sony card: import, import --as, rm, undelete, overwrite, format, restore; 32-52 s each (backup, second
  reading, write, full verify). Export matched; the card ended byte-identical to backups/ps1-card-20261201.mcd.

## Implemented
src/ps1fs.c (filesystem), src/tool_ps1.inc (commands, incl. undelete), PS1 section of src/ps3mca_backend.c, src/ps1_fuse.c
(read-only mount), gui formats/ps1.py. Tests: test/ps1_test.py, gui/tests/test_ps1.py. `card_id` of a PS1 card is a
fingerprint of its contents, and every write to one needs --confirm-id and --pre-backup. Cards with remapped sectors are
read-only. A power cut during an overwrite can leave old and new save under one name: both intact, `check` reports it.

## Still needed
1. Insert/remove events with a PS1 card. 2. A real card or image with real saves. 3. A third-party card.
4. A console reading a save written here. 5. Read-write mount.
